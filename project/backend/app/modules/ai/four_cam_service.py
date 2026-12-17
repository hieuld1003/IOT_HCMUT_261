from __future__ import annotations

import io
from dataclasses import dataclass

import cv2
import numpy as np
from fastapi import HTTPException, UploadFile

from app.core.config import get_settings
from app.modules.ai.schema import (
    AiFourCamComparisonOut,
    AiImageTestResultOut,
    AiReIdPairOut,
)
from app.modules.ai.service import test_image_ai
from app.services.camera_stream import CameraStreamManager
from app.services.gate_decision import are_vehicle_types_compatible, plate_similarity
from app.services.plate_recognizer import normalize_plate
from app.services.vehicle_color_recognizer import compare_vehicle_colors
from app.services.vehicle_reid import compare_vehicle_appearance

SLOT_ORDER = ("entry_front", "entry_rear", "exit_front", "exit_rear")


@dataclass
class _SlotAnalysis:
    frame_bgr: np.ndarray
    result: AiImageTestResultOut
    best_plate: str | None


def _degrade_exit_frame(frame_bgr: np.ndarray) -> np.ndarray:
    """Giả lập ảnh Cam Ra bị mờ chuyển động / thiếu sáng ban đêm để kiểm thử Re-ID."""
    blurred = cv2.GaussianBlur(frame_bgr, (9, 9), 2.2)
    return cv2.convertScaleAbs(blurred, alpha=0.84, beta=-6)


def _decode_upload_frame(upload: UploadFile) -> tuple[bytes, np.ndarray]:
    max_bytes = get_settings().max_upload_image_bytes
    raw_bytes = upload.file.read(max_bytes + 1)
    if len(raw_bytes) > max_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"Image '{upload.filename or 'upload'}' exceeds max size ({max_bytes // (1024 * 1024)} MB)",
        )
    arr = np.frombuffer(raw_bytes, dtype=np.uint8)
    frame = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if frame is None:
        raise HTTPException(
            status_code=400,
            detail=f"Unable to read image file ({upload.filename or 'image'})",
        )
    return raw_bytes, frame


def _analyze_slot(
    upload: UploadFile,
    camera_manager: CameraStreamManager,
    mode: str,
    custom_roi: str | None,
    apply_blur: bool,
) -> _SlotAnalysis:
    raw_bytes, frame_bgr = _decode_upload_frame(upload)
    if apply_blur:
        frame_bgr = _degrade_exit_frame(frame_bgr)
        ok, enc = cv2.imencode(".jpg", frame_bgr, [cv2.IMWRITE_JPEG_QUALITY, 90])
        if ok:
            raw_bytes = enc.tobytes()

    staged = UploadFile(file=io.BytesIO(raw_bytes), filename=upload.filename or "slot.jpg")
    res = test_image_ai(
        file=staged,
        camera_manager=camera_manager,
        mode=mode,
        custom_roi=custom_roi,
        simulate_blur=False,
    )
    best_plate: str | None = None
    if res.detections:
        top_det = max(res.detections, key=lambda d: float(d.confidence or 0.0))
        norm = normalize_plate(top_det.plate)
        best_plate = norm or None
    return _SlotAnalysis(frame_bgr=frame_bgr, result=res, best_plate=best_plate)


def _pick_side_plate(slots: list[_SlotAnalysis | None]) -> str | None:
    best_plate: str | None = None
    best_conf = -1.0
    for slot in slots:
        if slot is None or not slot.result.detections:
            continue
        top_det = max(slot.result.detections, key=lambda d: float(d.confidence or 0.0))
        norm = normalize_plate(top_det.plate)
        conf = float(top_det.confidence or 0.0)
        if norm and conf > best_conf:
            best_plate = norm
            best_conf = conf
    return best_plate


def _as_breakdown_dicts(items: list) -> list[dict]:
    return [b.model_dump() if hasattr(b, "model_dump") else dict(b) for b in (items or [])]


