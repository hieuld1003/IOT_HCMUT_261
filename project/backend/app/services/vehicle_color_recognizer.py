from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np

from app.services.onnx_utils import (
    ORT_AVAILABLE,
    create_cpu_session,
    letterbox,
    nms,
    resolve_model_file,
    xywh2xyxy,
)

# Ngưỡng confidence cho YOLOv11n-seg (COCO) & moto_paint_seg (3 lớp thân vỏ/người/đồ chở)
_YOLO_RAW_CONF = 0.10
_YOLO_IOU = 0.45
_PERSON_CLASS_ID = 0
_COCO_CARGO_CLASS_IDS: tuple[int, ...] = (24, 25, 26, 28)  # backpack, umbrella, handbag, suitcase
_MOTO_SHELL_CLASS_ID = 0
_MOTO_RIDER_CLASS_ID = 1
_MOTO_CARGO_CLASS_ID = 2
_COCO_VEHICLE_LABELS: dict[int, str] = {
    1: "Xe đạp",
    2: "Ô tô",
    3: "Xe máy",
    5: "Xe buýt",
    7: "Xe tải",
}

_VCOR_RAW_CLASSES: tuple[str, ...] = (
    "beige",
    "black",
    "blue",
    "brown",
    "gold",
    "green",
    "grey",
    "orange",
    "pink",
    "purple",
    "red",
    "silver",
    "tan",
    "white",
    "yellow",
)
_VCOR_TO_GROUP: dict[str, str] = {
    "beige": "Be / Kem",
    "black": "Đen",
    "blue": "Xanh dương",
    "brown": "Nâu",
    "gold": "Vàng",
    "green": "Xanh lá",
    "grey": "Xám / Bạc",
    "orange": "Cam",
    "pink": "Hồng",
    "purple": "Tím",
    "red": "Đỏ",
    "silver": "Xám / Bạc",
    "tan": "Be / Kem",
    "white": "Trắng",
    "yellow": "Vàng",
}

COLOR_HEX_MAP: dict[str, str] = {
    "Đỏ": "#E53935",
    "Hồng": "#EC407A",
    "Cam": "#FB8C00",
    "Vàng": "#FDD835",
    "Be / Kem": "#D7C49E",
    "Nâu": "#8D6E63",
    "Xanh lá": "#43A047",
    "Xanh dương": "#1E88E5",
    "Tím": "#8E24AA",
    "Trắng": "#ECEFF1",
    "Xám / Bạc": "#9E9E9E",
    "Đen": "#212121",
    "Không xác định": "#757575",
}
_LAB_COLOR_NAMES: tuple[str, ...] = (
    "Đỏ",
    "Hồng",
    "Cam",
    "Vàng",
    "Be / Kem",
    "Nâu",
    "Xanh lá",
    "Xanh dương",
    "Tím",
    "Trắng",
    "Xám / Bạc",
    "Đen",
)
_CHROMATIC_CLASSES: frozenset[str] = frozenset(
    {"Đỏ", "Hồng", "Cam", "Vàng", "Be / Kem", "Nâu", "Xanh lá", "Xanh dương", "Tím"}
)


@dataclass
class VehicleColorResult:
    """Kết quả nhận diện loại phương tiện và phân tích màu sơn thân vỏ xe."""

    primary_color: str
    secondary_color: str | None = None
    confidence: float = 0.0
    hex_code: str = "#757575"
    secondary_hex: str | None = None
    is_two_tone: bool = False
    roi_box: tuple[int, int, int, int] | None = None
    breakdown: list[dict[str, Any]] = field(default_factory=list)
    vehicle_type: str | None = None
    vehicle_type_confidence: float | None = None
    vehicle_box: tuple[int, int, int, int] | None = None
    analysis_method: str = "onnx_vcor_lab_hybrid"
    shell_coverage: float | None = None
    occlusion_ratio: float | None = None


