from __future__ import annotations

import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from app.core.config import get_settings
from app.database.session import SessionLocal, init_db
from app.modules.router import api_router
from app.services.camera_stream import CameraStreamManager, StreamConfig
from app.services.coreiot_gateway import CoreIotGatewayService
from app.services.plate_recognizer import load_plate_recognizer
from app.services.rfid_usb_reader import RfidReaderManager
from app.services.slot_camera_monitor import SlotCameraMonitor
from app.modules.parking_lots.model import ParkingLot
from app.modules.parking_slots.service import apply_ultrasonic_telemetry, ensure_default_slots_for_lot
from app.modules.rfid.service import ingest_gate_scan, ingest_rfid_event, get_rfid_card
from app.modules.rfid.schema import RfidEventIn
from datetime import datetime

settings = get_settings()
PROJECT_ROOT = Path(__file__).resolve().parents[2]
WEB_ROOT = PROJECT_ROOT / "frontend" / "renderer"
_CAMERA_MANAGER: CameraStreamManager | None = None
_RFID_READER_MANAGER: RfidReaderManager | None = None

# Debounce phía BACKEND (bổ sung, độc lập với debounce ở firmware) - lưới an toàn thứ
# 2: nếu vì lý do gì đó (firmware restart mất state debounce, nhiễu khiến 1 lần quẹt
# sinh 2 dòng serial sát nhau...) cùng 1 (bãi, hướng, thẻ) tới backend 2 lần liên tiếp,
# lần thứ 2 trong cửa sổ dưới đây bị bỏ qua NGAY (trước khi mở DB session) - không phụ
# thuộc hoàn toàn vào phần cứng debounce đúng. In-memory (đủ dùng, 1 process/instance).
_RFID_DEBOUNCE_SECONDS = 1.0
_rfid_debounce_seen: dict[str, float] = {}


def _rfid_debounced(direction: str, card_id: str, lot_id: int | None) -> bool:
    key = f"{lot_id}:{direction}:{card_id}"
    now = time.monotonic()
    if len(_rfid_debounce_seen) > 1000:
        cutoff = now - (_RFID_DEBOUNCE_SECONDS * 2.0)
        stale = [k for k, ts in _rfid_debounce_seen.items() if ts < cutoff]
        for k in stale:
            _rfid_debounce_seen.pop(k, None)
    last = _rfid_debounce_seen.get(key)
    _rfid_debounce_seen[key] = now
    return last is not None and (now - last) < _RFID_DEBOUNCE_SECONDS


def _handle_hw_state_from_usb(hw: dict[str, str], lot_id: int | None = None) -> None:
    try:
        with SessionLocal() as db:
            apply_ultrasonic_telemetry(db, lot_id, hw, rfid_reader_manager=_RFID_READER_MANAGER)
    except Exception as exc:
        print(f"[HW STATE] Error syncing telemetry (lot={lot_id}): {exc}")


