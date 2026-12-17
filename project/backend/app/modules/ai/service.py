from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np
from fastapi import HTTPException, UploadFile

from app.core.config import get_settings
from app.modules.ai.schema import (
    AiDetectionOut,
    AiImageTestResultOut,
    AiModelFileOut,
    AiModelUploadOut,
    AiReloadOut,
    AiStatusOut,
    AiTestResultOut,
    SlotLabEvalItemOut,
    SlotLabResultOut,
    SlotLabVehicleBoxOut,
)
from app.services.camera_stream import CameraStreamManager
from app.services.plate_recognizer import load_plate_recognizer
from app.services.slot_camera_monitor import (
    calibrate_polygons_dict,
    default_horizontal_polygons,
    evaluate_polygons_dict,
)
from app.services.vehicle_color_recognizer import (
    detect_vehicle_color,
    reload_color_models,
)
from app.services.vehicle_reid import is_reid_model_available, reload_reid_model

settings = get_settings()
ALLOWED_EXTENSIONS = {".pt", ".onnx", ".pth", ".engine", ".pkl", ".bin"}


def _models_root() -> Path:
    backend_root = Path(__file__).resolve().parents[3]
    target = (backend_root / settings.ai_models_dir).resolve()
    target.mkdir(parents=True, exist_ok=True)
    return target


def _safe_filename(name: str) -> str:
    candidate = Path(name).name.strip().replace(" ", "_")
    if not candidate:
        raise HTTPException(status_code=400, detail="Invalid filename")
    ext = Path(candidate).suffix.lower()
    if not ext or ext not in ALLOWED_EXTENSIONS:
        allowed = ", ".join(sorted(ALLOWED_EXTENSIONS))
        raise HTTPException(status_code=400, detail=f"Model file must have a valid extension ({allowed})")
    return candidate


def get_ai_status(camera_manager: CameraStreamManager) -> AiStatusOut:
    root = _models_root()
    model_paths = sorted((p for p in root.iterdir() if p.is_file()), key=lambda p: p.name)
    files = [p.name for p in model_paths]
    details = [AiModelFileOut(filename=p.name, size_bytes=int(p.stat().st_size)) for p in model_paths]
    return AiStatusOut(
        recognizer_name=camera_manager.recognizer_name,
        models_dir=str(root),
        uploaded_models=files,
        model_details=details,
        reid_available=is_reid_model_available(),
    )


def reload_ai_models(camera_manager: CameraStreamManager) -> AiReloadOut:
    new_recognizer = load_plate_recognizer(settings.plate_recognizer)
    camera_manager.reload_recognizer(new_recognizer)
    reload_color_models()
    reload_reid_model()
    reid_ok = is_reid_model_available()
    return AiReloadOut(
        ok=True,
        recognizer_name=camera_manager.recognizer_name,
        reid_available=reid_ok,
        message=f"Reloaded {camera_manager.recognizer_name} and appearance/Re-ID ONNX sessions.",
    )


def save_model(file: UploadFile) -> AiModelUploadOut:
    filename = _safe_filename(file.filename or "")
    target = _models_root() / filename
    max_bytes = settings.max_upload_model_bytes

    size = 0
    try:
        with target.open("wb") as output:
            while True:
                chunk = file.file.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=f"Model file exceeds max allowed size ({max_bytes // (1024 * 1024)} MB)",
                    )
                output.write(chunk)
    except Exception:
        target.unlink(missing_ok=True)
        raise

    return AiModelUploadOut(
        filename=filename,
        size_bytes=size,
        saved_path=str(target),
    )


def _parse_custom_roi(custom_roi: str | None) -> tuple[int, int, int, int] | None:
    if not custom_roi:
        return None
    try:
        parts = [int(float(p.strip())) for p in custom_roi.split(",")]
        if len(parts) == 4:
            return (parts[0], parts[1], parts[2], parts[3])
    except Exception:
        return None
    return None


def _analyze_vehicle_attributes(
    frame_bgr: np.ndarray,
    plate_box: tuple[int, int, int, int] | None,
    view_mode: str,
    custom_roi: str | None,
) -> dict:
    parsed_roi = _parse_custom_roi(custom_roi)
    color_res = detect_vehicle_color(
        frame_bgr,
        plate_box=plate_box,
        view_mode=view_mode,
        custom_roi=parsed_roi,
    )
    has_color = color_res.primary_color != "Không xác định"
    vehicle_type = color_res.vehicle_type if color_res.vehicle_type != "Không xác định" else None
    return {
        "vehicle_type": vehicle_type,
        "vehicle_type_confidence": color_res.vehicle_type_confidence if vehicle_type else None,
        "vehicle_box": color_res.vehicle_box,
        "vehicle_color": color_res.primary_color if has_color else None,
        "color_hex": color_res.hex_code if has_color else None,
        "color_confidence": color_res.confidence if has_color else None,
        "secondary_color": color_res.secondary_color if has_color else None,
        "secondary_hex": color_res.secondary_hex if has_color else None,
        "is_two_tone": color_res.is_two_tone if has_color else False,
        "color_breakdown": color_res.breakdown if has_color else None,
        "roi_box": color_res.roi_box,
        "analysis_method": color_res.analysis_method,
        "shell_coverage": color_res.shell_coverage if vehicle_type else None,
        "occlusion_ratio": color_res.occlusion_ratio if vehicle_type else None,
    }


