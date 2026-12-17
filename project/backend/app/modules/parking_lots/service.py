from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import HTTPException
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.modules.auth.security import create_snapshot_token
from app.modules.cameras.model import Camera
from app.modules.logs.model import AuditLog, LogType
from app.modules.logs.service import record_audit_log
from app.modules.parking_lots.model import ParkingLot
from app.modules.parking_lots.schema import (
    AnprGateOut,
    LotCaptureStatusOut,
    ParkingLotCreate,
    ParkingLotOut,
    ParkingLotOverviewOut,
    ParkingLotResetOut,
    ParkingLotUpdate,
    ParkingSessionBriefOut,
    RejectedRfidEventOut,
    RemoteGateIn,
    RemoteGateOut,
    SnapshotItemOut,
)
from app.modules.parking_slots.model import ParkingSlot
from app.modules.plates.model import PlateRead
from app.modules.rfid.model import RfidEvent
from app.modules.sessions.model import ParkingSession
from app.services.gate_decision import evaluate_exit_comparison, plate_similarity
from app.services.plate_recognizer import normalize_plate
from app.services.vehicle_color_recognizer import compare_vehicle_colors, detect_vehicle_color

if TYPE_CHECKING:
    from app.services.camera_stream import CameraStreamManager
    from app.services.rfid_usb_reader import RfidReaderManager

NO_PLATE_SENTINEL = "__NONE__"

# Trạng thái quẹt thẻ BỊ TỪ CHỐI - không tạo ParkingSession (xem
# rfid/service.py:_handle_check_in/_handle_check_out) nên phải lấy riêng từ RfidEvent.
REJECTED_RFID_STATUSES = (
    "already_in",
    "not_found",
    "plate_unreadable",
    "duplicate_plate",
    "plate_mismatch",
    "lot_full",
    "card_inactive",
)


def list_parking_lots(db: Session) -> list[ParkingLot]:
    return db.scalars(select(ParkingLot).order_by(ParkingLot.id.asc())).all()


def _active_count_by_lot(db: Session) -> dict[int, int]:
    rows = db.execute(
        select(ParkingSession.lot_id, func.count(ParkingSession.id))
        .where(ParkingSession.exit_time.is_(None))
        .group_by(ParkingSession.lot_id)
    ).all()
    return {lot_id: int(count) for lot_id, count in rows if lot_id is not None}


def lot_to_out(lot: ParkingLot, occupied: int | None = None) -> ParkingLotOut:
    out = ParkingLotOut.model_validate(lot)
    out.currency = get_settings().parking_currency
    if occupied is not None:
        out.occupied = occupied
        out.available = max(0, (lot.capacity or 0) - occupied)
    return out


def list_parking_lots_with_occupancy(db: Session) -> list[ParkingLotOut]:
    lots = list_parking_lots(db)
    counts = _active_count_by_lot(db)
    return [lot_to_out(lot, counts.get(lot.id, 0)) for lot in lots]


def get_parking_lot(db: Session, lot_id: int) -> ParkingLot | None:
    return db.get(ParkingLot, lot_id)


def _validate_lot_camera(db: Session, camera_id: int | None, role_label: str) -> None:
    if camera_id is not None and not db.get(Camera, camera_id):
        raise HTTPException(status_code=400, detail=f"{role_label} camera (#{camera_id}) not found")


def _clean_unique_rfid_port(db: Session, port: str | None, exclude_lot_id: int | None = None) -> str | None:
    clean_port = (port or "").strip() or None
    if not clean_port:
        return None
    stmt = select(ParkingLot).where(ParkingLot.rfid_usb_port == clean_port)
    if exclude_lot_id is not None:
        stmt = stmt.where(ParkingLot.id != exclude_lot_id)
    conflict = db.scalar(stmt)
    if conflict:
        raise HTTPException(
            status_code=400,
            detail=f"RFID USB port '{clean_port}' is already assigned to parking lot '{conflict.name}'",
        )
    return clean_port


def get_lot_occupied_count(db: Session, lot_id: int) -> int:
    return int(
        db.scalar(
            select(func.count(ParkingSession.id)).where(
                ParkingSession.lot_id == lot_id, ParkingSession.exit_time.is_(None)
            )
        )
        or 0
    )


