from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


class AiModelFileOut(BaseModel):
    filename: str
    size_bytes: int


class AiStatusOut(BaseModel):
    recognizer_name: str
    models_dir: str
    uploaded_models: list[str]
    model_details: list[AiModelFileOut] = []
    reid_available: bool = False


class AiReloadOut(BaseModel):
    ok: bool = True
    recognizer_name: str
    reid_available: bool
    message: str


class AiModelUploadOut(BaseModel):
    filename: str
    size_bytes: int
    saved_path: str


class AiTestRequest(BaseModel):
    camera_id: int
    mode: str = "general"
    roi: str | None = None


class AiDetectionOut(BaseModel):
    plate: str
    confidence: float | None
    # (x1, y1, x2, y2) trên đúng frame đang stream qua WS cùng camera_id - FE vẽ box lên
    # canvas không cần quy đổi toạ độ (test-camera dùng chung get_latest_frame với WS).
    box: tuple[int, int, int, int] | None = None
    color: str | None = None
    color_hex: str | None = None


class AiTestResultOut(BaseModel):
    camera_id: int
    frame_available: bool
    tested_at: datetime
    detections: list[AiDetectionOut]
    vehicle_type: str | None = None
    vehicle_type_confidence: float | None = None
    vehicle_box: tuple[int, int, int, int] | None = None
    vehicle_color: str | None = None
    color_hex: str | None = None
    color_confidence: float | None = None
    secondary_color: str | None = None
    secondary_hex: str | None = None
    is_two_tone: bool = False
    color_breakdown: list[dict] | None = None
    roi_box: tuple[int, int, int, int] | None = None
    analysis_method: str | None = None
    shell_coverage: float | None = None
    occlusion_ratio: float | None = None


class AiImageTestResultOut(BaseModel):
    filename: str
    width: int
    height: int
    tested_at: datetime
    detections: list[AiDetectionOut]
    vehicle_type: str | None = None
    vehicle_type_confidence: float | None = None
    vehicle_box: tuple[int, int, int, int] | None = None
    vehicle_color: str | None = None
    color_hex: str | None = None
    color_confidence: float | None = None
    secondary_color: str | None = None
    secondary_hex: str | None = None
    is_two_tone: bool = False
    color_breakdown: list[dict] | None = None
    roi_box: tuple[int, int, int, int] | None = None
    analysis_method: str | None = None
    shell_coverage: float | None = None
    occlusion_ratio: float | None = None


class AiReIdPairOut(BaseModel):
    similarity_pct: float
    osnet_cosine: float
    hist_similarity: float
    used_onnx: bool
    color_match: bool
    color_reason: str
    plate_similarity: float | None = None


class AiFourCamComparisonOut(BaseModel):
    entry_front: AiImageTestResultOut | None = None
    entry_rear: AiImageTestResultOut | None = None
    exit_front: AiImageTestResultOut | None = None
    exit_rear: AiImageTestResultOut | None = None
    front_pair: AiReIdPairOut | None = None
    rear_pair: AiReIdPairOut | None = None
    overall_similarity_pct: float | None = None
    entry_plate: str | None = None
    exit_plate: str | None = None
    plate_similarity: float | None = None
    plate_match_mode: str = "NONE"
    is_match: bool
    verdict: str  # "MATCHED", "MISMATCH", "UNCERTAIN"
    reason: str
    reason_en: str | None = None


class SlotLabVehicleBoxOut(BaseModel):
    label: str
    conf: float
    box: tuple[int, int, int, int]


class SlotLabEvalItemOut(BaseModel):
    slot_code: str
    occupied: bool
    yolo_conf: float
    diff_score: float | None = None
    has_baseline: bool = False
    polygon: list[list[float]]


class SlotLabResultOut(BaseModel):
    frame_available: bool = True
    camera_id: int | None = None
    width: int = 0
    height: int = 0
    detect_mode: str = "auto"
    latency_ms: float = 0.0
    yolo_threshold: float = 0.14
    diff_threshold: float = 0.22
    yolo_vehicles: list[SlotLabVehicleBoxOut] = []
    slots: list[SlotLabEvalItemOut] = []
    baselines: dict[str, dict] | None = None
    tested_at: datetime


class SlotLabCameraRequest(BaseModel):
    camera_id: int
    detect_mode: str = "auto"
    polygons: dict[str, list[list[float]]] | None = None
    baselines: dict[str, dict] | None = None

