from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from app.core.config import get_settings

try:
    import onnxruntime as ort

    ORT_AVAILABLE = True
except ImportError:
    ort = None  # type: ignore[assignment]
    ORT_AVAILABLE = False


def resolve_models_root(models_dir: str | None = None) -> Path:
    """Resolve the active AI models directory relative to `backend/`."""
    settings = get_settings()
    target_dir = models_dir or settings.ai_models_dir
    backend_root = Path(__file__).resolve().parents[2]
    return (backend_root / target_dir).resolve()


def resolve_model_file(filename: str, models_dir: str | None = None) -> Path | None:
    """Locate an ONNX model in the primary store with safe fallback to bundled stores."""
    backend_root = Path(__file__).resolve().parents[2]
    candidates = [resolve_models_root(models_dir) / filename]
    for fallback_rel in ("models_store", "data/models_store"):
        candidate = (backend_root / fallback_rel / filename).resolve()
        if candidate not in candidates:
            candidates.append(candidate)

    for path in candidates:
        if path.is_file():
            return path
    return None


def create_cpu_session(model_path: Path) -> "ort.InferenceSession":
    """Create a thread-bounded CPU ONNXRuntime session."""
    if not ORT_AVAILABLE or ort is None:
        raise RuntimeError("onnxruntime chưa được cài đặt")
    sess_opts = ort.SessionOptions()
    sess_opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    return ort.InferenceSession(str(model_path), sess_options=sess_opts, providers=["CPUExecutionProvider"])


def letterbox(
    img: np.ndarray,
    new_shape: int = 640,
    color: tuple[int, int, int] = (114, 114, 114),
) -> tuple[np.ndarray, float, tuple[int, int], tuple[int, int]]:
    """Resize and symmetrically pad an image to `new_shape x new_shape`.

    Returns `(padded_bgr, scale_ratio, (pad_left, pad_top), (resized_w, resized_h))`.
    """
    h, w = img.shape[:2]
    ratio = min(new_shape / h, new_shape / w)
    new_w, new_h = int(round(w * ratio)), int(round(h * ratio))
    dw, dh = (new_shape - new_w) / 2.0, (new_shape - new_h) / 2.0

    resized = cv2.resize(img, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
    top, bottom = int(round(dh - 0.1)), int(round(dh + 0.1))
    left, right = int(round(dw - 0.1)), int(round(dw + 0.1))
    padded = cv2.copyMakeBorder(resized, top, bottom, left, right, cv2.BORDER_CONSTANT, value=color)
    return padded, ratio, (left, top), (new_w, new_h)


def xywh2xyxy(x: np.ndarray) -> np.ndarray:
    """Convert center-format boxes `[cx, cy, w, h]` to corners `[x1, y1, x2, y2]`."""
    y = np.copy(x)
    y[:, 0] = x[:, 0] - x[:, 2] / 2.0
    y[:, 1] = x[:, 1] - x[:, 3] / 2.0
    y[:, 2] = x[:, 0] + x[:, 2] / 2.0
    y[:, 3] = x[:, 1] + x[:, 3] / 2.0
    return y


def nms(boxes: np.ndarray, scores: np.ndarray, iou_threshold: float) -> list[int]:
    """Pure-numpy non-maximum suppression returning retained row indices."""
    x1, y1, x2, y2 = boxes[:, 0], boxes[:, 1], boxes[:, 2], boxes[:, 3]
    areas = np.maximum(0.0, x2 - x1) * np.maximum(0.0, y2 - y1)
    order = scores.argsort()[::-1]
    keep: list[int] = []
    while order.size > 0:
        i = int(order[0])
        keep.append(i)
        xx1 = np.maximum(x1[i], x1[order[1:]])
        yy1 = np.maximum(y1[i], y1[order[1:]])
        xx2 = np.minimum(x2[i], x2[order[1:]])
        yy2 = np.minimum(y2[i], y2[order[1:]])
        inter = np.maximum(0.0, xx2 - xx1) * np.maximum(0.0, yy2 - yy1)
        iou = inter / (areas[i] + areas[order[1:]] - inter + 1e-9)
        order = order[1:][iou <= iou_threshold]
    return keep


def scale_boxes(
    boxes: np.ndarray,
    ratio: float,
    pad: tuple[float, float],
    orig_shape: tuple[int, int],
) -> np.ndarray:
    """Map letterbox-space `[x1, y1, x2, y2]` boxes back onto original `(h, w)` coordinates."""
    scaled = boxes.copy()
    scaled[:, [0, 2]] -= pad[0]
    scaled[:, [1, 3]] -= pad[1]
    scaled[:, :4] /= ratio
    scaled[:, 0] = scaled[:, 0].clip(0, orig_shape[1])
    scaled[:, 1] = scaled[:, 1].clip(0, orig_shape[0])
    scaled[:, 2] = scaled[:, 2].clip(0, orig_shape[1])
    scaled[:, 3] = scaled[:, 3].clip(0, orig_shape[0])
    return scaled