def create_parking_lot(
    db: Session,
    payload: ParkingLotCreate,
    rfid_reader_manager: "RfidReaderManager | None" = None,
) -> ParkingLot:
    existing = db.scalar(select(ParkingLot).where(ParkingLot.name == payload.name.strip()))
    if existing:
        raise HTTPException(status_code=400, detail="Parking lot name already exists")

    _validate_lot_camera(db, payload.entry_camera_id, "Entry")
    _validate_lot_camera(db, payload.exit_camera_id, "Exit")
    _validate_lot_camera(db, payload.slot_camera_id, "Slot")
    clean_port = _clean_unique_rfid_port(db, payload.rfid_usb_port)

    lot = ParkingLot(
        name=payload.name.strip(),
        capacity=payload.capacity,
        entry_camera_id=payload.entry_camera_id,
        exit_camera_id=payload.exit_camera_id,
        slot_camera_id=payload.slot_camera_id,
        moto_capacity=payload.moto_capacity,
        moto_occupied=min(payload.moto_occupied, payload.moto_capacity),
        ai_enabled=payload.ai_enabled,
        auto_gate_enabled=payload.auto_gate_enabled,
        rfid_usb_port=clean_port,
        fee=payload.fee,
    )
    db.add(lot)
    db.commit()
    db.refresh(lot)
    from app.modules.parking_slots.service import ensure_default_slots_for_lot
    ensure_default_slots_for_lot(db, lot.id)
    if rfid_reader_manager is not None:
        rfid_reader_manager.upsert_lot(lot)
    return lot


def update_parking_lot(
    db: Session,
    lot_id: int,
    payload: ParkingLotUpdate,
    rfid_reader_manager: "RfidReaderManager | None" = None,
) -> ParkingLot | None:
    lot = get_parking_lot(db, lot_id)
    if not lot:
        return None

    fields_set = payload.model_fields_set

    if payload.name is not None:
        cleaned = payload.name.strip()
        if not cleaned:
            raise HTTPException(status_code=400, detail="Name must not be empty")
        existing = db.scalar(select(ParkingLot).where(ParkingLot.name == cleaned, ParkingLot.id != lot_id))
        if existing:
            raise HTTPException(status_code=400, detail="Parking lot name already exists")
        lot.name = cleaned

    if payload.capacity is not None:
        lot.capacity = payload.capacity
    if "entry_camera_id" in fields_set:
        _validate_lot_camera(db, payload.entry_camera_id, "Entry")
        lot.entry_camera_id = payload.entry_camera_id
    if "exit_camera_id" in fields_set:
        _validate_lot_camera(db, payload.exit_camera_id, "Exit")
        lot.exit_camera_id = payload.exit_camera_id
    if "slot_camera_id" in fields_set:
        _validate_lot_camera(db, payload.slot_camera_id, "Slot")
        lot.slot_camera_id = payload.slot_camera_id
    if payload.moto_capacity is not None:
        lot.moto_capacity = payload.moto_capacity
        if lot.moto_occupied > lot.moto_capacity:
            lot.moto_occupied = lot.moto_capacity
    if payload.moto_occupied is not None:
        lot.moto_occupied = max(0, min(payload.moto_occupied, lot.moto_capacity))
    if payload.ai_enabled is not None:
        lot.ai_enabled = payload.ai_enabled
    if payload.auto_gate_enabled is not None:
        lot.auto_gate_enabled = payload.auto_gate_enabled
    port_changed = "rfid_usb_port" in fields_set
    if port_changed:
        new_port = _clean_unique_rfid_port(db, payload.rfid_usb_port, exclude_lot_id=lot_id)
        port_changed = new_port != lot.rfid_usb_port
        lot.rfid_usb_port = new_port
    if payload.fee is not None:
        lot.fee = payload.fee

    db.add(lot)
    db.commit()
    db.refresh(lot)
    if rfid_reader_manager is not None and port_changed:
        rfid_reader_manager.upsert_lot(lot)
    return lot


def delete_parking_lot(
    db: Session,
    lot_id: int,
    rfid_reader_manager: "RfidReaderManager | None" = None,
    force: bool = False,
) -> bool:
    lot = get_parking_lot(db, lot_id)
    if not lot:
        return False

    total_sessions = db.scalar(
        select(func.count(ParkingSession.id)).where(ParkingSession.lot_id == lot_id)
    ) or 0
    if total_sessions and not force:
        active_sessions = db.scalar(
            select(func.count(ParkingSession.id)).where(
                ParkingSession.lot_id == lot_id, ParkingSession.exit_time.is_(None)
            )
        ) or 0
        if active_sessions:
            detail = (
                f"Parking lot still has {active_sessions} active vehicle(s) and {total_sessions} historical session(s)."
            )
        else:
            detail = f"Parking lot has {total_sessions} historical session(s)."
        raise HTTPException(status_code=409, detail=f"{detail} Confirm force delete?")

    from sqlalchemy import delete
    from app.modules.parking_slots.model import ParkingSlot

    now_utc = datetime.utcnow()
    db.execute(
        update(ParkingSession)
        .where(
            ParkingSession.lot_id == lot_id,
            or_(ParkingSession.exit_time.is_(None), ParkingSession.gate_decision == "soc_pending"),
        )
        .values(
            status="out",
            exit_time=now_utc,
            gate_decision="lot_deleted",
            decision_reason="Bãi đỗ đã bị xóa",
        )
    )
    db.execute(update(ParkingSession).where(ParkingSession.lot_id == lot_id).values(lot_id=None))
    db.execute(update(RfidEvent).where(RfidEvent.lot_id == lot_id).values(lot_id=None))
    db.execute(delete(ParkingSlot).where(ParkingSlot.lot_id == lot_id))
    from app.modules.parking_slots.service import runtime_store
    runtime_store.clear_lot_state(lot_id)
    try:
        from app.services.coreiot_gateway import notify_coreiot_telemetry_dirty
        notify_coreiot_telemetry_dirty(clear_soc=True)
    except Exception:
        pass

    db.delete(lot)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Parking lot still has related records and cannot be deleted.")
    if rfid_reader_manager is not None:
        rfid_reader_manager.remove_lot(lot_id)
    return True