def test_camera_ai(
    camera_id: int,
    camera_manager: CameraStreamManager,
    mode: str = "general",
    custom_roi: str | None = None,
) -> AiTestResultOut:
    frame_available, detections, frame_bgr = camera_manager.test_camera_ai(camera_id)

    attrs: dict = {
        "vehicle_type": None,
        "vehicle_type_confidence": None,
        "vehicle_box": None,
        "vehicle_color": None,
        "color_hex": None,
        "color_confidence": None,
        "secondary_color": None,
        "secondary_hex": None,
        "is_two_tone": False,
        "color_breakdown": None,
        "roi_box": None,
        "analysis_method": None,
        "shell_coverage": None,
        "occlusion_ratio": None,
    }

    if mode != "plate" and frame_available and frame_bgr is not None:
        first_box = detections[0].box if detections else None
        attrs = _analyze_vehicle_attributes(frame_bgr, first_box, mode, custom_roi)

    mapped = [
        AiDetectionOut(
            plate=item.plate,
            confidence=item.confidence,
            box=item.box,
            color=attrs["vehicle_color"] if mode != "plate" else None,
            color_hex=attrs["color_hex"] if mode != "plate" else None,
        )
        for item in detections
    ]

    return AiTestResultOut(
        camera_id=camera_id,
        frame_available=frame_available,
        tested_at=datetime.utcnow(),
        detections=mapped,
        **attrs,
    )


def _decode_uploaded_image(file: UploadFile, simulate_blur: bool = False) -> np.ndarray:
    max_img_bytes = settings.max_upload_image_bytes
    contents = file.file.read(max_img_bytes + 1)
    if len(contents) > max_img_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"Uploaded image exceeds max size ({max_img_bytes // (1024 * 1024)} MB)",
        )
    if not contents:
        raise HTTPException(status_code=400, detail="Empty file or missing image data")

    nparr = np.frombuffer(contents, np.uint8)
    frame_bgr = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
    if frame_bgr is None:
        raise HTTPException(
            status_code=400,
            detail="Unable to decode image data. Please upload a valid image (JPG, PNG, WebP).",
        )

    if simulate_blur:
        frame_bgr = cv2.GaussianBlur(frame_bgr, (15, 15), 3.5)
        frame_bgr = cv2.convertScaleAbs(frame_bgr, alpha=0.82, beta=-12)
    return frame_bgr


def test_image_ai(
    file: UploadFile,
    camera_manager: CameraStreamManager,
    mode: str = "general",
    custom_roi: str | None = None,
    simulate_blur: bool = False,
) -> AiImageTestResultOut:
    """
    Nhận diện biển số, loại xe và màu xe trực tiếp từ file ảnh upload hoặc ảnh paste từ clipboard.
    - mode="general": Phân tích đầy đủ biển số + loại xe + màu xe (AI Center Tab 1).
    - mode="plate": Chỉ nhận diện biển số xe (bỏ qua phân tích thân xe/màu xe).
    - mode="front" / "full_front" / "rear" / "full_vehicle": Phân tích theo góc cam trước/sau.
    - custom_roi: Chuỗi "x1,y1,x2,y2" nếu người dùng tự kéo chọn vùng ROI tùy ý trên giao diện.
    - simulate_blur: Giả lập ảnh camera bị mờ + thiếu sáng để test độ bền AI nhận diện.
    """
    frame_bgr = _decode_uploaded_image(file, simulate_blur=simulate_blur)
    h_img, w_img = frame_bgr.shape[:2]

    # 1. Nhận diện biển số xe bằng recognizer đang nạp trong hệ thống
    raw_detections = camera_manager.recognizer.detect(frame_bgr)

    # 2. Xử lý chế độ chỉ biển số (giữ tương thích cho caller truyền mode=plate)
    if mode == "plate":
        mapped = [
            AiDetectionOut(
                plate=item.plate,
                confidence=item.confidence,
                box=item.box,
                color=None,
                color_hex=None,
            )
            for item in raw_detections
        ]
        return AiImageTestResultOut(
            filename=file.filename or "uploaded_image.jpg",
            width=w_img,
            height=h_img,
            tested_at=datetime.utcnow(),
            detections=mapped,
        )

    # 3. Nhận diện loại xe và màu sắc thân xe bằng pipeline ONNX + CIE Lab
    plate_roi_box = raw_detections[0].box if raw_detections else None
    attrs = _analyze_vehicle_attributes(frame_bgr, plate_roi_box, mode, custom_roi)

    mapped = [
        AiDetectionOut(
            plate=item.plate,
            confidence=item.confidence,
            box=item.box,
            color=attrs["vehicle_color"],
            color_hex=attrs["color_hex"],
        )
        for item in raw_detections
    ]

    return AiImageTestResultOut(
        filename=file.filename or "uploaded_image.jpg",
        width=w_img,
        height=h_img,
        tested_at=datetime.utcnow(),
        detections=mapped,
        **attrs,
    )


