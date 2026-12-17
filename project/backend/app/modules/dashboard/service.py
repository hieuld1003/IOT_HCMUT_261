from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import and_, case, func, or_, select, text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.modules.cameras.model import Camera
from app.modules.dashboard.schema import DailyPoint, DashboardSummaryOut, DiagnosticsOut, StatsOut
from app.modules.parking_lots.model import ParkingLot
from app.modules.sessions.model import ParkingSession
from app.modules.sessions.service import compute_duration_minutes, compute_fee
from app.services.vehicle_reid import is_reid_model_available

if TYPE_CHECKING:
    from app.services.camera_stream import CameraStreamManager
    from app.services.rfid_usb_reader import RfidReaderManager

settings = get_settings()


def _resolve_tz_offset(tz_offset: int | None) -> int:
    raw = tz_offset if tz_offset is not None else settings.app_timezone_offset_minutes
    return max(-720, min(840, int(raw)))


def dashboard_summary(db: Session, tz_offset: int | None = None) -> DashboardSummaryOut:
    offset_minutes = _resolve_tz_offset(tz_offset)
    offset_delta = timedelta(minutes=offset_minutes)

    now_utc = datetime.utcnow()
    local_now = now_utc + offset_delta
    local_today_start = datetime(local_now.year, local_now.month, local_now.day)
    today_start_utc = local_today_start - offset_delta

    cam_row = db.execute(
        select(
            func.count(Camera.id),
            func.coalesce(func.sum(case((Camera.enabled.is_(True), 1), else_=0)), 0),
        )
    ).one()
    cameras_total = int(cam_row[0] or 0)
    cameras_enabled = int(cam_row[1] or 0)

    total_capacity = int(db.scalar(select(func.coalesce(func.sum(ParkingLot.capacity), 0))) or 0)

    active_sessions = int(
        db.scalar(select(func.count(ParkingSession.id)).where(ParkingSession.exit_time.is_(None))) or 0
    )

    valid_checkout_cond = and_(
        ParkingSession.exit_time.is_not(None),
        ParkingSession.exit_time >= today_start_utc,
        func.coalesce(ParkingSession.gate_decision, "") != "soc_rejected",
        ParkingSession.status != "held",
    )
    today_row = db.execute(
        select(
            func.coalesce(func.sum(case((ParkingSession.entry_time >= today_start_utc, 1), else_=0)), 0),
            func.coalesce(func.sum(case((valid_checkout_cond, 1), else_=0)), 0),
            func.coalesce(
                func.sum(case((valid_checkout_cond, func.coalesce(ParkingSession.fee, 0)), else_=0)),
                0,
            ),
        ).where(or_(ParkingSession.entry_time >= today_start_utc, ParkingSession.exit_time >= today_start_utc))
    ).one()

    today_checkins = int(today_row[0] or 0)
    today_checkouts = int(today_row[1] or 0)
    today_revenue = int(today_row[2] or 0)

    total_occupied = int(active_sessions)
    occupancy_rate = min(100.0, round((total_occupied / total_capacity) * 100, 1)) if total_capacity else 0.0

    return DashboardSummaryOut(
        cameras_total=cameras_total,
        cameras_enabled=cameras_enabled,
        active_sessions=active_sessions,
        today_checkins=today_checkins,
        today_checkouts=today_checkouts,
        total_capacity=total_capacity,
        total_occupied=total_occupied,
        occupancy_rate=occupancy_rate,
        today_revenue=today_revenue,
        currency=settings.parking_currency,
    )