def resolve_snapshot_path_to_url(absolute_or_relative_path: str) -> str:
    p = Path(absolute_or_relative_path)
    filename = p.name
    parent = p.parent.name
    # Token nhúng sẵn ở đây (khoá cứng vào đúng path này, ngắn hạn) thay vì để frontend tự
    # gắn JWT đăng nhập lên URL ảnh - xem get_snapshot_access + Settings.snapshot_token_ttl_seconds.
    token = create_snapshot_token(f"{parent}/{filename}", get_settings().snapshot_token_ttl_seconds)
    return f"/api/v1/snapshots/files/{parent}/{filename}?token={token}"


def _session_entry_snapshot_item(s: ParkingSession, require_image: bool = True) -> SnapshotItemOut | None:
    # `require_image=False` (dùng cho get_lot_capture_status) - RFID service giờ commit
    # session NGAY lúc quét thẻ, ảnh/biển số chốt sau qua tác vụ nền (xem
    # rfid/service.py:_finalize_check_in) nên tại đây có thể CHƯA có entry_snapshot_path.
    # Chip trạng thái RFID cần biết "đã quẹt" ngay, không đợi ảnh xong mới hiện - xem yêu
    # cầu người dùng. Danh sách ảnh snapshot (list_snapshot_items) vẫn giữ require_image=True
    # mặc định (bỏ qua bản ghi chưa có ảnh, đúng hành vi cũ).
    if require_image and not s.entry_snapshot_path:
        return None
    plate_value = None if s.plate == NO_PLATE_SENTINEL else s.plate
    return SnapshotItemOut(
        session_id=s.id,
        lot_id=s.lot_id,
        plate=plate_value,
        rfid_card=s.rfid_card,
        direction="in",
        camera_id=s.entry_camera_id,
        timestamp=s.entry_time,
        image_path=s.entry_snapshot_path,
        image_url=resolve_snapshot_path_to_url(s.entry_snapshot_path) if s.entry_snapshot_path else None,
        vehicle_color=s.entry_vehicle_color,
        vehicle_type=s.entry_vehicle_type,
        gate_decision=s.gate_decision,
        decision_reason=s.decision_reason,
    )


def _session_exit_snapshot_item(s: ParkingSession, require_image: bool = True) -> SnapshotItemOut | None:
    has_exit_event = bool(
        s.exit_time is not None
        or s.exit_snapshot_path is not None
        or s.gate_decision in ("soc_pending", "soc_rejected")
    )
    if not has_exit_event:
        return None
    if require_image and not s.exit_snapshot_path:
        return None
    plate_value = _map_plate(s.ai_exit_plate) or _map_plate(s.plate)
    return SnapshotItemOut(
        session_id=s.id,
        lot_id=s.lot_id,
        plate=plate_value,
        rfid_card=s.rfid_card,
        direction="out",
        camera_id=s.exit_camera_id,
        timestamp=s.exit_time or s.entry_time,
        image_path=s.exit_snapshot_path,
        image_url=resolve_snapshot_path_to_url(s.exit_snapshot_path) if s.exit_snapshot_path else None,
        vehicle_color=s.exit_vehicle_color,
        vehicle_type=s.exit_vehicle_type,
        gate_decision=s.gate_decision,
        decision_reason=s.decision_reason,
    )


def list_snapshot_items(db: Session, lot_id: int | None, limit: int = 100) -> list[SnapshotItemOut]:
    safe_limit = max(1, min(limit, 500))
    stmt = select(ParkingSession).order_by(ParkingSession.entry_time.desc()).limit(safe_limit)
    if lot_id is not None:
        stmt = select(ParkingSession).where(ParkingSession.lot_id == lot_id).order_by(ParkingSession.entry_time.desc()).limit(safe_limit)

    rows = db.scalars(stmt).all()
    output: list[SnapshotItemOut] = []

    for s in rows:
        entry_item = _session_entry_snapshot_item(s)
        if entry_item:
            output.append(entry_item)
        exit_item = _session_exit_snapshot_item(s)
        if exit_item:
            output.append(exit_item)

    output.sort(key=lambda x: x.timestamp, reverse=True)
    return output[:safe_limit]


