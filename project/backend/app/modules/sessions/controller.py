from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.dependencies import get_rfid_reader_manager
from app.modules.auth.dependencies import get_current_user
from app.modules.sessions.schema import ParkingSessionOut, SocActionIn, SocActionOut, SocQueueOut
from app.modules.sessions.service import get_soc_exceptions, list_sessions, resolve_soc_exception
from app.services.rfid_usb_reader import RfidReaderManager

router = APIRouter(prefix="/sessions", tags=["sessions"])


@router.get("", response_model=list[ParkingSessionOut])
def list_sessions_endpoint(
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
    db: Session = Depends(get_db),
) -> list[ParkingSessionOut]:
    return list_sessions(
        db,
        active_only=active_only,
        limit=limit,
        lot_id=lot_id,
        vehicle_type=vehicle_type,
        vehicle_color=vehicle_color,
        gate_decision=gate_decision,
        from_date=from_date,
        to_date=to_date,
        tz_offset=tz_offset,
        q=q,
    )


@router.get("/exceptions", response_model=SocQueueOut)
def list_soc_exceptions_endpoint(
    lot_id: int | None = None,
    status: str = Query(default="pending", pattern="^(pending|resolved|all)$"),
    limit: int = 100,
    db: Session = Depends(get_db),
) -> SocQueueOut:
    return get_soc_exceptions(db, lot_id=lot_id, status_filter=status, limit=limit)


@router.post("/{session_id}/soc-action", response_model=SocActionOut)
def resolve_soc_exception_endpoint(
    session_id: int,
    payload: SocActionIn,
    db: Session = Depends(get_db),
    current_user: str = Depends(get_current_user),
    rfid_reader_manager: RfidReaderManager = Depends(get_rfid_reader_manager),
) -> SocActionOut:
    result = resolve_soc_exception(
        db,
        session_id=session_id,
        payload=payload,
        operator=current_user,
        rfid_reader_manager=rfid_reader_manager,
    )
    if not result:
        raise HTTPException(status_code=404, detail="Session not found")
    return result
