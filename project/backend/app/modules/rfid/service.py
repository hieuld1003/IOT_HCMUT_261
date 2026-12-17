from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import cv2
import numpy as np
from sqlalchemy import and_, desc, select
from sqlalchemy.orm import Session

from app.database.session import SessionLocal
from app.modules.cameras.model import Camera
from app.core.config import get_settings
from app.modules.plates.model import PlateRead
from app.modules.parking_lots.model import ParkingLot
from app.modules.rfid.model import RfidCard, RfidEvent
from app.modules.rfid.schema import RfidCardCreate, RfidCardOut, RfidCardUpdate, RfidEventIn, RfidEventResult
from app.modules.sessions.model import ParkingSession
from app.services.camera_stream import _capture_open_lock, parse_camera_source
from app.services.gate_decision import evaluate_exit_comparison, plate_similarity
from app.services.plate_recognizer import normalize_plate
from app.services.vehicle_color_recognizer import compare_vehicle_colors, detect_vehicle_color

if TYPE_CHECKING:
    from app.services.camera_stream import CameraStreamManager
    from app.services.rfid_usb_reader import RfidReaderManager

settings = get_settings()
NO_PLATE_SENTINEL = "__NONE__"


def _spawn_background(fn, *args) -> None:
    """Chạy `fn(*args)` trên 1 thread nền riêng (daemon) - dùng để tách phần AI detect +
    chụp ảnh (chậm, phụ thuộc camera) ra khỏi luồng xử lý sự kiện RFID chính, xem
    _finalize_check_in/_finalize_check_out. Không dùng chung `db: Session` của request/thread
    gọi quẹt thẻ (session đó có thể đã đóng lúc thread nền chạy xong) - mỗi lời gọi tự mở
    SessionLocal() riêng, tự đóng ở finally."""
    threading.Thread(target=fn, args=args, daemon=True).start()


def _is_unreachable_test_camera_url(source_url: str | None) -> bool:
    if not source_url:
        return False
    low = str(source_url).strip().lower()
    return any(net in low for net in ("203.0.113.", "198.51.100.", "192.0.2."))


def _should_run_async_only(source: str | None, camera_source_url: str | None) -> bool:
    src = (source or "").strip().lower()
    if src in ("usb-rfid-reader", "gate-node-scan"):
        return False
    if "playwright-async" in src:
        return True
    return _is_unreachable_test_camera_url(camera_source_url)


def _latest_active_session_by_card(
    db: Session,
    card_id: str,
    lot_id: int | None = None,
) -> ParkingSession | None:
    conditions = [
        ParkingSession.rfid_card == card_id,
        ParkingSession.exit_time.is_(None),
        ParkingSession.lot_id.is_not(None),
    ]
    if lot_id is not None:
        conditions.append(ParkingSession.lot_id == lot_id)
    return db.scalar(
        select(ParkingSession)
        .where(and_(*conditions))
        .order_by(desc(ParkingSession.entry_time))
        .limit(1)
    )


def _latest_active_session_by_plate(
    db: Session,
    plate: str | None,
    lot_id: int | None = None,
) -> ParkingSession | None:
    norm = normalize_plate(plate) if plate else ""
    if not norm or norm == NO_PLATE_SENTINEL:
        return None
    conditions = [
        ParkingSession.exit_time.is_(None),
        ParkingSession.lot_id.is_not(None),
    ]
    if lot_id is not None:
        conditions.append(ParkingSession.lot_id == lot_id)
    candidates = db.scalars(
        select(ParkingSession)
        .where(and_(*conditions))
        .order_by(desc(ParkingSession.entry_time))
        .limit(200)
    ).all()
    for sess in candidates:
        if not sess.plate or sess.plate == NO_PLATE_SENTINEL:
            continue
        matched, _score, _mode = plate_similarity(sess.plate, norm)
        if matched:
            return sess
    return None


def _display_plate(value: str | None) -> str | None:
    if not value or value == NO_PLATE_SENTINEL:
        return None
    return value


def _latest_unlinked_plate(db: Session, occurred_at: datetime, camera_id: int | None = None) -> PlateRead | None:
    from_time = occurred_at - timedelta(seconds=settings.rfid_link_window_seconds)
    conds = [
        PlateRead.linked.is_(False),
        PlateRead.seen_at >= from_time,
        PlateRead.seen_at <= occurred_at,
    ]
    if camera_id is not None:
        conds.append(PlateRead.camera_id == camera_id)
    return db.scalar(
        select(PlateRead)
        .where(and_(*conds))
        .order_by(PlateRead.seen_at.desc())
        .limit(1)
    )


def _persist_event(
    db: Session,
    payload: RfidEventIn,
    occurred_at: datetime,
    result_status: str | None = None,
    lot_id: int | None = None,
) -> None:
    event = RfidEvent(
        card_id=payload.card_id,
        direction=payload.direction,
        source=payload.source,
        received_at=occurred_at,
        payload_json=json.dumps(payload.data, ensure_ascii=False),
        result_status=result_status,
        # lot_id ĐÃ RESOLVE (lot.id sau _resolve_lot), không phải payload.lot_id gốc -
        # cho phép trang "Chi tiết bãi xe" biết được cả lượt quẹt BỊ TỪ CHỐI
        # (already_in/not_found) theo đúng bãi, kể cả khi quẹt qua cổng mặc định
        # (payload.lot_id=None nhưng vẫn resolve ra 1 bãi active cụ thể).
        lot_id=lot_id,
    )
    db.add(event)
    db.commit()


def _detect_plate_via_ai(
    camera_manager: "CameraStreamManager | None",
    camera_id: int | None,
) -> tuple[str | None, float | None, tuple[int, int, int, int] | None, "np.ndarray | None"]:
    """Chạy AI nhận diện NGAY lúc quét RFID (on-demand qua test_camera_ai - dùng frame
    mới nhất camera đang có, không phụ thuộc/không cần bật stream inference nền).
    Chỉ gọi khi bãi có ai_enabled=True. Không raise - lỗi/không đọc được thì trả toàn None.
    Trả kèm box + đúng frame đã chạy detect để vẽ box lên snapshot khớp toạ độ, tránh
    phải chụp lại 1 frame khác lúc lưu ảnh (frame có thể đã đổi, box lệch)."""
    if camera_manager is None or not camera_id:
        return None, None, None, None
    try:
        frame_available, detections, frame_bgr = camera_manager.test_camera_ai(camera_id)
    except Exception:
        return None, None, None, None
    if not frame_available:
        return None, None, None, None
    if not detections:
        return None, None, None, frame_bgr
    best = max(detections, key=lambda d: d.confidence or 0.0)
    plate = normalize_plate(best.plate)
    return (plate or None), best.confidence, best.box, frame_bgr


