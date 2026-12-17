from __future__ import annotations

import json

import cv2
import numpy as np

from app.core.config import get_settings
from app.services.onnx_utils import (
    ORT_AVAILABLE as _ORT_OK,
    create_cpu_session,
    letterbox,
    nms,
    ort,
    resolve_model_file,
    scale_boxes,
    xywh2xyxy,
)
from app.services.plate_recognizer import PlateDetection, normalize_plate

# Sửa lỗi nhầm hình dạng chữ/số kinh điển cho biển số VN theo vị trí ngữ pháp:
# - Vị trí 0..1 (mã tỉnh) & 4..cuối (cụm số): luôn là chữ số ở các định dạng VN phổ thông
#   (ô tô 4/5 số, LD/AF/NN, xe máy 1-2 chữ + 4-5 số).
# - Giữ nguyên vị trí 3 vì có thể là số ("51A-76328", "29Y3-03658") hoặc chữ thứ 2 ("50LD-054", "98AF-00127").
_LETTER_TO_DIGIT = {
    "B": "8",
    "O": "0",
    "D": "0",
    "Q": "0",
    "I": "1",
    "L": "1",
    "Z": "2",
    "S": "5",
    "G": "6",
}
_DIGIT_TO_SERIES_LETTER = {
    "8": "B",
    "0": "D",
    "5": "S",
    "2": "Z",
    "6": "G",
}


def _decode(
    output: np.ndarray,
    conf_thres: float,
    iou_thres: float,
    class_agnostic: bool = False,
) -> list[tuple[np.ndarray, float, int]]:
    """Decode raw output YOLOv5 (1, N, 5+nc) -> list[(box_xyxy, score, class_id)] đã qua NMS."""
    preds = output[0]
    obj_conf = preds[:, 4]
    preds = preds[obj_conf > conf_thres]
    if preds.shape[0] == 0:
        return []

    class_confs = preds[:, 5:]
    class_ids = class_confs.argmax(axis=1)
    scores = preds[:, 4] * class_confs.max(axis=1)

    keep_mask = scores > conf_thres
    preds, scores, class_ids = preds[keep_mask], scores[keep_mask], class_ids[keep_mask]
    if preds.shape[0] == 0:
        return []

    boxes_xyxy = xywh2xyxy(preds[:, :4])

    per_class: list[tuple[np.ndarray, float, int]] = []
    for cls in np.unique(class_ids):
        cls_mask = class_ids == cls
        cls_boxes = boxes_xyxy[cls_mask]
        cls_scores = scores[cls_mask]
        for idx in nms(cls_boxes, cls_scores, iou_thres):
            per_class.append((cls_boxes[idx], float(cls_scores[idx]), int(cls)))

    if not class_agnostic or len(per_class) <= 1:
        return per_class

    all_boxes = np.array([item[0] for item in per_class], dtype=np.float32)
    all_scores = np.array([item[1] for item in per_class], dtype=np.float32)
    keep_idx = nms(all_boxes, all_scores, min(iou_thres, 0.40))
    return [per_class[i] for i in keep_idx]


def _compute_skew_angle(img_bgr: np.ndarray) -> float:
    """Ước lượng góc lệch của biển số qua Hough line trên cạnh viền (giống utils_rotate.compute_skew gốc)."""
    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
    gray = cv2.medianBlur(gray, 3)
    edges = cv2.Canny(gray, 30, 100, apertureSize=3)
    h, w = gray.shape[:2]
    lines = cv2.HoughLinesP(edges, 1, np.pi / 180, 30, minLineLength=w / 1.5, maxLineGap=h / 4)
    if lines is None:
        return 0.0

    angles = []
    for line in lines:
        x1, y1, x2, y2 = line[0]
        angle = np.degrees(np.arctan2(y2 - y1, x2 - x1))
        if abs(angle) <= 30:
            angles.append(angle)
    if not angles:
        return 0.0
    return float(np.mean(angles))


