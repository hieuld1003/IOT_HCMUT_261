from __future__ import annotations

import json
import threading
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select

from app.core.config import BACKEND_ROOT, get_settings
from app.modules.logs.model import LogType
from app.modules.logs.service import record_audit_log
from app.modules.parking_lots.model import ParkingLot
from app.modules.parking_lots.schema import RemoteGateIn
from app.modules.parking_lots.service import trigger_remote_gate
from app.modules.parking_slots.schema import MotoCounterAdjustIn
from app.modules.parking_slots.service import (
    adjust_moto_counter,
    build_guidance_summary,
    ensure_default_slots_for_lot,
    runtime_store,
)
from app.modules.rfid.model import RfidEvent
from app.modules.sessions.model import ParkingSession

try:
    import paho.mqtt.client as mqtt
except ImportError:  # pragma: no cover
    mqtt = None  # type: ignore[assignment]

if TYPE_CHECKING:
    from app.services.rfid_usb_reader import RfidReaderManager

settings = get_settings()
_CONFIG_FILE = (BACKEND_ROOT / "data" / "coreiot_config.json").resolve()
_SUB_DEVICES: tuple[tuple[str, str], ...] = (
    ("SmartParking_Gateway", "gateway"),
    ("Gate_Node_01", "gate"),
    ("Sensor_Zone_A", "ultrasonic"),
    ("Camera_Zone_B", "camera_ai"),
)

_ACTIVE_GATEWAY: "CoreIotGatewayService | None" = None


def notify_coreiot_telemetry_dirty(
    soc_alert_msg: str | None = None,
    clear_soc: bool = False,
) -> None:
    if _ACTIVE_GATEWAY is not None:
        _ACTIVE_GATEWAY.trigger_push(soc_alert_msg=soc_alert_msg, clear_soc=clear_soc)


@dataclass
class CoreIotRuntimeConfig:
    enabled: bool = False
    host: str = "app.coreiot.io"
    port: int = 1883
    token: str = ""
    use_tls: bool = False
    telemetry_interval_seconds: float = 3.0