def _extract_color_and_type(
    frame_bgr: "np.ndarray | None",
    plate_box: tuple[int, int, int, int] | None = None,
) -> tuple[str | None, str | None]:
    """Trích xuất màu sắc & loại xe từ frame để lưu truy xuất + đối chiếu vào/ra."""
    if frame_bgr is None:
        return None, None
    c_res = detect_vehicle_color(frame_bgr, plate_box=plate_box)
    color = c_res.primary_color if c_res.primary_color and c_res.primary_color != "Không xác định" else None
    vtype = c_res.vehicle_type if c_res.vehicle_type and c_res.vehicle_type != "Không xác định" else None
    return color, vtype


def _resolve_lot(db: Session, lot_id: int | None) -> ParkingLot | None:
    if lot_id is not None:
        return db.get(ParkingLot, lot_id)
    return db.scalar(select(ParkingLot).order_by(ParkingLot.id.asc()).limit(1))


def _snapshot_root() -> Path:
    root = (Path(__file__).resolve().parents[3] / settings.snapshot_store_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _draw_plate_box(
    frame_bgr: "np.ndarray",
    box: tuple[int, int, int, int],
    plate: str,
    color_name: str | None = None,
) -> None:
    """Vẽ khung xanh quanh biển số + chữ biển (+ màu xe) lên frame (sửa tại chỗ, đã copy trước khi gọi)."""
    x1, y1, x2, y2 = (int(v) for v in box)
    cv2.rectangle(frame_bgr, (x1, y1), (x2, y2), (0, 255, 0), 2)
    label_y = y1 - 8 if y1 - 8 > 10 else y2 + 22
    label_text = f"{plate} | Mau: {color_name}" if color_name and color_name != "Không xác định" else plate
    cv2.putText(frame_bgr, label_text, (x1, label_y), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 0), 2, cv2.LINE_AA)


def _capture_snapshot(
    camera_manager: "CameraStreamManager | None",
    camera_id: int | None,
    direction: str,
    card_id: str,
    plate: str,
    occurred_at: datetime,
    camera_source_url: str | None = None,
    ai_frame_bgr: "np.ndarray | None" = None,
    plate_box: tuple[int, int, int, int] | None = None,
    color_name: str | None = None,
) -> str | None:
    if not camera_id and ai_frame_bgr is None:
        return None

    frame_bytes: bytes | None = None

    # Tái dùng đúng frame vừa chạy AI detect (nếu có) - khớp toạ độ box, đỡ 1 lần chụp lại.
    if ai_frame_bgr is not None:
        frame_to_save = ai_frame_bgr.copy() if plate_box is not None else ai_frame_bgr
        if plate_box is not None:
            _draw_plate_box(frame_to_save, plate_box, plate, color_name)
        enc_ok, jpeg = cv2.imencode(".jpg", frame_to_save)
        if enc_ok:
            frame_bytes = jpeg.tobytes()

    if not frame_bytes and camera_manager is not None:
        # Với capture on-demand, khi không ai xem live thì vòng capture của camera đang NGHỈ
        # -> chưa có frame sẵn. Đăng ký tạm 1 viewer để đánh thức pipeline (đọc qua MediaMTX,
        # giữ nguyên 1 kết nối tới camera) rồi chờ frame mới nhất, thay vì để rơi xuống nhánh
        # mở RTSP trực tiếp bên dưới (cold open chậm + nối thẳng camera thành 2 kết nối).
        camera_manager.add_stream_viewer(camera_id)
        try:
            deadline = time.time() + 3.0
            while time.time() < deadline:
                frame_bytes, _ = camera_manager.get_latest_frame(camera_id)
                if frame_bytes:
                    break
                time.sleep(0.08)
        finally:
            camera_manager.remove_stream_viewer(camera_id)

    if not frame_bytes:
        source_url = camera_source_url
        if source_url:
            # QUAN TRỌNG: cv2.VideoCapture(source, api) mở kết nối NGAY trong constructor
            # (đồng bộ) - gọi thẳng như trước đây khiến set timeout SAU ĐÓ hoàn toàn vô
            # tác dụng cho lần mở đầu, để treo theo timeout FFmpeg mặc định (có thể RẤT
            # lâu - tự phát hiện lúc test kỹ tính năng này: 1 tác vụ nền từ ~3 phút trước
            # vẫn còn chạy dở khi 1 loạt test khác đã bắt đầu). Đây CHÍNH LÀ bug đã tự phát
            # hiện + tự sửa ở CameraWorker._open_capture (camera_stream.py) trước đây nhưng
            # chưa backport sang nhánh fallback này - dùng lại ĐÚNG pattern đó: constructor
            # rỗng + set CAP_PROP_OPEN_TIMEOUT_MSEC/CAP_PROP_READ_TIMEOUT_MSEC TRƯỚC khi
            # gọi .open(). Dùng CHUNG `_capture_open_lock` với CameraWorker vì cả 2 cùng
            # mutate biến process-wide OPENCV_FFMPEG_CAPTURE_OPTIONS (rtsp_transport) - lock
            # riêng sẽ không chặn được race giữa 2 code path này.
            is_usb, usb_idx_or_source = parse_camera_source(source_url)
            with _capture_open_lock:
                if is_usb:
                    os.environ.pop("OPENCV_FFMPEG_CAPTURE_OPTIONS", None)
                    backend = cv2.CAP_DSHOW if os.name == "nt" else cv2.CAP_ANY
                    cap = cv2.VideoCapture(int(usb_idx_or_source), backend)
                else:
                    if source_url.startswith("rtsp://"):
                        transport = settings.stream_rtsp_transport.strip().lower() or "tcp"
                        os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = f"rtsp_transport;{transport}"
                    else:
                        os.environ.pop("OPENCV_FFMPEG_CAPTURE_OPTIONS", None)
                    cap = cv2.VideoCapture()
                    if hasattr(cv2, "CAP_PROP_OPEN_TIMEOUT_MSEC"):
                        cap.set(cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 5000)
                    if hasattr(cv2, "CAP_PROP_READ_TIMEOUT_MSEC"):
                        cap.set(cv2.CAP_PROP_READ_TIMEOUT_MSEC, 3000)
                    cap.open(source_url, cv2.CAP_FFMPEG)
            try:
                ok, frame = cap.read()
                if ok and frame is not None:
                    enc_ok, jpeg = cv2.imencode(".jpg", frame)
                    if enc_ok:
                        frame_bytes = jpeg.tobytes()
            finally:
                cap.release()

    if not frame_bytes:
        print(f"[RFID SNAPSHOT] No frame for camera_id={camera_id}, direction={direction}, card={card_id}")
        return None

    day_folder = occurred_at.strftime("%Y%m%d")
    timestamp = occurred_at.strftime("%Y%m%d_%H%M%S_%f")
    safe_plate = normalize_plate(plate) or "UNKNOWN"
    safe_card = card_id.replace(":", "").replace(" ", "")[:32] or "UNKNOWN"
    cam_tag = f"cam{camera_id}" if camera_id else "upload"
    filename = f"{direction}_{cam_tag}_{safe_card}_{safe_plate}_{timestamp}.jpg"

    target_dir = _snapshot_root() / day_folder
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / filename
    target.write_bytes(frame_bytes)
    return str(target)