def _deskew(img_bgr: np.ndarray) -> np.ndarray | None:
    angle = _compute_skew_angle(img_bgr)
    if abs(angle) < 0.5:
        return None
    h, w = img_bgr.shape[:2]
    center = (w / 2, h / 2)
    matrix = cv2.getRotationMatrix2D(center, angle, 1.0)
    return cv2.warpAffine(img_bgr, matrix, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


def _apply_clahe(img_bgr: np.ndarray, clip_limit: float = 2.2) -> np.ndarray:
    """Cân bằng tương phản cục bộ trên kênh sáng LAB - dùng cho cả crop và fallback ảnh tối."""
    lab = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2LAB)
    l, a, b = cv2.split(lab)
    l = cv2.createCLAHE(clipLimit=clip_limit, tileGridSize=(8, 8)).apply(l)
    return cv2.cvtColor(cv2.merge([l, a, b]), cv2.COLOR_LAB2BGR)


def _upscale_crop(img_bgr: np.ndarray, stretch_y: float = 1.0) -> np.ndarray:
    """Phóng to crop nhỏ bằng CUBIC; tùy chọn giãn dọc cho biển 1 dòng hẹp (xe mô hình/cam xa)."""
    h, w = img_bgr.shape[:2]
    if h <= 0 or w <= 0:
        return img_bgr
    scale = max(1.0, min(4.0, max(280.0 / w, 96.0 / h)))
    new_w = max(1, int(w * scale))
    new_h = max(1, int(h * scale * stretch_y))
    if new_w == w and new_h == h:
        return img_bgr
    return cv2.resize(img_bgr, (new_w, new_h), interpolation=cv2.INTER_CUBIC)


def _enhance_for_ocr(
    img_bgr: np.ndarray,
    stretch_y: float = 1.0,
    sharpen: bool = True,
) -> np.ndarray:
    """Tăng cường crop biển thiếu sáng/tương phản kém/chữ hẹp trước khi OCR."""
    out = _upscale_crop(img_bgr, stretch_y=stretch_y)
    out = _apply_clahe(out, clip_limit=2.2)
    if sharpen:
        blur = cv2.GaussianBlur(out, (0, 0), 1.0)
        out = cv2.addWeighted(out, 1.5, blur, -0.5, 0)
    return out


def _crop_with_margin(
    frame_bgr: np.ndarray,
    box: np.ndarray,
    px_ratio: float,
    py_ratio: float,
    min_pad: int = 4,
) -> np.ndarray:
    """Cắt vùng biển kèm lề theo tỷ lệ (`px_ratio == py_ratio == 0` để lấy sát đúng box)."""
    fh, fw = frame_bgr.shape[:2]
    x1, y1, x2, y2 = (int(v) for v in box)
    if x2 <= x1 or y2 <= y1:
        return np.empty((0, 0, 3), dtype=frame_bgr.dtype)
    bw, bh = max(1, x2 - x1), max(1, y2 - y1)
    px = max(min_pad, int(bw * px_ratio)) if px_ratio > 0 else 0
    py = max(min_pad, int(bh * py_ratio)) if py_ratio > 0 else 0
    return frame_bgr[max(0, y1 - py):min(fh, y2 + py), max(0, x1 - px):min(fw, x2 + px)]


def _inset_crop(crop: np.ndarray, rx: float = 0.04, ry: float = 0.08) -> np.ndarray:
    """Cắt bớt viền khung/cản sát mép crop để không dính bóng đen vào ký tự đầu/cuối."""
    h, w = crop.shape[:2]
    if h < 20 or w < 48:
        return crop
    dx = int(round(w * rx))
    dy = int(round(h * ry))
    if w - 2 * dx < 24 or h - 2 * dy < 12:
        return crop
    return crop[dy : h - dy, dx : w - dx]