def _map_plate(plate: str | None) -> str | None:
    if not plate or plate == NO_PLATE_SENTINEL:
        return None
    return plate


def get_parking_lot_overview(db: Session, lot_id: int, limit: int = 100) -> ParkingLotOverviewOut | None:
    lot = get_parking_lot(db, lot_id)
    if not lot:
        return None

    safe_limit = max(1, min(limit, 500))
    sessions = db.scalars(
        select(ParkingSession)
        .where(ParkingSession.lot_id == lot_id)
        .order_by(ParkingSession.entry_time.desc())
        .limit(safe_limit)
    ).all()

    mapped_sessions = [
        ParkingSessionBriefOut(
            session_id=s.id,
            lot_id=s.lot_id,
            plate=_map_plate(s.plate),
            rfid_card=s.rfid_card,
            entry_time=s.entry_time,
            exit_time=s.exit_time,
            status=s.status,
            entry_camera_id=s.entry_camera_id,
            exit_camera_id=s.exit_camera_id,
            entry_snapshot_path=s.entry_snapshot_path,
            exit_snapshot_path=s.exit_snapshot_path,
            ai_plate_match=s.ai_plate_match,
            ai_exit_plate=s.ai_exit_plate,
            entry_vehicle_color=s.entry_vehicle_color,
            exit_vehicle_color=s.exit_vehicle_color,
            entry_vehicle_type=s.entry_vehicle_type,
            exit_vehicle_type=s.exit_vehicle_type,
            ai_color_match=s.ai_color_match,
            gate_decision=s.gate_decision,
            decision_reason=s.decision_reason,
            auth_method=s.auth_method,
        )
        for s in sessions
    ]

    # Build snapshots directly from already-fetched sessions to avoid duplicate query.
    snapshots: list[SnapshotItemOut] = []
    for s in sessions:
        entry_item = _session_entry_snapshot_item(s)
        if entry_item:
            snapshots.append(entry_item)
        exit_item = _session_exit_snapshot_item(s)
        if exit_item:
            snapshots.append(exit_item)
    snapshots.sort(key=lambda x: x.timestamp, reverse=True)
    snapshots = snapshots[:safe_limit]

    occupied = db.scalar(
        select(func.count(ParkingSession.id)).where(
            ParkingSession.lot_id == lot_id, ParkingSession.exit_time.is_(None)
        )
    ) or 0

    rejected_rows = db.scalars(
        select(RfidEvent)
        .where(RfidEvent.lot_id == lot_id, RfidEvent.result_status.in_(REJECTED_RFID_STATUSES))
        .order_by(RfidEvent.received_at.desc())
        .limit(20)
    ).all()
    rejected_events = [_rejected_event_out(e) for e in rejected_rows]

    return ParkingLotOverviewOut(
        lot=lot_to_out(lot, int(occupied)),
        sessions=mapped_sessions,
        snapshots=snapshots,
        rejected_events=rejected_events,
    )


def _rejected_event_out(e: RfidEvent) -> RejectedRfidEventOut:
    return RejectedRfidEventOut(
        card_id=e.card_id,
        direction=e.direction,
        result_status=e.result_status,
        received_at=e.received_at,
    )


def _get_lot_capture_reset_cutoff(db: Session, lot_id: int) -> datetime | None:
    from app.modules.parking_slots.service import runtime_store

    loaded, cached = runtime_store.get_capture_reset_state(lot_id)
    if loaded:
        return cached

    cutoff: datetime | None = None
    logs = db.scalars(
        select(AuditLog)
        .where(AuditLog.event_type == LogType.REMOTE_GATE.value)
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .limit(50)
    ).all()
    for log_row in logs:
        if not log_row.details_json:
            continue
        try:
            details = json.loads(log_row.details_json)
        except Exception:
            continue
        if isinstance(details, dict) and details.get("lot_id") == lot_id and details.get("mode") in ("active", "wipe_all"):
            raw_ts = details.get("reset_at")
            if isinstance(raw_ts, str):
                try:
                    cutoff = datetime.fromisoformat(raw_ts)
                except ValueError:
                    cutoff = log_row.created_at
            else:
                cutoff = log_row.created_at
            break

    runtime_store.set_capture_reset_at(lot_id, cutoff)
    return cutoff