def _finalize_check_in(
    session_id: int,
    entry_camera_id: int | None,
    entry_camera_source_url: str | None,
    camera_manager: "CameraStreamManager | None",
    occurred_at: datetime,
    card_id: str,
    resolve_plate: bool,
    known_plate: str,
    ai_enabled: bool = False,
) -> None:
    """Chạy NỀN (xem _spawn_background trong _handle_check_in) - chốt biển số, màu sắc,
    loại xe và chụp ảnh cổng vào, rồi cập nhật lại session đã tạo NHANH ở _handle_check_in."""
    normalized_plate: str | None = None if resolve_plate else known_plate
    ai_box: tuple[int, int, int, int] | None = None
    ai_frame_bgr: np.ndarray | None = None
    detected_color: str | None = None
    detected_type: str | None = None

    use_appearance = settings.anpr_use_appearance_compare
    if ai_enabled or resolve_plate:
        ai_plate, _ai_conf, ai_box, ai_frame_bgr = _detect_plate_via_ai(camera_manager, entry_camera_id)
        if use_appearance and ai_frame_bgr is not None:
            detected_color, detected_type = _extract_color_and_type(ai_frame_bgr, plate_box=ai_box if ai_plate else None)
        if resolve_plate and ai_plate:
            normalized_plate = ai_plate
        if not ai_plate:
            ai_box = None

    if resolve_plate:
        if not normalized_plate:
            db_lookup = SessionLocal()
            try:
                chosen_plate_read = _latest_unlinked_plate(db_lookup, occurred_at, camera_id=entry_camera_id)
                if chosen_plate_read:
                    normalized_plate = chosen_plate_read.plate
                    chosen_plate_read.linked = True
                    db_lookup.add(chosen_plate_read)
                    db_lookup.commit()
            finally:
                db_lookup.close()
        if not normalized_plate:
            normalized_plate = NO_PLATE_SENTINEL

    entry_snapshot_path = _capture_snapshot(
        camera_manager=camera_manager,
        camera_id=entry_camera_id,
        camera_source_url=entry_camera_source_url,
        direction="in",
        card_id=card_id,
        plate=normalized_plate or NO_PLATE_SENTINEL,
        occurred_at=occurred_at,
        ai_frame_bgr=ai_frame_bgr,
        plate_box=ai_box,
        color_name=detected_color,
    )

    if not resolve_plate and not entry_snapshot_path and not detected_color and not detected_type:
        return  # Không có gì mới để cập nhật - khỏi mở DB.

    db = SessionLocal()
    try:
        session = db.get(ParkingSession, session_id)
        if not session:
            return
        if resolve_plate and normalized_plate:
            session.plate = normalized_plate
        if detected_color:
            session.entry_vehicle_color = detected_color
        if detected_type:
            session.entry_vehicle_type = detected_type
        if entry_snapshot_path:
            session.entry_snapshot_path = entry_snapshot_path
        db.add(session)
        db.commit()
        print(
            f"[RFID EVENT] Car IN finalize: card={card_id}, plate={session.plate}, "
            f"type={session.entry_vehicle_type}, color={session.entry_vehicle_color}, session={session_id}"
        )
    except Exception as exc:
        print(f"[RFID EVENT] finalize check-in error (session={session_id}): {exc}")
    finally:
        db.close()