def load_coreiot_config() -> CoreIotRuntimeConfig:
    cfg = CoreIotRuntimeConfig(
        enabled=bool(settings.coreiot_enabled),
        host=(settings.coreiot_host or "app.coreiot.io").strip(),
        port=int(settings.coreiot_port or 1883),
        token=(settings.coreiot_token or "").strip(),
        use_tls=bool(settings.coreiot_use_tls),
        telemetry_interval_seconds=max(1.0, float(settings.coreiot_telemetry_interval_seconds or 3.0)),
    )
    if _CONFIG_FILE.is_file():
        try:
            raw = json.loads(_CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                if "enabled" in raw:
                    cfg.enabled = bool(raw["enabled"])
                if raw.get("host"):
                    cfg.host = str(raw["host"]).strip()
                if raw.get("port"):
                    cfg.port = int(raw["port"])
                if "token" in raw and raw["token"] is not None:
                    cfg.token = str(raw["token"]).strip()
                if "use_tls" in raw:
                    cfg.use_tls = bool(raw["use_tls"])
                if raw.get("telemetry_interval_seconds"):
                    cfg.telemetry_interval_seconds = max(1.0, float(raw["telemetry_interval_seconds"]))
        except Exception:
            pass
    return cfg


def save_coreiot_config(cfg: CoreIotRuntimeConfig) -> None:
    _CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    _CONFIG_FILE.write_text(json.dumps(asdict(cfg), indent=2, ensure_ascii=False), encoding="utf-8")


class CoreIotGatewayService:
    """Client MQTT chuẩn CoreIOT / ThingsBoard Gateway API (T08 + T15)."""

    def __init__(
        self,
        db_session_factory,
        rfid_reader_manager: "RfidReaderManager | None" = None,
    ) -> None:
        self._db_session_factory = db_session_factory
        self._rfid_reader_manager = rfid_reader_manager
        self._lock = threading.Lock()
        self._wake_event = threading.Event()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._client: Any = None

        self._config = load_coreiot_config()
        self._connected = False
        self._connecting = False
        self._last_error: str | None = None
        self._last_tx_at: str | None = None
        self._last_rpc_at: str | None = None
        self._last_rpc_summary: str | None = None
        self._tx_count = 0
        self._rx_rpc_count = 0
        self._soc_alert_active = False
        self._soc_alert_message: str | None = None

    def set_rfid_reader_manager(self, manager: "RfidReaderManager | None") -> None:
        self._rfid_reader_manager = manager

    def start(self) -> None:
        global _ACTIVE_GATEWAY
        _ACTIVE_GATEWAY = self
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="coreiot-gateway")
        self._thread.start()
        print(
            f"[COREIOT] Gateway service ready (enabled={self._config.enabled}, "
            f"host={self._config.host}:{self._config.port})"
        )

    def stop(self) -> None:
        global _ACTIVE_GATEWAY
        if _ACTIVE_GATEWAY is self:
            _ACTIVE_GATEWAY = None
        self._stop_event.set()
        self._wake_event.set()
        self._disconnect_client()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3)
        self._thread = None

    def trigger_push(self, soc_alert_msg: str | None = None, clear_soc: bool = False) -> None:
        with self._lock:
            if soc_alert_msg:
                self._soc_alert_active = True
                self._soc_alert_message = soc_alert_msg[:200]
            elif clear_soc:
                self._soc_alert_active = False
                self._soc_alert_message = None
        self._wake_event.set()

    def update_config(self, new_cfg: CoreIotRuntimeConfig) -> None:
        save_coreiot_config(new_cfg)
        with self._lock:
            self._config = new_cfg
            self._last_error = None
        self._disconnect_client()
        self._wake_event.set()

    def reconnect_now(self) -> None:
        with self._lock:
            self._last_error = None
        self._disconnect_client()
        self._wake_event.set()

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            cfg = self._config
            tok = cfg.token
            masked = (f"{tok[:4]}...{tok[-4:]}" if len(tok) > 8 else ("*" * len(tok))) if tok else ""
            return {
                "paho_available": mqtt is not None,
                "enabled": cfg.enabled,
                "host": cfg.host,
                "port": cfg.port,
                "use_tls": cfg.use_tls,
                "telemetry_interval_seconds": cfg.telemetry_interval_seconds,
                "has_token": bool(tok),
                "token_masked": masked,
                "connected": self._connected,
                "connecting": self._connecting,
                "last_error": self._last_error,
                "last_tx_at": self._last_tx_at,
                "last_rpc_at": self._last_rpc_at,
                "last_rpc_summary": self._last_rpc_summary,
                "tx_count": self._tx_count,
                "rx_rpc_count": self._rx_rpc_count,
                "soc_alert_active": self._soc_alert_active,
                "soc_alert_message": self._soc_alert_message,
                "sub_devices": [name for name, _ in _SUB_DEVICES],
            }

    def _disconnect_client(self) -> None:
        with self._lock:
            client = self._client
            self._client = None
            self._connected = False
            self._connecting = False
        runtime_store.set_coreiot_connected(False)
        if client is not None:
            try:
                client.loop_stop()
            except Exception:
                pass
            try:
                client.disconnect()
            except Exception:
                pass

    def _build_client(self, cfg: CoreIotRuntimeConfig):
        if mqtt is None:
            raise RuntimeError("paho-mqtt is not installed")
        if hasattr(mqtt, "CallbackAPIVersion"):
            client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"scp-gw-{int(time.time()) % 100000}")
        else:  # pragma: no cover
            client = mqtt.Client(client_id=f"scp-gw-{int(time.time()) % 100000}")
        client.username_pw_set(cfg.token)
        if cfg.use_tls:
            client.tls_set()
        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        client.on_message = self._on_message
        return client

    def _on_connect(self, client, _userdata, _flags, reason_code, _properties=None) -> None:
        rc_val = getattr(reason_code, "value", reason_code)
        ok = (rc_val == 0)
        with self._lock:
            self._connected = ok
            self._connecting = False
            self._last_error = None if ok else f"MQTT connect refused (rc={reason_code})"
        runtime_store.set_coreiot_connected(ok)
        if not ok:
            print(f"[COREIOT] Connect failed: rc={reason_code}")
            return

        print("[COREIOT] Connected to CoreIOT Gateway MQTT")
        client.subscribe("v1/gateway/rpc", qos=1)
        for dev_name, dev_type in _SUB_DEVICES:
            client.publish("v1/gateway/connect", json.dumps({"device": dev_name, "type": dev_type}), qos=1)
        self._wake_event.set()

    def _on_disconnect(self, _client, _userdata, _disconnect_flags=None, reason_code=None, _properties=None) -> None:
        with self._lock:
            self._connected = False
            self._connecting = False
            if reason_code not in (None, 0):
                self._last_error = f"Disconnected (rc={reason_code})"
        runtime_store.set_coreiot_connected(False)

    def _on_message(self, client, _userdata, msg) -> None:
        if msg.topic == "v1/gateway/rpc":
            self._handle_rpc_message(client, msg.payload.decode("utf-8", errors="replace"))

    def _handle_rpc_message(self, client, raw_payload: str) -> None:
        try:
            payload = json.loads(raw_payload)
        except Exception:
            return
        device = str(payload.get("device") or "SmartParking_Gateway")
        data = payload.get("data") or {}
        req_id = data.get("id")
        method = str(data.get("method") or "").strip()
        params = data.get("params")
        print(f"[COREIOT RPC] device={device} method={method} params={params}")

        reply: dict[str, Any] = {"ok": True, "method": method}
        try:
            with self._db_session_factory() as db:
                lot = db.scalar(select(ParkingLot).order_by(ParkingLot.id.asc()).limit(1))
                if not lot:
                    reply = {"ok": False, "error": "No parking lot configured"}
                elif method in ("open_entry", "remote_gate_in"):
                    res = trigger_remote_gate(
                        db, lot.id, RemoteGateIn(direction="in", action="open", note="CoreIOT RPC"),
                        operator="coreiot-rpc", rfid_reader_manager=self._rfid_reader_manager,
                    )
                    reply["hardware_sent"] = bool(res and res.hardware_sent)
                elif method in ("open_exit", "remote_gate_out"):
                    res = trigger_remote_gate(
                        db, lot.id, RemoteGateIn(direction="out", action="open", note="CoreIOT RPC"),
                        operator="coreiot-rpc", rfid_reader_manager=self._rfid_reader_manager,
                    )
                    reply["hardware_sent"] = bool(res and res.hardware_sent)
                elif method in ("set_full_alert", "set_lot_mode"):
                    mode_val = params.get("mode") if isinstance(params, dict) else params
                    is_full = str(mode_val).upper() in ("FULL", "TRUE", "1")
                    if self._rfid_reader_manager is not None:
                        self._rfid_reader_manager.send_full_alert(lot.id, is_full)
                        if is_full:
                            self._rfid_reader_manager.send_gate_command(lot.id, "full", "deny")
                        from app.modules.parking_slots.service import push_pc_sync_to_hardware
                        push_pc_sync_to_hardware(db, lot.id, self._rfid_reader_manager, force=True)
                    record_audit_log(
                        db, event_type=LogType.COREIOT_RPC.value, actor="coreiot-rpc",
                        message=f"CoreIOT RPC {method} -> {mode_val}",
                        details={"device": device, "method": method, "params": params},
                        commit=True,
                    )
                elif method == "adjust_moto":
                    delta = int(params.get("delta", 0)) if isinstance(params, dict) else int(params or 0)
                    g = adjust_moto_counter(
                        db, lot.id, MotoCounterAdjustIn(delta=delta),
                        rfid_reader_manager=self._rfid_reader_manager,
                    )
                    reply["moto_occupied"] = g.moto_occupied if g else 0
                else:
                    slots = ensure_default_slots_for_lot(db, lot.id)
                    g = build_guidance_summary(db, lot, slots)
                    reply["guidance"] = g.model_dump()
        except Exception as exc:
            reply = {"ok": False, "error": str(exc)}

        with self._lock:
            self._rx_rpc_count += 1
            self._last_rpc_at = datetime.utcnow().isoformat() + "Z"
            self._last_rpc_summary = f"{device}: {method} -> ok={reply.get('ok')}"

        if req_id is not None:
            resp = {"device": device, "id": req_id, "data": reply}
            client.publish("v1/gateway/rpc", json.dumps(resp), qos=1)
        self._wake_event.set()

    def _collect_gateway_payloads(self) -> tuple[dict[str, Any], dict[str, Any]] | None:
        ts_ms = int(time.time() * 1000)
        with self._db_session_factory() as db:
            lot = db.scalar(select(ParkingLot).order_by(ParkingLot.id.asc()).limit(1))
            if not lot:
                return None
            slots = ensure_default_slots_for_lot(db, lot.id)
            g = build_guidance_summary(db, lot, slots)

            active_sessions = int(
                db.scalar(
                    select(func.count(ParkingSession.id)).where(
                        ParkingSession.lot_id == lot.id, ParkingSession.exit_time.is_(None)
                    )
                )
                or 0
            )
            soc_pending_count = int(
                db.scalar(
                    select(func.count(ParkingSession.id)).where(
                        ParkingSession.gate_decision == "soc_pending"
                    )
                )
                or 0
            )
            last_event = db.scalar(select(RfidEvent).order_by(RfidEvent.received_at.desc()).limit(1))
            last_sess = db.scalar(select(ParkingSession).order_by(ParkingSession.entry_time.desc()).limit(1))

            offset_minutes = max(-720, min(840, int(settings.app_timezone_offset_minutes)))
            offset_delta = timedelta(minutes=offset_minutes)
            local_now = datetime.utcnow() + offset_delta
            today_start_utc = datetime(local_now.year, local_now.month, local_now.day) - offset_delta
            today_rev = int(
                db.scalar(
                    select(func.coalesce(func.sum(ParkingSession.fee), 0)).where(
                        ParkingSession.exit_time.is_not(None),
                        ParkingSession.exit_time >= today_start_utc,
                        func.coalesce(ParkingSession.gate_decision, "") != "soc_rejected",
                        ParkingSession.status != "held",
                    )
                )
                or 0
            )

            by_code = {s.slot_code: s for s in slots}
            occ_pct = round((g.occupied_car_slots / max(1, g.total_car_slots)) * 100.0, 1)
            lot_status = "FULL" if g.is_full else ("WARNING" if g.free_car_slots <= 1 else "AVAILABLE")

            with self._lock:
                soc_alert = self._soc_alert_active or (soc_pending_count > 0)
                soc_msg = self._soc_alert_message or (
                    f"{soc_pending_count} SOC exception(s) awaiting operator review" if soc_pending_count else "Normal"
                )

            gate_values: dict[str, Any] = {
                "online": 1 if g.gate_node_online else 0,
                "gate_state": g.gate_state,
                "entry_sensor": 1 if g.entry_sensor else 0,
                "exit_sensor": 1 if g.exit_sensor else 0,
                "relay_ch1_entry": 1 if g.relay_entry_on else 0,
                "relay_ch2_exit": 1 if g.relay_exit_on else 0,
                "last_card_uid": last_event.card_id if last_event else "",
                "last_plate": (
                    ""
                    if (last_sess is None or last_sess.plate == "__NONE__")
                    else last_sess.plate
                ),
            }
            if g.entry_dist_cm is not None:
                gate_values["entry_dist_cm"] = g.entry_dist_cm
            if g.exit_dist_cm is not None:
                gate_values["exit_dist_cm"] = g.exit_dist_cm

            zone_a_values: dict[str, Any] = {
                "online": 1 if g.slots_node_online else 0,
                "zone_a_free": g.zone_a_free,
                "A1_occupied": 1 if (by_code.get("A1") and by_code["A1"].occupied) else 0,
                "A2_occupied": 1 if (by_code.get("A2") and by_code["A2"].occupied) else 0,
                "A3_occupied": 1 if (by_code.get("A3") and by_code["A3"].occupied) else 0,
                "A4_occupied": 1 if (by_code.get("A4") and by_code["A4"].occupied) else 0,
                "espnow_rx": g.espnow_rx,
                "espnow_lost": g.espnow_lost,
                "espnow_loss_pct": g.espnow_loss_pct,
            }
            for code in ("A1", "A2", "A3", "A4"):
                slot_obj = by_code.get(code)
                if slot_obj and slot_obj.distance_mm is not None:
                    zone_a_values[f"{code}_cm"] = round(slot_obj.distance_mm / 10.0, 1)

            telemetry: dict[str, Any] = {
                "SmartParking_Gateway": [
                    {
                        "ts": ts_ms,
                        "values": {
                            "lot_name": lot.name,
                            "free_car_slots": g.free_car_slots,
                            "occupied_car_slots": g.occupied_car_slots,
                            "total_car_slots": g.total_car_slots,
                            "occupancy_pct": occ_pct,
                            "lot_status": lot_status,
                            "is_full": 1 if g.is_full else 0,
                            "recommended_slot": g.recommended_slot,
                            "turn_hint": g.turn_hint,
                            "moto_occupied": g.moto_occupied,
                            "moto_capacity": g.moto_capacity,
                            "moto_free": g.moto_free,
                            "active_sessions": active_sessions,
                            "soc_pending_count": soc_pending_count,
                            "today_revenue": today_rev,
                            "last_check_in_ms": g.last_check_in_latency_ms or 0.0,
                        },
                    }
                ],
                "Gate_Node_01": [{"ts": ts_ms, "values": gate_values}],
                "Sensor_Zone_A": [{"ts": ts_ms, "values": zone_a_values}],
                "Camera_Zone_B": [
                    {
                        "ts": ts_ms,
                        "values": {
                            "slot_camera_assigned": 1 if lot.slot_camera_id else 0,
                            "zone_b_free": g.zone_b_free,
                            "B1_occupied": 1 if (by_code.get("B1") and by_code["B1"].occupied) else 0,
                            "B2_occupied": 1 if (by_code.get("B2") and by_code["B2"].occupied) else 0,
                            "B3_occupied": 1 if (by_code.get("B3") and by_code["B3"].occupied) else 0,
                            "B4_occupied": 1 if (by_code.get("B4") and by_code["B4"].occupied) else 0,
                            "B1_yolo_conf": by_code["B1"].yolo_conf if (by_code.get("B1") and by_code["B1"].yolo_conf is not None) else 0.0,
                            "B2_yolo_conf": by_code["B2"].yolo_conf if (by_code.get("B2") and by_code["B2"].yolo_conf is not None) else 0.0,
                            "B3_yolo_conf": by_code["B3"].yolo_conf if (by_code.get("B3") and by_code["B3"].yolo_conf is not None) else 0.0,
                            "B4_yolo_conf": by_code["B4"].yolo_conf if (by_code.get("B4") and by_code["B4"].yolo_conf is not None) else 0.0,
                            "ai_slot_latency_ms": g.ai_slot_latency_ms or 0.0,
                            "soc_alert": 1 if soc_alert else 0,
                            "soc_alert_message": soc_msg,
                        },
                    }
                ],
            }
            attributes: dict[str, Any] = {
                "SmartParking_Gateway": {
                    "recommended_slot": g.recommended_slot,
                    "turn_hint": g.turn_hint,
                    "lot_status": lot_status,
                    "espnow_channel": 1,
                }
            }
            return telemetry, attributes

    def publish_now(self) -> bool:
        with self._lock:
            client = self._client
            connected = self._connected
        if client is None or not connected:
            return False
        built = self._collect_gateway_payloads()
        if not built:
            return False
        telemetry, attributes = built
        client.publish("v1/gateway/telemetry", json.dumps(telemetry), qos=1)
        client.publish("v1/gateway/attributes", json.dumps(attributes), qos=1)
        with self._lock:
            self._tx_count += 1
            self._last_tx_at = datetime.utcnow().isoformat() + "Z"
        return True

    def _run_loop(self) -> None:
        last_tx_mono = 0.0
        while not self._stop_event.is_set():
            with self._lock:
                cfg = self._config
                client = self._client
                connected = self._connected

            if not cfg.enabled or not cfg.host or not cfg.token:
                if client is not None:
                    self._disconnect_client()
                self._wake_event.wait(timeout=1.5)
                self._wake_event.clear()
                continue

            if mqtt is None:
                with self._lock:
                    self._last_error = "paho-mqtt package missing"
                self._wake_event.wait(timeout=3.0)
                self._wake_event.clear()
                continue

            if client is None:
                try:
                    with self._lock:
                        self._connecting = True
                        self._last_error = None
                    c = self._build_client(cfg)
                    c.connect_async(cfg.host, int(cfg.port), keepalive=45)
                    c.loop_start()
                    with self._lock:
                        self._client = c
                except Exception as exc:
                    with self._lock:
                        self._connecting = False
                        self._connected = False
                        self._last_error = f"{type(exc).__name__}: {exc}"
                    self._disconnect_client()
                    self._wake_event.wait(timeout=4.0)
                    self._wake_event.clear()
                    continue

            now_mono = time.monotonic()
            dirty = self._wake_event.is_set()
            self._wake_event.clear()
            if connected and (dirty or (now_mono - last_tx_mono) >= cfg.telemetry_interval_seconds):
                try:
                    if self.publish_now():
                        last_tx_mono = now_mono
                except Exception as exc:
                    with self._lock:
                        self._last_error = f"Publish error: {exc}"

            self._wake_event.wait(timeout=max(0.5, min(cfg.telemetry_interval_seconds, 1.5)))
