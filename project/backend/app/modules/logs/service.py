from __future__ import annotations

import json
from datetime import datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.modules.auth.security import create_snapshot_token
from app.modules.logs.model import AuditLog, LogEntry, LogType
from app.modules.plates.model import PlateRead
from app.modules.rfid.model import RfidEvent
from app.modules.sessions.model import ParkingSession

NO_PLATE_SENTINEL = "__NONE__"


def _clean_plate(plate: str | None) -> str | None:
    if not plate or plate == NO_PLATE_SENTINEL:
        return None
    return plate


def record_audit_log(
    db: Session,
    *,
    event_type: str,
    actor: str,
    message: str,
    details: dict | None = None,
    commit: bool = False,
) -> AuditLog:
    row = AuditLog(
        event_type=event_type,
        actor=(actor or "system")[:64],
        message=message[:255],
        details_json=json.dumps(details, ensure_ascii=False) if details else None,
    )
    db.add(row)
    if commit:
        db.commit()
    return row


def _to_snapshot_url(path: str | None) -> str | None:
    if not path:
        return None
    parts = path.replace("\\", "/").split("/")
    if len(parts) < 2:
        return None
    folder = parts[-2]
    filename = parts[-1]
    # Token khoá cứng vào đúng path này - xem parking_lots/service.py:resolve_snapshot_path_to_url.
    token = create_snapshot_token(f"{folder}/{filename}", get_settings().snapshot_token_ttl_seconds)
    return f"/api/v1/snapshots/files/{folder}/{filename}?token={token}"


def get_recent_logs(
    db: Session,
    limit: int = 100,
    hours: int = 24,
    log_type: str | None = None,
    q: str | None = None,
) -> list[LogEntry]:
    since = datetime.utcnow() - timedelta(hours=hours)
    logs: list[LogEntry] = []
    wanted_type = (log_type or "").strip().lower() or None

    if wanted_type in (None, LogType.RFID_IN.value, LogType.RFID_OUT.value):
        rfid_stmt = select(RfidEvent).where(RfidEvent.received_at >= since)
        if wanted_type == LogType.RFID_IN.value:
            rfid_stmt = rfid_stmt.where(RfidEvent.direction == "in")
        elif wanted_type == LogType.RFID_OUT.value:
            rfid_stmt = rfid_stmt.where(RfidEvent.direction == "out")
        rfid_events = db.scalars(rfid_stmt.order_by(RfidEvent.received_at.desc()).limit(limit)).all()

        for evt in rfid_events:
            evt_type = LogType.RFID_IN if evt.direction == "in" else LogType.RFID_OUT
            logs.append(
                LogEntry(
                    timestamp=evt.received_at,
                    log_type=evt_type,
                    message=f"RFID {evt.direction.upper()}: card={evt.card_id}, source={evt.source}, result={evt.result_status}",
                    details={
                        "card_id": evt.card_id,
                        "direction": evt.direction,
                        "source": evt.source,
                        "result_status": evt.result_status,
                        "lot_id": evt.lot_id,
                    },
                )
            )

    if wanted_type in (None, LogType.PLATE_READ.value):
        plate_reads = db.scalars(
            select(PlateRead).where(PlateRead.seen_at >= since).order_by(PlateRead.seen_at.desc()).limit(limit)
        ).all()

        for pr in plate_reads:
            conf_text = f"{pr.confidence:.2f}" if pr.confidence is not None else "N/A"
            plate_val = _clean_plate(pr.plate)
            logs.append(
                LogEntry(
                    timestamp=pr.seen_at,
                    log_type=LogType.PLATE_READ,
                    message=f"Plate: {plate_val or '-'} (conf={conf_text}) camera_id={pr.camera_id}",
                    details={"plate": plate_val, "confidence": pr.confidence, "camera_id": pr.camera_id, "linked": pr.linked},
                )
            )

    if wanted_type in (None, LogType.SESSION_IN.value, LogType.SESSION_OUT.value):
        sessions = db.scalars(
            select(ParkingSession)
            .where(or_(ParkingSession.entry_time >= since, ParkingSession.exit_time >= since))
            .order_by(ParkingSession.entry_time.desc())
            .limit(limit * 2)
        ).all()

        for s in sessions:
            plate_val = _clean_plate(s.plate)
            plate_label = plate_val or "-"
            if s.entry_time >= since and wanted_type in (None, LogType.SESSION_IN.value):
                logs.append(
                    LogEntry(
                        timestamp=s.entry_time,
                        log_type=LogType.SESSION_IN,
                        message=f"ENTRY: {plate_label}, RFID={s.rfid_card}",
                        details={
                            "session_id": s.id,
                            "plate": plate_val,
                            "rfid_card": s.rfid_card,
                            "camera_id": s.entry_camera_id,
                            "lot_id": s.lot_id,
                            "entry_snapshot_path": s.entry_snapshot_path,
                            "entry_snapshot_url": _to_snapshot_url(s.entry_snapshot_path),
                        },
                    )
                )
            if s.exit_time and s.exit_time >= since and wanted_type in (None, LogType.SESSION_OUT.value):
                logs.append(
                    LogEntry(
                        timestamp=s.exit_time,
                        log_type=LogType.SESSION_OUT,
                        message=f"EXIT: {plate_label}, RFID={s.rfid_card}",
                        details={
                            "session_id": s.id,
                            "plate": plate_val,
                            "rfid_card": s.rfid_card,
                            "lot_id": s.lot_id,
                            "gate_decision": s.gate_decision,
                            "entry_snapshot_path": s.entry_snapshot_path,
                            "entry_snapshot_url": _to_snapshot_url(s.entry_snapshot_path),
                            "exit_snapshot_path": s.exit_snapshot_path,
                            "exit_snapshot_url": _to_snapshot_url(s.exit_snapshot_path),
                        },
                    )
                )

    audit_types = {
        LogType.CAMERA_ADDED.value,
        LogType.CAMERA_REMOVED.value,
        LogType.REMOTE_GATE.value,
        LogType.SOC_ACTION.value,
        LogType.COREIOT_RPC.value,
    }
    if wanted_type is None or wanted_type in audit_types:
        audit_stmt = select(AuditLog).where(AuditLog.created_at >= since)
        if wanted_type:
            audit_stmt = audit_stmt.where(AuditLog.event_type == wanted_type)
        audit_rows = db.scalars(audit_stmt.order_by(AuditLog.created_at.desc()).limit(limit)).all()
        for row in audit_rows:
            try:
                enum_type = LogType(row.event_type)
            except ValueError:
                continue
            try:
                details = json.loads(row.details_json) if row.details_json else {}
            except Exception:
                details = {}
            details["actor"] = row.actor
            logs.append(
                LogEntry(
                    timestamp=row.created_at,
                    log_type=enum_type,
                    message=row.message,
                    details=details,
                )
            )

    if q and q.strip():
        needle = q.strip().lower()
        logs = [
            entry
            for entry in logs
            if needle in entry.message.lower()
            or needle in json.dumps(entry.details, ensure_ascii=False, default=str).lower()
        ]

    logs.sort(key=lambda x: x.timestamp, reverse=True)
    return logs[:limit]