def _handle_check_in(
    db: Session,
    payload: RfidEventIn,
    occurred_at: datetime,
    lot: ParkingLot | None,
    camera_manager: "CameraStreamManager | None",
    rfid_reader_manager: "RfidReaderManager | None" = None,
) -> RfidEventResult:
    is_hw_scan = payload.source in ("usb-rfid-reader", "gate-node-scan")
    resolved_lot_id = lot.id if lot else payload.lot_id
    existing_active = _latest_active_session_by_card(db, payload.card_id, lot_id=resolved_lot_id)
    if existing_active:
        db.commit()
        if rfid_reader_manager is not None and is_hw_scan:
            rfid_reader_manager.send_gate_command(existing_active.lot_id or resolved_lot_id, "bad_card", "deny")
        return RfidEventResult(
            status="already_in",
            message="Card is already assigned to an active parking session",
            session_id=existing_active.id,
            plate=_display_plate(existing_active.plate),
            card_id=payload.card_id,
            lot_id=existing_active.lot_id,
        )

    card = get_rfid_card(db, payload.card_id)
    if card is not None and not card.is_active:
        db.commit()
        if rfid_reader_manager is not None and is_hw_scan:
            rfid_reader_manager.send_gate_command(resolved_lot_id, "bad_card", "deny")
        return RfidEventResult(
            status="card_inactive",
            message="RFID card is disabled",
            card_id=payload.card_id,
            lot_id=lot.id if lot else None,
            gate_decision="soc_rejected",
            decision_reason="Thẻ RFID đang bị khóa — Từ chối mở cổng",
        )
    card_bound_plate = normalize_plate(card.plate) if card and card.is_active and (card.plate or "").strip() else ""

    lot_slots = None
    lot_guidance = None
    if lot is not None:
        from app.modules.parking_slots.service import (
            build_guidance_summary,
            ensure_default_slots_for_lot,
            push_pc_sync_to_hardware,
            runtime_store,
        )
        from sqlalchemy import func as sa_func

        lot_slots = ensure_default_slots_for_lot(db, lot.id)
        lot_guidance = build_guidance_summary(db, lot, lot_slots)
        active_in_lot = int(
            db.scalar(
                select(sa_func.count(ParkingSession.id)).where(
                    ParkingSession.lot_id == lot.id,
                    ParkingSession.exit_time.is_(None),
                )
            )
            or 0
        )
        capacity_full = bool(lot.capacity and lot.capacity <= 8 and active_in_lot >= lot.capacity)
        if lot_guidance.is_full or capacity_full:
            db.commit()
            if rfid_reader_manager is not None and (is_hw_scan or lot.auto_gate_enabled):
                rfid_reader_manager.send_gate_command(lot.id, "full", "deny")
            try:
                from app.services.coreiot_gateway import notify_coreiot_telemetry_dirty
                notify_coreiot_telemetry_dirty()
            except Exception:
                pass
            return RfidEventResult(
                status="lot_full",
                message="Parking lot is full — all bays A1..B4 are currently occupied",
                card_id=payload.card_id,
                lot_id=lot.id,
                gate_decision="soc_rejected",
                decision_reason="Bãi đỗ đã đầy (0/8 ô trống) — Từ chối mở cổng",
            )

    explicit_plate = normalize_plate(payload.plate) if payload.plate else ""
    entry_camera_id = lot.entry_camera_id if lot and lot.entry_camera_id else None
    entry_camera = db.get(Camera, entry_camera_id) if entry_camera_id else None
    entry_camera_source_url = entry_camera.source_url if entry_camera else None
    ai_enabled = bool(lot and lot.ai_enabled)
    defer_plate_resolution = not explicit_plate and ai_enabled and bool(entry_camera_id)
    async_only = _should_run_async_only(payload.source, entry_camera_source_url)

    use_appearance = settings.anpr_use_appearance_compare
    sync_entry_ai_frame = None
    sync_entry_ai_box: tuple[int, int, int, int] | None = None
    sync_entry_conf: float | None = None
    sync_entry_color: str | None = None
    sync_entry_type: str | None = None
    sync_entry_snapshot_path: str | None = None
    sync_entry_verified = False

    if defer_plate_resolution and not async_only:
        ai_plate, sync_entry_conf, sync_entry_ai_box, sync_entry_ai_frame = _detect_plate_via_ai(
            camera_manager, entry_camera_id
        )
        detected_norm = normalize_plate(ai_plate) if ai_plate else ""
        if not detected_norm:
            if rfid_reader_manager is not None and (is_hw_scan or (lot and lot.auto_gate_enabled)):
                rfid_reader_manager.send_gate_command(lot.id if lot else resolved_lot_id, "soc", "deny")
            db.commit()
            return RfidEventResult(
                status="plate_unreadable",
                message="Entry camera could not read a license plate — gate remains closed",
                card_id=payload.card_id,
                lot_id=lot.id if lot else None,
                mismatch=True,
                gate_decision="soc_rejected",
                decision_reason="Camera vào chưa đọc được biển số — Không mở cổng",
            )
        if card_bound_plate and card_bound_plate != NO_PLATE_SENTINEL:
            card_ok, _score, _mode = plate_similarity(card_bound_plate, detected_norm)
            if not card_ok:
                reason = f"Biển số vào ({detected_norm}) không khớp thẻ đăng ký ({card_bound_plate}) — Không mở cổng"
                if rfid_reader_manager is not None and (is_hw_scan or (lot and lot.auto_gate_enabled)):
                    rfid_reader_manager.send_gate_command(lot.id if lot else resolved_lot_id, "soc", "deny")
                try:
                    from app.services.coreiot_gateway import notify_coreiot_telemetry_dirty
                    notify_coreiot_telemetry_dirty(soc_alert_msg=reason)
                except Exception:
                    pass
                db.commit()
                return RfidEventResult(
                    status="plate_mismatch",
                    message="Entry plate does not match registered RFID card",
                    plate=detected_norm,
                    card_id=payload.card_id,
                    lot_id=lot.id if lot else None,
                    mismatch=True,
                    gate_decision="soc_rejected",
                    decision_reason=reason,
                )
        dup_session = _latest_active_session_by_plate(db, detected_norm, lot_id=lot.id if lot else None)
        if dup_session is not None:
            if rfid_reader_manager is not None and (is_hw_scan or (lot and lot.auto_gate_enabled)):
                rfid_reader_manager.send_gate_command(lot.id if lot else resolved_lot_id, "bad_card", "deny")
            db.commit()
            return RfidEventResult(
                status="duplicate_plate",
                message=f"Plate {detected_norm} already has an active session in this lot",
                session_id=dup_session.id,
                plate=detected_norm,
                card_id=payload.card_id,
                lot_id=lot.id if lot else None,
                mismatch=True,
                gate_decision="soc_rejected",
                decision_reason=f"Xe biển số {detected_norm} đang ở trong bãi (thẻ {dup_session.rfid_card}) — Không mở cổng",
            )
        explicit_plate = detected_norm
        sync_entry_verified = True
        if use_appearance and sync_entry_ai_frame is not None:
            sync_entry_color, sync_entry_type = _extract_color_and_type(sync_entry_ai_frame, plate_box=sync_entry_ai_box)

    assigned_slot_label: str | None = None
    assigned_slot_idx: int | None = None
    if lot is not None and lot_guidance is not None:
        from app.modules.parking_slots.service import (
            push_pc_sync_to_hardware,
            runtime_store,
        )

        assigned_slot_label = lot_guidance.recommended_slot
        assigned_slot_idx = lot_guidance.recommended_idx if lot_guidance.recommended_idx < 8 else None
        if assigned_slot_label and assigned_slot_label != "FULL":
            runtime_store.reserve_slot(lot.id, assigned_slot_label)

    normalized_plate = explicit_plate
    chosen_plate_read: PlateRead | None = None
    if not normalized_plate and (not defer_plate_resolution or sync_entry_verified):
        if card_bound_plate and card_bound_plate != NO_PLATE_SENTINEL:
            normalized_plate = card_bound_plate
        else:
            chosen_plate_read = _latest_unlinked_plate(db, occurred_at, camera_id=entry_camera_id)
            if chosen_plate_read:
                normalized_plate = chosen_plate_read.plate

    if not normalized_plate and (not defer_plate_resolution or sync_entry_verified):
        normalized_plate = NO_PLATE_SENTINEL

    if not entry_camera_id and chosen_plate_read:
        entry_camera_id = chosen_plate_read.camera_id

    if sync_entry_verified and entry_camera_id:
        sync_entry_snapshot_path = _capture_snapshot(
            camera_manager=camera_manager,
            camera_id=entry_camera_id,
            camera_source_url=entry_camera_source_url,
            direction="in",
            card_id=payload.card_id,
            plate=normalized_plate,
            occurred_at=occurred_at,
            ai_frame_bgr=sync_entry_ai_frame,
            plate_box=sync_entry_ai_box,
            color_name=sync_entry_color,
        )

    entry_reason = (
        f"Khớp cổng vào ({normalized_plate}) · Chỉ dẫn vào ô {assigned_slot_label}"
        if (sync_entry_verified and assigned_slot_label)
        else f"Quẹt thẻ RFID hợp lệ · Chỉ dẫn vào ô {assigned_slot_label}"
        if assigned_slot_label
        else "Quẹt thẻ RFID hợp lệ cổng vào · Mở cổng"
    )
    session = ParkingSession(
        plate=normalized_plate or NO_PLATE_SENTINEL,
        rfid_card=payload.card_id,
        entry_time=occurred_at,
        status="in",
        lot_id=lot.id if lot else None,
        entry_camera_id=entry_camera_id,
        entry_snapshot_path=sync_entry_snapshot_path,
        entry_vehicle_color=sync_entry_color,
        entry_vehicle_type=sync_entry_type,
        gate_decision="auto_open",
        decision_reason=entry_reason,
        auth_method="rfid",
        assigned_slot=assigned_slot_label,
    )
    db.add(session)

    if chosen_plate_read:
        chosen_plate_read.linked = True
        db.add(chosen_plate_read)
    elif sync_entry_verified and entry_camera_id and normalized_plate != NO_PLATE_SENTINEL:
        db.add(
            PlateRead(
                camera_id=entry_camera_id,
                plate=normalized_plate,
                confidence=sync_entry_conf,
                vehicle_color=sync_entry_color,
                vehicle_type=sync_entry_type,
                seen_at=occurred_at,
                linked=True,
            )
        )

    db.commit()
    db.refresh(session)
    print(
        f"[RFID EVENT] Car IN ({'sync' if sync_entry_verified else 'fast'}): card={payload.card_id}, plate={session.plate}, "
        f"slot={assigned_slot_label}, session={session.id}"
    )

    if lot and rfid_reader_manager is not None and (lot.auto_gate_enabled or is_hw_scan):
        rfid_reader_manager.send_gate_command(lot.id, "in", "open", slot_idx=assigned_slot_idx)
        push_pc_sync_to_hardware(db, lot.id, rfid_reader_manager, force=True)

    try:
        from app.services.coreiot_gateway import notify_coreiot_telemetry_dirty
        notify_coreiot_telemetry_dirty(clear_soc=True)
    except Exception:
        pass

    if entry_camera_id and not sync_entry_verified:
        _spawn_background(
            _finalize_check_in,
            session.id, entry_camera_id, entry_camera_source_url, camera_manager, occurred_at, payload.card_id,
            defer_plate_resolution, session.plate, ai_enabled,
        )

    return RfidEventResult(
        status="checked_in",
        message="Vehicle checked in successfully",
        session_id=session.id,
        plate=_display_plate(session.plate),
        card_id=payload.card_id,
        lot_id=session.lot_id,
        snapshot_path=sync_entry_snapshot_path,
        gate_decision="auto_open",
        decision_reason=entry_reason,
        assigned_slot=assigned_slot_label,
    )