class _VehicleOnnxBundle:
    """Lazy-load các ONNX model thực tế: `yolo11n-seg.onnx`, `moto_paint_seg.onnx` và `vehicle_color_vcor.onnx`."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._initialized = False
        self.seg_session = None
        self.seg_input: str = "images"
        self.moto_seg_session = None
        self.moto_seg_input: str = "images"
        self.vcor_session = None
        self.vcor_input: str = "input_rgb"

    def ensure_loaded(self) -> None:
        if self._initialized or not ORT_AVAILABLE:
            return
        with self._lock:
            if self._initialized:
                return
            self._load_locked()

    def reload(self) -> None:
        with self._lock:
            self.seg_session = None
            self.moto_seg_session = None
            self.vcor_session = None
            self._initialized = False
            if ORT_AVAILABLE:
                self._load_locked()

    def _load_locked(self) -> None:
        seg_path = resolve_model_file("yolo11n-seg.onnx")
        if seg_path is not None:
            try:
                self.seg_session = create_cpu_session(seg_path)
                self.seg_input = self.seg_session.get_inputs()[0].name
            except Exception:
                self.seg_session = None

        moto_seg_path = resolve_model_file("moto_paint_seg.onnx")
        if moto_seg_path is not None:
            try:
                self.moto_seg_session = create_cpu_session(moto_seg_path)
                self.moto_seg_input = self.moto_seg_session.get_inputs()[0].name
            except Exception:
                self.moto_seg_session = None

        vcor_path = resolve_model_file("vehicle_color_vcor.onnx")
        if vcor_path is not None:
            try:
                self.vcor_session = create_cpu_session(vcor_path)
                self.vcor_input = self.vcor_session.get_inputs()[0].name
            except Exception:
                self.vcor_session = None
        self._initialized = True


_MODELS = _VehicleOnnxBundle()


def reload_color_models() -> None:
    _MODELS.reload()


def _sigmoid(x: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-np.clip(x, -40.0, 40.0)))


def _boxes_overlap(box_a: tuple[int, int, int, int], box_b: tuple[int, int, int, int]) -> bool:
    return max(box_a[0], box_b[0]) < min(box_a[2], box_b[2]) and max(box_a[1], box_b[1]) < min(box_a[3], box_b[3])


def _decode_yolo_seg_instances(
    session: Any,
    input_name: str,
    image_bgr: np.ndarray,
    num_classes: int,
    target_class_ids: tuple[int, ...] | list[int],
    min_conf: float,
    mask_thr: float = 0.50,
) -> list[dict[str, Any]]:
    """Chạy YOLO11-seg ONNX trên `image_bgr` và giải mã mask cho các lớp chỉ định."""
    if session is None or image_bgr.size == 0:
        return []

    h, w = image_bgr.shape[:2]
    padded, ratio, (pad_l, pad_t), (res_w, res_h) = letterbox(image_bgr, 640)
    blob = cv2.cvtColor(padded, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
    blob = np.transpose(blob, (2, 0, 1))[None]

    try:
        out0, out1 = session.run(None, {input_name: blob})
    except Exception:
        return []

    preds = out0[0].T
    cls_end = 4 + num_classes
    boxes_xywh = preds[:, :4]
    cls_scores = preds[:, 4:cls_end]
    mask_coeffs = preds[:, cls_end:]

    class_ids = cls_scores.argmax(axis=1)
    scores = cls_scores[np.arange(len(preds)), class_ids]
    keep = (scores >= min_conf) & np.isin(class_ids, target_class_ids)
    if not keep.any():
        return []

    b_xywh = boxes_xywh[keep]
    s_kept = scores[keep]
    c_kept = class_ids[keep]
    mc_kept = mask_coeffs[keep]

    boxes_xyxy = xywh2xyxy(b_xywh)
    retained_indices: list[int] = []
    for cls_val in np.unique(c_kept):
        cls_mask = c_kept == cls_val
        orig_rows = np.where(cls_mask)[0]
        for idx in nms(boxes_xyxy[cls_mask], s_kept[cls_mask], _YOLO_IOU):
            retained_indices.append(int(orig_rows[idx]))

    if not retained_indices:
        return []

    protos = out1[0]
    instances: list[dict[str, Any]] = []
    for row_idx in retained_indices:
        bx1, by1, bx2, by2 = boxes_xyxy[row_idx]
        mask_160 = _sigmoid(np.tensordot(mc_kept[row_idx], protos, axes=([0], [0])))
        mask_640 = cv2.resize(mask_160, (640, 640), interpolation=cv2.INTER_LINEAR)
        mask_unpad = mask_640[pad_t : pad_t + res_h, pad_l : pad_l + res_w]
        mask_orig = cv2.resize(mask_unpad, (w, h), interpolation=cv2.INTER_LINEAR)

        ox1 = max(0, int(round((bx1 - pad_l) / ratio)))
        oy1 = max(0, int(round((by1 - pad_t) / ratio)))
        ox2 = min(w, int(round((bx2 - pad_l) / ratio)))
        oy2 = min(h, int(round((by2 - pad_t) / ratio)))
        if ox2 <= ox1 or oy2 <= oy1:
            continue

        inst_mask = np.zeros((h, w), dtype=bool)
        inst_mask[oy1:oy2, ox1:ox2] = mask_orig[oy1:oy2, ox1:ox2] > mask_thr
        instances.append(
            {
                "class_id": int(c_kept[row_idx]),
                "conf": float(s_kept[row_idx]),
                "box": (ox1, oy1, ox2, oy2),
                "mask": inst_mask,
            }
        )
    return instances


def _detect_vehicles_and_people(
    frame_bgr: np.ndarray,
) -> tuple[list[dict[str, Any]], np.ndarray | None, np.ndarray | None]:
    """Chạy YOLOv11n-seg lấy bbox + mask cho xe, người lái (kể cả người ngồi sau) và hành lý COCO (ba lô, vali, túi, ô)."""
    _MODELS.ensure_loaded()
    target_ids = list(_COCO_VEHICLE_LABELS.keys()) + [_PERSON_CLASS_ID, *_COCO_CARGO_CLASS_IDS]
    instances = _decode_yolo_seg_instances(
        _MODELS.seg_session,
        _MODELS.seg_input,
        frame_bgr,
        num_classes=80,
        target_class_ids=target_ids,
        min_conf=_YOLO_RAW_CONF,
        mask_thr=0.50,
    )
    if not instances:
        return [], None, None

    h, w = frame_bgr.shape[:2]
    vehicles: list[dict[str, Any]] = []
    people_items: list[dict[str, Any]] = []
    cargo_items: list[dict[str, Any]] = []
    frame_area = float(max(1, h * w))

    for inst in instances:
        cid = inst["class_id"]
        if cid == _PERSON_CLASS_ID:
            people_items.append(inst)
        elif cid in _COCO_CARGO_CLASS_IDS:
            cargo_items.append(inst)
        else:
            vehicles.append(
                {
                    "class_id": cid,
                    "label": _COCO_VEHICLE_LABELS[cid],
                    "conf": inst["conf"],
                    "box": inst["box"],
                    "mask": inst["mask"],
                    "area_frac": float(inst["mask"].sum()) / frame_area,
                }
            )

    # Giữ ngưỡng thấp hơn (0.12) cho người ngồi sau / hành lý chồng lấn lên box phương tiện
    person_mask = np.zeros((h, w), dtype=bool)
    for item in people_items:
        overlaps_vehicle = any(_boxes_overlap(item["box"], v["box"]) for v in vehicles)
        if item["conf"] >= 0.25 or (item["conf"] >= 0.12 and overlaps_vehicle):
            person_mask |= item["mask"]

    cargo_mask = np.zeros((h, w), dtype=bool)
    for item in cargo_items:
        if item["conf"] >= 0.12 and any(_boxes_overlap(item["box"], v["box"]) for v in vehicles):
            cargo_mask |= item["mask"]

    excl_mask = person_mask | cargo_mask
    return (
        vehicles,
        person_mask if person_mask.any() else None,
        excl_mask if excl_mask.any() else None,
    )


def _select_target_vehicle(
    vehicles: list[dict[str, Any]],
    plate_box: tuple[int, int, int, int] | None,
    person_mask: np.ndarray | None = None,
    frame_shape: tuple[int, int] | None = None,
) -> dict[str, Any] | None:
    """Chọn xe chính tại barrier; ưu tiên xe chứa biển số, xe có người lái, vùng trung tâm và lọc box nền nhỏ."""
    h, w = frame_shape if frame_shape is not None else (0, 0)
    candidates: list[tuple[dict[str, Any], bool, bool]] = []
    for veh in vehicles:
        cid = veh["class_id"]
        vx1, vy1, vx2, vy2 = veh["box"]
        plate_inside = False
        if plate_box is not None:
            px1, py1, px2, py2 = plate_box
            pcx, pcy = (px1 + px2) * 0.5, (py1 + py2) * 0.5
            plate_inside = (vx1 <= pcx <= vx2) and (vy1 <= pcy <= vy2)

        person_ov = 0.0
        if cid in (1, 3) and person_mask is not None:
            box_area = max(1, (vx2 - vx1) * (vy2 - vy1))
            person_ov = float(person_mask[vy1:vy2, vx1:vx2].sum()) / box_area
        ridden = cid in (1, 3) and person_ov >= 0.08

        if (not plate_inside) and h > 0 and w > 0:
            touches_edge = vx1 <= 4 or vy1 <= 4 or vx2 >= w - 4 or vy2 >= h - 4
            if touches_edge and veh["area_frac"] < 0.014 and veh["conf"] < 0.38:
                continue

        min_conf = 0.11 if plate_inside else (0.13 if ridden else (0.20 if cid in (1, 3) else 0.18))
        if veh["conf"] >= min_conf:
            candidates.append((veh, plate_inside, ridden))

    if not candidates:
        return None

    has_primary_class = any(v["class_id"] in (2, 3) for v, _, _ in candidates)

    def _score(item: tuple[dict[str, Any], bool, bool]) -> float:
        veh, inside, ridden = item
        vx1, vy1, vx2, vy2 = veh["box"]
        area_term = (min(veh["area_frac"], 0.45) ** 0.80) + 0.010
        conf_term = veh["conf"] ** (0.90 if ridden else 1.25)
        plate_bonus = 2.8 if inside else 1.0

        center_bonus = 1.0
        if h > 0 and w > 0:
            ncx = ((vx1 + vx2) * 0.5) / w
            ncy = ((vy1 + vy2) * 0.5) / h
            if 0.15 <= ncx <= 0.85 and 0.22 <= ncy <= 0.92:
                center_bonus = 1.28
            elif ncx < 0.10 or ncx > 0.90:
                center_bonus = 0.60

        cid = veh["class_id"]
        if cid == 2:
            type_bonus = 1.30
        elif ridden:
            type_bonus = 2.15
        elif cid == 3:
            type_bonus = 1.18
        elif has_primary_class and cid in (5, 7) and veh["area_frac"] < 0.10:
            type_bonus = 0.55
        else:
            type_bonus = 1.0

        return area_term * conf_term * plate_bonus * center_bonus * type_bonus

    return max(candidates, key=_score)[0]


def _classify_lab_pixels(
    bgr_pixels: np.ndarray,
    wb_b_shift: float = 0.0,
    prefer_dark_chrom: bool = False,
    wb_shadow_shift: float = 0.0,
) -> dict[str, float]:
    """Phân loại mảng pixel `(N, 3)` BGR theo 12 nhóm màu cảm nhận CIE L*a*b*."""
    if bgr_pixels.size == 0:
        return {name: 0.0 for name in _LAB_COLOR_NAMES}

    px = bgr_pixels.reshape(-1, 1, 3).astype(np.uint8)
    lab = cv2.cvtColor(px, cv2.COLOR_BGR2Lab).reshape(-1, 3).astype(np.float32)
    l_pct = lab[:, 0] * (100.0 / 255.0)
    a_val = lab[:, 1] - 128.0
    b_raw = lab[:, 2] - 128.0
    if wb_b_shift < 0.0:
        # Khử ám xanh lạnh toàn khung hình (trời mưa/u ám) trên các vùng sáng/trung tính
        b_val = np.where((b_raw < 10.0) & (l_pct >= 12.0), b_raw - wb_b_shift, b_raw)
    else:
        b_val = np.where((l_pct >= 35.0) & (b_raw > 0.0), b_raw - wb_b_shift, b_raw)
    chroma = np.hypot(a_val, b_val)
    angle = np.degrees(np.arctan2(b_val, a_val)) % 360.0
    rel_sat = chroma / (l_pct + 5.0)

    # Khử ánh xanh bầu trời hắt vào vùng râm (nhựa đen, bưởng máy/hộp xích kim loại) theo trục daylight 250..290°
    # Không sửa trực tiếp b_val ở vùng râm để tránh xoay các pixel navy/tím nhẹ (+a) sang góc Đỏ (>= 332°)
    sky_shadow_mag = max(0.0, -wb_shadow_shift)
    in_sky_locus = (b_val < -2.0) & (angle >= 250.0) & (angle <= 290.0) & (a_val >= -4.5) & (a_val <= 5.5)
    is_sky_shadow_dark = (sky_shadow_mag > 0.0) & in_sky_locus & (l_pct >= 10.0) & (l_pct <= 28.0) & (chroma < 16.0 + sky_shadow_mag * 0.85)
    is_sky_shadow_mid = (sky_shadow_mag > 0.0) & in_sky_locus & (l_pct > 28.0) & (l_pct <= 70.0) & (chroma < 15.5 + sky_shadow_mag * 1.65)

    # Bảo toàn màu sơn đậm trong vùng thiếu sáng (đỏ đô, nâu đậm, xanh navy, xanh rêu đậm)
    is_dark_red = (
        (l_pct >= 3.0) & (l_pct <= 42.0) & (a_val >= 5.5)
        & ((angle <= 40.0) | (angle >= 332.0)) & (chroma >= 6.8)
    )
    is_dark_brown = (
        (~is_dark_red) & (l_pct >= 14.0) & (l_pct <= 45.0) & (a_val >= 6.5) & (b_val >= 9.0)
        & (angle >= 35.0) & (angle <= 84.0) & (chroma >= 12.0) & (chroma < 46.0)
    )
    if prefer_dark_chrom:
        # Tách 3 dải màu tối xanh dương trên xe máy để không nhận nhầm nhựa/sơn đen phản chiếu bầu trời:
        # 1) Xanh navy/cobalt (286..308°, a >= +2.5), 2) Xanh ngọc/cyan (198..252°, a <= -5.0),
        # 3) Dải trục bầu trời (252..286°) yêu cầu chroma >= 16.0 và rel_sat >= 0.62
        in_cobalt = (angle >= 286.0) & (angle <= 308.0) & (a_val >= 2.5) & (
            ((l_pct >= 6.0) & (l_pct <= 34.0) & (chroma >= 7.8) & (rel_sat >= 0.44))
            | ((l_pct >= 4.5) & (l_pct < 6.0) & (chroma >= 13.0))
        )
        in_teal_dk = (
            (angle >= 198.0) & (angle < 252.0) & (a_val <= -5.0)
            & (l_pct >= 7.5) & (l_pct <= 34.0) & (chroma >= 10.5) & (rel_sat >= 0.45)
        )
        in_sky_band_dk = (
            (angle >= 252.0) & (angle < 286.0)
            & (l_pct >= 7.5) & (l_pct <= 34.0) & (chroma >= 16.0) & (rel_sat >= 0.62)
        )
        is_dark_blue = (b_val <= -5.0) & (~is_sky_shadow_dark) & (~is_sky_shadow_mid) & (in_cobalt | in_teal_dk | in_sky_band_dk)
    else:
        is_dark_blue = (
            (l_pct >= 7.5) & (l_pct <= 33.0) & (b_val <= -6.0) & (~is_sky_shadow_dark)
            & (angle >= 198.0) & (angle <= 308.0) & (chroma >= 9.0) & (rel_sat >= 0.42)
        )
    is_dark_green = (l_pct >= 5.0) & (l_pct <= 33.0) & (a_val <= -5.5) & (angle >= 107.0) & (angle <= 198.0) & (chroma >= 7.5) & (rel_sat >= 0.38)
    is_black = (~is_dark_red) & (~is_dark_brown) & (~is_dark_blue) & (~is_dark_green) & (
        (l_pct <= 11.0) | ((l_pct <= 29.0) & (chroma < 12.5)) | ((l_pct <= 21.0) & (chroma < 17.0)) | is_sky_shadow_dark
    )

    # Khử ám xanh bầu trời nhẹ trên nền sơn trắng/bạc sáng (242..298°, a gần trung tính),
    # đồng thời bảo toàn xe màu xanh ngọc / xanh mint / xanh dương nhạt (a <= -5.0, 140..248°)
    is_cool_neutral = ((angle >= 242.0) & (angle <= 298.0) & (a_val >= -4.5) & (
        ((l_pct >= 58.0) & (chroma < 15.0)) | ((l_pct >= 30.0) & (chroma < 13.5))
    )) | is_sky_shadow_mid
    is_pastel_pink = (l_pct >= 52.0) & (a_val >= 6.5) & ((angle >= 328.0) | (angle <= 40.0))
    is_pastel_mint_sky = (l_pct >= 45.0) & (a_val <= -5.0) & (angle >= 140.0) & (angle <= 248.0)
    chroma_thr = np.where(
        (angle >= 58.0) & (angle <= 106.0) & (l_pct >= 42.0),
        7.2,
        np.where(
            is_pastel_pink | is_pastel_mint_sky,
            7.8,
            np.where((angle >= 40.0) & (angle <= 105.0) & (l_pct >= 45.0), 11.5, 14.5),
        ),
    )
    is_achrom = (~is_dark_red) & (~is_dark_brown) & (~is_dark_blue) & (~is_dark_green) & (~is_black) & ((chroma < chroma_thr) | is_cool_neutral)

    is_white = is_achrom & (l_pct >= 74.5)
    is_gray = is_achrom & (l_pct < 74.5)
    is_chrom = is_dark_red | is_dark_brown | is_dark_blue | is_dark_green | ((~is_black) & (~is_achrom))

    # Tách 9 nhóm màu sắc nét: Tím, Hồng, Đỏ, Nâu, Be / Kem, Cam, Vàng, Xanh lá, Xanh dương
    is_purple = is_chrom & (angle > 308.0) & ((angle < 332.0) | ((angle <= 344.0) & (l_pct < 48.0)))
    is_pink = (
        is_chrom
        & (~is_dark_red)
        & (~is_purple)
        & (l_pct >= 43.0)
        & (
            (angle >= 332.0)
            | (angle <= 16.0)
            | ((angle <= 40.0) & (l_pct >= 55.0) & (chroma < 42.0))
            | ((angle <= 34.0) & (l_pct >= 43.0) & (chroma < 26.0))
            | ((angle <= 26.0) & (l_pct >= 58.0) & (chroma < 68.0))
        )
    )
    is_red = is_dark_red | (is_chrom & (~is_purple) & (~is_pink) & ((angle <= 44.0) | (angle >= 340.0)))
    is_brown = is_dark_brown | (
        is_chrom & (~is_red) & (~is_pink) & (~is_purple) & (angle > 44.0) & (angle <= 84.0) & (l_pct < 50.0) & (chroma < 46.0)
    )
    is_beige = (
        is_chrom
        & (~is_red)
        & (~is_pink)
        & (~is_purple)
        & (~is_brown)
        & (angle > 44.0)
        & (angle <= 105.0)
        & (l_pct >= 50.0)
        & (chroma < 38.0)
    )
    is_orange = (
        is_chrom
        & (~is_red)
        & (~is_pink)
        & (~is_purple)
        & (~is_brown)
        & (~is_beige)
        & (angle > 44.0)
        & ((angle <= 72.0) | ((angle <= 77.0) & (a_val >= 14.0)))
    )
    is_green = is_dark_green | (
        is_chrom & (~is_red) & ((angle > 107.0) | ((angle > 102.0) & (a_val <= -16.0))) & (angle <= 198.0)
    )
    is_blue = is_dark_blue | (is_chrom & (~is_purple) & (angle > 198.0) & (angle <= 308.0))
    is_yellow = (
        is_chrom & (~is_red) & (~is_pink) & (~is_purple) & (~is_brown) & (~is_beige) & (~is_orange) & (~is_green)
        & (angle > 44.0) & (angle <= 108.0)
    )

    labels = np.full(len(l_pct), _LAB_COLOR_NAMES.index("Xám / Bạc"), dtype=np.int32)
    labels[is_red] = 0
    labels[is_pink] = 1
    labels[is_orange] = 2
    labels[is_yellow] = 3
    labels[is_beige] = 4
    labels[is_brown] = 5
    labels[is_green] = 6
    labels[is_blue] = 7
    labels[is_purple] = 8
    labels[is_white] = 9
    labels[is_gray] = 10
    labels[is_black] = 11

    counts = np.bincount(labels, minlength=len(_LAB_COLOR_NAMES))
    total = float(max(1, len(labels)))
    return {_LAB_COLOR_NAMES[i]: float(counts[i]) / total for i in range(len(_LAB_COLOR_NAMES))}


def _predict_vcor_colors(crop_bgr: np.ndarray) -> dict[str, float] | None:
    """Chạy `vehicle_color_vcor.onnx` trên crop phương tiện sạch và gộp về 12 nhóm màu chuẩn."""
    _MODELS.ensure_loaded()
    if _MODELS.vcor_session is None or crop_bgr.size == 0:
        return None
    try:
        resized = cv2.resize(crop_bgr, (224, 224), interpolation=cv2.INTER_LINEAR)
        rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB).astype(np.float32)
        blob = np.transpose(rgb, (2, 0, 1))[None]
        probs_15 = _MODELS.vcor_session.run(None, {_MODELS.vcor_input: blob})[0][0]
        grouped = {name: 0.0 for name in _LAB_COLOR_NAMES}
        for idx, raw_name in enumerate(_VCOR_RAW_CLASSES):
            grouped[_VCOR_TO_GROUP[raw_name]] += float(probs_15[idx])
        return grouped
    except Exception:
        return None


def _mask_to_bbox(mask: np.ndarray) -> tuple[int, int, int, int] | None:
    ys, xs = np.where(mask)
    if ys.size == 0:
        return None
    return (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1)


def _detect_flat_canvas_bg(frame_bgr: np.ndarray) -> tuple[bool, np.ndarray | None]:
    """Phát hiện ảnh nền đồng nhất (studio / nền phẳng) qua 4 dải biên và trả về màu nền trung vị."""
    h, w = frame_bgr.shape[:2]
    patches = [
        frame_bgr[int(h * 0.06) : int(h * 0.14), int(w * 0.03) : int(w * 0.12)].reshape(-1, 3),
        frame_bgr[int(h * 0.06) : int(h * 0.14), int(w * 0.88) : int(w * 0.97)].reshape(-1, 3),
        frame_bgr[int(h * 0.35) : int(h * 0.45), int(w * 0.02) : int(w * 0.08)].reshape(-1, 3),
        frame_bgr[int(h * 0.35) : int(h * 0.45), int(w * 0.92) : int(w * 0.98)].reshape(-1, 3),
    ]
    flat_patches = [p for p in patches if p.size > 0 and float(np.mean(np.std(p, axis=0))) < 7.5]
    if len(flat_patches) < 2:
        return False, None

    meds = [np.median(p, axis=0) for p in flat_patches]
    best_group: list[np.ndarray] = []
    for ref in meds:
        grp = [p for p, m in zip(flat_patches, meds) if float(np.linalg.norm(m - ref)) < 16.0]
        if len(grp) > len(best_group):
            best_group = grp
    if len(best_group) < 2:
        return False, None
    return True, np.median(np.concatenate(best_group, axis=0), axis=0)


def _estimate_plate_wb_shift(frame_bgr: np.ndarray, plate_box: tuple[int, int, int, int] | None) -> float:
    """Ước lượng độ lệch ánh sáng vàng/lạnh từ nền trắng của biển số làm chuẩn cân bằng trắng."""
    if plate_box is None:
        return 0.0
    h, w = frame_bgr.shape[:2]
    px1, py1, px2, py2 = (int(v) for v in plate_box)
    pcrop = frame_bgr[max(0, py1) : min(h, py2), max(0, px1) : min(w, px2)]
    if pcrop.size < 50:
        return 0.0
    plab = cv2.cvtColor(pcrop, cv2.COLOR_BGR2Lab).reshape(-1, 3).astype(np.float32)
    pl = plab[:, 0] * (100.0 / 255.0)
    bright = pl >= np.percentile(pl, 65)
    if not bright.any():
        return 0.0
    pa = float(np.median(plab[bright, 1] - 128.0))
    pb = float(np.median(plab[bright, 2] - 128.0))
    if float(np.median(pl[bright])) < 55.0 or float(np.hypot(pa, pb)) > 10.0:
        return 0.0
    if pb > 2.5:
        return min(pb - 1.5, 5.5)
    if pb < -0.5:
        return max(pb * 0.90, -3.0)
    return 0.0


def _estimate_scene_cool_wb_shifts(
    frame_bgr: np.ndarray,
    target_box: tuple[int, int, int, int] | None,
) -> tuple[float, float]:
    """Ước lượng độ lệch ánh sáng lạnh từ nền bối cảnh ngoài xe: `(wb_global, wb_shadow)`.

    - `wb_global < 0`: cân bằng trắng toàn khung bị ám xanh do trời mưa/u ám (đo trên mặt đường/tường sáng trung tính có kết cấu).
    - `wb_shadow < 0`: vùng râm ngoài trời nắng gắt chỉ nhận ánh sáng bầu trời xanh (`hi_b - sh_b >= 4.5`).
    """
    h, w = frame_bgr.shape[:2]
    bg_mask = np.ones((h, w), dtype=bool)
    bg_mask[: int(h * 0.04), :] = False
    bg_mask[int(h * 0.92) :, :] = False
    if target_box is not None:
        vx1, vy1, vx2, vy2 = target_box
        bg_mask[max(0, vy1) : min(h, vy2), max(0, vx1) : min(w, vx2)] = False

    bg_px = frame_bgr[bg_mask]
    if bg_px.shape[0] < 120:
        return 0.0, 0.0
    blab = cv2.cvtColor(bg_px.reshape(-1, 1, 3), cv2.COLOR_BGR2Lab).reshape(-1, 3).astype(np.float32)
    bl = blab[:, 0] * (100.0 / 255.0)
    ba = blab[:, 1] - 128.0
    bb = blab[:, 2] - 128.0
    bc = np.hypot(ba, bb)

    wb_global = 0.0
    hi_b = 0.0
    hi_neu = (bl >= 56.0) & (bl <= 94.0) & (np.abs(ba) <= 5.5) & (bc <= 18.0)
    if int(hi_neu.sum()) >= max(80, int(0.008 * h * w)) and float(np.mean(np.std(bg_px[hi_neu], axis=0))) >= 2.2:
        hi_b = float(np.median(bb[hi_neu]))
        if hi_b <= -5.5:
            wb_global = max(-10.0, hi_b * 0.72 + 1.2)

    wb_shadow = 0.0
    if wb_global == 0.0:
        sh_neu = (bl >= 18.0) & (bl <= 58.0) & (np.abs(ba) <= 5.0) & (bc <= 22.0)
        if int(sh_neu.sum()) >= max(100, int(0.01 * h * w)) and float(np.mean(np.std(bg_px[sh_neu], axis=0))) >= 2.2:
            sh_b = float(np.median(bb[sh_neu]))
            if sh_b <= -5.0 and (hi_b - sh_b) >= 4.5:
                wb_shadow = max(-10.0, sh_b * 0.90)

    return wb_global, wb_shadow


def _detect_motorbike_parts(
    frame_bgr: np.ndarray,
    target_vehicle: dict[str, Any] | None,
    coco_excl_mask: np.ndarray | None,
) -> tuple[np.ndarray | None, float | None, float | None]:
    """Tách riêng dàn áo sơn xe máy (`painted_shell`) khỏi người lái/người ngồi sau (`rider`) và đồ chở (`cargo`)."""
    if target_vehicle is None or target_vehicle["label"] not in ("Xe máy", "Xe đạp"):
        return None, None, None

    _MODELS.ensure_loaded()
    if _MODELS.moto_seg_session is None:
        return None, None, None

    h, w = frame_bgr.shape[:2]
    vx1, vy1, vx2, vy2 = target_vehicle["box"]
    bw, bh = max(12, vx2 - vx1), max(12, vy2 - vy1)
    # Bỏ qua các chấm xe quá nhỏ/mờ từ camera trần xa (< 60px) vì thiếu chi tiết tách bộ phận 3 lớp
    if bw < 60 or bh < 60:
        return None, None, None
    pad_x, pad_y = int(round(0.12 * bw)), int(round(0.12 * bh))
    x1c = max(0, vx1 - pad_x)
    y1c = max(0, vy1 - pad_y)
    x2c = min(w, vx2 + pad_x)
    y2c = min(h, vy2 + pad_y)
    if x2c - x1c < 24 or y2c - y1c < 24:
        return None, None, None

    crop_bgr = frame_bgr[y1c:y2c, x1c:x2c]
    instances = _decode_yolo_seg_instances(
        _MODELS.moto_seg_session,
        _MODELS.moto_seg_input,
        crop_bgr,
        num_classes=3,
        target_class_ids=(_MOTO_SHELL_CLASS_ID, _MOTO_RIDER_CLASS_ID, _MOTO_CARGO_CLASS_ID),
        min_conf=0.16,
        mask_thr=0.48,
    )
    if not instances:
        return None, None, None

    ch, cw = crop_bgr.shape[:2]
    shell_crop = np.zeros((ch, cw), dtype=bool)
    rider_crop = np.zeros((ch, cw), dtype=bool)
    cargo_crop = np.zeros((ch, cw), dtype=bool)
    for inst in instances:
        cid, conf, inst_mask = inst["class_id"], inst["conf"], inst["mask"]
        if cid == _MOTO_SHELL_CLASS_ID and conf >= 0.22:
            shell_crop |= inst_mask
        elif cid == _MOTO_RIDER_CLASS_ID and conf >= 0.22:
            rider_crop |= inst_mask
        elif cid == _MOTO_CARGO_CLASS_ID and conf >= 0.16:
            cargo_crop |= inst_mask

    shell_full = np.zeros((h, w), dtype=bool)
    rider_full = np.zeros((h, w), dtype=bool)
    cargo_full = np.zeros((h, w), dtype=bool)
    shell_full[y1c:y2c, x1c:x2c] = shell_crop
    rider_full[y1c:y2c, x1c:x2c] = rider_crop
    cargo_full[y1c:y2c, x1c:x2c] = cargo_crop

    # Giãn nhẹ biên đồ chở (5x5) và người ngồi (3x3) để không lẫn mép túi/quần áo vào vùng sơn
    cargo_dil = cv2.dilate(cargo_full.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    rider_dil = cv2.dilate(rider_full.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    excl_parts = cargo_dil | rider_dil
    if coco_excl_mask is not None and coco_excl_mask.any():
        excl_parts |= cv2.dilate(coco_excl_mask.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0

    clean_shell = shell_full & (~excl_parts)

    box_region = np.zeros((h, w), dtype=bool)
    box_region[vy1:vy2, vx1:vx2] = True
    box_area = max(1, (vx2 - vx1) * (vy2 - vy1))
    sh_px = int(clean_shell.sum())
    rc_in_box = int((excl_parts & box_region).sum())
    shell_coverage = round(min(1.0, sh_px / float(box_area)), 3)
    occlusion_ratio = round(min(1.0, rc_in_box / float(max(1, sh_px + rc_in_box))), 3)

    if sh_px < 180:
        return None, shell_coverage, occlusion_ratio
    return clean_shell, shell_coverage, occlusion_ratio


def _compute_paint_masks(
    frame_bgr: np.ndarray,
    target_vehicle: dict[str, Any] | None,
    person_mask: np.ndarray | None,
    plate_box: tuple[int, int, int, int] | None,
    view_mode: str,
    moto_shell_mask: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray | None, tuple[int, int, int, int] | None, bool, np.ndarray]:
    """Tách mask sơn thân vỏ sạch (loại người, nền phẳng/studio, biển số, timestamp DVR, nan hoa và lưới tản nhiệt)."""
    h, w = frame_bgr.shape[:2]

    # Loại dải chữ ngày/giờ DVR ở mép trên & mép dưới khung hình
    osd_mask = np.zeros((h, w), dtype=bool)
    osd_mask[: int(h * 0.04), :] = True
    osd_mask[int(h * 0.92) :, :] = True

    is_flat_canvas, bg_med = _detect_flat_canvas_bg(frame_bgr)
    gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    grad = cv2.GaussianBlur(np.hypot(gx, gy), (5, 5), 0)

    mask: np.ndarray | None = None
    vehicle_label = target_vehicle["label"] if target_vehicle else None
    is_moto = vehicle_label in ("Xe máy", "Xe đạp")
    if moto_shell_mask is not None:
        mask = moto_shell_mask.copy()
        if is_flat_canvas and bg_med is not None:
            dist_bg = np.linalg.norm(frame_bgr.astype(np.float32) - bg_med, axis=2)
            hole_bg = (dist_bg <= 14.0) & (grad <= 4.5)
            cleaned = mask & (~hole_bg)
            if cleaned.sum() >= 180:
                mask = cleaned
    elif target_vehicle is not None:
        mask = target_vehicle["mask"].copy()
        if person_mask is not None and person_mask.any():
            vx1, vy1, vx2, vy2 = target_vehicle["box"]
            p_ov = float(person_mask[vy1:vy2, vx1:vx2].sum()) / max(1, (vx2 - vx1) * (vy2 - vy1))
            p_k = 9 if (is_moto and p_ov >= 0.35) else (15 if is_moto else 11)
            dilated_p = cv2.dilate(person_mask.astype(np.uint8), np.ones((p_k, p_k), np.uint8)) > 0
            without_rider = mask & (~dilated_p)
            if without_rider.sum() > 200:
                mask = without_rider

        # Loại nền studio (nhất là khoảng trắng lọt qua khe nan hoa / yếm / gương trong mask thô của YOLO)
        if is_flat_canvas and bg_med is not None:
            dist_bg = np.linalg.norm(frame_bgr.astype(np.float32) - bg_med, axis=2)
            bg_cand = ((dist_bg <= 24.0) & (grad <= 10.0)).astype(np.uint8)
            _, cc_labels = cv2.connectedComponents(bg_cand)
            border_ids = np.unique(
                np.concatenate([cc_labels[0, :], cc_labels[-1, :], cc_labels[:, 0], cc_labels[:, -1]])
            )
            border_ids = border_ids[border_ids > 0]
            ext_bg = np.isin(cc_labels, border_ids)
            hole_bg = (dist_bg <= 16.0) & (grad <= 4.5)
            cleaned = mask & (~ext_bg) & (~hole_bg)
            if cleaned.sum() >= max(350, int(mask.sum() * 0.18)):
                mask = cleaned
            else:
                # Dự phòng cho xe màu trắng đặt trên nền trắng: chỉ gỡ phần nền liên thông mép ảnh
                strict_clean = mask & (~(ext_bg & (dist_bg <= 12.0)))
                if strict_clean.sum() >= 300:
                    mask = strict_clean

        # Với xe máy / xe đạp: cắt bớt vùng bánh/lốp dưới đáy và tay lái/gương trên đỉnh rồi co nhẹ viền mask
        if is_moto:
            vx1, vy1, vx2, vy2 = target_vehicle["box"]
            vh = max(1, vy2 - vy1)
            fairing_mask = mask.copy()
            fairing_mask[: int(vy1 + vh * 0.10), :] = False
            fairing_mask[int(vy1 + vh * 0.68) :, :] = False
            if fairing_mask.sum() >= 250:
                mask = fairing_mask
            er_k = 3 if mask.sum() < 2000 else 5
            eroded = cv2.erode(mask.astype(np.uint8), np.ones((er_k, er_k), np.uint8)) > 0
            if eroded.sum() >= 250:
                mask = eroded
    else:
        if is_flat_canvas and bg_med is not None:
            fg = np.linalg.norm(frame_bgr.astype(np.float32) - bg_med, axis=2) > 20.0
            road_px = frame_bgr[int(h * 0.80) : int(h * 0.90), int(w * 0.04) : int(w * 0.14)].reshape(-1, 3)
            if float(np.mean(np.std(road_px, axis=0))) < 6.0:
                road_med = np.median(road_px, axis=0)
                fg &= np.linalg.norm(frame_bgr.astype(np.float32) - road_med, axis=2) > 20.0
            if fg.sum() > h * w * 0.04:
                mask = fg

        if mask is None:
            mask = np.zeros((h, w), dtype=bool)
            if plate_box is not None:
                px1, py1, px2, py2 = (int(v) for v in plate_box)
                bw, bh = max(12, px2 - px1), max(12, py2 - py1)
                ry1 = max(int(h * 0.05), int(py1 - bh * 7.5))
                ry2 = min(int(h * 0.90), int(py2 + bh * (1.2 if view_mode in ("full_front", "full_vehicle") else 0.6)))
                rx1 = max(int(w * 0.06), int(px1 - bw * 2.2))
                rx2 = min(int(w * 0.94), int(px2 + bw * 2.2))
                mask[ry1:ry2, rx1:rx2] = True
            else:
                mask[int(h * 0.12) : int(h * 0.85), int(w * 0.12) : int(w * 0.88)] = True

    mask &= ~osd_mask
    if plate_box is not None:
        px1, py1, px2, py2 = (int(v) for v in plate_box)
        mask[max(0, py1 - 6) : min(h, py2 + 6), max(0, px1 - 6) : min(w, px2 + 6)] = False

    # Lọc bề mặt sơn mịn (gradient thấp), tránh nan hoa, lưới tản nhiệt, logo và rãnh vỏ xe
    paint_mask = mask
    if (target_vehicle is not None or not is_flat_canvas) and mask.sum() > 400:
        pct_keep = 68 if moto_shell_mask is not None else (62 if is_moto else 55)
        grad_thr = float(np.percentile(grad[mask], pct_keep))
        smooth = mask & (grad <= grad_thr)
        if smooth.sum() >= 250:
            paint_mask = smooth

    # Với xe máy có dàn áo nhựa màu/sáng rõ nét, cắt bỏ phần yên đen, sàn để chân và nhựa nhám tối màu
    # (không áp dụng bừa khi nền đen chiếm chủ đạo trên xe sơn tối màu có biển số trắng đi kèm)
    if is_moto and int(paint_mask.sum()) >= 400:
        lab_m = cv2.cvtColor(frame_bgr[paint_mask].reshape(-1, 1, 3), cv2.COLOR_BGR2Lab).reshape(-1, 3).astype(np.float32)
        ml_pct = lab_m[:, 0] * (100.0 / 255.0)
        ma = lab_m[:, 1] - 128.0
        mb = lab_m[:, 2] - 128.0
        m_chroma = np.hypot(ma, mb)
        is_matte_dark = (ml_pct <= 27.0) & (m_chroma <= 6.2)
        if moto_shell_mask is not None:
            has_shell = ((ml_pct >= 58.0) & (m_chroma <= 24.0)) | (m_chroma >= 9.5)
            min_shell_frac, max_dark_frac = 0.24, 0.65
        else:
            has_shell = ((ml_pct >= 44.0) & (m_chroma <= 35.0)) | (m_chroma >= 8.5)
            min_shell_frac, max_dark_frac = 0.24, 0.72
        if float(has_shell.mean()) >= min_shell_frac and float(is_matte_dark.mean()) < max_dark_frac:
            keep_shell = ~is_matte_dark
            if int(keep_shell.sum()) >= 250:
                ys_m, xs_m = np.where(paint_mask)
                shell_mask = np.zeros_like(paint_mask)
                shell_mask[ys_m[keep_shell], xs_m[keep_shell]] = True
                paint_mask = shell_mask

    # Với góc đầu xe ô tô cần focus, giảm ảnh hưởng vùng lưới tản nhiệt quanh biển trước (không áp dụng góc đuôi xe)
    no_grille_mask: np.ndarray | None = None
    if (
        plate_box is not None
        and not is_flat_canvas
        and view_mode not in ("full_front", "full_vehicle", "rear")
        and vehicle_label in (None, "Ô tô", "Xe tải", "Xe buýt")
    ):
        px1, py1, px2, py2 = (int(v) for v in plate_box)
        bh, bw = max(12, py2 - py1), max(12, px2 - px1)
        grille_zone = np.zeros((h, w), dtype=bool)
        gz_top = max(0, int(py1 - bh * 2.4))
        gz_bot = min(h, int(py2 + bh * 0.4))
        gz_left = max(0, int(px1 - bw * 1.1))
        gz_right = min(w, int(px2 + bw * 1.1))
        grille_zone[gz_top:gz_bot, gz_left:gz_right] = True
        candidate_ng = paint_mask & (~grille_zone)
        if candidate_ng.sum() >= 350:
            no_grille_mask = candidate_ng

    # Tạo crop sạch đưa vào CNN `vehicle_color_vcor.onnx`
    if target_vehicle is not None:
        vx1, vy1, vx2, vy2 = target_vehicle["box"]
        crop_box = (vx1, max(vy1, int(h * 0.04)), vx2, min(vy2, int(h * 0.92)))
        crop = frame_bgr[crop_box[1] : crop_box[3], crop_box[0] : crop_box[2]].copy()
        if crop.size > 0 and person_mask is not None:
            pm_slice = person_mask[crop_box[1] : crop_box[3], crop_box[0] : crop_box[2]]
            if pm_slice.any():
                dil_slice = cv2.dilate(pm_slice.astype(np.uint8), np.ones((7, 7), np.uint8)) > 0
                if (~dil_slice).any():
                    crop[dil_slice] = np.median(crop[~dil_slice], axis=0).astype(np.uint8)
    else:
        roi_bounds = _mask_to_bbox(mask)
        crop = (
            frame_bgr[roi_bounds[1] : roi_bounds[3], roi_bounds[0] : roi_bounds[2]]
            if roi_bounds is not None
            else frame_bgr[int(h * 0.05) : int(h * 0.92), :]
        )

    if crop.size == 0:
        crop = frame_bgr

    roi_box = _mask_to_bbox(paint_mask) or _mask_to_bbox(mask)
    return paint_mask, no_grille_mask, roi_box, is_flat_canvas, crop


def _build_color_result(
    scores: dict[str, float],
    roi_box: tuple[int, int, int, int] | None,
    target_vehicle: dict[str, Any] | None,
    method: str,
    is_moto: bool = False,
    shell_coverage: float | None = None,
    occlusion_ratio: float | None = None,
) -> VehicleColorResult:
    """Chuẩn hóa xác suất màu thành `VehicleColorResult` hoàn chỉnh kèm phân bố top màu."""
    filtered = [(name, pct * 100.0) for name, pct in scores.items() if pct * 100.0 >= 4.0]
    filtered.sort(key=lambda x: x[1], reverse=True)
    if not filtered:
        return VehicleColorResult(
            primary_color="Không xác định",
            roi_box=roi_box,
            vehicle_type=target_vehicle["label"] if target_vehicle else None,
            vehicle_type_confidence=round(target_vehicle["conf"], 2) if target_vehicle else None,
            vehicle_box=target_vehicle["box"] if target_vehicle else None,
            analysis_method=method,
            shell_coverage=shell_coverage,
            occlusion_ratio=occlusion_ratio,
        )

    top1_name, top1_pct = filtered[0]
    top2_name, top2_pct = filtered[1] if len(filtered) > 1 else (None, 0.0)

    is_high_contrast = bool(
        top2_name
        and (
            top1_name in _CHROMATIC_CLASSES
            or top2_name in _CHROMATIC_CLASSES
            or {top1_name, top2_name} == {"Trắng", "Đen"}
        )
    )
    shade_neighbor_pairs = (
        {"Đỏ", "Hồng"},
        {"Đỏ", "Nâu"},
        {"Cam", "Nâu"},
        {"Vàng", "Cam"},
        {"Vàng", "Be / Kem"},
        {"Be / Kem", "Trắng"},
        {"Cam", "Đỏ"},
        {"Xanh lá", "Xanh dương"},
    )
    is_shade_neighbor = bool(top2_name and any({top1_name, top2_name} == grp for grp in shade_neighbor_pairs))
    if is_shade_neighbor:
        # Phản chiếu ánh sáng hoặc vùng râm giữa 2 sắc độ liền kề không coi là xe phối 2 màu
        two_tone_min = 32.0
    elif is_moto and top2_name in ("Đen", "Xám / Bạc") and (top1_pct >= 45.0 or (top1_name in _CHROMATIC_CLASSES and top1_pct >= 30.0)):
        # Trên xe máy có dàn áo chủ đạo rõ ràng, không gắn nhãn 2 màu chỉ vì yên/lốp/nan hoa đen bạc
        two_tone_min = 30.0
    elif top1_name in _CHROMATIC_CLASSES and top2_name == "Trắng":
        # Tránh lốp sáng/bóng phản chiếu trên xe màu sắc đơn bị đẩy thành xe 2 màu Trắng
        two_tone_min = 24.0
    else:
        two_tone_min = 17.5 if is_high_contrast else 24.0
    is_two_tone = bool(top2_name and top2_pct >= two_tone_min and top1_pct <= 78.0)
    secondary = top2_name if is_two_tone else None

    breakdown = [
        {"color": name, "percent": round(pct, 1), "hex": COLOR_HEX_MAP.get(name, "#757575")}
        for name, pct in filtered[:6]
    ]

    return VehicleColorResult(
        primary_color=top1_name,
        secondary_color=secondary,
        confidence=round(top1_pct / 100.0, 2),
        hex_code=COLOR_HEX_MAP.get(top1_name, "#757575"),
        secondary_hex=COLOR_HEX_MAP.get(secondary, "#757575") if secondary else None,
        is_two_tone=is_two_tone,
        roi_box=roi_box,
        breakdown=breakdown,
        vehicle_type=target_vehicle["label"] if target_vehicle else None,
        vehicle_type_confidence=round(target_vehicle["conf"], 2) if target_vehicle else None,
        vehicle_box=target_vehicle["box"] if target_vehicle else None,
        analysis_method=method,
        shell_coverage=shell_coverage,
        occlusion_ratio=occlusion_ratio,
    )


def detect_vehicle_color(
    frame_bgr: np.ndarray,
    plate_box: tuple[int, int, int, int] | None = None,
    view_mode: str = "general",
    custom_roi: tuple[int, int, int, int] | None = None,
) -> VehicleColorResult:
    """
    Nhận diện loại xe và màu sơn xe bằng pipeline lai:
    1. YOLOv11n-seg (`yolo11n-seg.onnx`): phát hiện phương tiện & tách mask sơn từng pixel (trừ người lái).
    2. MotoPaintSeg (`moto_paint_seg.onnx`): tách riêng dàn áo sơn xe máy khỏi người ngồi & đồ chở.
    3. CNN màu sơn (`vehicle_color_vcor.onnx`, EfficientNet-B0 huấn luyện trên VCoR 15 màu): phân loại 12 nhóm màu tách biệt.
    4. CIE L*a*b* mask-guided colorimetry: bảo toàn màu xe máy, vùng kéo chọn ROI và kiểm chứng phản chứng ban đêm.
    - Nếu người dùng tự kéo chọn `custom_roi`: phân tích trực tiếp vùng sơn trong hộp đó.
    """
    if frame_bgr is None or frame_bgr.size == 0:
        return VehicleColorResult(primary_color="Không xác định", analysis_method="empty")

    h_frame, w_frame = frame_bgr.shape[:2]
    vehicles, person_mask, excl_mask = _detect_vehicles_and_people(frame_bgr)
    target_vehicle = _select_target_vehicle(
        vehicles,
        plate_box,
        person_mask=person_mask,
        frame_shape=(h_frame, w_frame),
    )
    veh_label = target_vehicle["label"] if target_vehicle else None
    is_moto = veh_label in ("Xe máy", "Xe đạp")

    if custom_roi is not None:
        cx1, cy1, cx2, cy2 = (int(v) for v in custom_roi)
        rx1 = max(0, min(w_frame - 5, cx1))
        ry1 = max(0, min(h_frame - 5, cy1))
        rx2 = max(rx1 + 5, min(w_frame, cx2))
        ry2 = max(ry1 + 5, min(h_frame, cy2))
        roi_crop = frame_bgr[ry1:ry2, rx1:rx2]
        if roi_crop.size == 0 or roi_crop.shape[0] < 5 or roi_crop.shape[1] < 5:
            return VehicleColorResult(primary_color="Không xác định", roi_box=(rx1, ry1, rx2, ry2))
        lab_scores = _classify_lab_pixels(roi_crop.reshape(-1, 3), prefer_dark_chrom=is_moto)
        return _build_color_result(lab_scores, (rx1, ry1, rx2, ry2), target_vehicle, "custom_roi_lab", is_moto=is_moto)

    moto_shell_mask: np.ndarray | None = None
    shell_coverage: float | None = None
    occlusion_ratio: float | None = None
    if is_moto:
        moto_shell_mask, shell_coverage, occlusion_ratio = _detect_motorbike_parts(
            frame_bgr, target_vehicle, excl_mask
        )

    paint_mask, no_grille_mask, roi_box, is_flat_canvas, crop = _compute_paint_masks(
        frame_bgr,
        target_vehicle,
        excl_mask,
        plate_box,
        view_mode,
        moto_shell_mask=moto_shell_mask,
    )
    if plate_box is not None:
        wb_b_shift = 0.0 if is_flat_canvas else _estimate_plate_wb_shift(frame_bgr, plate_box)
        wb_shadow_shift = 0.0
    else:
        wb_b_shift, wb_shadow_shift = _estimate_scene_cool_wb_shifts(
            frame_bgr, target_vehicle["box"] if target_vehicle else None
        )

    lab_raw = _classify_lab_pixels(
        frame_bgr[paint_mask],
        wb_b_shift=wb_b_shift,
        prefer_dark_chrom=is_moto,
        wb_shadow_shift=wb_shadow_shift,
    )
    if no_grille_mask is not None:
        lab_ng = _classify_lab_pixels(
            frame_bgr[no_grille_mask],
            wb_b_shift=wb_b_shift,
            prefer_dark_chrom=is_moto,
            wb_shadow_shift=wb_shadow_shift,
        )
        lab_probs = {k: 0.65 * lab_ng.get(k, 0.0) + 0.35 * lab_raw.get(k, 0.0) for k in _LAB_COLOR_NAMES}
    else:
        lab_probs = lab_raw

    # Giảm trọng số chi tiết kết cấu trung tính (lốp, yên, vành, yếm nhám) trên xe máy khi có mảng sơn rõ
    if is_moto:
        chrom_sum = sum(lab_probs.get(c, 0.0) for c in _CHROMATIC_CLASSES)
        max_chrom = max(lab_probs.get(c, 0.0) for c in _CHROMATIC_CLASSES)
        white_sum = lab_probs.get("Trắng", 0.0)
        if max_chrom >= 0.14 or chrom_sum >= 0.18 or white_sum >= 0.30:
            trimmed = dict(lab_probs)
            trimmed["Đen"] *= 0.35
            trimmed["Xám / Bạc"] *= 0.35
            s_tot = sum(trimmed.values())
            if s_tot > 0:
                lab_probs = {k: v / s_tot for k, v in trimmed.items()}

    # VCoR CNN được huấn luyện thuần trên ô tô; với xe máy giữ CIE L*a*b* trên mask đã tách bánh/người/đồ chở
    vcor_probs = None if is_moto else _predict_vcor_colors(crop)
    if vcor_probs is None:
        if moto_shell_mask is not None:
            method = "onnx_moto_seg_lab"
        elif target_vehicle is not None:
            method = "onnx_seg_lab"
        else:
            method = "lab_fallback"
        return _build_color_result(
            lab_probs,
            roi_box,
            target_vehicle,
            method,
            is_moto=is_moto,
            shell_coverage=shell_coverage,
            occlusion_ratio=occlusion_ratio,
        )

    cnn_top_color, cnn_top_prob = max(vcor_probs.items(), key=lambda x: x[1])
    lab_dark_neutral = lab_probs.get("Đen", 0.0) + lab_probs.get("Xám / Bạc", 0.0)
    lab_light_neutral = lab_probs.get("Trắng", 0.0) + lab_probs.get("Xám / Bạc", 0.0)

    is_close_up = False
    if plate_box is not None:
        plate_w = max(1, int(plate_box[2]) - int(plate_box[0]))
        ref_w = max(1, (int(target_vehicle["box"][2]) - int(target_vehicle["box"][0])) if target_vehicle else w_frame)
        is_close_up = (plate_w / float(ref_w)) >= 0.19

    # Trọng số kết hợp giữa VCoR CNN (92.3% trên toàn xe) và CIE L*a*b* (chống ảo giác ở góc soi sát biển số ban đêm):
    if is_flat_canvas:
        w_cnn = 0.08
    elif is_close_up and cnn_top_color in _CHROMATIC_CLASSES and lab_dark_neutral >= 0.88 and lab_probs.get(cnn_top_color, 0.0) < 0.035:
        # Góc cam soi sát cốp/cản đen ban đêm có ánh đèn hậu hoặc phản chiếu nền
        w_cnn = 0.16
    elif is_close_up and cnn_top_color == "Tím" and lab_probs.get("Tím", 0.0) < 0.025:
        w_cnn = 0.14
    elif cnn_top_color == "Xanh dương" and lab_dark_neutral >= 0.88 and lab_probs.get("Xanh dương", 0.0) < 0.04:
        w_cnn = 0.20
    elif is_close_up and cnn_top_color == "Be / Kem" and lab_light_neutral >= 0.75 and (lab_probs.get("Be / Kem", 0.0) + lab_probs.get("Vàng", 0.0)) < 0.03:
        # Góc cận cảnh xe Trắng ngả nắng ấm -> giữ Trắng theo CIE L*a*b* đã cân bằng trắng từ biển số
        w_cnn = 0.25
    elif target_vehicle is not None and veh_label in ("Ô tô", "Xe tải", "Xe buýt") and target_vehicle["conf"] >= 0.45:
        if is_close_up:
            w_cnn = 0.72 if cnn_top_prob >= 0.65 else 0.56
        else:
            w_cnn = 0.86 if cnn_top_prob >= 0.58 else 0.74
    elif target_vehicle is None and cnn_top_color == "Tím" and lab_probs.get("Tím", 0.0) < 0.025:
        w_cnn = 0.14
    elif cnn_top_color in _CHROMATIC_CLASSES and lab_probs.get(cnn_top_color, 0.0) >= 0.025 and cnn_top_prob >= 0.82:
        w_cnn = 0.68
    else:
        w_cnn = 0.44 if cnn_top_prob >= 0.72 else 0.30

    w_lab = 1.0 - w_cnn
    fused_scores = {c: w_cnn * vcor_probs.get(c, 0.0) + w_lab * lab_probs.get(c, 0.0) for c in _LAB_COLOR_NAMES}

    method = "onnx_seg_vcor_lab" if target_vehicle is not None else "onnx_vcor_lab"
    return _build_color_result(fused_scores, roi_box, target_vehicle, method, is_moto=is_moto)


def compare_vehicle_colors(
    color_in: str | None,
    color_out: str | None,
    sec_in: str | None = None,
    sec_out: str | None = None,
    breakdown_in: list[dict[str, Any]] | None = None,
    breakdown_out: list[dict[str, Any]] | None = None,
) -> tuple[bool, str]:
    """
    So sánh màu xe lúc vào vs lúc ra (hoặc Cam Trước vs Cam Sau):
    - Khớp hoàn toàn: True
    - Xe 2 màu khớp chéo giữa màu chính và màu phụ: True
    - Phân bổ histogram 2 chiều cho thấy cả 2 góc đều chứa chéo màu của nhau (xe 2 màu góc crop lệch): True
    - Chỉ chấp nhận tương đương trung tính hợp lý dưới bóng râm/nắng (Trắng <-> Xám/Bạc, Đen <-> Xám/Bạc).
    - Khác tông màu rõ rệt (kể cả Đỏ vs Hồng/Cam/Vàng/Be): False -> Cảnh báo nghi vấn tráo biển!
    """
    if not color_in or not color_out or color_in == "Không xác định" or color_out == "Không xác định":
        return True, "Không đủ dữ liệu màu để đối chiếu"

    cin = color_in.strip()
    cout = color_out.strip()

    if cin == cout:
        return True, "Trùng khớp màu hoàn toàn"

    if sec_out and cin == sec_out.strip():
        return True, f"Trùng khớp màu (xe 2 màu: {cin} & {cout})"
    if sec_in and cout == sec_in.strip():
        return True, f"Trùng khớp màu (xe 2 màu: {cin} & {cout})"
    if sec_in and sec_out and sec_in.strip() == sec_out.strip():
        return True, f"Trùng khớp màu phụ (xe 2 màu: {sec_in})"

    equiv_groups = (
        {"Trắng", "Xám / Bạc"},
        {"Đen", "Xám / Bạc"},
    )
    for grp in equiv_groups:
        if cin in grp and cout in grp:
            return True, f"Màu trung tính tương đương ({cin} ~ {cout})"

    if breakdown_in and breakdown_out:
        v_in = {str(x.get("color", "")).strip(): float(x.get("percent", 0.0)) for x in breakdown_in}
        v_out = {str(x.get("color", "")).strip(): float(x.get("percent", 0.0)) for x in breakdown_out}
        p_in_of_out = v_in.get(cout, 0.0)
        p_out_of_in = v_out.get(cin, 0.0)
        if min(p_in_of_out, p_out_of_in) >= 4.0 and (p_in_of_out + p_out_of_in) >= 15.0:
            return True, f"Trùng khớp trên xe phối màu ({cin} ↔ {cout} xuất hiện chéo trên cả 2 góc cam)"

    return False, f"Cảnh báo lệch màu: Màu trước ({cin}) khác màu sau ({cout})"


def get_vehicle_box(
    frame_bgr: np.ndarray,
    plate_box: tuple[int, int, int, int] | None = None,
) -> tuple[int, int, int, int] | None:
    """Trả bounding box (x1, y1, x2, y2) của phương tiện mục tiêu để crop cho Vehicle Re-ID."""
    if frame_bgr is None or frame_bgr.size == 0:
        return None
    vehicles, person_mask, _ = _detect_vehicles_and_people(frame_bgr)
    target = _select_target_vehicle(
        vehicles,
        plate_box,
        person_mask=person_mask,
        frame_shape=frame_bgr.shape[:2],
    )
    return target["box"] if target else None