def get_lot_capture_status(db: Session, lot_id: int) -> LotCaptureStatusOut | None:
    """Phiên bản NHẸ của overview - CHỈ phục vụ 2 ô capture + chip trạng thái RFID ở
    trang "Chi tiết bãi xe", để FE poll nhanh hơn (gần realtime) mà không phải tính lại
    occupancy/danh sách session/log - những phần này vẫn giữ nhịp poll chậm hơn qua
    `/overview` như cũ. 4 query LIMIT 1 riêng biệt, rẻ hơn nhiều so với kéo cả 100 session
    + 20 rfid_event rồi lọc ở FE (cách cũ)."""
    lot = get_parking_lot(db, lot_id)
    if not lot:
        return None

    cutoff = _get_lot_capture_reset_cutoff(db, lot_id)

    in_conds = [
        ParkingSession.lot_id == lot_id,
        or_(ParkingSession.gate_decision.is_(None), ParkingSession.gate_decision != "reset_cleared"),
    ]
    out_conds = [
        ParkingSession.lot_id == lot_id,
        or_(
            ParkingSession.exit_time.isnot(None),
            ParkingSession.exit_snapshot_path.isnot(None),
            ParkingSession.gate_decision.in_(("soc_pending", "soc_rejected")),
        ),
        or_(ParkingSession.gate_decision.is_(None), ParkingSession.gate_decision != "reset_cleared"),
    ]
    rej_in_conds = [
        RfidEvent.lot_id == lot_id,
        RfidEvent.direction == "in",
        RfidEvent.result_status.in_(REJECTED_RFID_STATUSES),
    ]
    rej_out_conds = [
        RfidEvent.lot_id == lot_id,
        RfidEvent.direction == "out",
        RfidEvent.result_status.in_(REJECTED_RFID_STATUSES),
    ]
    if cutoff is not None:
        in_conds.append(ParkingSession.entry_time >= cutoff)
        out_conds.append(func.coalesce(ParkingSession.exit_time, ParkingSession.entry_time) >= cutoff)
        rej_in_conds.append(RfidEvent.received_at >= cutoff)
        rej_out_conds.append(RfidEvent.received_at >= cutoff)

    latest_in_session = db.scalar(
        select(ParkingSession)
        .where(*in_conds)
        .order_by(ParkingSession.entry_time.desc())
        .limit(1)
    )
    latest_out_session = db.scalar(
        select(ParkingSession)
        .where(*out_conds)
        .order_by(func.coalesce(ParkingSession.exit_time, ParkingSession.entry_time).desc(), ParkingSession.id.desc())
        .limit(1)
    )

    rejected_in = db.scalar(
        select(RfidEvent)
        .where(*rej_in_conds)
        .order_by(RfidEvent.received_at.desc())
        .limit(1)
    )
    rejected_out = db.scalar(
        select(RfidEvent)
        .where(*rej_out_conds)
        .order_by(RfidEvent.received_at.desc())
        .limit(1)
    )

    return LotCaptureStatusOut(
        latest_in=_session_entry_snapshot_item(latest_in_session, require_image=False) if latest_in_session else None,
        latest_out=_session_exit_snapshot_item(latest_out_session, require_image=False) if latest_out_session else None,
        # Ảnh vào của ĐÚNG phiên vừa ra - lấy từ CÙNG 1 row `latest_out_session`, không
        # phải query riêng (session ra nào cũng có sẵn field entry_snapshot_path của
        # chính nó).
        paired_in_for_out=_session_entry_snapshot_item(latest_out_session, require_image=False) if latest_out_session else None,
        rejected_in=_rejected_event_out(rejected_in) if rejected_in else None,
        rejected_out=_rejected_event_out(rejected_out) if rejected_out else None,
    )


def trigger_remote_gate(
    db: Session,
    lot_id: int,
    payload: RemoteGateIn,
    operator: str,
    rfid_reader_manager: "RfidReaderManager | None" = None,
) -> RemoteGateOut | None:
    lot = get_parking_lot(db, lot_id)
    if not lot:
        return None
    sent = (
        rfid_reader_manager.send_gate_command(lot.id, payload.direction, payload.action)
        if rfid_reader_manager is not None
        else False
    )
    dir_label = "Entry Gate" if payload.direction == "in" else "Exit Gate"
    act_label = "OPEN" if payload.action == "open" else "HOLD"
    suffix = " (Serial command sent)" if sent else " (Simulation / Serial disconnected)"
    msg = f"[{operator}] {act_label} {dir_label} on {lot.name}{suffix}"
    record_audit_log(
        db,
        event_type=LogType.REMOTE_GATE.value,
        actor=operator,
        message=msg,
        details={
            "lot_id": lot.id,
            "lot_name": lot.name,
            "direction": payload.direction,
            "action": payload.action,
            "hardware_sent": sent,
            "note": payload.note,
        },
        commit=True,
    )
    return RemoteGateOut(
        ok=True,
        lot_id=lot.id,
        direction=payload.direction,
        action=payload.action,
        hardware_sent=sent,
        message=msg,
    )


