from __future__ import annotations

from queue import Empty, Full, Queue
import re
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable

from sqlalchemy import select

try:
    import serial
    from serial.serialutil import SerialException
except ImportError:
    serial = None  # type: ignore[assignment]

if TYPE_CHECKING:
    from app.modules.parking_lots.model import ParkingLot


RFID_PATTERN = re.compile(r"\{(in|out):\s*([0-9A-Fa-f:]*)\}")
SCAN_PATTERN = re.compile(r"\{scan:\s*([0-9A-Fa-f:]+)\s*,\s*exit:(\d+)\s*,\s*entry:(\d+)\}")
HW_STATE_PATTERN = re.compile(r"\{hw_state:([^}]+)\}")
VIP_PATTERN = re.compile(r"\{vip:(in|out),src=([^}]+)\}")
GATE_DONE_PATTERN = re.compile(r"\{gate_done:(in|out),reason=([^}]+)\}")


def _parse_kv_payload(raw_body: str) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for part in raw_body.split(","):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        parsed[k.strip()] = v.strip()
    return parsed


@dataclass
class RfidUsbConfig:
    port: str = "/dev/ttyUSB0"
    baudrate: int = 115200
    timeout: float = 0.5
    retry_interval: float = 3.0
    queue_max_size: int = 500
    enabled: bool = True


# (direction_or_scan, card_id, exit_car, entry_car) -> None
RfidCallback = Callable[[str, str, int, int], None]
HwStateCallback = Callable[[dict[str, str]], None]