def _normalize_bw(img_bgr: np.ndarray, gamma: float = 1.0, thin_strokes: bool = False) -> np.ndarray:
    """Chuẩn hóa sáng tối theo bách phân vị trên thang xám, giảm nhiễu ám màu nền trắng/vàng."""
    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
    lo, hi = np.percentile(gray, [3, 96])
    norm = np.clip((gray.astype(np.float32) - lo) * (255.0 / max(12.0, hi - lo)), 0, 255).astype(np.uint8)
    if gamma != 1.0:
        norm = np.clip(((norm / 255.0) ** gamma) * 255.0, 0, 255).astype(np.uint8)
    if thin_strokes:
        norm = cv2.dilate(norm, np.ones((2, 2), np.uint8), iterations=1)
    return cv2.cvtColor(norm, cv2.COLOR_GRAY2BGR)


def _is_dark_or_blue_plate(crop: np.ndarray) -> bool:
    """Nhận biết biển nền xanh/tối chữ trắng (vd biển công vụ VN) qua vùng giữa của crop."""
    h, w = crop.shape[:2]
    if h < 8 or w < 16:
        return False
    inner = crop[int(h * 0.22) : max(int(h * 0.22) + 1, int(h * 0.78)), int(w * 0.14) : max(int(w * 0.14) + 1, int(w * 0.86))]
    hsv = cv2.cvtColor(inner, cv2.COLOR_BGR2HSV)
    med_h = float(np.median(hsv[:, :, 0]))
    med_s = float(np.median(hsv[:, :, 1]))
    med_v = float(np.median(hsv[:, :, 2]))
    med_g = float(np.median(cv2.cvtColor(inner, cv2.COLOR_BGR2GRAY)))
    return (med_g < 105.0) or (85.0 <= med_h <= 135.0 and med_s >= 70.0 and med_v < 165.0)


def _invert_dark_plate_variants(crop: np.ndarray) -> list[np.ndarray]:
    """Đảo cực biển xanh/nền tối thành chữ đen trên nền sáng (dùng kênh Red tách nền xanh rất nét)."""
    trimmed = _inset_crop(crop, rx=0.05, ry=0.10)
    hsv = cv2.cvtColor(trimmed, cv2.COLOR_BGR2HSV)
    med_h = float(np.median(hsv[:, :, 0]))
    med_s = float(np.median(hsv[:, :, 1]))
    src_chan = trimmed[:, :, 2] if (85.0 <= med_h <= 135.0 and med_s >= 60.0) else cv2.cvtColor(trimmed, cv2.COLOR_BGR2GRAY)
    lo, hi = np.percentile(src_chan, [8, 96])
    norm = np.clip((src_chan.astype(np.float32) - lo) * (255.0 / max(15.0, hi - lo)), 0, 255).astype(np.uint8)
    inv_chan_bgr = cv2.cvtColor(255 - norm, cv2.COLOR_GRAY2BGR)
    inv_bgr = cv2.bitwise_not(trimmed)
    return [
        inv_chan_bgr,
        cv2.resize(inv_chan_bgr, None, fx=1.0, fy=1.28, interpolation=cv2.INTER_CUBIC),
        cv2.resize(inv_bgr, None, fx=1.0, fy=1.28, interpolation=cv2.INTER_CUBIC),
        _apply_clahe(inv_chan_bgr, clip_limit=2.0),
    ]


def _correct_vn_plate_chars(plate: str) -> str:
    """Sửa nhầm chữ/số theo vị trí ngữ pháp biển VN (vd B->8 ở cụm số cuối) cho biển 7-9 ký tự."""
    if not (7 <= len(plate) <= 9):
        return plate
    chars = list(plate)
    if any(c.isdigit() or c in _LETTER_TO_DIGIT for c in chars[:2]):
        for i in (0, 1):
            if chars[i] in _LETTER_TO_DIGIT:
                chars[i] = _LETTER_TO_DIGIT[chars[i]]

    if not (chars[0].isdigit() and chars[1].isdigit()):
        return "".join(chars)

    # Chỉ ép vị trí 2 thành chữ khi phần đuôi từ vị trí 4 trở đi toàn là số (hoặc ký tự số bị nhầm),
    # tránh ảnh hưởng định dạng hiếm như ngoại giao NN-123-LL-45.
    tail_numeric = all(c.isdigit() or c in _LETTER_TO_DIGIT for c in chars[4:])
    if tail_numeric and chars[2] in _DIGIT_TO_SERIES_LETTER:
        chars[2] = _DIGIT_TO_SERIES_LETTER[chars[2]]

    if chars[2].isalpha():
        for i in range(4, len(chars)):
            if chars[i] in _LETTER_TO_DIGIT:
                chars[i] = _LETTER_TO_DIGIT[chars[i]]

    return "".join(chars)