def _decode_anpr_frame(
    camera_manager: "CameraStreamManager | None",
    camera_id: int | None,
    image_bytes: bytes | None,
    plate_override: str | None,
):
    import cv2
    import numpy as np

    frame_bgr = None
    ai_plate: str | None = None
    ai_conf: float | None = None
    ai_box: tuple[int, int, int, int] | None = None

    if image_bytes:
        arr = np.frombuffer(image_bytes, dtype=np.uint8)
        frame_bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if frame_bgr is None:
            raise HTTPException(status_code=400, detail="Unable to decode uploaded image")
        if camera_manager is not None:
            detections = camera_manager.detect_on_image(frame_bgr)
            if detections:
                best = max(detections, key=lambda d: d.confidence or 0.0)
                ai_plate = normalize_plate(best.plate) or None
                ai_conf = best.confidence
                ai_box = best.box
    else:
        if not camera_id or camera_manager is None:
            raise HTTPException(status_code=400, detail="Parking lot has no camera assigned for this gate")
        frame_ok, detections, frame_bgr = camera_manager.test_camera_ai(camera_id)
        if not frame_ok or frame_bgr is None:
            raise HTTPException(status_code=400, detail="Camera feed frame not ready yet")
        if detections:
            best = max(detections, key=lambda d: d.confidence or 0.0)
            ai_plate = normalize_plate(best.plate) or None
            ai_conf = best.confidence
            ai_box = best.box

    if plate_override:
        manual_plate = normalize_plate(plate_override)
        if manual_plate:
            ai_plate = manual_plate

    color: str | None = None
    vtype: str | None = None
    if frame_bgr is not None:
        c_res = detect_vehicle_color(frame_bgr, plate_box=ai_box)
        if c_res.primary_color and c_res.primary_color != "Không xác định":
            color = c_res.primary_color
        if c_res.vehicle_type and c_res.vehicle_type != "Không xác định":
            vtype = c_res.vehicle_type

    return frame_bgr, ai_plate, ai_conf, (ai_box if ai_plate else None), color, vtype


def _find_active_session_for_anpr(
    db: Session,
    lot_id: int,
    ai_plate: str | None,
    session_id: int | None = None,
) -> ParkingSession | None:
    if session_id is not None:
        s = db.get(ParkingSession, session_id)
        if s and s.exit_time is None and (s.lot_id is None or s.lot_id == lot_id):
            return s
        return None
    if not ai_plate:
        return None
    candidates = db.scalars(
        select(ParkingSession)
        .where(ParkingSession.lot_id == lot_id, ParkingSession.exit_time.is_(None))
        .order_by(ParkingSession.entry_time.desc())
        .limit(200)
    ).all()
    best_session: ParkingSession | None = None
    best_score = 0.0
    for s in candidates:
        if s.plate == NO_PLATE_SENTINEL:
            continue
        is_match, score, _mode = plate_similarity(s.plate, ai_plate)
        if is_match and score > best_score:
            best_score = score
            best_session = s
    return best_session


