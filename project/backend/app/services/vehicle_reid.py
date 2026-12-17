from __future__ import annotations

import threading
from dataclasses import dataclass

import cv2
import numpy as np

from app.services.onnx_utils import (
    ORT_AVAILABLE,
    create_cpu_session,
    resolve_model_file,
)

_REID_MODEL_NAME = "vehicle_reid_0001.onnx"
_INPUT_SIZE = (208, 208)


@dataclass(frozen=True)
class ReIdComparison:
    """Kết quả đối chiếu ngoại hình xe (ONNX Vehicle Re-ID + histogram không gian HSV)."""

    similarity_pct: float
    osnet_cosine: float
    hist_similarity: float
    used_onnx: bool


class _VehicleReIdBundle:
    """Lazy-load model ONNX `vehicle_reid_0001.onnx` (OSNet-AIN Vehicle Re-ID)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._initialized = False
        self.session = None
        self.input_name = "input"

    def ensure_loaded(self) -> None:
        if self._initialized or not ORT_AVAILABLE:
            return
        with self._lock:
            if self._initialized:
                return
            self._load_locked()

    def reload(self) -> None:
        with self._lock:
            self.session = None
            self._initialized = False
            if ORT_AVAILABLE:
                self._load_locked()

    def _load_locked(self) -> None:
        model_path = resolve_model_file(_REID_MODEL_NAME)
        if model_path is not None:
            try:
                self.session = create_cpu_session(model_path)
                self.input_name = self.session.get_inputs()[0].name
            except Exception:
                self.session = None
        self._initialized = True


_REID = _VehicleReIdBundle()


def reload_reid_model() -> None:
    _REID.reload()


def is_reid_model_available() -> bool:
    _REID.ensure_loaded()
    return _REID.session is not None


def _crop_vehicle(
    frame_bgr: np.ndarray,
    vehicle_box: tuple[int, int, int, int] | None,
) -> np.ndarray:
    h, w = frame_bgr.shape[:2]
    if vehicle_box is not None:
        x1, y1, x2, y2 = vehicle_box
        x1_c = max(0, min(w - 1, int(x1)))
        y1_c = max(0, min(h - 1, int(y1)))
        x2_c = max(x1_c + 1, min(w, int(x2)))
        y2_c = max(y1_c + 1, min(h, int(y2)))
        if (x2_c - x1_c) >= 32 and (y2_c - y1_c) >= 32:
            return frame_bgr[y1_c:y2_c, x1_c:x2_c]

    y1 = int(h * 0.08)
    y2 = max(y1 + 1, int(h * 0.92))
    x1 = int(w * 0.08)
    x2 = max(x1 + 1, int(w * 0.92))
    return frame_bgr[y1:y2, x1:x2]


def _sharpen_bgr(crop: np.ndarray) -> np.ndarray:
    gaussian = cv2.GaussianBlur(crop, (0, 0), 2.0)
    return cv2.addWeighted(crop, 1.5, gaussian, -0.5, 0)


def _l2_normalize(vec: np.ndarray) -> np.ndarray:
    norm = float(np.linalg.norm(vec))
    if norm <= 1e-8:
        return vec
    return vec / norm


def extract_vehicle_embedding(
    frame_bgr: np.ndarray,
    vehicle_box: tuple[int, int, int, int] | None = None,
    *,
    sharpen: bool = False,
) -> np.ndarray | None:
    """Trích xuất vector đặc trưng 512 chiều từ `vehicle_reid_0001.onnx` (đầu vào RGB [0..255] 208x208)."""
    _REID.ensure_loaded()
    if _REID.session is None or frame_bgr is None or frame_bgr.size == 0:
        return None

    crop = _crop_vehicle(frame_bgr, vehicle_box)
    if sharpen:
        crop = _sharpen_bgr(crop)

    resized = cv2.resize(crop, _INPUT_SIZE, interpolation=cv2.INTER_LINEAR)
    rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB).astype(np.float32)
    blob = np.transpose(rgb, (2, 0, 1))[None, ...]  # (1, 3, 208, 208)

    try:
        out = _REID.session.run(None, {_REID.input_name: blob})[0]
    except Exception:
        return None

    vec = np.asarray(out, dtype=np.float32).reshape(-1)
    if vec.size == 0:
        return None
    return _l2_normalize(vec)


def extract_spatial_hist(
    frame_bgr: np.ndarray,
    vehicle_box: tuple[int, int, int, int] | None = None,
) -> np.ndarray:
    """Histogram HSV theo lưới 2x2 (Hellinger-embedded) giữ được phân bố màu theo vùng thân xe."""
    crop = _crop_vehicle(frame_bgr, vehicle_box)
    resized = cv2.resize(crop, (160, 160), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(resized, cv2.COLOR_BGR2HSV)

    h_mid, w_mid = 80, 80
    quads = (
        hsv[0:h_mid, 0:w_mid],
        hsv[0:h_mid, w_mid:160],
        hsv[h_mid:160, 0:w_mid],
        hsv[h_mid:160, w_mid:160],
    )
    parts: list[np.ndarray] = []
    for quad in quads:
        hs = cv2.calcHist([quad], [0, 1], None, [12, 8], [0, 180, 0, 256]).reshape(-1)
        hs_sum = float(hs.sum())
        if hs_sum > 0:
            hs = hs / hs_sum

        v = cv2.calcHist([quad], [2], None, [8], [0, 256]).reshape(-1)
        v_sum = float(v.sum())
        if v_sum > 0:
            v = v / v_sum

        parts.append(np.sqrt(np.concatenate([0.72 * hs, 0.28 * v])))

    return _l2_normalize(np.concatenate(parts).astype(np.float32))


def compare_vehicle_appearance(
    frame_a: np.ndarray,
    frame_b: np.ndarray,
    box_a: tuple[int, int, int, int] | None = None,
    box_b: tuple[int, int, int, int] | None = None,
) -> ReIdComparison:
    """
    So sánh 2 ảnh xe cùng góc (Cam Vào vs Cam Ra) bằng ONNX OSNet-AIN Re-ID + HSV 2x2.
    Tự thử thêm bản tăng nét nhẹ trên ảnh Ra/Vào để vẫn nhận ra xe khi camera bị mờ chuyển động.
    """
    hist_a = extract_spatial_hist(frame_a, box_a)
    hist_b = extract_spatial_hist(frame_b, box_b)
    hist_sim = float(np.clip(np.dot(hist_a, hist_b), 0.0, 1.0))

    emb_a = extract_vehicle_embedding(frame_a, box_a, sharpen=False)
    emb_b = extract_vehicle_embedding(frame_b, box_b, sharpen=False)

    if emb_a is not None and emb_b is not None:
        cos_scores = [float(np.dot(emb_a, emb_b))]
        emb_b_sharp = extract_vehicle_embedding(frame_b, box_b, sharpen=True)
        if emb_b_sharp is not None:
            cos_scores.append(float(np.dot(emb_a, emb_b_sharp)))
        emb_a_sharp = extract_vehicle_embedding(frame_a, box_a, sharpen=True)
        if emb_a_sharp is not None:
            cos_scores.append(float(np.dot(emb_a_sharp, emb_b)))

        # Đối chiếu đồng miền độ mờ (nếu ảnh Ra bị nhòe chuyển động/thiếu sáng)
        a_soft = cv2.GaussianBlur(frame_a, (7, 7), 1.8)
        emb_a_soft = extract_vehicle_embedding(a_soft, box_a, sharpen=False)
        if emb_a_soft is not None:
            cos_scores.append(0.94 * float(np.dot(emb_a_soft, emb_b)))

        b_soft = cv2.GaussianBlur(frame_b, (7, 7), 1.8)
        emb_b_soft = extract_vehicle_embedding(b_soft, box_b, sharpen=False)
        if emb_b_soft is not None:
            cos_scores.append(0.94 * float(np.dot(emb_a, emb_b_soft)))

        raw_cos = max(cos_scores)
        osnet_pos = float(np.clip(raw_cos, 0.0, 1.0))
        combined = 0.65 * osnet_pos + 0.35 * hist_sim
        return ReIdComparison(
            similarity_pct=round(float(np.clip(combined * 100.0, 0.0, 100.0)), 1),
            osnet_cosine=round(raw_cos, 4),
            hist_similarity=round(hist_sim, 4),
            used_onnx=True,
        )

    return ReIdComparison(
        similarity_pct=round(float(np.clip(hist_sim * 100.0, 0.0, 100.0)), 1),
        osnet_cosine=0.0,
        hist_similarity=round(hist_sim, 4),
        used_onnx=False,
    )