def _evaluate_same_angle_pair(
    entry_slot: _SlotAnalysis | None,
    exit_slot: _SlotAnalysis | None,
) -> AiReIdPairOut | None:
    if entry_slot is None or exit_slot is None:
        return None
    box_a = tuple(entry_slot.result.vehicle_box) if entry_slot.result.vehicle_box else None
    box_b = tuple(exit_slot.result.vehicle_box) if exit_slot.result.vehicle_box else None
    reid = compare_vehicle_appearance(
        entry_slot.frame_bgr,
        exit_slot.frame_bgr,
        box_a=box_a,
        box_b=box_b,
    )
    color_ok, color_reason = compare_vehicle_colors(
        entry_slot.result.vehicle_color,
        exit_slot.result.vehicle_color,
        sec_in=entry_slot.result.secondary_color,
        sec_out=exit_slot.result.secondary_color,
        breakdown_in=_as_breakdown_dicts(entry_slot.result.color_breakdown),
        breakdown_out=_as_breakdown_dicts(exit_slot.result.color_breakdown),
    )
    p_sim: float | None = None
    if entry_slot.best_plate and exit_slot.best_plate:
        _, sim_val, _ = plate_similarity(entry_slot.best_plate, exit_slot.best_plate)
        p_sim = round(sim_val, 3)

    return AiReIdPairOut(
        similarity_pct=reid.similarity_pct,
        osnet_cosine=reid.osnet_cosine,
        hist_similarity=reid.hist_similarity,
        used_onnx=reid.used_onnx,
        color_match=color_ok,
        color_reason=color_reason,
        plate_similarity=p_sim,
    )


def _check_cross_side_colors_and_types(
    entry_slots: list[_SlotAnalysis],
    exit_slots: list[_SlotAnalysis],
) -> tuple[bool, bool, str]:
    type_ok = True
    color_ok = True
    mismatch_note = ""

    for e_slot in entry_slots:
        for x_slot in exit_slots:
            if not are_vehicle_types_compatible(e_slot.result.vehicle_type, x_slot.result.vehicle_type):
                type_ok = False
                mismatch_note = (
                    f"Vehicle type mismatch (Entry: {e_slot.result.vehicle_type or '?'} vs "
                    f"Exit: {x_slot.result.vehicle_type or '?'})"
                )
                return False, False, mismatch_note

    # Nếu không có cặp cùng góc, kiểm tra màu chéo Vào vs Ra
    e_main = entry_slots[0].result
    x_main = exit_slots[0].result
    c_ok, c_msg = compare_vehicle_colors(
        e_main.vehicle_color,
        x_main.vehicle_color,
        sec_in=e_main.secondary_color,
        sec_out=x_main.secondary_color,
        breakdown_in=_as_breakdown_dicts(e_main.color_breakdown),
        breakdown_out=_as_breakdown_dicts(x_main.color_breakdown),
    )
    if not c_ok:
        color_ok = False
        mismatch_note = c_msg
    return type_ok, color_ok, mismatch_note


def _is_two_wheeler_slots(entry_slots: list[_SlotAnalysis], exit_slots: list[_SlotAnalysis]) -> bool:
    types = {
        str(getattr(s.result, "vehicle_type", None) or "").strip()
        for s in (*entry_slots, *exit_slots)
    } - {"", "Không xác định"}
    return bool(types) and types.issubset({"Xe máy", "Xe đạp"})


def _is_slot_occluded(slot: _SlotAnalysis | None) -> bool:
    if slot is None:
        return False
    occ = getattr(slot.result, "occlusion_ratio", None)
    cov = getattr(slot.result, "shell_coverage", None)
    if occ is not None and float(occ) >= 0.48:
        return True
    if cov is not None and float(cov) <= 0.16:
        return True
    return False