class RfidUsbReader:
    def __init__(
        self,
        config: RfidUsbConfig,
        on_rfid: RfidCallback,
        on_hw_state: HwStateCallback | None = None,
    ) -> None:
        self._config = config
        self._on_rfid = on_rfid
        self._on_hw_state = on_hw_state
        self._running = threading.Event()
        self._reader_thread: threading.Thread | None = None
        self._consumer_thread: threading.Thread | None = None
        self._ser: serial.Serial | None = None
        self._write_lock = threading.Lock()
        self._event_queue: Queue[tuple[str, str, int, int, float]] = Queue(maxsize=max(10, config.queue_max_size))
        self._last_open_error: str | None = None

    def start(self) -> None:
        if not self._config.enabled:
            print("[RFID USB] Disabled by config")
            return
        if serial is None:
            print("[RFID USB] pyserial not installed, USB reader is disabled")
            return
        if self._reader_thread and self._reader_thread.is_alive():
            return
        self._running.set()
        self._reader_thread = threading.Thread(target=self._read_loop, daemon=True, name="rfid-usb-reader")
        self._consumer_thread = threading.Thread(target=self._consume_loop, daemon=True, name="rfid-usb-consumer")
        self._reader_thread.start()
        self._consumer_thread.start()
        print(
            f"[RFID USB] Reader started on {self._config.port} "
            f"(baud={self._config.baudrate}, queue={self._event_queue.maxsize})"
        )

    def stop(self) -> None:
        self._running.clear()
        if self._reader_thread and self._reader_thread.is_alive():
            self._reader_thread.join(timeout=2)
        if self._consumer_thread and self._consumer_thread.is_alive():
            self._consumer_thread.join(timeout=2)
        self._reader_thread = None
        self._consumer_thread = None
        if self._ser:
            try:
                self._ser.close()
            except Exception:
                pass
            self._ser = None

    def _ensure_serial(self) -> bool:
        if self._ser and self._ser.is_open:
            return True
        try:
            self._ser = serial.Serial(
                port=self._config.port,
                baudrate=self._config.baudrate,
                timeout=self._config.timeout,
            )
            self._last_open_error = None
            print(f"[RFID USB] Connected: {self._config.port}")
            # Announce PC Gateway presence immediately so gate_node switches into PC-Master mode
            try:
                self._ser.write(b"{pc_hb}\n")
                self._ser.flush()
            except Exception:
                pass
            return True
        except (SerialException, OSError) as exc:
            self._ser = None
            err = f"{type(exc).__name__}: {exc}"
            if err != self._last_open_error:
                print(f"[RFID USB] Cannot open {self._config.port} @ {self._config.baudrate}: {err}")
                self._last_open_error = err
            return False

    def _enqueue_event(self, direction: str, card_id: str, exit_car: int = 0, entry_car: int = 0) -> None:
        item = (direction, card_id, exit_car, entry_car, time.time())
        try:
            self._event_queue.put_nowait(item)
            return
        except Full:
            pass

        # Queue full: drop oldest to keep latest events and prevent overflow.
        try:
            self._event_queue.get_nowait()
        except Empty:
            pass

        try:
            self._event_queue.put_nowait(item)
            print("[RFID USB] Queue full, dropped oldest event")
        except Full:
            print("[RFID USB] Queue still full, skipped event")

    def _read_loop(self) -> None:
        last_hb_sent = 0.0
        while self._running.is_set():
            if not self._ensure_serial():
                time.sleep(self._config.retry_interval)
                continue

            now_mono = time.monotonic()
            if (now_mono - last_hb_sent) >= 2.5:
                last_hb_sent = now_mono
                with self._write_lock:
                    ser = self._ser
                    if ser is not None and getattr(ser, "is_open", False):
                        try:
                            ser.write(b"{pc_hb}\n")
                            ser.flush()
                        except Exception:
                            pass

            try:
                raw = self._ser.readline()
                if not raw:
                    continue
                text = raw.decode("utf-8", errors="replace").strip()
                if not text:
                    continue

                hw_match = HW_STATE_PATTERN.search(text)
                if hw_match:
                    if self._on_hw_state is not None:
                        try:
                            self._on_hw_state(_parse_kv_payload(hw_match.group(1)))
                        except Exception:
                            pass
                    continue

                if not text.startswith("[GATE US]"):
                    print(f"[RFID USB RAW] {text}")

                scan_m = SCAN_PATTERN.search(text)
                if scan_m:
                    uid = scan_m.group(1).strip()
                    if uid:
                        self._enqueue_event("scan", uid, int(scan_m.group(2)), int(scan_m.group(3)))
                    continue

                done_m = GATE_DONE_PATTERN.search(text)
                if done_m:
                    self._enqueue_event("gate_done", f"{done_m.group(1)}:{done_m.group(2).strip()}", 0, 0)
                    continue

                vip_m = VIP_PATTERN.search(text)
                if vip_m:
                    print(f"[RFID USB VIP] Gate opened manually by button: dir={vip_m.group(1)} src={vip_m.group(2)}")
                    self._enqueue_event("vip", f"{vip_m.group(1)}:{vip_m.group(2).strip()}", 0, 0)
                    continue

                m = RFID_PATTERN.search(text)
                if not m:
                    continue

                direction, card_id = m.group(1), m.group(2)
                card_id = card_id.strip()
                if not card_id:
                    print(f"[RFID USB] Ignore empty {direction} event")
                    continue

                self._enqueue_event(direction, card_id, 0, 0)
            except SerialException:
                try:
                    if self._ser:
                        self._ser.close()
                except Exception:
                    pass
                self._ser = None
                time.sleep(self._config.retry_interval)
            except Exception:
                time.sleep(0.5)

    def _consume_loop(self) -> None:
        while self._running.is_set():
            try:
                direction, card_id, exit_car, entry_car, _ = self._event_queue.get(timeout=0.5)
            except Empty:
                continue

            try:
                self._on_rfid(direction, card_id, exit_car, entry_car)
            except Exception:
                pass

    def send_command(self, command: str) -> bool:
        """Gửi lệnh điều khiển barie/cổng xuống thiết bị Serial USB một cách an toàn."""
        payload = (command.strip() + "\n").encode("utf-8")
        with self._write_lock:
            ser = self._ser
            if ser is None or not getattr(ser, "is_open", False):
                return False
            try:
                ser.write(payload)
                ser.flush()
                print(f"[RFID USB TX] {command.strip()}")
                return True
            except Exception as exc:
                print(f"[RFID USB TX ERR] {exc}")
                return False

    def get_status(self) -> dict[str, object]:
        return {
            "port": self._config.port,
            "baudrate": self._config.baudrate,
            "enabled": self._config.enabled,
            "connected": bool(self._ser and getattr(self._ser, "is_open", False)),
            "last_error": self._last_open_error,
        }


# (direction, card_id, lot_id) -> None. lot_id=None nghĩa là sự kiện đến từ cổng mặc
# định (không gán riêng cho bãi nào) - ingest_rfid_event sẽ tự fallback về bãi active
# đầu tiên (_resolve_lot), giữ đúng hành vi cũ trước khi có nhiều đầu đọc.
RfidLotCallback = Callable[[str, str, int, int, "int | None"], None]
HwStateLotCallback = Callable[[dict[str, str], "int | None"], None]