def _normalize_lab_polygons(raw: dict | str | None) -> dict[str, list[list[float]]]:
    parsed = raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = None
    if not isinstance(parsed, dict) or not parsed:
        return default_horizontal_polygons()
    clean: dict[str, list[list[float]]] = {}
    for code in sorted(parsed.keys()):
        pts = parsed.get(code)
        if not isinstance(pts, list) or len(pts) < 3:
            continue
        clean_pts = []
        for p in pts:
            if isinstance(p, (list, tuple)) and len(p) >= 2:
                clean_pts.append([round(max(0.0, min(1.0, float(p[0]))), 4), round(max(0.0, min(1.0, float(p[1]))), 4)])
        if len(clean_pts) >= 3:
            clean[str(code)] = clean_pts
    return clean or default_horizontal_polygons()


def _normalize_lab_baselines(raw: dict | str | None) -> dict[str, dict] | None:
    if not raw:
        return None
    parsed = raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except Exception:
            return None
    if not isinstance(parsed, dict):
        return None
    return {str(k): v for k, v in parsed.items() if isinstance(v, dict)}


def _build_slot_lab_out(
    eval_res: dict,
    detect_mode: str,
    camera_id: int | None = None,
    baselines: dict[str, dict] | None = None,
) -> SlotLabResultOut:
    return SlotLabResultOut(
        frame_available=True,
        camera_id=camera_id,
        width=eval_res["width"],
        height=eval_res["height"],
        detect_mode=detect_mode,
        latency_ms=eval_res["latency_ms"],
        yolo_threshold=eval_res["yolo_threshold"],
        diff_threshold=eval_res["diff_threshold"],
        yolo_vehicles=[SlotLabVehicleBoxOut(**v) for v in eval_res["yolo_vehicles"]],
        slots=[SlotLabEvalItemOut(**s) for s in eval_res["slots"]],
        baselines=baselines,
        tested_at=datetime.utcnow(),
    )


def test_slot_image_ai(
    file: UploadFile,
    detect_mode: str = "auto",
    calibrate_empty: bool = False,
    polygons_json: str | None = None,
    baselines_json: str | None = None,
    simulate_blur: bool = False,
) -> SlotLabResultOut:
    """Chạy nhận diện ô trống B1..B4 thử nghiệm trên ảnh tĩnh trong AI Lab (không ghi DB)."""
    frame_bgr = _decode_uploaded_image(file, simulate_blur=simulate_blur)
    polys = _normalize_lab_polygons(polygons_json)
    mode = detect_mode if detect_mode in {"auto", "yolo", "baseline"} else "auto"
    baselines = calibrate_polygons_dict(frame_bgr, polys) if calibrate_empty else _normalize_lab_baselines(baselines_json)
    eval_res = evaluate_polygons_dict(frame_bgr, polys, baselines=baselines, detect_mode=mode)
    return _build_slot_lab_out(eval_res, mode, baselines=baselines if calibrate_empty else None)


def test_slot_camera_ai(
    camera_id: int,
    camera_manager: CameraStreamManager,
    detect_mode: str = "auto",
    polygons: dict[str, list[list[float]]] | None = None,
    baselines: dict[str, dict] | None = None,
    calibrate_empty: bool = False,
) -> SlotLabResultOut:
    """Chạy hoặc calibrate nhận diện ô trống B1..B4 trực tiếp trên camera sandbox trong AI Lab."""
    frame_bgr = camera_manager.grab_latest_frame(camera_id, timeout_sec=2.5)
    mode = detect_mode if detect_mode in {"auto", "yolo", "baseline"} else "auto"
    if frame_bgr is None:
        if calibrate_empty:
            raise HTTPException(status_code=400, detail="Camera frame is not available yet")
        return SlotLabResultOut(
            frame_available=False,
            camera_id=camera_id,
            detect_mode=mode,
            tested_at=datetime.utcnow(),
        )
    polys = _normalize_lab_polygons(polygons)
    clean_base = calibrate_polygons_dict(frame_bgr, polys) if calibrate_empty else _normalize_lab_baselines(baselines)
    eval_res = evaluate_polygons_dict(frame_bgr, polys, baselines=clean_base, detect_mode=mode)
    return _build_slot_lab_out(
        eval_res,
        mode,
        camera_id=camera_id,
        baselines=clean_base if calibrate_empty else None,
    )