def _finalize_check_out(
    session_id: int,
    exit_camera_id: int | None,
    exit_camera_source_url: str | None,
    camera_manager: "CameraStreamManager | None",
    occurred_at: datetime,
    card_id: str,
    ai_enabled: bool,
    known_plate: str,
    auto_gate_enabled: bool = False,
    rfid_reader_manager: "RfidReaderManager | None" = None,
    lot_id: int | None = None,
    is_hw_scan: bool = False,
) -> None:
    """Chạy NỀN - detect biển số + màu/loại xe cổng RA, lưu snapshot, đối chiếu ảnh Vào/Ra
    và quyết định mở barie tự động (`auto_open`) hoặc đẩy sang Cloud SOC (`soc_pending`)."""
    ai_plate_match: bool | None = None
    ai_exit_plate: str | None = None
    ai_box: tuple[int, int, int, int] | None = None
    ai_frame_bgr: np.ndarray | None = None
    resolved_plate = known_plate
    detected_exit_color: str | None = None
    detected_exit_type: str | None = None

    use_appearance = settings.anpr_use_appearance_compare
    if ai_enabled:
        ai_plate, _ai_conf, ai_box, ai_frame_bgr = _detect_plate_via_ai(camera_manager, exit_camera_id)
        if use_appearance and ai_frame_bgr is not None:
            detected_exit_color, detected_exit_type = _extract_color_and_type(ai_frame_bgr, plate_box=ai_box if ai_plate else None)
        if ai_plate:
            ai_exit_plate = ai_plate
            if known_plate == NO_PLATE_SENTINEL:
                resolved_plate = ai_plate
        else:
            ai_box = None

    exit_snapshot_path = _capture_snapshot(
        camera_manager=camera_manager,
        camera_id=exit_camera_id,
        camera_source_url=exit_camera_source_url,
        direction="out",
        card_id=card_id,
        plate=resolved_plate,
        occurred_at=occurred_at,
        ai_frame_bgr=ai_frame_bgr,
        plate_box=ai_box,
        color_name=detected_exit_color,
    )

    gate_decision_to_open = False
    db = SessionLocal()
    try:
        session = db.get(ParkingSession, session_id)
        if not session:
            return

        color_match: bool | None = None
        color_reason: str | None = None
        if use_appearance and session.entry_vehicle_color and detected_exit_color:
            color_match, color_reason = compare_vehicle_colors(session.entry_vehicle_color, detected_exit_color)
            session.ai_color_match = color_match
            if not color_match:
                print(f"[RFID EVENT] AI vehicle color MISMATCH: in={session.entry_vehicle_color}, out={detected_exit_color} ({color_reason})")

        session.ai_exit_plate = ai_exit_plate
        if use_appearance:
            session.exit_vehicle_color = detected_exit_color
            session.exit_vehicle_type = detected_exit_type

        if ai_enabled:
            gate_decision, decision_reason, effective_match = evaluate_exit_comparison(
                known_plate=known_plate,
                ai_exit_plate=ai_exit_plate,
                entry_type=session.entry_vehicle_type if use_appearance else None,
                exit_type=detected_exit_type if use_appearance else None,
                ai_color_match=color_match if use_appearance else None,
                color_reason=color_reason if use_appearance else None,
                no_plate_sentinel=NO_PLATE_SENTINEL,
            )
            ai_plate_match = effective_match
            session.ai_plate_match = effective_match
            session.gate_decision = gate_decision
            session.decision_reason = decision_reason
            gate_decision_to_open = gate_decision == "auto_open"
            if not gate_decision_to_open:
                session.status = "in"
                session.exit_time = None
                session.fee = None
                session.duration_minutes = None
        else:
            session.ai_plate_match = None

        if resolved_plate != known_plate:
            session.plate = resolved_plate
        if exit_snapshot_path:
            session.exit_snapshot_path = exit_snapshot_path
        db.add(session)
        db.commit()
        if ai_plate_match is False:
            print(f"[RFID EVENT] AI plate MISMATCH luc check-out (finalize): card={card_id}, session_plate={session.plate}")
        print(
            f"[RFID EVENT] Car OUT finalize: card={card_id}, plate={session.plate}, "
            f"type={session.exit_vehicle_type}, color={session.exit_vehicle_color}, "
            f"gate={session.gate_decision}, session={session_id}"
        )
    except Exception as exc:
        print(f"[RFID EVENT] finalize check-out error (session={session_id}): {exc}")
        try:
            db.rollback()
            err_session = db.get(ParkingSession, session_id)
            if err_session and err_session.gate_decision == "checking":
                err_session.gate_decision = "soc_pending"
                err_session.decision_reason = "AI check failed — pending operator review"
                err_session.status = "in"
                err_session.exit_time = None
                err_session.fee = None
                err_session.duration_minutes = None
                db.add(err_session)
                db.commit()
        except Exception:
            pass
    finally:
        db.close()

    if rfid_reader_manager is not None:
        if gate_decision_to_open and (auto_gate_enabled or is_hw_scan):
            rfid_reader_manager.send_gate_command(lot_id, "out", "open")
        elif not gate_decision_to_open and is_hw_scan:
            rfid_reader_manager.send_gate_command(lot_id, "soc", "deny")

    try:
        from app.services.coreiot_gateway import notify_coreiot_telemetry_dirty
        if not gate_decision_to_open and ai_enabled:
            notify_coreiot_telemetry_dirty(
                soc_alert_msg=f"SOC Alert: card={card_id} session={session_id} mismatch ({ai_exit_plate or 'unreadable'})"
            )
        else:
            notify_coreiot_telemetry_dirty(clear_soc=True)
    except Exception:
        pass