def run_anpr_gate(
    db: Session,
    lot_id: int,
    direction: str,
    camera_manager: "CameraStreamManager | None",
    rfid_reader_manager: "RfidReaderManager | None",
    image_bytes: bytes | None = None,
    plate_override: str | None = None,
    session_id: int | None = None,
) -> AnprGateOut | None:
    lot = get_parking_lot(db, lot_id)
    if not lot:
        return None

    from app.modules.rfid.service import _capture_snapshot
    from app.modules.sessions.service import compute_duration_minutes, compute_fee

    camera_id = lot.entry_camera_id if direction == "in" else lot.exit_camera_id
    frame_bgr, ai_plate, ai_conf, ai_box, detected_color, detected_type = _decode_anpr_frame(
        camera_manager, camera_id, image_bytes, plate_override,
    )
    occurred_at = datetime.utcnow()

    if direction == "in":
        if ai_plate:
            existing = _find_active_session_for_anpr(db, lot.id, ai_plate)
            if existing:
                return AnprGateOut(
                    ok=False,
                    status="already_in",
                    gate_decision="soc_rejected",
                    decision_reason=f"Plate {ai_plate} already has active session #{existing.id} in this lot",
                    session_id=existing.id,
                    plate=ai_plate,
                    vehicle_type=detected_type,
                    vehicle_color=detected_color,
                    hardware_sent=False,
                )

        virtual_card = f"ANPR-{occurred_at.strftime('%y%m%d%H%M%S%f')[:16]}"
        snap_path = _capture_snapshot(
            camera_manager=camera_manager,
            camera_id=camera_id,
            direction="in",
            card_id=virtual_card,
            plate=ai_plate or NO_PLATE_SENTINEL,
            occurred_at=occurred_at,
            ai_frame_bgr=frame_bgr,
            plate_box=ai_box,
            color_name=detected_color,
        )
        reason = f"ANPR entry ({ai_plate or 'plate unreadable'}) · Barrier opened"
        session = ParkingSession(
            plate=ai_plate or NO_PLATE_SENTINEL,
            rfid_card=virtual_card,
            entry_time=occurred_at,
            status="in",
            lot_id=lot.id,
            entry_camera_id=camera_id,
            entry_snapshot_path=snap_path,
            entry_vehicle_color=detected_color,
            entry_vehicle_type=detected_type,
            gate_decision="auto_open",
            decision_reason=reason,
            auth_method="anpr",
        )
        db.add(session)
        if ai_plate and camera_id:
            db.add(
                PlateRead(
                    camera_id=camera_id,
                    plate=ai_plate,
                    confidence=ai_conf,
                    vehicle_color=detected_color,
                    vehicle_type=detected_type,
                    seen_at=occurred_at,
                    linked=True,
                )
            )
        db.commit()
        db.refresh(session)

        hw_sent = (
            rfid_reader_manager.send_gate_command(lot.id, "in", "open")
            if (lot.auto_gate_enabled and rfid_reader_manager is not None)
            else False
        )
        return AnprGateOut(
            ok=True,
            status="checked_in",
            gate_decision="auto_open",
            decision_reason=reason,
            session_id=session.id,
            plate=ai_plate,
            vehicle_type=detected_type,
            vehicle_color=detected_color,
            hardware_sent=hw_sent,
        )

    matched = _find_active_session_for_anpr(db, lot.id, ai_plate, session_id=session_id)
    if not matched:
        return AnprGateOut(
            ok=False,
            status="not_found",
            gate_decision="soc_pending",
            decision_reason=(
                f"No active vehicle matching {ai_plate or '(unreadable)'} — "
                "Scan RFID card or select session in Review Queue"
            ),
            plate=ai_plate,
            vehicle_type=detected_type,
            vehicle_color=detected_color,
            hardware_sent=False,
        )

    use_appearance = bool(get_settings().anpr_use_appearance_compare)
    color_match: bool | None = None
    color_reason: str | None = None
    if use_appearance and matched.entry_vehicle_color and detected_color:
        color_match, color_reason = compare_vehicle_colors(matched.entry_vehicle_color, detected_color)

    gate_decision, decision_reason, effective_match = evaluate_exit_comparison(
        known_plate=matched.plate,
        ai_exit_plate=ai_plate,
        entry_type=matched.entry_vehicle_type if use_appearance else None,
        exit_type=detected_type if use_appearance else None,
        ai_color_match=color_match if use_appearance else None,
        color_reason=color_reason if use_appearance else None,
        no_plate_sentinel=NO_PLATE_SENTINEL,
    )

    resolved_plate = matched.plate
    if matched.plate == NO_PLATE_SENTINEL and ai_plate:
        resolved_plate = ai_plate

    snap_path = _capture_snapshot(
        camera_manager=camera_manager,
        camera_id=camera_id,
        direction="out",
        card_id=matched.rfid_card,
        plate=ai_plate or resolved_plate,
        occurred_at=occurred_at,
        ai_frame_bgr=frame_bgr,
        plate_box=ai_box,
        color_name=detected_color if use_appearance else None,
    )
    duration = compute_duration_minutes(matched.entry_time, occurred_at)
    fee = lot.fee if lot is not None else compute_fee(matched.entry_time, occurred_at)

    if gate_decision == "auto_open":
        matched.exit_time = occurred_at
        matched.status = "out"
        matched.duration_minutes = duration
        matched.fee = fee
    if camera_id:
        matched.exit_camera_id = camera_id
    if snap_path:
        matched.exit_snapshot_path = snap_path
    matched.ai_exit_plate = ai_plate
    matched.ai_plate_match = effective_match
    matched.exit_vehicle_color = detected_color if use_appearance else None
    matched.exit_vehicle_type = detected_type if use_appearance else None
    matched.ai_color_match = color_match
    matched.gate_decision = gate_decision
    matched.decision_reason = decision_reason
    if resolved_plate != matched.plate:
        matched.plate = resolved_plate

    db.add(matched)
    db.commit()
    db.refresh(matched)

    hw_sent = (
        rfid_reader_manager.send_gate_command(lot.id, "out", "open")
        if (lot.auto_gate_enabled and gate_decision == "auto_open" and rfid_reader_manager is not None)
        else False
    )
    return AnprGateOut(
        ok=gate_decision == "auto_open",
        status="checked_out" if gate_decision == "auto_open" else "soc_pending",
        gate_decision=gate_decision,
        decision_reason=decision_reason,
        session_id=matched.id,
        plate=ai_plate,
        matched_plate=_map_plate(matched.plate),
        vehicle_type=detected_type,
        vehicle_color=detected_color,
        hardware_sent=hw_sent,
        fee=fee,
        currency=get_settings().parking_currency,
    )


