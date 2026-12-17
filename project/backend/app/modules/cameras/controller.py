from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.database.session import get_db
from app.dependencies import get_camera_manager
from app.modules.auth.dependencies import get_current_user, verify_stream_token
from app.modules.cameras.model import Camera
from app.modules.cameras.schema import CameraCreate, CameraOut, CameraToggleRequest, CameraUpdateRequest
from app.modules.cameras.service import (
    create_camera,
    delete_camera,
    list_cameras,
    toggle_camera,
    update_camera,
)
from app.services.camera_stream import CameraStreamManager

# REST router (sẽ được gắn prefix /api/v1 + bảo vệ token ở router.py)
router = APIRouter(prefix="/cameras", tags=["cameras"])

# WebSocket router riêng — KHÔNG nằm dưới /api/v1 (browser `new WebSocket(url)` không tự
# gắn được header Authorization), nhưng vẫn bắt buộc JWT hợp lệ qua query string ?token=
# trước khi accept() - xem check trong ws_camera_stream bên dưới.
ws_router = APIRouter()


@router.get("", response_model=list[CameraOut])
def list_camera_endpoint(
    db: Session = Depends(get_db),
    camera_manager: CameraStreamManager = Depends(get_camera_manager),
) -> list[CameraOut]:
    return list_cameras(db, camera_manager)


@router.post("", response_model=CameraOut)
def create_camera_endpoint(
    payload: CameraCreate,
    db: Session = Depends(get_db),
    current_user: str = Depends(get_current_user),
    camera_manager: CameraStreamManager = Depends(get_camera_manager),
) -> CameraOut:
    return create_camera(db, payload, camera_manager, actor=current_user)


@router.patch("/{camera_id}", response_model=CameraOut)
def toggle_camera_endpoint(
    camera_id: int,
    payload: CameraToggleRequest,
    db: Session = Depends(get_db),
    camera_manager: CameraStreamManager = Depends(get_camera_manager),
) -> CameraOut:
    return toggle_camera(db, camera_id, payload.enabled, camera_manager)


@router.delete("/{camera_id}")
def delete_camera_endpoint(
    camera_id: int,
    db: Session = Depends(get_db),
    current_user: str = Depends(get_current_user),
    camera_manager: CameraStreamManager = Depends(get_camera_manager),
) -> dict[str, bool]:
    return delete_camera(db, camera_id, camera_manager, actor=current_user)


@router.put("/{camera_id}", response_model=CameraOut)
def update_camera_endpoint(
    camera_id: int,
    payload: CameraUpdateRequest,
    db: Session = Depends(get_db),
    camera_manager: CameraStreamManager = Depends(get_camera_manager),
) -> CameraOut:
    return update_camera(db, camera_id, payload, camera_manager)


@router.get("/{camera_id}/webrtc")
def camera_webrtc_info(camera_id: int, db: Session = Depends(get_db)) -> dict:
    """Cho frontend biết camera này có xem được qua WebRTC không, và path/base để dựng URL
    WHEP. WebRTC chỉ khả dụng khi bật tính năng + camera là nguồn rtsp:// (MediaMTX chỉ kéo
    được RTSP) + camera đang enabled. Nguồn HTTP/MJPEG hoặc khi tắt tính năng -> available
    False, frontend tự dùng JPEG-over-WS như cũ."""
    settings = get_settings()
    camera = db.get(Camera, camera_id)
    available = bool(
        settings.stream_webrtc_enabled
        and camera is not None
        and camera.enabled
        and camera.source_url.lower().startswith("rtsp://")
    )
    return {
        "available": available,
        # path MediaMTX cho camera này (khớp MediaMTXClient.path_name).
        "path": f"cam{camera_id}",
        # Base công khai nếu đặt sẵn (reverse-proxy); rỗng => frontend tự suy ra host:8889.
        "public_base": settings.mediamtx_webrtc_public_base or "",
    }


@ws_router.websocket("/ws/cameras/{camera_id}")
async def ws_camera_stream(websocket: WebSocket, camera_id: int) -> None:
    token = websocket.query_params.get("token")
    if not verify_stream_token(token):
        await websocket.close(code=1008)
        return

    await websocket.accept()
    camera_manager: CameraStreamManager = websocket.app.state.camera_manager
    ws_target_fps = int(getattr(websocket.app.state, "stream_ws_target_fps", 25))
    last_seq = 0
    last_send_time = 0.0
    min_interval = 1.0 / max(1, ws_target_fps)

    viewer_id = id(websocket)
    disconnected = asyncio.Event()

    async def _watch_disconnect() -> None:
        try:
            while True:
                msg = await websocket.receive()
                if msg.get("type") == "websocket.disconnect":
                    break
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            disconnected.set()

    camera_manager.add_stream_viewer(camera_id, viewer_id)
    rx_task = asyncio.create_task(_watch_disconnect())
    loop = asyncio.get_running_loop()
    try:
        while not disconnected.is_set():
            wait_pace = min_interval - (loop.time() - last_send_time)
            if wait_pace > 0.004:
                await asyncio.sleep(wait_pace)
                if disconnected.is_set():
                    break
            frame, _, seq = camera_manager.get_latest_packet(camera_id)
            if not frame or seq <= last_seq:
                frame, _, seq = await asyncio.to_thread(
                    camera_manager.wait_for_next_packet, camera_id, last_seq, 0.2
                )
            if frame and seq > last_seq:
                await websocket.send_bytes(frame)
                last_seq = seq
                last_send_time = loop.time()
            elif not frame:
                await asyncio.sleep(0.12)
    except (WebSocketDisconnect, RuntimeError):
        return
    finally:
        rx_task.cancel()
        try:
            await rx_task
        except asyncio.CancelledError:
            pass
        camera_manager.remove_stream_viewer(camera_id, viewer_id)
