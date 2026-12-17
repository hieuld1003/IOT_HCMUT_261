from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from fastapi import HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.modules.cameras.model import Camera
from app.modules.logs.model import LogType
from app.modules.logs.service import record_audit_log
from app.modules.parking_lots.model import ParkingLot
from app.modules.parking_lots.service import resolve_snapshot_path_to_url
from app.modules.sessions.model import ParkingSession
from app.modules.sessions.schema import ParkingSessionOut, SocActionIn, SocActionOut, SocQueueOut
from app.services.gate_decision import clean_plate, plate_similarity

if TYPE_CHECKING:
    from app.services.rfid_usb_reader import RfidReaderManager

settings = get_settings()
NO_PLATE_SENTINEL = "__NONE__"


def compute_duration_minutes(entry_time: datetime, end_time: datetime | None) -> int:
    end = end_time or datetime.utcnow()
    delta = (end - entry_time).total_seconds() / 60.0
    return max(0, int(round(delta)))


def compute_fee(entry_time: datetime, end_time: datetime | None) -> int:
    """Phí = base + số block (sau khi trừ phút miễn phí) * giá mỗi block."""
    minutes = compute_duration_minutes(entry_time, end_time)
    billable = max(0, minutes - settings.parking_free_minutes)
    if billable <= 0:
        return settings.parking_fee_base
    block = max(1, settings.parking_fee_block_minutes)
    blocks = math.ceil(billable / block)
    return settings.parking_fee_base + blocks * settings.parking_fee_per_block


def _to_out(
    s: ParkingSession,
    lot_fee: int | None = None,
    lot_name: str | None = None,
    camera_names: dict[int, str] | None = None,
) -> ParkingSessionOut:
    if s.exit_time is not None and s.fee is not None:
        fee = s.fee
        duration = s.duration_minutes if s.duration_minutes is not None else compute_duration_minutes(s.entry_time, s.exit_time)
    else:
        duration = compute_duration_minutes(s.entry_time, s.exit_time)
        fee = lot_fee if lot_fee is not None else compute_fee(s.entry_time, s.exit_time)
    cam_map = camera_names or {}
    return ParkingSessionOut(
        id=s.id,
        plate=None if s.plate == NO_PLATE_SENTINEL else s.plate,
        rfid_card=s.rfid_card,
        entry_time=s.entry_time,
        exit_time=s.exit_time,
        status=s.status,
        lot_id=s.lot_id,
        lot_name=lot_name,
        entry_camera_id=s.entry_camera_id,
        exit_camera_id=s.exit_camera_id,
        entry_camera_name=cam_map.get(s.entry_camera_id) if s.entry_camera_id else None,
        exit_camera_name=cam_map.get(s.exit_camera_id) if s.exit_camera_id else None,
        entry_snapshot_path=s.entry_snapshot_path,
        exit_snapshot_path=s.exit_snapshot_path,
        entry_snapshot_url=resolve_snapshot_path_to_url(s.entry_snapshot_path) if s.entry_snapshot_path else None,
        exit_snapshot_url=resolve_snapshot_path_to_url(s.exit_snapshot_path) if s.exit_snapshot_path else None,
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
        assigned_slot=s.assigned_slot,
        soc_resolved_at=s.soc_resolved_at,
        soc_resolved_by=s.soc_resolved_by,
        soc_note=s.soc_note,
        duration_minutes=duration,
        fee=fee,
        currency=settings.parking_currency,
    )


def _fetch_camera_names(db: Session, sessions: list[ParkingSession]) -> dict[int, str]:
    cam_ids = {cid for s in sessions for cid in (s.entry_camera_id, s.exit_camera_id) if cid is not None}
    if not cam_ids:
        return {}
    rows = db.execute(select(Camera.id, Camera.name).where(Camera.id.in_(cam_ids))).all()
    return {cid: name for cid, name in rows}


def _parse_local_date(val: str) -> datetime:
    try:
        return datetime.strptime(val.strip()[:10], "%Y-%m-%d")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid date format, expected YYYY-MM-DD") from exc


def _fetch_lot_meta(db: Session, sessions: list[ParkingSession]) -> dict[int, tuple[int, str]]:
    lot_ids = {s.lot_id for s in sessions if s.lot_id is not None}
    if not lot_ids:
        return {}
    rows = db.execute(select(ParkingLot.id, ParkingLot.fee, ParkingLot.name).where(ParkingLot.id.in_(lot_ids))).all()
    return {lot_id: (fee, name) for lot_id, fee, name in rows}