def reset_parking_lot_state(
    db: Session,
    lot_id: int,
    mode: str,
    operator: str,
    rfid_reader_manager: "RfidReaderManager | None" = None,
) -> ParkingLotResetOut | None:
    lot = get_parking_lot(db, lot_id)
    if not lot:
        return None

    from app.modules.parking_slots.service import (
        ensure_default_slots_for_lot,
        push_pc_sync_to_hardware,
        runtime_store,
    )

    now_utc = datetime.utcnow()
    closed_sessions = 0
    cleared_pending = 0
    cleared_orphans = 0
    deleted_sessions = 0
    deleted_events = 0

    orphan_active_res = db.execute(
        update(ParkingSession)
        .where(
            ParkingSession.lot_id.is_(None),
            or_(ParkingSession.exit_time.is_(None), ParkingSession.gate_decision == "soc_pending"),
        )
        .values(
            status="out",
            exit_time=now_utc,
            fee=0,
            gate_decision="reset_cleared",
            decision_reason="Đã xóa phiên treo từ bãi cũ",
        )
    )
    cleared_orphans = int(orphan_active_res.rowcount or 0)

    if mode == "wipe_all":
        cam_ids = [c for c in (lot.entry_camera_id, lot.exit_camera_id, lot.slot_camera_id) if c is not None]
        del_sess_res = db.execute(
            delete(ParkingSession).where(or_(ParkingSession.lot_id == lot_id, ParkingSession.lot_id.is_(None)))
        )
        del_evt_res = db.execute(
            delete(RfidEvent).where(or_(RfidEvent.lot_id == lot_id, RfidEvent.lot_id.is_(None)))
        )
        if cam_ids:
            db.execute(delete(PlateRead).where(PlateRead.camera_id.in_(cam_ids)))
        deleted_sessions = int(del_sess_res.rowcount or 0)
        deleted_events = int(del_evt_res.rowcount or 0)
    else:
        closed_res = db.execute(
            update(ParkingSession)
            .where(ParkingSession.lot_id == lot_id, ParkingSession.exit_time.is_(None))
            .values(
                status="out",
                exit_time=now_utc,
                fee=0,
                gate_decision="reset_cleared",
                decision_reason="Reset trạng thái bãi xe",
            )
        )
        closed_sessions = int(closed_res.rowcount or 0)
        pending_res = db.execute(
            update(ParkingSession)
            .where(ParkingSession.lot_id == lot_id, ParkingSession.gate_decision == "soc_pending")
            .values(
                gate_decision="reset_cleared",
                decision_reason="Đã reset hàng đợi cảnh báo SOC",
            )
        )
        cleared_pending = int(pending_res.rowcount or 0)

    lot.moto_occupied = 0
    db.add(lot)

    slots = ensure_default_slots_for_lot(db, lot_id)
    for slot in slots:
        slot.occupied = False
        slot.fault = False
        slot.pending_state = None
        slot.pending_hits = 0
        db.add(slot)

    db.commit()

    runtime_store.clear_lot_state(lot_id, reset_at=now_utc)
    if rfid_reader_manager is not None:
        push_pc_sync_to_hardware(db, lot_id, rfid_reader_manager, force=True)
    try:
        from app.services.coreiot_gateway import notify_coreiot_telemetry_dirty
        notify_coreiot_telemetry_dirty(clear_soc=True)
    except Exception:
        pass

    msg = (
        f"Reset full demo data on {lot.name}: deleted {deleted_sessions} sessions, {deleted_events} events"
        if mode == "wipe_all"
        else f"Reset active state on {lot.name}: closed {closed_sessions} stuck sessions, cleared {cleared_pending + cleared_orphans} alerts"
    )
    record_audit_log(
        db,
        event_type=LogType.REMOTE_GATE.value,
        actor=operator,
        message=f"[{operator}] {msg}",
        details={
            "lot_id": lot_id,
            "mode": mode,
            "reset_at": now_utc.isoformat(),
            "closed_sessions": closed_sessions,
            "deleted_sessions": deleted_sessions,
        },
        commit=True,
    )
    return ParkingLotResetOut(
        ok=True,
        lot_id=lot_id,
        mode=mode,
        closed_sessions=closed_sessions,
        cleared_pending=cleared_pending,
        cleared_orphans=cleared_orphans,
        deleted_sessions=deleted_sessions,
        deleted_events=deleted_events,
        message=msg,
    )