def dashboard_stats(
    db: Session,
    days: int = 7,
    lot_id: int | None = None,
    tz_offset: int | None = None,
) -> StatsOut:
    safe_days = max(1, min(days, 90))
    offset_minutes = _resolve_tz_offset(tz_offset)
    offset_delta = timedelta(minutes=offset_minutes)

    now_utc = datetime.utcnow()
    local_now = now_utc + offset_delta
    local_today_start = datetime(local_now.year, local_now.month, local_now.day)
    local_since = local_today_start - timedelta(days=safe_days - 1)
    since_utc = local_since - offset_delta

    daily_map: dict[str, dict[str, int]] = {}
    for i in range(safe_days):
        day = (local_since + timedelta(days=i)).strftime("%Y-%m-%d")
        daily_map[day] = {"checkins": 0, "checkouts": 0, "revenue": 0}

    by_hour = [0] * 24

    stmt = select(
        ParkingSession.entry_time,
        ParkingSession.exit_time,
        ParkingSession.fee,
        ParkingSession.duration_minutes,
        ParkingSession.status,
        ParkingSession.gate_decision,
    ).where(or_(ParkingSession.entry_time >= since_utc, ParkingSession.exit_time >= since_utc))
    if lot_id is not None:
        stmt = stmt.where(ParkingSession.lot_id == lot_id)

    rows = db.execute(stmt).all()

    durations: list[int] = []
    total_revenue = 0
    completed_in_range = 0

    for entry_time, exit_time, fee, duration_minutes, sess_status, gate_decision in rows:
        if entry_time and entry_time >= since_utc:
            local_in = entry_time + offset_delta
            key = local_in.strftime("%Y-%m-%d")
            if key in daily_map:
                daily_map[key]["checkins"] += 1
            by_hour[local_in.hour] += 1
        if exit_time and exit_time >= since_utc:
            if sess_status == "held" or gate_decision == "soc_rejected":
                continue
            local_out = exit_time + offset_delta
            key = local_out.strftime("%Y-%m-%d")
            eff_fee = fee if fee is not None else compute_fee(entry_time, exit_time)
            if key in daily_map:
                daily_map[key]["checkouts"] += 1
                daily_map[key]["revenue"] += int(eff_fee)
            durations.append(duration_minutes if duration_minutes is not None else compute_duration_minutes(entry_time, exit_time))
            total_revenue += eff_fee
            completed_in_range += 1

    avg_duration = int(round(sum(durations) / len(durations))) if durations else 0

    daily = [
        DailyPoint(date=d, checkins=v["checkins"], checkouts=v["checkouts"], revenue=v["revenue"])
        for d, v in daily_map.items()
    ]

    return StatsOut(
        days=safe_days,
        daily=daily,
        by_hour=by_hour,
        avg_duration_minutes=avg_duration,
        total_revenue=int(total_revenue),
        total_sessions=completed_in_range,
        currency=settings.parking_currency,
    )


def dashboard_diagnostics(
    db: Session,
    *,
    camera_manager: "CameraStreamManager | None" = None,
    rfid_reader_manager: "RfidReaderManager | None" = None,
) -> DiagnosticsOut:
    dialect = db.bind.dialect.name if db.bind is not None else "unknown"
    db_ok = True
    wal_mode: str | None = None
    try:
        db.execute(text("SELECT 1"))
        if dialect == "sqlite":
            wal_mode = str(db.execute(text("PRAGMA journal_mode")).scalar() or "")
    except Exception:
        db_ok = False

    cams = db.scalars(select(Camera)).all()
    cam_summary = (
        camera_manager.get_all_runtime_summary(cams)
        if camera_manager is not None
        else {"total": len(cams), "enabled": sum(1 for c in cams if c.enabled), "streaming": 0, "reconnecting": 0, "idle": 0}
    )

    rfid_status = rfid_reader_manager.get_status() if rfid_reader_manager is not None else {"enabled": False}

    mediamtx_ok = False
    if settings.stream_webrtc_enabled and camera_manager is not None and getattr(camera_manager, "_mediamtx", None) is not None:
        mediamtx_ok = bool(getattr(camera_manager._mediamtx, "is_reachable", False))

    models_root = (Path(__file__).resolve().parents[3] / settings.ai_models_dir).resolve()
    model_count = sum(1 for p in models_root.iterdir() if p.is_file()) if models_root.exists() else 0

    return DiagnosticsOut(
        db={"ok": db_ok, "dialect": dialect, "journal_mode": wal_mode},
        cameras=cam_summary,
        rfid_usb=rfid_status,
        webrtc={"enabled": settings.stream_webrtc_enabled, "mediamtx_reachable": mediamtx_ok},
        ai={
            "recognizer_name": camera_manager.recognizer_name if camera_manager else "Unknown",
            "models_count": model_count,
            "reid_loaded": is_reid_model_available(),
        },
        timezone_offset_minutes=settings.app_timezone_offset_minutes,
    )