def _handle_rfid_from_usb(
    direction: str,
    card_id: str,
    exit_car: int = 0,
    entry_car: int = 0,
    lot_id: int | None = None,
) -> None:
    """Callback dùng chung cho MỌI đầu đọc RFID + gate_node {scan:...}/{gate_done:...}/{vip:...}."""
    if direction not in ("gate_done", "vip") and _rfid_debounced(direction, card_id, lot_id):
        print(f"[RFID USB] Debounced (trùng trong {_RFID_DEBOUNCE_SECONDS}s): lot={lot_id} {direction} {card_id}")
        return
    try:
        with SessionLocal() as db:
            if direction == "gate_done":
                gate_dir, _, reason = card_id.partition(":")
                if gate_dir == "in" and reason == "TIMEOUT_NO_CAR":
                    from sqlalchemy import select
                    from app.modules.sessions.model import ParkingSession
                    from app.modules.parking_slots.service import (
                        push_pc_sync_to_hardware,
                        resolve_lot_id_for_hardware,
                        runtime_store,
                    )
                    resolved_lot_id = resolve_lot_id_for_hardware(db, lot_id)
                    conds = [ParkingSession.exit_time.is_(None)]
                    if resolved_lot_id is not None:
                        conds.append(ParkingSession.lot_id == resolved_lot_id)
                    stale = db.scalar(select(ParkingSession).where(*conds).order_by(ParkingSession.entry_time.desc()).limit(1))
                    if stale is not None and (datetime.utcnow() - stale.entry_time).total_seconds() <= 60:
                        stale.status = "out"
                        stale.exit_time = datetime.utcnow()
                        stale.fee = 0
                        stale.gate_decision = "entry_timeout"
                        stale.decision_reason = "Xe quẹt thẻ nhưng không đi qua barie vào (timeout 15s)"
                        db.add(stale)
                        db.commit()
                        if stale.lot_id is not None and stale.assigned_slot:
                            runtime_store.release_slot_if_occupied(stale.lot_id, stale.assigned_slot)
                        if stale.lot_id is not None:
                            push_pc_sync_to_hardware(db, stale.lot_id, _RFID_READER_MANAGER, force=True)
                        try:
                            from app.services.coreiot_gateway import notify_coreiot_telemetry_dirty
                            notify_coreiot_telemetry_dirty()
                        except Exception:
                            pass
                        print(f"[GATE TIMEOUT] Cancelled stale check-in session #{stale.id} ({stale.rfid_card})")
                return

            if direction == "vip":
                vip_dir, _, vip_src = card_id.partition(":")
                from app.modules.logs.model import LogType
                from app.modules.logs.service import record_audit_log
                from app.modules.parking_slots.service import resolve_lot_id_for_hardware
                resolved_lot_id = resolve_lot_id_for_hardware(db, lot_id)
                record_audit_log(
                    db,
                    event_type=LogType.REMOTE_GATE.value,
                    actor="hardware-button",
                    message=f"Hardware manual VIP button {vip_dir.upper()} ({vip_src})",
                    details={"lot_id": resolved_lot_id, "direction": vip_dir, "source": vip_src},
                    commit=True,
                )
                return

            if direction == "scan":
                result = ingest_gate_scan(
                    db,
                    card_id=card_id,
                    exit_car=exit_car,
                    entry_car=entry_car,
                    lot_id=lot_id,
                    camera_manager=_CAMERA_MANAGER,
                    rfid_reader_manager=_RFID_READER_MANAGER,
                )
                print(
                    f"[RFID SCAN] lot={lot_id} card={card_id} exit_us={exit_car} → {result.status} "
                    f"(slot={result.assigned_slot}, plate={result.plate}, gate={result.gate_decision})"
                )
                return

            payload = RfidEventIn(
                card_id=card_id,
                direction=direction,
                plate=None,
                lot_id=lot_id,
                source="usb-rfid-reader",
                occurred_at=datetime.utcnow(),
                data={"from": "usb_serial"},
            )
            result = ingest_rfid_event(
                db,
                payload,
                camera_manager=_CAMERA_MANAGER,
                rfid_reader_manager=_RFID_READER_MANAGER,
            )
            print(
                f"[RFID USB] lot={lot_id} {direction.upper()}: {card_id} → {result.status} "
                f"(slot={result.assigned_slot}, plate={result.plate}, gate={result.gate_decision})"
            )
    except Exception as exc:
        print(f"[RFID USB] Error processing {card_id} (lot={lot_id}): {exc}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()

    # Seed tài khoản admin mặc định (admin/admin) nếu DB chưa có user & seed 8 ô A1..B4 cho bãi có sẵn.
    from sqlalchemy import select
    from app.modules.auth.service import ensure_admin_seed
    with SessionLocal() as db:
        ensure_admin_seed(db)
        for lot in db.scalars(select(ParkingLot)).all():
            ensure_default_slots_for_lot(db, lot.id)

    recognizer = load_plate_recognizer(settings.plate_recognizer)
    stream_config = StreamConfig(
        target_fps=settings.stream_target_fps,
        jpeg_quality=settings.stream_jpeg_quality,
        max_width=settings.stream_max_width,
        capture_skip_grabs=settings.stream_capture_skip_grabs,
        infer_every_n_frames=settings.stream_infer_every_n_frames,
        plate_dedupe_seconds=settings.stream_plate_dedupe_seconds,
        enable_inference=settings.stream_enable_inference,
        periodic_reconnect_seconds=settings.stream_periodic_reconnect_seconds,
        webrtc_enabled=settings.stream_webrtc_enabled,
        mediamtx_api_url=settings.mediamtx_api_url,
        mediamtx_rtsp_base=settings.mediamtx_rtsp_base,
        internal_token=settings.stream_internal_token,
    )

    camera_manager = CameraStreamManager(
        db_session_factory=SessionLocal,
        recognizer=recognizer,
        config=stream_config,
    )
    app.state.camera_manager = camera_manager
    app.state.stream_ws_target_fps = settings.stream_ws_target_fps
    global _CAMERA_MANAGER
    _CAMERA_MANAGER = camera_manager

    camera_manager.bootstrap_enabled_cameras()

    # 1 đầu đọc "mặc định" (RFID_USB_PORT trong .env, dùng cho bãi không gán cổng
    # riêng) + N đầu đọc riêng theo từng bãi (ParkingLot.rfid_usb_port) - xem
    # services/rfid_usb_reader.py:RfidReaderManager.
    rfid_reader_manager = RfidReaderManager(
        db_session_factory=SessionLocal,
        event_handler=_handle_rfid_from_usb,
        default_port=settings.rfid_usb_port,
        baudrate=settings.rfid_usb_baudrate,
        queue_max_size=settings.rfid_usb_queue_max_size,
        enabled=settings.rfid_usb_enabled,
        hw_state_handler=_handle_hw_state_from_usb,
    )
    rfid_reader_manager.start()
    app.state.rfid_reader_manager = rfid_reader_manager
    global _RFID_READER_MANAGER
    _RFID_READER_MANAGER = rfid_reader_manager

    slot_monitor = SlotCameraMonitor(
        db_session_factory=SessionLocal,
        camera_manager=camera_manager,
        rfid_reader_manager=rfid_reader_manager,
    )
    slot_monitor.start()
    app.state.slot_monitor = slot_monitor

    coreiot_gateway = CoreIotGatewayService(
        db_session_factory=SessionLocal,
        rfid_reader_manager=rfid_reader_manager,
    )
    coreiot_gateway.start()
    app.state.coreiot_gateway = coreiot_gateway

    yield

    coreiot_gateway.stop()
    slot_monitor.stop()
    _RFID_READER_MANAGER = None
    _CAMERA_MANAGER = None
    rfid_reader_manager.shutdown()
    camera_manager.shutdown()


app = FastAPI(title=settings.app_name, lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def disable_api_cache(request: Request, call_next):
    response = await call_next(request)

    if request.url.path.startswith("/api/") or request.url.path == "/health":
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
        if "ETag" in response.headers:
            del response.headers["ETag"]
        if "Last-Modified" in response.headers:
            del response.headers["Last-Modified"]
    elif request.url.path in ("/", "/login") or request.url.path.endswith((".js", ".css", ".html")):
        response.headers["Cache-Control"] = "no-cache"

    return response


@app.get("/health")
def health() -> dict[str, object]:
    # Toàn bộ field dưới đây đều KHÔNG nhạy cảm - chỉ để FE biết vài giá trị cấu hình
    # server (đọc qua endpoint public sẵn có, không cần thêm route riêng):
    # - rfid_test_mode_enabled: có hiện nút "Giả lập quét RFID" ở Parking Lots hay không.
    # - parking_currency/parking_default_capacity/parking_default_lot_fee: điền sẵn ĐÚNG
    #   giá trị .env hiện tại vào form tạo bãi mới (sức chứa/giá) + đơn vị tiền hiển thị -
    #   xem parking.js:initParking. Đổi các biến PARKING_* trong .env có tác dụng NGAY (chỉ
    #   ảnh hưởng form tạo bãi MỚI, không đổi bãi đã tạo trước đó - mỗi bãi tự lưu giá riêng).
    return {
        "status": "ok",
        "rfid_test_mode_enabled": settings.rfid_test_mode_enabled,
        "parking_currency": settings.parking_currency,
        "parking_default_capacity": settings.parking_default_capacity,
        "parking_default_lot_fee": settings.parking_default_lot_fee,
        "timezone_offset_minutes": settings.app_timezone_offset_minutes,
    }


app.include_router(api_router)


@app.get("/favicon.ico", include_in_schema=False)
def favicon_ico() -> Response:
    ico = WEB_ROOT / "favicon.ico"
    if ico.is_file():
        return FileResponse(ico)
    return Response(status_code=204, headers={"Cache-Control": "public, max-age=86400"})


@app.get("/", include_in_schema=False)
def web_index() -> FileResponse:
    if not WEB_ROOT.exists():
        raise HTTPException(status_code=404, detail="Web frontend not found")
    return FileResponse(WEB_ROOT / "index.html")


@app.get("/login", include_in_schema=False)
def web_login() -> FileResponse:
    if not WEB_ROOT.exists():
        raise HTTPException(status_code=404, detail="Web frontend not found")
    return FileResponse(WEB_ROOT / "login.html")


@app.get("/{full_path:path}", include_in_schema=False)
def web_assets(full_path: str) -> FileResponse:
    if full_path.startswith(("api/", "docs", "redoc", "openapi.json", "health", "ws/")):
        raise HTTPException(status_code=404, detail="Not found")

    if not WEB_ROOT.exists():
        raise HTTPException(status_code=404, detail="Web frontend not found")

    candidate = (WEB_ROOT / full_path).resolve()
    if WEB_ROOT.resolve() not in candidate.parents and candidate != WEB_ROOT.resolve():
        raise HTTPException(status_code=404, detail="Not found")

    if candidate.is_file():
        return FileResponse(candidate)

    return FileResponse(WEB_ROOT / "index.html")
