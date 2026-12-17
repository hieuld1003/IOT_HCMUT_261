from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.database.session import get_db
from app.dependencies import get_camera_manager, get_rfid_reader_manager
from app.modules.auth.dependencies import get_current_user, get_snapshot_access
from app.modules.parking_lots.schema import (
    AnprGateIn,
    AnprGateOut,
    LotCaptureStatusOut,
    ParkingLotCreate,
    ParkingLotOut,
    ParkingLotOverviewOut,
    ParkingLotResetIn,
    ParkingLotResetOut,
    ParkingLotUpdate,
    RemoteGateIn,
    RemoteGateOut,
    SnapshotItemOut,
)
from app.modules.parking_lots.service import (
    create_parking_lot,
    delete_parking_lot,
    get_lot_capture_status,
    get_lot_occupied_count,
    get_parking_lot_overview,
    get_parking_lot,
    list_parking_lots_with_occupancy,
    list_snapshot_items,
    lot_to_out,
    reset_parking_lot_state,
    run_anpr_gate,
    trigger_remote_gate,
    update_parking_lot,
)
from app.services.camera_stream import CameraStreamManager
from app.services.rfid_usb_reader import RfidReaderManager

# Protected router (gắn prefix /api/v1 + token ở router.py)
router = APIRouter(tags=["parking-lots"])

# <img>/<a> trên browser KHÔNG gửi được header Authorization, nên router này không nằm
# dưới dependencies=_auth ở router.py - nhưng vẫn bắt buộc token qua query string
# (?token=) bằng get_snapshot_access ở từng endpoint (token snapshot riêng, khoá vào
# đúng 1 file, KHÔNG để mở hoàn toàn và KHÔNG dùng JWT đăng nhập toàn quyền cho URL ảnh).
files_router = APIRouter(tags=["snapshots"])


@router.get("/parking-lots", response_model=list[ParkingLotOut])
def list_parking_lots_endpoint(db: Session = Depends(get_db)) -> list[ParkingLotOut]:
    return list_parking_lots_with_occupancy(db)


@router.post("/parking-lots", response_model=ParkingLotOut)
def create_parking_lot_endpoint(
    payload: ParkingLotCreate,
    db: Session = Depends(get_db),
    rfid_reader_manager: RfidReaderManager = Depends(get_rfid_reader_manager),
) -> ParkingLotOut:
    lot = create_parking_lot(db, payload, rfid_reader_manager)
    return lot_to_out(lot, 0)


@router.put("/parking-lots/{lot_id}", response_model=ParkingLotOut)
def update_parking_lot_endpoint(
    lot_id: int,
    payload: ParkingLotUpdate,
    db: Session = Depends(get_db),
    rfid_reader_manager: RfidReaderManager = Depends(get_rfid_reader_manager),
) -> ParkingLotOut:
    lot = update_parking_lot(db, lot_id, payload, rfid_reader_manager)
    if not lot:
        raise HTTPException(status_code=404, detail="Parking lot not found")
    return lot_to_out(lot, get_lot_occupied_count(db, lot.id))


@router.delete("/parking-lots/{lot_id}")
def delete_parking_lot_endpoint(
    lot_id: int,
    force: bool = False,
    db: Session = Depends(get_db),
    rfid_reader_manager: RfidReaderManager = Depends(get_rfid_reader_manager),
) -> dict[str, bool]:
    # force=False (mặc định): còn phiên gửi xe thật -> 409 kèm số liệu, để FE hỏi lại người
    # dùng bằng popup xác nhận. force=True: người dùng đã xác nhận ở popup đó -> xóa bãi,
    # GIỮ LẠI log (session/rfid event chỉ bị ngắt lot_id về NULL, không xóa dữ liệu).
    ok = delete_parking_lot(db, lot_id, rfid_reader_manager, force=force)
    if not ok:
        raise HTTPException(status_code=404, detail="Parking lot not found")
    return {"ok": True}


@router.get("/snapshots", response_model=list[SnapshotItemOut])
def list_snapshots_endpoint(lot_id: int | None = None, limit: int = 100, db: Session = Depends(get_db)) -> list[SnapshotItemOut]:
    return list_snapshot_items(db, lot_id=lot_id, limit=limit)


@router.get("/parking-lots/{lot_id}/overview", response_model=ParkingLotOverviewOut)
def parking_lot_overview_endpoint(lot_id: int, limit: int = 100, db: Session = Depends(get_db)) -> ParkingLotOverviewOut:
    overview = get_parking_lot_overview(db, lot_id=lot_id, limit=limit)
    if not overview:
        raise HTTPException(status_code=404, detail="Parking lot not found")
    return overview