def _capture_mismatch_exit_snapshot(
    session_id: int,
    exit_camera_id: int | None,
    exit_camera_source_url: str | None,
    camera_manager: "CameraStreamManager | None",
    occurred_at: datetime,
    card_id: str,
    detected_plate: str,
) -> None:
    snap_path = _capture_snapshot(
        camera_manager=camera_manager,
        camera_id=exit_camera_id,
        camera_source_url=exit_camera_source_url,
        direction="out",
        card_id=card_id,
        plate=detected_plate,
        occurred_at=occurred_at,
    )
    if not snap_path:
        return
    db = SessionLocal()
    try:
        s = db.get(ParkingSession, session_id)
        if s and not s.exit_snapshot_path:
            s.exit_snapshot_path = snap_path
            db.add(s)
            db.commit()
    except Exception:
        pass
    finally:
        db.close()


def _handle_check_out(
    db: Session,
    payload: RfidEventIn,
    occurred_at: datetime,
    lot: ParkingLot | None,
    camera_manager: "CameraStreamManager | None",
    rfid_reader_manager: "RfidReaderManager | None" = None,
) -> RfidEventResult:
    active_session = _latest_active_session_by_card(db, payload.card_id, lot_id=payload.lot_id)
    is_hw_scan = payload.source in ("usb-rfid-reader", "gate-node-scan")

    if not active_session:
        db.commit()
        if rfid_reader_manager is not None and (is_hw_scan or (lot and lot.auto_gate_enabled)):
            rfid_reader_manager.send_gate_command(lot.id if lot else payload.lot_id, "bad_card", "deny")
        return RfidEventResult(
            status="not_found",
            message="No active parking session found for this RFID card",
            card_id=payload.card_id,
            lot_id=lot.id if lot else payload.lot_id,
            gate_decision="soc_rejected",
            decision_reason="Thẻ chưa có lượt xe đang gửi trong bãi — Không mở cổng",
        )

    # If checkout event omitted lot_id, prefer the lot recorded on check-in for accurate fee/camera.
    if payload.lot_id is None and active_session.lot_id is not None:
        entry_lot = db.get(ParkingLot, active_session.lot_id)
        if entry_lot is not None:
            lot = entry_lot

    exit_camera_id = lot.exit_camera_id if lot and lot.exit_camera_id else None
    exit_camera = db.get(Camera, exit_camera_id) if exit_camera_id else None
    exit_camera_source_url = exit_camera.source_url if exit_camera else None
    explicit_plate = normalize_plate(payload.plate) if payload.plate else ""

    if explicit_plate and active_session.plate != NO_PLATE_SENTINEL:
        is_match, _score, _mode = plate_similarity(active_session.plate, explicit_plate)
        if not is_match:
            mismatch_reason = f"Plate mismatch at exit ({_display_plate(active_session.plate)} != {explicit_plate}) — Pending operator review"
            active_session.ai_exit_plate = explicit_plate
            active_session.ai_plate_match = False
            active_session.gate_decision = "soc_pending"
            active_session.decision_reason = mismatch_reason
            if exit_camera_id:
                active_session.exit_camera_id = exit_camera_id
            db.add(active_session)
            db.commit()
            if exit_camera_id:
                _spawn_background(
                    _capture_mismatch_exit_snapshot,
                    active_session.id, exit_camera_id, exit_camera_source_url, camera_manager, occurred_at,
                    payload.card_id, explicit_plate,
                )
            if rfid_reader_manager is not None and (is_hw_scan or (lot and lot.auto_gate_enabled)):
                rfid_reader_manager.send_gate_command(active_session.lot_id, "soc", "deny")
            try:
                from app.services.coreiot_gateway import notify_coreiot_telemetry_dirty
                notify_coreiot_telemetry_dirty(soc_alert_msg=mismatch_reason)
            except Exception:
                pass
            return RfidEventResult(
                status="plate_mismatch",
                message="RFID matched but plate does not match entry record",
                session_id=active_session.id,
                plate=_display_plate(active_session.plate),
                card_id=payload.card_id,
                lot_id=active_session.lot_id,
                mismatch=True,
                ai_plate_match=False,
                ai_exit_plate=explicit_plate,
                gate_decision="soc_pending",
                decision_reason=mismatch_reason,
            )

    ai_enabled = bool(lot and lot.ai_enabled)
    auto_gate_enabled = bool(lot and lot.auto_gate_enabled)
    resolved_lot_id = lot.id if lot is not None else active_session.lot_id

    from app.modules.sessions.service import compute_duration_minutes, compute_fee

    duration = compute_duration_minutes(active_session.entry_time, occurred_at)
    fee = lot.fee if lot is not None else compute_fee(active_session.entry_time, occurred_at)

    will_ai_compare = bool(exit_camera_id and ai_enabled and not explicit_plate)
    async_only = _should_run_async_only(payload.source, exit_camera_source_url)
    use_appearance = settings.anpr_use_appearance_compare

    if will_ai_compare and not async_only:
        ai_plate, _ai_conf, ai_box, ai_frame_bgr = _detect_plate_via_ai(camera_manager, exit_camera_id)
        ai_exit_plate = normalize_plate(ai_plate) if ai_plate else None
        detected_exit_color: str | None = None
        detected_exit_type: str | None = None
        color_match: bool | None = None
        color_reason: str | None = None
        if use_appearance and ai_frame_bgr is not None:
            detected_exit_color, detected_exit_type = _extract_color_and_type(ai_frame_bgr, plate_box=ai_box if ai_exit_plate else None)
            if active_session.entry_vehicle_color and detected_exit_color:
                color_match, color_reason = compare_vehicle_colors(active_session.entry_vehicle_color, detected_exit_color)

        gate_decision, decision_reason, effective_match = evaluate_exit_comparison(
            known_plate=active_session.plate,
            ai_exit_plate=ai_exit_plate,
            entry_type=active_session.entry_vehicle_type if use_appearance else None,
            exit_type=detected_exit_type if use_appearance else None,
            ai_color_match=color_match if use_appearance else None,
            color_reason=color_reason if use_appearance else None,
            no_plate_sentinel=NO_PLATE_SENTINEL,
        )

        resolved_plate = active_session.plate
        if active_session.plate == NO_PLATE_SENTINEL and ai_exit_plate:
            resolved_plate = ai_exit_plate

        exit_snapshot_path = _capture_snapshot(
            camera_manager=camera_manager,
            camera_id=exit_camera_id,
            camera_source_url=exit_camera_source_url,
            direction="out",
            card_id=payload.card_id,
            plate=ai_exit_plate or resolved_plate,
            occurred_at=occurred_at,
            ai_frame_bgr=ai_frame_bgr,
            plate_box=ai_box if ai_exit_plate else None,
            color_name=detected_exit_color if use_appearance else None,
        )

        if exit_camera_id:
            active_session.exit_camera_id = exit_camera_id
        if exit_snapshot_path:
            active_session.exit_snapshot_path = exit_snapshot_path
        active_session.ai_exit_plate = ai_exit_plate
        active_session.ai_plate_match = effective_match
        active_session.auth_method = "rfid"
        active_session.gate_decision = gate_decision
        active_session.decision_reason = decision_reason
        if use_appearance:
            active_session.exit_vehicle_color = detected_exit_color
            active_session.exit_vehicle_type = detected_exit_type
            active_session.ai_color_match = color_match
        if resolved_plate != active_session.plate:
            active_session.plate = resolved_plate

        if gate_decision != "auto_open":
            # KHÔNG đánh dấu xe đã ra khi barie bị giữ chờ Cloud SOC!
            active_session.status = "in"
            active_session.exit_time = None
            active_session.fee = None
            db.add(active_session)
            db.commit()
            print(
                f"[RFID EVENT] Car OUT HELD (sync): card={payload.card_id}, in={active_session.plate}, "
                f"out={ai_exit_plate}, decision={gate_decision}, session={active_session.id}"
            )
            if rfid_reader_manager is not None and (is_hw_scan or auto_gate_enabled):
                rfid_reader_manager.send_gate_command(resolved_lot_id, "soc", "deny")
            try:
                from app.services.coreiot_gateway import notify_coreiot_telemetry_dirty
                notify_coreiot_telemetry_dirty(
                    soc_alert_msg=f"SOC Alert: card={payload.card_id} session={active_session.id} ({ai_exit_plate or 'unreadable'})"
                )
            except Exception:
                pass
            return RfidEventResult(
                status="soc_pending",
                message="Exit verification requires operator review — barrier remains closed",
                session_id=active_session.id,
                plate=_display_plate(active_session.plate),
                card_id=payload.card_id,
                lot_id=active_session.lot_id,
                snapshot_path=exit_snapshot_path,
                mismatch=True,
                ai_plate_match=effective_match,
                ai_exit_plate=ai_exit_plate,
                gate_decision=gate_decision,
                decision_reason=decision_reason,
                assigned_slot=active_session.assigned_slot,
            )

        active_session.exit_time = occurred_at
        active_session.status = "out"
        active_session.duration_minutes = duration
        active_session.fee = fee
        if exit_camera_id and ai_exit_plate:
            db.add(
                PlateRead(
                    camera_id=exit_camera_id,
                    plate=ai_exit_plate,
                    vehicle_color=detected_exit_color if use_appearance else None,
                    vehicle_type=detected_exit_type if use_appearance else None,
                    seen_at=occurred_at,
                    linked=True,
                )
            )
        db.add(active_session)
        db.commit()
        print(
            f"[RFID EVENT] Car OUT (sync ok): card={payload.card_id}, plate={active_session.plate}, "
            f"out={ai_exit_plate}, fee={fee}, session={active_session.id}"
        )
        if resolved_lot_id is not None and active_session.assigned_slot:
            from app.modules.parking_slots.service import runtime_store
            runtime_store.release_slot_if_occupied(resolved_lot_id, active_session.assigned_slot)
        if rfid_reader_manager is not None and (auto_gate_enabled or is_hw_scan):
            rfid_reader_manager.send_gate_command(resolved_lot_id, "out", "open")
        if resolved_lot_id is not None and rfid_reader_manager is not None:
            from app.modules.parking_slots.service import push_pc_sync_to_hardware
            push_pc_sync_to_hardware(db, resolved_lot_id, rfid_reader_manager, force=True)
        try:
            from app.services.coreiot_gateway import notify_coreiot_telemetry_dirty
            notify_coreiot_telemetry_dirty(clear_soc=True)
        except Exception:
            pass
        return RfidEventResult(
            status="checked_out",
            message="Vehicle checked out successfully",
            session_id=active_session.id,
            plate=_display_plate(active_session.plate),
            card_id=payload.card_id,
            lot_id=active_session.lot_id,
            snapshot_path=exit_snapshot_path,
            fee=fee,
            currency=settings.parking_currency,
            duration_minutes=duration,
            ai_plate_match=effective_match,
            ai_exit_plate=ai_exit_plate,
            gate_decision=gate_decision,
            decision_reason=decision_reason,
            assigned_slot=active_session.assigned_slot,
        )

    initial_decision = "checking" if will_ai_compare else "auto_open"
    initial_reason = (
        "Đang đối chiếu ảnh Vào/Ra bằng AI..."
        if will_ai_compare
        else (
            f"Khớp biển số {explicit_plate} · Mở cổng"
            if explicit_plate
            else "Quẹt thẻ RFID hợp lệ cổng ra · Mở cổng"
        )
    )

    active_session.exit_time = occurred_at
    active_session.status = "out"
    active_session.duration_minutes = duration
    active_session.fee = fee
    active_session.auth_method = "rfid"
    active_session.gate_decision = initial_decision
    active_session.decision_reason = initial_reason
    if exit_camera_id:
        active_session.exit_camera_id = exit_camera_id
    db.add(active_session)
    db.commit()
    print(f"[RFID EVENT] Car OUT (fast): card={payload.card_id}, plate={active_session.plate}, fee={fee} ({duration}m), session={active_session.id}")

    if resolved_lot_id is not None and active_session.assigned_slot:
        from app.modules.parking_slots.service import runtime_store
        runtime_store.release_slot_if_occupied(resolved_lot_id, active_session.assigned_slot)

    if not will_ai_compare and rfid_reader_manager is not None and (auto_gate_enabled or is_hw_scan):
        rfid_reader_manager.send_gate_command(resolved_lot_id, "out", "open")

    if resolved_lot_id is not None and rfid_reader_manager is not None:
        from app.modules.parking_slots.service import push_pc_sync_to_hardware
        push_pc_sync_to_hardware(db, resolved_lot_id, rfid_reader_manager, force=True)

    try:
        from app.services.coreiot_gateway import notify_coreiot_telemetry_dirty
        notify_coreiot_telemetry_dirty(clear_soc=not will_ai_compare)
    except Exception:
        pass

    if exit_camera_id and (will_ai_compare or async_only):
        _spawn_background(
            _finalize_check_out,
            active_session.id, exit_camera_id, exit_camera_source_url, camera_manager, occurred_at, payload.card_id,
            ai_enabled and not explicit_plate, active_session.plate, auto_gate_enabled, rfid_reader_manager, resolved_lot_id, is_hw_scan,
        )

    return RfidEventResult(
        status="checked_out",
        message="Vehicle checked out successfully",
        session_id=active_session.id,
        plate=_display_plate(active_session.plate),
        card_id=payload.card_id,
        lot_id=active_session.lot_id,
        snapshot_path=None,
        fee=fee,
        currency=settings.parking_currency,
        duration_minutes=duration,
        ai_plate_match=True if explicit_plate else None,
        ai_exit_plate=explicit_plate or None,
        gate_decision=initial_decision,
        decision_reason=initial_reason,
        assigned_slot=active_session.assigned_slot,
    )