def _compute_verdict(
    entry_slots: list[_SlotAnalysis],
    exit_slots: list[_SlotAnalysis],
    front_pair: AiReIdPairOut | None,
    rear_pair: AiReIdPairOut | None,
    entry_plate: str | None,
    exit_plate: str | None,
    entry_front: _SlotAnalysis | None = None,
    entry_rear: _SlotAnalysis | None = None,
    exit_front: _SlotAnalysis | None = None,
    exit_rear: _SlotAnalysis | None = None,
) -> tuple[bool, str, str, str, float | None, float | None]:
    pairs = [p for p in (front_pair, rear_pair) if p is not None]
    overall_sim = round(sum(p.similarity_pct for p in pairs) / len(pairs), 1) if pairs else None

    if not entry_slots or not exit_slots:
        return (
            False,
            "UNCERTAIN",
            "NONE",
            "Provide at least 1 Entry Lane image and 1 Exit Lane image for 4-Cam Re-ID.",
            overall_sim,
            None,
        )

    type_ok, cross_color_ok, type_or_color_msg = _check_cross_side_colors_and_types(entry_slots, exit_slots)
    pair_color_ok = all(p.color_match for p in pairs) if pairs else cross_color_ok

    front_anchor_used = False
    anchor_note = ""
    if (
        front_pair is not None
        and rear_pair is not None
        and _is_two_wheeler_slots(entry_slots, exit_slots)
        and front_pair.color_match
        and front_pair.similarity_pct >= 55.0
        and not rear_pair.color_match
    ):
        rear_occluded = _is_slot_occluded(entry_rear) or _is_slot_occluded(exit_rear)
        f_covs = [
            float(getattr(s.result, "shell_coverage", None))
            for s in (entry_front, exit_front)
            if s is not None and getattr(s.result, "shell_coverage", None) is not None
        ]
        r_covs = [
            float(getattr(s.result, "shell_coverage", None))
            for s in (entry_rear, exit_rear)
            if s is not None and getattr(s.result, "shell_coverage", None) is not None
        ]
        front_cleaner = bool(f_covs and r_covs and (min(f_covs) - min(r_covs) >= 0.08))
        if rear_occluded or front_cleaner:
            front_anchor_used = True
            pair_color_ok = True
            overall_sim = round(0.72 * front_pair.similarity_pct + 0.28 * rear_pair.similarity_pct, 1)
            anchor_note = " · Rear cam partially occluded (Front cam anchor used)"

    if not type_ok and (overall_sim is None or overall_sim < 72.0 or not pair_color_ok):
        return False, "MISMATCH", "MISMATCH", type_or_color_msg, overall_sim, None

    plate_ok, p_sim_raw, p_tag = plate_similarity(entry_plate, exit_plate)
    plate_sim = round(p_sim_raw, 3) if (entry_plate and exit_plate) else None

    if entry_plate and exit_plate:
        min_pair_sim = min(p.similarity_pct for p in pairs) if pairs else None
        effective_min_sim = (
            front_pair.similarity_pct
            if (front_anchor_used and front_pair is not None and front_pair.similarity_pct >= 62.0)
            else min_pair_sim
        )
        if entry_plate == exit_plate:
            if overall_sim is not None and (
                overall_sim < 48.0
                or (effective_min_sim is not None and effective_min_sim < 45.0)
                or (not pair_color_ok and overall_sim < 72.0)
            ):
                color_note = "color conflict and " if not pair_color_ok else ""
                return (
                    False,
                    "MISMATCH",
                    "EXACT",
                    f"Possible plate swap ({entry_plate}): {color_note}overall Re-ID appearance similarity is only {overall_sim:.1f}%.",
                    overall_sim,
                    plate_sim,
                )
            if not pair_color_ok:
                neutral_colors = {"Đen", "Xám / Bạc", "Trắng"}
                entry_confs = [
                    float(getattr(getattr(s, "result", None), "color_confidence", None) or 0.0)
                    for s in entry_slots
                ]
                exit_confs = [
                    float(getattr(getattr(s, "result", None), "color_confidence", None) or 0.0)
                    for s in exit_slots
                ]
                all_colors = {
                    str(getattr(getattr(s, "result", None), "vehicle_color", None) or "")
                    for s in (*entry_slots, *exit_slots)
                } - {""}
                if (
                    entry_confs
                    and exit_confs
                    and min(max(entry_confs), max(exit_confs)) >= 0.60
                    and not all_colors.issubset(neutral_colors)
                ):
                    sim_text = f"{overall_sim:.1f}%" if overall_sim is not None else "N/A"
                    return (
                        False,
                        "UNCERTAIN",
                        "EXACT",
                        f"Color conflict alert ({entry_plate}): Entry/Exit paint differs sharply despite Re-ID {sim_text} — operator check required.",
                        overall_sim,
                        plate_sim,
                    )
            sim_note = f" · Re-ID {overall_sim:.1f}%" if overall_sim is not None else ""
            return (
                True,
                "MATCHED",
                "EXACT",
                f"Exact plate match ({entry_plate}){sim_note}{anchor_note} — Verified same vehicle.",
                overall_sim,
                plate_sim,
            )

        if plate_ok or p_sim_raw >= 0.72:
            if overall_sim is not None and overall_sim >= 62.0 and pair_color_ok:
                return (
                    True,
                    "MATCHED",
                    "FUZZY",
                    f"Minor OCR variance ({entry_plate} ~ {exit_plate}) confirmed by Re-ID {overall_sim:.1f}% + color match{anchor_note} — Open gate.",
                    overall_sim,
                    plate_sim,
                )
            if not pair_color_ok or (overall_sim is not None and overall_sim < 48.0):
                return (
                    False,
                    "MISMATCH",
                    "MISMATCH",
                    f"Similar plates ({entry_plate} vs {exit_plate}) but paint/appearance Re-ID failed ({overall_sim or 0:.1f}%).",
                    overall_sim,
                    plate_sim,
                )
            return (
                False,
                "UNCERTAIN",
                "FUZZY",
                f"Fuzzy plate match ({entry_plate} ~ {exit_plate}, {p_tag}) with moderate Re-ID score — operator check required.",
                overall_sim,
                plate_sim,
            )

        return (
            False,
            "MISMATCH",
            "MISMATCH",
            f"Entry plate ({entry_plate}) differs from Exit plate ({exit_plate})!",
            overall_sim,
            plate_sim,
        )

    if overall_sim is not None:
        if overall_sim >= 70.0 and pair_color_ok:
            return (
                True,
                "MATCHED",
                "APPEARANCE_ONLY",
                f"Plate unreadable on one lane, but Re-ID reached {overall_sim:.1f}% + matching color{anchor_note} — Verified same vehicle.",
                overall_sim,
                plate_sim,
            )
        if not pair_color_ok or overall_sim < 55.0:
            fail_why = "Vehicle appearance/paint differs significantly" if not all(p.color_match for p in pairs) else "Low appearance similarity"
            return (
                False,
                "MISMATCH",
                "MISMATCH",
                f"{fail_why} (Overall Re-ID {overall_sim:.1f}%).",
                overall_sim,
                plate_sim,
            )
        return (
            False,
            "UNCERTAIN",
            "APPEARANCE_ONLY",
            f"Incomplete plates and borderline Re-ID ({overall_sim:.1f}%) — operator verification required.",
            overall_sim,
            plate_sim,
        )

    if not cross_color_ok:
        return False, "MISMATCH", "MISMATCH", "Entry and Exit vehicle paint colors do not match.", None, plate_sim

    return (
        False,
        "UNCERTAIN",
        "APPEARANCE_ONLY",
        "Cross-angle comparison (Front vs Rear) without matching plate — add same-angle pair for higher Re-ID confidence.",
        None,
        plate_sim,
    )


