from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.dependencies import get_rfid_reader_manager, get_slot_monitor
from app.modules.parking_slots.schema import (
    GuidanceSummaryOut,
    MotoCounterAdjustIn,
    ParkingSlotMapOut,
    SlotOverrideIn,
    SlotPolygonsUpdateIn,
    SlotScanModeIn,
)
from app.modules.parking_slots.service import (
    adjust_moto_counter,
    get_lot_slot_map,
    override_slot_state,
    update_lot_slots_detect_mode,
    update_slot_polygons,
)
from app.services.rfid_usb_reader import RfidReaderManager
from app.services.slot_camera_monitor import SlotCameraMonitor

router = APIRouter(tags=["parking-slots"])


@router.get("/parking-lots/{lot_id}/slots", response_model=ParkingSlotMapOut)
def get_lot_slots_endpoint(lot_id: int, db: Session = Depends(get_db)) -> ParkingSlotMapOut:
    res = get_lot_slot_map(db, lot_id)
    if not res:
        raise HTTPException(status_code=404, detail="Parking lot not found")
    return res


@router.put("/parking-lots/{lot_id}/slots/polygons", response_model=ParkingSlotMapOut)
def update_lot_slot_polygons_endpoint(
    lot_id: int,
    payload: SlotPolygonsUpdateIn,
    db: Session = Depends(get_db),
) -> ParkingSlotMapOut:
    res = update_slot_polygons(db, lot_id, payload.items)
    if not res:
        raise HTTPException(status_code=404, detail="Parking lot not found")
    return res


@router.put("/parking-lots/{lot_id}/slots/mode", response_model=ParkingSlotMapOut)
def update_lot_slot_mode_endpoint(
    lot_id: int,
    payload: SlotScanModeIn,
    db: Session = Depends(get_db),
) -> ParkingSlotMapOut:
    res = update_lot_slots_detect_mode(db, lot_id, payload.detect_mode)
    if not res:
        raise HTTPException(status_code=404, detail="Parking lot not found")
    return res


@router.post("/parking-lots/{lot_id}/slots/calibrate")
def calibrate_lot_slots_endpoint(
    lot_id: int,
    db: Session = Depends(get_db),
    slot_monitor: SlotCameraMonitor = Depends(get_slot_monitor),
) -> dict[str, object]:
    ok, msg = slot_monitor.calibrate_lot(db, lot_id)
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"ok": True, "message": msg, "map": get_lot_slot_map(db, lot_id)}


@router.post("/parking-lots/{lot_id}/slots/scan-now", response_model=ParkingSlotMapOut)
def scan_lot_slots_now_endpoint(
    lot_id: int,
    db: Session = Depends(get_db),
    slot_monitor: SlotCameraMonitor = Depends(get_slot_monitor),
) -> ParkingSlotMapOut:
    ok, _latency, msg = slot_monitor.scan_lot_now(db, lot_id, force_immediate_flip=True)
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    res = get_lot_slot_map(db, lot_id)
    if not res:
        raise HTTPException(status_code=404, detail="Parking lot not found")
    return res


@router.put("/parking-lots/{lot_id}/slots/{slot_code}", response_model=ParkingSlotMapOut)
def override_lot_slot_endpoint(
    lot_id: int,
    slot_code: str,
    payload: SlotOverrideIn,
    db: Session = Depends(get_db),
    rfid_reader_manager: RfidReaderManager = Depends(get_rfid_reader_manager),
) -> ParkingSlotMapOut:
    res = override_slot_state(db, lot_id, slot_code, payload, rfid_reader_manager=rfid_reader_manager)
    if not res:
        raise HTTPException(status_code=404, detail="Parking slot not found")
    return res


@router.post("/parking-lots/{lot_id}/moto-counter", response_model=GuidanceSummaryOut)
def adjust_moto_counter_endpoint(
    lot_id: int,
    payload: MotoCounterAdjustIn,
    db: Session = Depends(get_db),
    rfid_reader_manager: RfidReaderManager = Depends(get_rfid_reader_manager),
) -> GuidanceSummaryOut:
    res = adjust_moto_counter(db, lot_id, payload, rfid_reader_manager=rfid_reader_manager)
    if not res:
        raise HTTPException(status_code=404, detail="Parking lot not found")
    return res


@router.get("/parking-lots/{lot_id}/slots/preview.jpg")
def get_slot_preview_jpeg_endpoint(
    lot_id: int,
    slot_monitor: SlotCameraMonitor = Depends(get_slot_monitor),
) -> Response:
    jpeg = slot_monitor.get_latest_preview_jpeg(lot_id)
    if not jpeg:
        raise HTTPException(status_code=404, detail="No annotated slot frame available yet")
    return Response(content=jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})