class RfidReaderManager:
    """Quản lý NHIỀU RfidUsbReader cùng lúc - 1 cổng "mặc định" (global, từ .env, dùng
    chung cho các bãi KHÔNG gán cổng riêng) + N cổng riêng theo từng bãi
    (ParkingLot.rfid_usb_port). Quẹt thẻ ở cổng riêng của bãi nào thì event mang đúng
    lot_id đó - không còn phải đoán/luôn rơi về bãi đầu tiên như khi chỉ có 1 cổng
    global. Đồng bộ động khi bãi được tạo/sửa/xóa qua upsert_lot/remove_lot, cùng
    pattern với CameraStreamManager.upsert_camera/set_enabled/remove_camera.

    Cùng 1 cổng vật lý không được mở 2 lần từ 2 thread khác nhau (OS sẽ báo lỗi "port
    busy" hoặc gây đọc chồng dữ liệu không xác định) - nếu cổng mặc định trùng với cổng
    1 bãi đã gán riêng, reader mặc định tự dừng nhường cổng đó cho reader của bãi.
    """

    def __init__(
        self,
        db_session_factory,
        event_handler: RfidLotCallback,
        default_port: str,
        baudrate: int,
        queue_max_size: int,
        enabled: bool,
        hw_state_handler: HwStateLotCallback | None = None,
    ) -> None:
        self._db_session_factory = db_session_factory
        self._event_handler = event_handler
        self._hw_state_handler = hw_state_handler
        self._default_port = (default_port or "").strip()
        self._baudrate = baudrate
        self._queue_max_size = queue_max_size
        self._enabled = enabled
        self._lock = threading.Lock()
        self._lot_readers: dict[int, RfidUsbReader] = {}
        self._lot_ports: dict[int, str] = {}
        self._default_reader: RfidUsbReader | None = None

    def _make_config(self, port: str) -> RfidUsbConfig:
        return RfidUsbConfig(port=port, baudrate=self._baudrate, queue_max_size=self._queue_max_size, enabled=True)

    def _start_lot_reader(self, lot_id: int, port: str) -> None:
        reader = RfidUsbReader(
            self._make_config(port),
            lambda direction, card_id, exit_c, entry_c, _lot_id=lot_id: self._event_handler(
                direction, card_id, exit_c, entry_c, _lot_id
            ),
            on_hw_state=(
                (lambda hw, _lot_id=lot_id: self._hw_state_handler(hw, _lot_id))
                if self._hw_state_handler is not None
                else None
            ),
        )
        with self._lock:
            self._lot_readers[lot_id] = reader
            self._lot_ports[lot_id] = port
        reader.start()
        print(f"[RFID MANAGER] Bãi #{lot_id}: đầu đọc riêng trên cổng {port}")

    def _stop_lot_reader(self, lot_id: int) -> None:
        with self._lock:
            reader = self._lot_readers.pop(lot_id, None)
            self._lot_ports.pop(lot_id, None)
        if reader:
            reader.stop()

    def _default_port_claimed(self) -> bool:
        with self._lock:
            return self._default_port in self._lot_ports.values()

    def _refresh_default_reader(self) -> None:
        should_run = bool(self._default_port) and not self._default_port_claimed()
        running = self._default_reader is not None
        if should_run and not running:
            self._default_reader = RfidUsbReader(
                self._make_config(self._default_port),
                lambda direction, card_id, exit_c, entry_c: self._event_handler(
                    direction, card_id, exit_c, entry_c, None
                ),
                on_hw_state=(
                    (lambda hw: self._hw_state_handler(hw, None))
                    if self._hw_state_handler is not None
                    else None
                ),
            )
            self._default_reader.start()
        elif not should_run and running:
            self._default_reader.stop()
            self._default_reader = None
            if self._default_port:
                print(
                    f"[RFID MANAGER] Cổng mặc định {self._default_port} đã được 1 bãi "
                    "gán riêng - dừng reader mặc định để tránh mở trùng cổng"
                )

    def start(self) -> None:
        if not self._enabled:
            print("[RFID MANAGER] Disabled by config (RFID_USB_ENABLED=false)")
            return
        with self._db_session_factory() as db:
            lots: list["ParkingLot"] = list(db.scalars(select(_parking_lot_model())).all())
        for lot in lots:
            port = (lot.rfid_usb_port or "").strip()
            if port:
                self._start_lot_reader(lot.id, port)
        self._refresh_default_reader()

    def shutdown(self) -> None:
        with self._lock:
            lot_ids = list(self._lot_readers.keys())
        for lot_id in lot_ids:
            self._stop_lot_reader(lot_id)
        if self._default_reader:
            self._default_reader.stop()
            self._default_reader = None

    def upsert_lot(self, lot: "ParkingLot") -> None:
        if not self._enabled:
            return
        self._stop_lot_reader(lot.id)
        port = (lot.rfid_usb_port or "").strip()
        if port:
            self._start_lot_reader(lot.id, port)
        self._refresh_default_reader()

    def remove_lot(self, lot_id: int) -> None:
        if not self._enabled:
            return
        self._stop_lot_reader(lot_id)
        self._refresh_default_reader()

    def _pick_reader(self, lot_id: int | None) -> RfidUsbReader | None:
        with self._lock:
            reader = self._lot_readers.get(lot_id) if lot_id is not None else None
            if reader is None:
                reader = self._default_reader
        return reader

    def send_gate_command(
        self,
        lot_id: int | None,
        direction: str,
        action: str = "open",
        slot_idx: int | None = None,
    ) -> bool:
        """Gửi lệnh điều khiển mở/đóng/cảnh báo barie xuống đúng cổng Serial của bãi."""
        reader = self._pick_reader(lot_id)
        if reader is None:
            return False
        if action == "deny":
            safe_reason = direction if direction in ("full", "bad_card", "soc") else "full"
            cmd = f"{{deny:{safe_reason}}}"
        elif action == "open" and direction == "in" and slot_idx is not None and 0 <= int(slot_idx) < 8:
            cmd = f"{{open:in:{int(slot_idx)}}}"
        else:
            safe_dir = "in" if direction == "in" else "out"
            cmd = f"{{{action}:{safe_dir}}}"
        return reader.send_command(cmd)

    def send_pc_sync(
        self,
        lot_id: int | None,
        b_count: int,
        b_mask: int,
        active_sessions: int,
        max_capacity: int,
        assigned_idx: int,
        moto_occupied: int = 0,
        moto_capacity: int = 0,
    ) -> bool:
        reader = self._pick_reader(lot_id)
        if reader is None:
            return False
        cmd = (
            f"{{pc_sync:{int(b_count)},{int(b_mask)},{int(active_sessions)},"
            f"{int(max_capacity)},{int(assigned_idx)},{int(moto_occupied)},{int(moto_capacity)}}}"
        )
        return reader.send_command(cmd)

    def send_full_alert(self, lot_id: int | None, is_full: bool) -> bool:
        reader = self._pick_reader(lot_id)
        if reader is None:
            return False
        return reader.send_command(f"{{set_full_alert:{1 if is_full else 0}}}")

    def send_moto_state(self, lot_id: int | None, moto_occupied: int, moto_capacity: int) -> bool:
        reader = self._pick_reader(lot_id)
        if reader is None:
            return False
        return reader.send_command(f"{{moto:{int(moto_occupied)},{int(moto_capacity)}}}")

    def send_pc_heartbeat(self, lot_id: int | None = None) -> bool:
        reader = self._pick_reader(lot_id)
        if reader is None:
            return False
        return reader.send_command("{pc_hb}")

    def get_status(self) -> dict[str, object]:
        with self._lock:
            default_status = self._default_reader.get_status() if self._default_reader else None
            lot_statuses = {
                str(lid): r.get_status()
                for lid, r in self._lot_readers.items()
            }
        return {
            "enabled": self._enabled,
            "pyserial_available": serial is not None,
            "default_port": self._default_port,
            "baudrate": self._baudrate,
            "default_reader": default_status,
            "lot_readers": lot_statuses,
        }


def _parking_lot_model():
    # Import trễ để tránh vòng import (parking_lots.model không phụ thuộc ngược lại
    # service này, nhưng module rfid_usb_reader được import rất sớm trong lifespan).
    from app.modules.parking_lots.model import ParkingLot

    return ParkingLot