def compare_four_cam_ai(
    camera_manager: CameraStreamManager,
    files: dict[str, UploadFile | None],
    modes: dict[str, str],
    rois: dict[str, str | None],
    simulate_exit_blur: bool = False,
) -> AiFourCamComparisonOut:
    provided = [k for k in SLOT_ORDER if files.get(k) is not None]
    if len(provided) < 2:
        raise HTTPException(status_code=400, detail="Select at least 2 camera images to compare.")

    analyses: dict[str, _SlotAnalysis | None] = {}
    for slot_key in SLOT_ORDER:
        up = files.get(slot_key)
        if up is None:
            analyses[slot_key] = None
            continue
        is_exit = slot_key.startswith("exit_")
        analyses[slot_key] = _analyze_slot(
            up,
            camera_manager,
            mode=modes.get(slot_key, "general") or "general",
            custom_roi=rois.get(slot_key),
            apply_blur=(is_exit and simulate_exit_blur),
        )

    entry_slots = [s for s in (analyses["entry_front"], analyses["entry_rear"]) if s is not None]
    exit_slots = [s for s in (analyses["exit_front"], analyses["exit_rear"]) if s is not None]

    front_pair = _evaluate_same_angle_pair(analyses["entry_front"], analyses["exit_front"])
    rear_pair = _evaluate_same_angle_pair(analyses["entry_rear"], analyses["exit_rear"])

    entry_plate = _pick_side_plate([analyses["entry_front"], analyses["entry_rear"]])
    exit_plate = _pick_side_plate([analyses["exit_front"], analyses["exit_rear"]])

    is_match, verdict, plate_mode, reason, overall_sim, plate_sim = _compute_verdict(
        entry_slots,
        exit_slots,
        front_pair,
        rear_pair,
        entry_plate,
        exit_plate,
        entry_front=analyses["entry_front"],
        entry_rear=analyses["entry_rear"],
        exit_front=analyses["exit_front"],
        exit_rear=analyses["exit_rear"],
    )

    return AiFourCamComparisonOut(
        entry_front=analyses["entry_front"].result if analyses["entry_front"] else None,
        entry_rear=analyses["entry_rear"].result if analyses["entry_rear"] else None,
        exit_front=analyses["exit_front"].result if analyses["exit_front"] else None,
        exit_rear=analyses["exit_rear"].result if analyses["exit_rear"] else None,
        front_pair=front_pair,
        rear_pair=rear_pair,
        overall_similarity_pct=overall_sim,
        entry_plate=entry_plate,
        exit_plate=exit_plate,
        plate_similarity=plate_sim,
        plate_match_mode=plate_mode,
        is_match=is_match,
        verdict=verdict,
        reason=reason,
        reason_en=reason,
    )