def _assemble_plate_text(chars: list[tuple[float, float, float, str]]) -> str:
    """chars: (x_center, y_center, box_height, char). Tự nhận diện biển 1 dòng / 2 dòng như helper.py gốc."""
    if not chars:
        return ""
    chars = sorted(chars, key=lambda c: c[0])
    if len(chars) == 1:
        return chars[0][3]

    x1, y1 = chars[0][0], chars[0][1]
    x2, y2 = chars[-1][0], chars[-1][1]
    avg_h = sum(c[2] for c in chars) / len(chars)

    def line_y(x: float) -> float:
        if x2 == x1:
            return y1
        return y1 + (y2 - y1) * (x - x1) / (x2 - x1)

    is_two_line = any(abs(c[1] - line_y(c[0])) > avg_h * 0.6 for c in chars)
    if not is_two_line:
        return "".join(c[3] for c in chars)

    y_mid = (min(c[1] for c in chars) + max(c[1] for c in chars)) / 2
    top_row = sorted((c for c in chars if c[1] <= y_mid), key=lambda c: c[0])
    bottom_row = sorted((c for c in chars if c[1] > y_mid), key=lambda c: c[0])
    return "".join(c[3] for c in top_row) + "-" + "".join(c[3] for c in bottom_row)


class YoloOnnxPlateRecognizer:
    """
    ANPR 2 giai đoạn (port từ Marsmallotr/License-Plate-Recognition, chạy bằng ONNX Runtime):
    1. YOLOv5 detect vùng biển số (1 class "license_plate").
    2. YOLOv5 thứ 2 detect TỪNG KÝ TỰ như 1 object riêng (không phải OCR đọc chuỗi)
       - chính xác hơn OCR tổng quát vì bộ ký tự biển số cố định (0-9 + ~20 chữ).
    Cả 2 model không có NMS sẵn trong graph ONNX -> tự decode + NMS bằng numpy.
    """

    # Biển VN thật tối thiểu 7 ký tự, biển ô tô/xe máy 5 số chuẩn dài 8-9 ký tự.
    _MIN_PLAUSIBLE_CHARS = 7
    _TARGET_CAR_CHARS = 8
    _MIN_OCR_AVG_CONF = 0.50

    def __init__(self) -> None:
        if not _ORT_OK:
            raise RuntimeError("onnxruntime chưa được cài (pip install onnxruntime)")

        settings = get_settings()
        detector_path = resolve_model_file(settings.plate_detector_model, settings.ai_models_dir)
        ocr_path = resolve_model_file(settings.plate_ocr_model, settings.ai_models_dir)

        if not detector_path:
            raise FileNotFoundError(f"Không tìm thấy plate detector model: {settings.plate_detector_model}")
        if not ocr_path:
            raise FileNotFoundError(f"Không tìm thấy plate OCR model: {settings.plate_ocr_model}")

        self._det_session = create_cpu_session(detector_path)
        self._ocr_session = create_cpu_session(ocr_path)
        self._det_names = self._read_names(self._det_session)
        self._ocr_names = self._read_names(self._ocr_session)

        self._imgsz = settings.plate_detector_imgsz
        self._det_conf = settings.plate_detector_conf
        self._ocr_conf = settings.plate_ocr_conf
        self._iou = 0.45
        self._max_boxes = max(1, settings.plate_detector_max_boxes)

    @staticmethod
    def _read_names(session: "ort.InferenceSession") -> dict[int, str]:
        raw = session.get_modelmeta().custom_metadata_map.get("names", "{}")
        return {int(k): v for k, v in json.loads(raw).items()}

    def _run(
        self,
        session: "ort.InferenceSession",
        img_bgr: np.ndarray,
        conf_thres: float,
        class_agnostic: bool = False,
    ) -> list[tuple[np.ndarray, float, int]]:
        letterboxed, ratio, pad, _ = letterbox(img_bgr, self._imgsz)
        blob = letterboxed[:, :, ::-1].transpose(2, 0, 1).astype(np.float32) / 255.0
        blob = np.expand_dims(blob, axis=0)
        input_name = session.get_inputs()[0].name
        output = session.run(None, {input_name: blob})[0]

        detections = _decode(output, conf_thres, self._iou, class_agnostic=class_agnostic)
        results = []
        for box, conf, cls in detections:
            scaled = scale_boxes(box.reshape(1, 4), ratio, pad, img_bgr.shape[:2])[0]
            results.append((scaled, conf, cls))
        return results

    def _filter_char_detections(
        self,
        char_detections: list[tuple[np.ndarray, float, int]],
        strong_conf: float,
        rescue_conf: float,
    ) -> list[tuple[np.ndarray, float, str]]:
        """Giữ ký tự tự tin cao làm neo; chỉ cứu ký tự yếu (vd số 6 mờ) ở đúng khe trống cùng kích thước."""
        named: list[tuple[np.ndarray, float, str]] = []
        for box, conf, cls in char_detections:
            ch = self._ocr_names.get(cls, "")
            if ch:
                named.append((box, float(conf), ch))
        if not named:
            return []

        strong = [item for item in named if item[1] >= strong_conf]
        if len(strong) < 4:
            strong = [item for item in named if item[1] >= min(strong_conf, 0.45)]
            if len(strong) < 4:
                return [item for item in named if item[1] >= self._ocr_conf]

        med_h = max(1.0, float(np.median([float(b[3] - b[1]) for b, _, _ in strong])))
        med_w = max(1.0, float(np.median([float(b[2] - b[0]) for b, _, _ in strong])))

        selected = list(strong)
        for box, conf, ch in named:
            if conf >= strong_conf or conf < rescue_conf:
                continue
            ch_h = float(box[3] - box[1])
            if not (0.55 * med_h <= ch_h <= 1.60 * med_h):
                continue
            cx = float((box[0] + box[2]) / 2.0)
            cy = float((box[1] + box[3]) / 2.0)
            overlaps_same_row = any(
                abs(cx - float((sb[0] + sb[2]) / 2.0)) < 0.42 * med_w
                and abs(cy - float((sb[1] + sb[3]) / 2.0)) < 0.55 * med_h
                for sb, _, _ in selected
            )
            if not overlaps_same_row:
                selected.append((box, conf, ch))
        return selected

    def _ocr_candidate(self, candidate: np.ndarray) -> tuple[str, float, int, float]:
        """Chạy OCR (class-agnostic NMS + rescue) trả (norm_plate, avg_conf, char_count, min_conf)."""
        if candidate.size == 0:
            return "", 0.0, 0, 0.0

        strong_conf = min(self._ocr_conf, 0.50)
        rescue_conf = max(0.24, min(strong_conf - 0.18, self._ocr_conf - 0.32))
        char_detections = self._run(self._ocr_session, candidate, rescue_conf, class_agnostic=True)
        chosen = self._filter_char_detections(char_detections, strong_conf=strong_conf, rescue_conf=rescue_conf)
        if not chosen:
            return "", 0.0, 0, 0.0

        chars: list[tuple[float, float, float, str]] = []
        confs: list[float] = []
        for box, conf, ch in chosen:
            chars.append((
                float((box[0] + box[2]) / 2.0),
                float((box[1] + box[3]) / 2.0),
                float(box[3] - box[1]),
                ch,
            ))
            confs.append(conf)

        raw_text = _assemble_plate_text(chars)
        norm_plate = _correct_vn_plate_chars(normalize_plate(raw_text))
        avg_conf = sum(confs) / len(confs)
        return norm_plate, avg_conf, len(norm_plate), min(confs)

    @staticmethod
    def _is_better_result(
        cand: tuple[str, float, int, float],
        best: tuple[str, float, int, float],
    ) -> bool:
        """Ưu tiên candidate hợp lệ 7-9 ký tự, đủ ký tự hơn (cứu 8 vs thiếu còn 7) và tự tin cao hơn."""
        c_plate, c_avg, c_cnt, c_min = cand
        b_plate, b_avg, b_cnt, b_min = best
        if not c_plate:
            return False
        if not b_plate:
            return True

        c_valid = 7 <= c_cnt <= 9 and c_avg >= 0.50
        b_valid = 7 <= b_cnt <= 9 and b_avg >= 0.50
        if c_valid != b_valid:
            return c_valid

        if c_cnt != b_cnt:
            if c_cnt > b_cnt:
                # Cứu biển bị thiếu thành <=7 ký tự -> luôn ưu tiên bản 8 ký tự tự tin;
                # còn từ 8 -> 9 chỉ nhận nếu thật sự sắc nét (tránh râu/chấm biến thành ký tự thứ 9).
                if b_cnt <= 7:
                    return c_avg >= 0.55 or c_avg >= b_avg - 0.05
                return c_cnt <= 9 and c_min >= 0.68 and c_avg >= b_avg + 0.03
            return b_avg < 0.52 and c_avg >= b_avg + 0.12

        return (c_avg, c_min) > (b_avg, b_min)

    def _detect_zoomed_out(self, frame_bgr: np.ndarray) -> list[tuple[np.ndarray, float, int]]:
        """Thêm viền xám rộng quanh frame khi xe dí sát camera khiến biển to vượt phân bố huấn luyện."""
        fh, fw = frame_bgr.shape[:2]
        if fh <= 0 or fw <= 0:
            return []
        pad_y = max(48, int(round(fh * 0.60)))
        pad_x = max(48, int(round(fw * 0.60)))
        padded = cv2.copyMakeBorder(
            frame_bgr,
            pad_y,
            pad_y,
            pad_x,
            pad_x,
            cv2.BORDER_CONSTANT,
            value=(128, 128, 128),
        )
        zoom_conf = max(0.38, self._det_conf - 0.12)
        raw_boxes = self._run(self._det_session, padded, zoom_conf)
        mapped: list[tuple[np.ndarray, float, int]] = []
        for box, conf, cls in raw_boxes:
            x1 = max(0.0, float(box[0]) - pad_x)
            y1 = max(0.0, float(box[1]) - pad_y)
            x2 = min(float(fw), float(box[2]) - pad_x)
            y2 = min(float(fh), float(box[3]) - pad_y)
            if (x2 - x1) >= 16.0 and (y2 - y1) >= 8.0:
                mapped.append((np.array([x1, y1, x2, y2], dtype=np.float32), conf, cls))
        return mapped

    def _read_plate_text(
        self,
        plate_crop: np.ndarray,
        wide_crop: np.ndarray | None = None,
    ) -> tuple[str, float]:
        is_dark = _is_dark_or_blue_plate(plate_crop)
        trimmed = _inset_crop(plate_crop, rx=0.04, ry=0.08)

        candidates: list[np.ndarray] = []
        if is_dark:
            candidates.extend(_invert_dark_plate_variants(plate_crop))
            candidates.extend([plate_crop, trimmed])
        else:
            candidates.extend([plate_crop, trimmed])
            deskewed = _deskew(trimmed)
            if deskewed is not None:
                candidates.append(deskewed)

        best: tuple[str, float, int, float] = ("", 0.0, 0, 0.0)
        for candidate in candidates:
            cur = self._ocr_candidate(candidate)
            if self._is_better_result(cur, best):
                best = cur

        # Fast-path: đã đọc đủ 8+ ký tự mượt và đều (min >= 0.58, avg >= 0.76) thì dừng sớm cho nhanh.
        if best[2] >= self._TARGET_CAR_CHARS and best[3] >= 0.58 and best[1] >= 0.76:
            return best[0], best[1]

        extra_candidates: list[np.ndarray] = []
        if not is_dark:
            # Biển 1 dòng hẹp ngang hoặc nén phông (30G-519.64, 51A-763.28): giãn dọc 1.35x & chuẩn hóa xám.
            bh, bw = trimmed.shape[:2]
            if bw / max(1, bh) >= 1.8:
                extra_candidates.append(cv2.resize(trimmed, None, fx=1.0, fy=1.35, interpolation=cv2.INTER_CUBIC))
                extra_candidates.append(cv2.resize(_normalize_bw(trimmed), None, fx=1.0, fy=1.35, interpolation=cv2.INTER_CUBIC))
            else:
                extra_candidates.append(_normalize_bw(trimmed))
                extra_candidates.append(_enhance_for_ocr(trimmed, stretch_y=1.0, sharpen=True))

        # Chỉ mở rộng margin ngoài nếu crop sát chưa đọc đủ chuỗi (hiếm khi box cắt phạm ký tự mép).
        if (best[2] < self._MIN_PLAUSIBLE_CHARS or best[1] < 0.62) and wide_crop is not None and wide_crop.size > 0:
            if not is_dark:
                extra_candidates.append(wide_crop)
            extra_candidates.append(_enhance_for_ocr(wide_crop, stretch_y=1.25 if wide_crop.shape[1] / max(1, wide_crop.shape[0]) >= 2.0 else 1.0, sharpen=True))
            if not is_dark:
                extra_candidates.extend(_invert_dark_plate_variants(wide_crop)[:2])

        for candidate in extra_candidates:
            cur = self._ocr_candidate(candidate)
            if self._is_better_result(cur, best):
                best = cur
            if best[2] >= self._TARGET_CAR_CHARS and best[3] >= 0.72 and best[1] >= 0.82:
                break

        return best[0], best[1]

    def _evaluate_boxes(
        self,
        frame_bgr: np.ndarray,
        plate_boxes: list[tuple[np.ndarray, float, int]],
    ) -> list[PlateDetection]:
        candidates = sorted(plate_boxes, key=lambda item: item[1], reverse=True)[: self._max_boxes]
        results: list[PlateDetection] = []
        seen: set[str] = set()
        for box, det_conf, _cls in candidates:
            x1, y1, x2, y2 = (int(v) for v in box)
            if x2 <= x1 or y2 <= y1:
                continue

            exact_crop = _crop_with_margin(frame_bgr, box, px_ratio=0.0, py_ratio=0.0, min_pad=0)
            wide_crop = _crop_with_margin(frame_bgr, box, px_ratio=0.04, py_ratio=0.06, min_pad=2)
            if exact_crop.size == 0:
                continue

            try:
                plate, ocr_conf = self._read_plate_text(exact_crop, wide_crop=wide_crop)
            except Exception:
                continue

            if not plate or len(plate) < self._MIN_PLAUSIBLE_CHARS or len(plate) > 12:
                continue
            if ocr_conf < self._MIN_OCR_AVG_CONF:
                continue
            if not any(c.isdigit() for c in plate[:2]):
                continue
            if plate in seen:
                continue
            seen.add(plate)

            confidence = float(det_conf * ocr_conf) if ocr_conf else float(det_conf)
            results.append(PlateDetection(plate=plate, confidence=confidence, box=(x1, y1, x2, y2)))
        return results

    def detect(self, frame_bgr: np.ndarray) -> list[PlateDetection]:
        try:
            work_frame = frame_bgr
            plate_boxes = self._run(self._det_session, work_frame, self._det_conf)
            if not plate_boxes:
                work_frame = _apply_clahe(frame_bgr, clip_limit=2.0)
                fallback_conf = max(0.35, self._det_conf - 0.15)
                plate_boxes = self._run(self._det_session, work_frame, fallback_conf)
        except Exception:
            return []

        results = self._evaluate_boxes(work_frame, plate_boxes) if plate_boxes else []
        if results:
            return results

        # Fallback cuối: thu nhỏ biển bằng viền xám để bắt xe dí sát camera hoặc biển v2 cỡ lớn.
        try:
            zoomed_boxes = self._detect_zoomed_out(frame_bgr)
            if zoomed_boxes:
                return self._evaluate_boxes(frame_bgr, zoomed_boxes)
        except Exception:
            pass
        return []