def _session_search_score(s: ParkingSession, q_raw: str, q_clean: str) -> float:
    """Chấm điểm mức độ khớp truy xuất xe (biển số / mờ OCR / RFID / màu / loại xe)."""
    plate_raw = "" if s.plate == NO_PLATE_SENTINEL else (s.plate or "")
    plate_clean = clean_plate(plate_raw)
    exit_clean = clean_plate(s.ai_exit_plate)

    if q_clean:
        if q_clean == plate_clean or q_clean == exit_clean:
            return 3.0
        if q_clean in plate_clean or q_clean in exit_clean:
            return 2.2
        if len(q_clean) >= 4:
            for cand in (plate_raw, s.ai_exit_plate):
                is_match, sim, _mode = plate_similarity(q_raw, cand)
                if is_match or sim >= 0.65:
                    return 1.2 + sim

    q_lower = q_raw.strip().lower()
    if q_lower:
        haystack = " ".join(
            part
            for part in (
                s.rfid_card,
                s.entry_vehicle_color,
                s.exit_vehicle_color,
                s.entry_vehicle_type,
                s.exit_vehicle_type,
                plate_raw,
                s.ai_exit_plate,
            )
            if part
        ).lower()
        if q_lower in haystack:
            return 1.5
    return 0.0


def list_sessions(
    db: Session,
    active_only: bool = False,
    limit: int = 100,
    lot_id: int | None = None,
    vehicle_type: str | None = None,
    vehicle_color: str | None = None,
    gate_decision: str | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
    tz_offset: int | None = None,
    q: str | None = None,
) -> list[ParkingSessionOut]:
    safe_limit = max(1, min(limit, 500))
    offset_minutes = tz_offset if tz_offset is not None else settings.app_timezone_offset_minutes
    offset_minutes = max(-720, min(840, int(offset_minutes)))
    offset_delta = timedelta(minutes=offset_minutes)

    stmt = select(ParkingSession)

    if active_only:
        stmt = stmt.where(ParkingSession.exit_time.is_(None))
    if lot_id is not None:
        stmt = stmt.where(ParkingSession.lot_id == lot_id)
    if vehicle_type:
        vt = vehicle_type.strip()
        if vt:
            stmt = stmt.where(
                or_(
                    ParkingSession.entry_vehicle_type == vt,
                    ParkingSession.exit_vehicle_type == vt,
                )
            )
    if vehicle_color:
        vc = vehicle_color.strip()
        if vc:
            pattern = f"%{vc}%"
            stmt = stmt.where(
                or_(
                    ParkingSession.entry_vehicle_color.ilike(pattern),
                    ParkingSession.exit_vehicle_color.ilike(pattern),
                )
            )
    if gate_decision:
        gd = gate_decision.strip()
        if gd:
            stmt = stmt.where(ParkingSession.gate_decision == gd)
    if from_date and from_date.strip():
        start_utc = _parse_local_date(from_date) - offset_delta
        stmt = stmt.where(ParkingSession.entry_time >= start_utc)
    if to_date and to_date.strip():
        end_utc = _parse_local_date(to_date) + timedelta(days=1) - offset_delta
        stmt = stmt.where(ParkingSession.entry_time < end_utc)

    q_trimmed = (q or "").strip()
    if q_trimmed:
        like_pat = f"%{q_trimmed}%"
        sql_matches = db.scalars(
            stmt.where(
                or_(
                    ParkingSession.plate.ilike(like_pat),
                    ParkingSession.ai_exit_plate.ilike(like_pat),
                    ParkingSession.rfid_card.ilike(like_pat),
                    ParkingSession.entry_vehicle_color.ilike(like_pat),
                    ParkingSession.exit_vehicle_color.ilike(like_pat),
                    ParkingSession.entry_vehicle_type.ilike(like_pat),
                    ParkingSession.exit_vehicle_type.ilike(like_pat),
                )
            )
            .order_by(ParkingSession.entry_time.desc())
            .limit(500)
        ).all()
        recent_for_fuzzy = db.scalars(
            stmt.order_by(ParkingSession.entry_time.desc()).limit(max(safe_limit * 5, 500))
        ).all()
        seen_ids: set[int] = set()
        merged: list[ParkingSession] = []
        for s in (*sql_matches, *recent_for_fuzzy):
            if s.id not in seen_ids:
                seen_ids.add(s.id)
                merged.append(s)

        q_clean = clean_plate(q_trimmed)
        scored: list[tuple[float, datetime, ParkingSession]] = []
        for s in merged:
            score = _session_search_score(s, q_trimmed, q_clean)
            if score > 0.0:
                scored.append((score, s.entry_time, s))
        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        sessions = [item[2] for item in scored[:safe_limit]]
    else:
        sessions = db.scalars(stmt.order_by(ParkingSession.entry_time.desc()).limit(safe_limit)).all()

    lot_meta = _fetch_lot_meta(db, sessions)
    cam_names = _fetch_camera_names(db, sessions)
    return [
        _to_out(
            s,
            lot_fee=lot_meta[s.lot_id][0] if s.lot_id in lot_meta else None,
            lot_name=lot_meta[s.lot_id][1] if s.lot_id in lot_meta else None,
            camera_names=cam_names,
        )
        for s in sessions
    ]


