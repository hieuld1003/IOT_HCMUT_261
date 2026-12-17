from __future__ import annotations

from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.modules.cameras.model import Camera
from app.modules.cameras.schema import CameraCreate, CameraOut, CameraUpdateRequest
from app.modules.logs.model import LogType
from app.modules.logs.service import record_audit_log
from app.modules.parking_lots.model import ParkingLot
from app.modules.plates.model import PlateRead
from app.modules.sessions.model import ParkingSession
from app.services.camera_stream import CameraStreamManager, parse_camera_source


def _get_camera_or_404(db: Session, camera_id: int) -> Camera:
    camera = db.get(Camera, camera_id)
    if not camera:
        raise HTTPException(status_code=404, detail="Camera not found")
    return camera


def _save_camera(db: Session, camera: Camera) -> Camera:
    db.add(camera)
    db.commit()
    db.refresh(camera)
    return camera


def to_camera_out(camera: Camera, camera_manager: CameraStreamManager | None = None) -> CameraOut:
    rt = camera_manager.get_camera_runtime(camera.id, camera.enabled) if camera_manager else {}
    return CameraOut(
        id=camera.id,
        name=camera.name,
        source_url=camera.source_url,
        enabled=camera.enabled,
        created_at=camera.created_at,
        updated_at=camera.updated_at,
        stream_ws_path=f"/ws/cameras/{camera.id}",
        runtime_status=str(rt.get("runtime_status") or ("idle" if camera.enabled else "disabled")),
        last_frame_age_seconds=rt.get("last_frame_age_seconds"),
    )


def validate_camera_source(source_url: str) -> None:
    is_usb, _ = parse_camera_source(source_url)
    if is_usb:
        return
    lower = source_url.strip().lower()
    if lower.startswith("rtsp://") or lower.startswith("http://") or lower.startswith("https://"):
        return
    raise HTTPException(
        status_code=400,
        detail="Camera source must be a USB webcam index (0, 1, 2...) or start with rtsp://, http://, https://",
    )


def list_cameras(db: Session, camera_manager: CameraStreamManager | None = None) -> list[CameraOut]:
    rows = db.scalars(select(Camera).order_by(Camera.id.asc())).all()
    return [to_camera_out(row, camera_manager) for row in rows]


def create_camera(
    db: Session,
    payload: CameraCreate,
    camera_manager: CameraStreamManager,
    actor: str = "admin",
) -> CameraOut:
    validate_camera_source(payload.source_url)

    camera = Camera(name=payload.name.strip(), source_url=payload.source_url.strip(), enabled=payload.enabled)
    _save_camera(db, camera)

    camera_manager.upsert_camera(camera)
    record_audit_log(
        db,
        event_type=LogType.CAMERA_ADDED.value,
        actor=actor,
        message=f"Camera added: {camera.name} (#{camera.id})",
        details={"camera_id": camera.id, "name": camera.name, "source_url": camera.source_url, "enabled": camera.enabled},
        commit=True,
    )
    return to_camera_out(camera, camera_manager)


def toggle_camera(db: Session, camera_id: int, enabled: bool, camera_manager: CameraStreamManager) -> CameraOut:
    camera = _get_camera_or_404(db, camera_id)

    camera.enabled = enabled
    camera.updated_at = datetime.utcnow()
    _save_camera(db, camera)

    camera_manager.set_enabled(camera.id, camera.enabled)
    return to_camera_out(camera, camera_manager)


def delete_camera(
    db: Session,
    camera_id: int,
    camera_manager: CameraStreamManager,
    actor: str = "admin",
) -> dict[str, bool]:
    camera = _get_camera_or_404(db, camera_id)

    session_refs = db.scalar(
        select(func.count(ParkingSession.id)).where(
            or_(ParkingSession.entry_camera_id == camera_id, ParkingSession.exit_camera_id == camera_id)
        )
    ) or 0
    if session_refs:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Camera is referenced in {session_refs} parking session(s) and cannot be deleted. "
                "Disable the camera instead to preserve history."
            ),
        )

    cam_name = camera.name
    cam_source = camera.source_url
    db.execute(update(ParkingLot).where(ParkingLot.entry_camera_id == camera_id).values(entry_camera_id=None))
    db.execute(update(ParkingLot).where(ParkingLot.exit_camera_id == camera_id).values(exit_camera_id=None))
    db.execute(update(ParkingLot).where(ParkingLot.slot_camera_id == camera_id).values(slot_camera_id=None))
    db.execute(delete(PlateRead).where(PlateRead.camera_id == camera_id))

    db.delete(camera)
    record_audit_log(
        db,
        event_type=LogType.CAMERA_REMOVED.value,
        actor=actor,
        message=f"Camera removed: {cam_name} (#{camera_id})",
        details={"camera_id": camera_id, "name": cam_name},
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Camera is currently in use and cannot be deleted.")

    camera_manager.remove_camera(camera_id, source_url=cam_source)
    return {"ok": True}


def update_camera(
    db: Session,
    camera_id: int,
    payload: CameraUpdateRequest,
    camera_manager: CameraStreamManager,
) -> CameraOut:
    camera = _get_camera_or_404(db, camera_id)

    validate_camera_source(payload.source_url)

    old_source = camera.source_url
    old_enabled = camera.enabled

    camera.name = payload.name.strip()
    camera.source_url = payload.source_url.strip()
    if payload.enabled is not None:
        camera.enabled = payload.enabled
    camera.updated_at = datetime.utcnow()

    _save_camera(db, camera)

    # Skip restarting worker if only metadata like `name` changed.
    if camera.source_url != old_source or camera.enabled != old_enabled:
        camera_manager.upsert_camera(camera)
    return to_camera_out(camera, camera_manager)
