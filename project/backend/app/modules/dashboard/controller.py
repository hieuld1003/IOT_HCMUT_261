from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.dependencies import get_camera_manager, get_rfid_reader_manager
from app.modules.dashboard.schema import DashboardSummaryOut, DiagnosticsOut, StatsOut
from app.modules.dashboard.service import dashboard_diagnostics, dashboard_stats, dashboard_summary
from app.services.camera_stream import CameraStreamManager
from app.services.rfid_usb_reader import RfidReaderManager

router = APIRouter(prefix="/dashboard", tags=["dashboard"])


@router.get("/summary", response_model=DashboardSummaryOut)
def dashboard_summary_endpoint(
    tz_offset: int | None = None,
    db: Session = Depends(get_db),
) -> DashboardSummaryOut:
    return dashboard_summary(db, tz_offset=tz_offset)


@router.get("/stats", response_model=StatsOut)
def dashboard_stats_endpoint(
    days: int = 7,
    lot_id: int | None = None,
    tz_offset: int | None = None,
    db: Session = Depends(get_db),
) -> StatsOut:
    return dashboard_stats(db, days=days, lot_id=lot_id, tz_offset=tz_offset)


@router.get("/diagnostics", response_model=DiagnosticsOut)
def dashboard_diagnostics_endpoint(
    db: Session = Depends(get_db),
    camera_manager: CameraStreamManager = Depends(get_camera_manager),
    rfid_reader_manager: RfidReaderManager = Depends(get_rfid_reader_manager),
) -> DiagnosticsOut:
    return dashboard_diagnostics(db, camera_manager=camera_manager, rfid_reader_manager=rfid_reader_manager)