def get_soc_exceptions(
    db: Session,
    lot_id: int | None = None,
    status_filter: str = "pending",
    limit: int = 100,
) -> SocQueueOut:
    """Trả hàng đợi ngoại lệ Cloud SOC đa bãi (pending / resolved / all)."""
    safe_limit = max(1, min(limit, 300))

    pending_stmt = select(func.count(ParkingSession.id)).where(ParkingSession.gate_decision == "soc_pending")
    if lot_id is not None:
        pending_stmt = pending_stmt.where(ParkingSession.lot_id == lot_id)
    pending_count = int(db.scalar(pending_stmt) or 0)

    stmt = select(ParkingSession)
    if lot_id is not None:
        stmt = stmt.where(ParkingSession.lot_id == lot_id)

    if status_filter == "resolved":
        stmt = stmt.where(ParkingSession.gate_decision.in_(("soc_approved", "soc_rejected")))
    elif status_filter == "all":
        stmt = stmt.where(ParkingSession.gate_decision.in_(("soc_pending", "soc_approved", "soc_rejected")))
    else:
        stmt = stmt.where(ParkingSession.gate_decision == "soc_pending")

    stmt = stmt.order_by(func.coalesce(ParkingSession.exit_time, ParkingSession.entry_time).desc()).limit(safe_limit)
    rows = db.scalars(stmt).all()
    lot_meta = _fetch_lot_meta(db, rows)
    cam_names = _fetch_camera_names(db, rows)
    items = [
        _to_out(
            s,
            lot_fee=lot_meta[s.lot_id][0] if s.lot_id in lot_meta else None,
            lot_name=lot_meta[s.lot_id][1] if s.lot_id in lot_meta else None,
            camera_names=cam_names,
        )
        for s in rows
    ]
    return SocQueueOut(pending_count=pending_count, items=items)


def resolve_soc_exception(
    db: Session,
    session_id: int,
    payload: SocActionIn,
    operator: str,
    rfid_reader_manager: "RfidReaderManager | None" = None,
) -> SocActionOut | None:
    session = db.get(ParkingSession, session_id)
    if not session:
        return None

    if payload.action == "approve_open" and session.gate_decision == "soc_approved" and session.status == "out":
        raise HTTPException(status_code=409, detail="Session has already been approved and released")
    if payload.action == "reject_hold" and session.gate_decision == "soc_rejected" and session.status == "held":
        raise HTTPException(status_code=409, detail="Session is already marked held")

    lot = db.get(ParkingLot, session.lot_id) if session.lot_id else None
    note = (payload.note or "").strip() or None
    now = datetime.utcnow()
    previous_plate = None if session.plate == NO_PLATE_SENTINEL else session.plate
    corrected_plate_clean = clean_plate(payload.corrected_plate)
    plate_corrected = bool(corrected_plate_clean) and corrected_plate_clean != (previous_plate or "")

    if plate_corrected:
        session.plate = corrected_plate_clean

    session.soc_resolved_at = now
    session.soc_resolved_by = operator
    session.soc_note = note
    plate_change_suffix = (
        f" [plate: {previous_plate or 'NONE'}->{corrected_plate_clean}]" if plate_corrected else ""
    )

    if payload.action == "approve_open":
        session.gate_decision = "soc_approved"
        if plate_corrected:
            session.ai_plate_match = True
        if session.exit_time is None:
            session.exit_time = now
        session.status = "out"
        if session.duration_minutes is None:
            session.duration_minutes = compute_duration_minutes(session.entry_time, session.exit_time)
        if session.fee is None:
            session.fee = lot.fee if lot is not None else compute_fee(session.entry_time, session.exit_time)
        session.decision_reason = (
            f"Cloud SOC ({operator}) approved gate open{plate_change_suffix}"
            + (f": {note}" if note else "")
        )
        cmd_action = "open"
        msg = "Approved exception and sent remote exit barrier open command"
    else:
        session.gate_decision = "soc_rejected"
        session.status = "held"
        session.decision_reason = (
            f"Held by operator ({operator}){plate_change_suffix}"
            + (f": {note}" if note else "")
        )
        cmd_action = "hold"
        msg = "Vehicle held at lane for security inspection"

    plate_display = None if session.plate == NO_PLATE_SENTINEL else session.plate
    record_audit_log(
        db,
        event_type=LogType.SOC_ACTION.value,
        actor=operator,
        message=f"SOC ACTION: [{operator}] {payload.action} session #{session.id} ({plate_display or session.rfid_card})",
        details={
            "session_id": session.id,
            "action": payload.action,
            "plate": plate_display,
            "previous_plate": previous_plate,
            "corrected_plate": corrected_plate_clean if plate_corrected else None,
            "rfid_card": session.rfid_card,
            "lot_id": session.lot_id,
            "note": note,
        },
    )
    db.add(session)
    db.commit()
    db.refresh(session)

    gate_sent = (
        rfid_reader_manager.send_gate_command(session.lot_id, "out", cmd_action)
        if rfid_reader_manager is not None
        else False
    )
    try:
        from app.services.coreiot_gateway import notify_coreiot_telemetry_dirty
        notify_coreiot_telemetry_dirty(clear_soc=True)
    except Exception:
        pass
    cam_names = _fetch_camera_names(db, [session])

    return SocActionOut(
        ok=True,
        session=_to_out(
            session,
            lot_fee=lot.fee if lot else None,
            lot_name=lot.name if lot else None,
            camera_names=cam_names,
        ),
        gate_command_sent=gate_sent,
        message=msg,
    )