# Endpoint NHẸ, poll tần suất cao (gần realtime) cho riêng 2 ô capture + chip trạng thái -
# xem docstring get_lot_capture_status. Danh sách session/log/occupancy vẫn dùng /overview
# ở nhịp poll chậm hơn như cũ.
@router.get("/parking-lots/{lot_id}/capture-status", response_model=LotCaptureStatusOut)
def parking_lot_capture_status_endpoint(lot_id: int, db: Session = Depends(get_db)) -> LotCaptureStatusOut:
    status = get_lot_capture_status(db, lot_id=lot_id)
    if not status:
        raise HTTPException(status_code=404, detail="Parking lot not found")
    return status


@router.post("/parking-lots/{lot_id}/remote-gate", response_model=RemoteGateOut)
def remote_gate_endpoint(
    lot_id: int,
    payload: RemoteGateIn,
    db: Session = Depends(get_db),
    current_user: str = Depends(get_current_user),
    rfid_reader_manager: RfidReaderManager = Depends(get_rfid_reader_manager),
) -> RemoteGateOut:
    res = trigger_remote_gate(
        db,
        lot_id=lot_id,
        payload=payload,
        operator=current_user,
        rfid_reader_manager=rfid_reader_manager,
    )
    if not res:
        raise HTTPException(status_code=404, detail="Parking lot not found")
    return res


@router.post("/parking-lots/{lot_id}/reset", response_model=ParkingLotResetOut)
def reset_parking_lot_endpoint(
    lot_id: int,
    payload: ParkingLotResetIn = Body(default_factory=ParkingLotResetIn),
    db: Session = Depends(get_db),
    current_user: str = Depends(get_current_user),
    rfid_reader_manager: RfidReaderManager = Depends(get_rfid_reader_manager),
) -> ParkingLotResetOut:
    res = reset_parking_lot_state(
        db,
        lot_id=lot_id,
        mode=payload.mode,
        operator=current_user,
        rfid_reader_manager=rfid_reader_manager,
    )
    if not res:
        raise HTTPException(status_code=404, detail="Parking lot not found")
    return res


@router.post("/parking-lots/{lot_id}/anpr-gate", response_model=AnprGateOut)
def anpr_gate_endpoint(
    lot_id: int,
    payload: AnprGateIn,
    db: Session = Depends(get_db),
    camera_manager: CameraStreamManager = Depends(get_camera_manager),
    rfid_reader_manager: RfidReaderManager = Depends(get_rfid_reader_manager),
) -> AnprGateOut:
    res = run_anpr_gate(
        db,
        lot_id=lot_id,
        direction=payload.direction,
        camera_manager=camera_manager,
        rfid_reader_manager=rfid_reader_manager,
        plate_override=payload.plate_override,
        session_id=payload.session_id,
    )
    if not res:
        raise HTTPException(status_code=404, detail="Parking lot not found")
    return res


@router.post("/parking-lots/{lot_id}/anpr-gate-image", response_model=AnprGateOut)
def anpr_gate_image_endpoint(
    lot_id: int,
    direction: str = Form(default="in"),
    plate_override: str | None = Form(default=None),
    session_id: int | None = Form(default=None),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    camera_manager: CameraStreamManager = Depends(get_camera_manager),
    rfid_reader_manager: RfidReaderManager = Depends(get_rfid_reader_manager),
) -> AnprGateOut:
    clean_dir = "out" if str(direction).strip().lower() == "out" else "in"
    max_bytes = get_settings().max_upload_image_bytes
    image_bytes = file.file.read(max_bytes + 1)
    if len(image_bytes) > max_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"Uploaded image exceeds max size ({max_bytes // (1024 * 1024)} MB)",
        )
    res = run_anpr_gate(
        db,
        lot_id=lot_id,
        direction=clean_dir,
        camera_manager=camera_manager,
        rfid_reader_manager=rfid_reader_manager,
        image_bytes=image_bytes,
        plate_override=plate_override,
        session_id=session_id,
    )
    if not res:
        raise HTTPException(status_code=404, detail="Parking lot not found")
    return res


@files_router.get("/snapshots/files/{folder}/{filename}", include_in_schema=False)
def snapshot_file_endpoint(folder: str, filename: str, _access: None = Depends(get_snapshot_access)) -> FileResponse:
    settings = get_settings()
    root = (Path(__file__).resolve().parents[3] / settings.snapshot_store_dir).resolve()
    candidate = (root / folder / filename).resolve()
    if root not in candidate.parents:
        raise HTTPException(status_code=404, detail="Not found")
    if not candidate.is_file():
        raise HTTPException(status_code=404, detail="Not found")
    return FileResponse(candidate)