def ingest_rfid_event(
    db: Session,
    payload: RfidEventIn,
    camera_manager: "CameraStreamManager | None" = None,
    rfid_reader_manager: "RfidReaderManager | None" = None,
) -> RfidEventResult:
    occurred_at = payload.occurred_at or datetime.utcnow()
    lot = _resolve_lot(db, payload.lot_id)

    if payload.direction == "in":
        result = _handle_check_in(
            db, payload, occurred_at, lot=lot,
            camera_manager=camera_manager, rfid_reader_manager=rfid_reader_manager,
        )
    else:
        result = _handle_check_out(
            db, payload, occurred_at, lot=lot,
            camera_manager=camera_manager, rfid_reader_manager=rfid_reader_manager,
        )

    effective_lot_id = result.lot_id if result.lot_id is not None else (lot.id if lot else None)
    _persist_event(db, payload, occurred_at, result_status=result.status, lot_id=effective_lot_id)
    return result


def ingest_gate_scan(
    db: Session,
    card_id: str,
    exit_car: int,
    entry_car: int,
    lot_id: int | None = None,
    camera_manager: "CameraStreamManager | None" = None,
    rfid_reader_manager: "RfidReaderManager | None" = None,
) -> RfidEventResult:
    """Single-RFID gate scanner handler: Backend determines ENTRY vs EXIT & enforces 8-slot guidance."""
    t0 = time.perf_counter()
    lot = _resolve_lot(db, lot_id)
    resolved_lot_id = lot.id if lot else lot_id
    active_session = _latest_active_session_by_card(db, card_id, lot_id=resolved_lot_id)
    occurred_at = datetime.utcnow()

    # Dùng cảm biến siêu âm cổng Vào/Ra để phân biệt làn khi xe đang đứng đúng làn
    if entry_car > 0 and exit_car == 0:
        direction = "in"
    elif exit_car > 0 and entry_car == 0:
        direction = "out"
    elif active_session is not None:
        direction = "out"
    else:
        direction = "in"

    payload = RfidEventIn(
        card_id=card_id,
        direction=direction,
        plate=None,
        lot_id=resolved_lot_id,
        source="gate-node-scan",
        occurred_at=occurred_at,
        data={"from": "gate_node_single_rfid", "exit_car": exit_car, "entry_car": entry_car},
    )
    res = ingest_rfid_event(
        db,
        payload,
        camera_manager=camera_manager,
        rfid_reader_manager=rfid_reader_manager,
    )
    if direction == "in" and lot is not None and res.status == "checked_in":
        from app.modules.parking_slots.service import runtime_store
        runtime_store.set_checkin_latency(lot.id, (time.perf_counter() - t0) * 1000.0)
    return res


