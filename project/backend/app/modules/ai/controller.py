from __future__ import annotations

from fastapi import APIRouter, Depends, File, UploadFile

from app.dependencies import get_camera_manager
from app.modules.ai.schema import (
    AiImageTestResultOut,
    AiModelUploadOut,
    AiReloadOut,
    AiStatusOut,
    AiTestRequest,
    AiTestResultOut,
    SlotLabCameraRequest,
    SlotLabResultOut,
)
from app.modules.ai.service import (
    get_ai_status,
    reload_ai_models,
    save_model,
    test_camera_ai,
    test_image_ai,
    test_slot_camera_ai,
    test_slot_image_ai,
)
from app.services.camera_stream import CameraStreamManager

router = APIRouter(prefix="/ai", tags=["ai"])


@router.get("/status", response_model=AiStatusOut)
def ai_status_endpoint(camera_manager: CameraStreamManager = Depends(get_camera_manager)) -> AiStatusOut:
    return get_ai_status(camera_manager)


@router.post("/reload", response_model=AiReloadOut)
def reload_ai_endpoint(camera_manager: CameraStreamManager = Depends(get_camera_manager)) -> AiReloadOut:
    return reload_ai_models(camera_manager)


@router.post("/models", response_model=AiModelUploadOut)
def upload_model_endpoint(file: UploadFile = File(...)) -> AiModelUploadOut:
    return save_model(file)


@router.post("/test-camera", response_model=AiTestResultOut)
def test_camera_endpoint(
    payload: AiTestRequest,
    camera_manager: CameraStreamManager = Depends(get_camera_manager),
) -> AiTestResultOut:
    return test_camera_ai(payload.camera_id, camera_manager, mode=payload.mode, custom_roi=payload.roi)


@router.post("/test-image", response_model=AiImageTestResultOut)
def test_image_endpoint(
    file: UploadFile = File(...),
    mode: str = "general",
    roi: str | None = None,
    simulate_blur: bool = False,
    camera_manager: CameraStreamManager = Depends(get_camera_manager),
) -> AiImageTestResultOut:
    return test_image_ai(file, camera_manager, mode=mode, custom_roi=roi, simulate_blur=simulate_blur)


from fastapi import Form  # noqa: E402

from app.modules.ai.four_cam_service import compare_four_cam_ai  # noqa: E402
from app.modules.ai.schema import AiFourCamComparisonOut  # noqa: E402


@router.post("/compare-four-cam", response_model=AiFourCamComparisonOut)
def compare_four_cam_endpoint(
    entry_front: UploadFile | None = File(default=None),
    entry_rear: UploadFile | None = File(default=None),
    exit_front: UploadFile | None = File(default=None),
    exit_rear: UploadFile | None = File(default=None),
    entry_front_mode: str = Form("general"),
    entry_rear_mode: str = Form("general"),
    exit_front_mode: str = Form("general"),
    exit_rear_mode: str = Form("general"),
    entry_front_roi: str | None = Form(None),
    entry_rear_roi: str | None = Form(None),
    exit_front_roi: str | None = Form(None),
    exit_rear_roi: str | None = Form(None),
    simulate_exit_blur: bool = Form(False),
    camera_manager: CameraStreamManager = Depends(get_camera_manager),
) -> AiFourCamComparisonOut:
    return compare_four_cam_ai(
        camera_manager=camera_manager,
        files={
            "entry_front": entry_front,
            "entry_rear": entry_rear,
            "exit_front": exit_front,
            "exit_rear": exit_rear,
        },
        modes={
            "entry_front": entry_front_mode,
            "entry_rear": entry_rear_mode,
            "exit_front": exit_front_mode,
            "exit_rear": exit_rear_mode,
        },
        rois={
            "entry_front": entry_front_roi,
            "entry_rear": entry_rear_roi,
            "exit_front": exit_front_roi,
            "exit_rear": exit_rear_roi,
        },
        simulate_exit_blur=simulate_exit_blur,
    )


@router.post("/slot-test-image", response_model=SlotLabResultOut)
def test_slot_image_endpoint(
    file: UploadFile = File(...),
    detect_mode: str = Form("auto"),
    calibrate_empty: bool = Form(False),
    polygons_json: str | None = Form(None),
    baselines_json: str | None = Form(None),
    simulate_blur: bool = Form(False),
) -> SlotLabResultOut:
    return test_slot_image_ai(
        file,
        detect_mode=detect_mode,
        calibrate_empty=calibrate_empty,
        polygons_json=polygons_json,
        baselines_json=baselines_json,
        simulate_blur=simulate_blur,
    )


@router.post("/slot-test-camera", response_model=SlotLabResultOut)
def test_slot_camera_endpoint(
    payload: SlotLabCameraRequest,
    camera_manager: CameraStreamManager = Depends(get_camera_manager),
) -> SlotLabResultOut:
    return test_slot_camera_ai(
        payload.camera_id,
        camera_manager,
        detect_mode=payload.detect_mode,
        polygons=payload.polygons,
        baselines=payload.baselines,
        calibrate_empty=False,
    )


@router.post("/slot-calibrate-camera", response_model=SlotLabResultOut)
def calibrate_slot_camera_endpoint(
    payload: SlotLabCameraRequest,
    camera_manager: CameraStreamManager = Depends(get_camera_manager),
) -> SlotLabResultOut:
    return test_slot_camera_ai(
        payload.camera_id,
        camera_manager,
        detect_mode=payload.detect_mode,
        polygons=payload.polygons,
        baselines=None,
        calibrate_empty=True,
    )