# ---- RfidCard CRUD ----
def list_rfid_cards(db: Session) -> list[RfidCard]:
    return db.scalars(select(RfidCard).order_by(RfidCard.id.desc())).all()


def get_rfid_card(db: Session, card_id: str) -> RfidCard | None:
    return db.scalar(select(RfidCard).where(RfidCard.card_id == card_id))


def create_rfid_card(db: Session, payload: RfidCardCreate) -> RfidCard:
    card = RfidCard(
        card_id=payload.card_id,
        plate=payload.plate,
        owner_name=payload.owner_name,
        is_active=True,
    )
    db.add(card)
    db.commit()
    db.refresh(card)
    return card


def update_rfid_card(db: Session, card_id: str, payload: RfidCardUpdate) -> RfidCard | None:
    card = get_rfid_card(db, card_id)
    if not card:
        return None
    if payload.plate is not None:
        card.plate = payload.plate
    if payload.owner_name is not None:
        card.owner_name = payload.owner_name
    if payload.is_active is not None:
        card.is_active = payload.is_active
    db.add(card)
    db.commit()
    db.refresh(card)
    return card


def delete_rfid_card(db: Session, card_id: str) -> bool:
    card = get_rfid_card(db, card_id)
    if not card:
        return False
    db.delete(card)
    db.commit()
    return True


def find_plate_by_card(card_id: str) -> str | None:
    from app.database.session import SessionLocal

    with SessionLocal() as db:
        card = get_rfid_card(db, card_id)
        if card and card.is_active:
            return card.plate
    return None
