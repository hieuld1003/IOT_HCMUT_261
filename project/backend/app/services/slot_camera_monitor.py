from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from typing import TYPE_CHECKING, Any

import cv2
import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.database.session import SessionLocal
from app.modules.parking_lots.model import ParkingLot
from app.modules.parking_slots.model import ParkingSlot
from app.modules.parking_slots.service import (
    _DEFAULT_CAMERA_POLYGONS,
    _parse_polygon,
    build_guidance_summary,
    ensure_default_slots_for_lot,
    push_pc_sync_to_hardware,
    runtime_store,
)
from app.services.vehicle_color_recognizer import _detect_vehicles_and_people

if TYPE_CHECKING:
    from app.services.camera_stream import CameraStreamManager
    from app.services.rfid_usb_reader import RfidReaderManager

settings = get_settings()

# COCO labels representing motor vehicles that can occupy a car bay on a real lot or toy bench
_SLOT_VEHICLE_CLASS_IDS = frozenset({2, 3, 5, 7})  # car, motorcycle, bus, truck


def _polygon_to_px(polygon_norm: list[list[float]], w: int, h: int) -> np.ndarray:
    pts = np.array(
        [[int(round(max(0.0, min(1.0, p[0])) * w)), int(round(max(0.0, min(1.0, p[1])) * h))] for p in polygon_norm],
        dtype=np.int32,
    )
    return pts


def _polygon_mask(pts: np.ndarray, w: int, h: int) -> np.ndarray:
    mask = np.zeros((h, w), dtype=np.uint8)
    if len(pts) >= 3:
        cv2.fillPoly(mask, [pts], 255)
    return mask


def compute_polygon_signature(frame_bgr: np.ndarray, polygon_norm: list[list[float]]) -> dict[str, Any]:
    """Trích xuất chữ ký nền trống của một ô đỗ (luma, màu HSV và mật độ biên Canny) để phát hiện cả xe mô hình nhỏ."""
    h, w = frame_bgr.shape[:2]
    pts = _polygon_to_px(polygon_norm, w, h)
    mask = _polygon_mask(pts, w, h)
    pixels = mask > 0
    if not pixels.any():
        return {"mean_gray": 0.0, "std_gray": 0.0, "edge_ratio": 0.0, "hsv_hist": []}

    gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    vals = blur[pixels].astype(np.float32)

    edges = cv2.Canny(blur, 45, 130)
    edge_ratio = float((edges[pixels] > 0).mean())

    hsv = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2HSV)
    # Collapse achromatic / mildly tinted neutral pixels (S < 64) to shared bin (0, 0)
    # so white-balance or exposure drift on white/gray bay floors does not scatter across Hue bins.
    achrom = hsv[:, :, 1] < 64
    hsv[achrom, 0] = 0
    hsv[achrom, 1] = 0
    hist = cv2.calcHist([hsv], [0, 1], mask, [12, 8], [0, 180, 0, 256])
    cv2.normalize(hist, hist, alpha=1.0, norm_type=cv2.NORM_L1)

    return {
        "mean_gray": round(float(vals.mean()), 2),
        "std_gray": round(float(vals.std()), 2),
        "edge_ratio": round(edge_ratio, 4),
        "hsv_hist": [round(float(v), 5) for v in hist.flatten()],
        "achrom_v2": 2,
    }


def compare_polygon_signature(cur_sig: dict[str, Any], base_raw: str | dict[str, Any] | None) -> float | None:
    """Trả về điểm khác biệt [0..1] giữa khung hình hiện tại và nền trống đã calibrate."""
    if not base_raw:
        return None
    if isinstance(base_raw, dict):
        base_sig = base_raw
    else:
        try:
            base_sig = json.loads(base_raw)
        except Exception:
            return None
    if not isinstance(base_sig, dict) or not base_sig.get("hsv_hist"):
        return None

    h_cur = np.array(cur_sig.get("hsv_hist") or [], dtype=np.float32)
    h_base = np.array(base_sig.get("hsv_hist") or [], dtype=np.float32)
    bhatt = 0.0
    if h_cur.size == h_base.size and h_cur.size > 0:
        bhatt = float(cv2.compareHist(h_base, h_cur, cv2.HISTCMP_BHATTACHARYYA))

    edge_delta = abs(float(cur_sig.get("edge_ratio", 0.0)) - float(base_sig.get("edge_ratio", 0.0)))
    std_raw = abs(float(cur_sig.get("std_gray", 0.0)) - float(base_sig.get("std_gray", 0.0)))
    mean_raw = abs(float(cur_sig.get("mean_gray", 0.0)) - float(base_sig.get("mean_gray", 0.0)))

    if cur_sig.get("achrom_v2") == 2 and base_sig.get("achrom_v2") == 2:
        # Emphasize structural edges/contrast + achromatic-safe color while keeping raw exposure drift mild.
        score = (
            (0.35 * bhatt)
            + (0.35 * min(1.0, edge_delta * 7.5))
            + (0.24 * min(1.0, std_raw / 56.0))
            + (0.06 * min(1.0, mean_raw / 110.0))
        )
    else:
        # Stale pre-upgrade baseline: ignore histogram if bin scheme differs so white floors stay safe.
        hist_weight = 0.50 if (cur_sig.get("achrom_v2") == base_sig.get("achrom_v2")) else 0.0
        struct_scale = 1.0 if hist_weight > 0 else 2.0
        score = (
            (hist_weight * bhatt)
            + (0.25 * struct_scale * min(1.0, edge_delta * 4.5))
            + (0.15 * struct_scale * min(1.0, std_raw / 64.0))
            + (0.10 * struct_scale * min(1.0, mean_raw / 96.0))
        )
    return round(float(max(0.0, min(1.0, score))), 3)


def _yolo_overlap_for_polygon(
    vehicles: list[dict[str, Any]],
    poly_mask_u8: np.ndarray,
    w: int,
    h: int,
) -> float:
    poly_bool = poly_mask_u8 > 0
    poly_area = float(poly_bool.sum())
    if poly_area <= 1.0 or not vehicles:
        return 0.0

    best_score = 0.0
    for veh in vehicles:
        if int(veh.get("class_id", -1)) not in _SLOT_VEHICLE_CLASS_IDS:
            continue
        conf = float(veh.get("conf", 0.0))
        bx1, by1, bx2, by2 = veh["box"]
        # Bottom-center 35% of car bbox avoids tall cars leaning into upper neighbor rows
        cy = min(h - 1, max(0, int(round(by1 + (by2 - by1) * 0.65))))
        cx = min(w - 1, max(0, int(round((bx1 + bx2) * 0.5))))
        center_inside = bool(poly_bool[cy, cx])

        veh_mask = veh.get("mask")
        if veh_mask is not None and veh_mask.shape == poly_bool.shape:
            inter = float(np.logical_and(poly_bool, veh_mask).sum())
        else:
            box_mask = np.zeros((h, w), dtype=bool)
            box_mask[max(0, by1) : min(h, by2), max(0, bx1) : min(w, bx2)] = True
            inter = float(np.logical_and(poly_bool, box_mask).sum())

        fill_ratio = inter / poly_area
        if center_inside and fill_ratio >= 0.12:
            score = max(conf, min(1.0, conf * 0.6 + fill_ratio * 0.5))
        elif fill_ratio >= 0.30:
            score = conf * min(1.0, fill_ratio * 1.3)
        else:
            score = 0.0
        if score > best_score:
            best_score = score
    return round(float(best_score), 3)


def default_horizontal_polygons() -> dict[str, list[list[float]]]:
    """Lưới 1x4 ngang mặc định (B4..B1 từ trái sang phải theo cam gắn ngược trên trần)."""
    return {code: [list(pt) for pt in pts] for code, pts in _DEFAULT_CAMERA_POLYGONS.items()}


def score_slot_polygon(
    frame_bgr: np.ndarray,
    vehicles: list[dict[str, Any]],
    poly: list[list[float]],
    baseline_raw: str | dict[str, Any] | None,
    detect_mode: str = "auto",
    yolo_thr: float | None = None,
    diff_thr: float | None = None,
) -> tuple[bool, float, float | None, bool]:
    """Chấm điểm một ô camera theo chế độ auto/yolo/baseline dùng chung cho live worker và AI Lab."""
    h, w = frame_bgr.shape[:2]
    pts = _polygon_to_px(poly, w, h)
    mask_u8 = _polygon_mask(pts, w, h)

    y_score = _yolo_overlap_for_polygon(vehicles, mask_u8, w, h)
    cur_sig = compute_polygon_signature(frame_bgr, poly)
    d_score = compare_polygon_signature(cur_sig, baseline_raw)

    y_cut = float(settings.slot_ai_yolo_threshold if yolo_thr is None else yolo_thr)
    d_cut = float(settings.slot_ai_diff_threshold if diff_thr is None else diff_thr)

    mode = (detect_mode or "auto").lower()
    if mode == "yolo":
        raw_occ = y_score >= y_cut
    elif mode == "baseline":
        raw_occ = (d_score is not None) and (d_score >= d_cut)
    else:
        raw_occ = (y_score >= y_cut) or ((d_score is not None) and (d_score >= d_cut))
    return raw_occ, float(y_score), d_score, (baseline_raw is not None)


def calibrate_polygons_dict(
    frame_bgr: np.ndarray,
    polygons: dict[str, list[list[float]]],
) -> dict[str, dict[str, Any]]:
    """Tính chữ ký nền trống cho tập polygon B1..B4 trong bộ nhớ (không ghi DB)."""
    return {
        str(code): compute_polygon_signature(frame_bgr, poly)
        for code, poly in polygons.items()
        if isinstance(poly, list) and len(poly) >= 3
    }


def evaluate_polygons_dict(
    frame_bgr: np.ndarray,
    polygons: dict[str, list[list[float]]],
    baselines: dict[str, Any] | None = None,
    detect_mode: str = "auto",
) -> dict[str, Any]:
    """Đánh giá trạng thái toàn bộ các ô camera trên 1 frame cho AI Lab sandbox (không ghi DB)."""
    t0 = time.perf_counter()
    vehicles, _pmask, _cmask = _detect_vehicles_and_people(frame_bgr)
    yolo_thr = float(settings.slot_ai_yolo_threshold)
    diff_thr = float(settings.slot_ai_diff_threshold)

    results = []
    for code, poly in polygons.items():
        if not isinstance(poly, list) or len(poly) < 3:
            continue
        base_raw = baselines.get(code) if isinstance(baselines, dict) else None
        raw_occ, y_score, d_score, has_base = score_slot_polygon(
            frame_bgr,
            vehicles,
            poly,
            base_raw,
            detect_mode=detect_mode,
            yolo_thr=yolo_thr,
            diff_thr=diff_thr,
        )
        results.append(
            {
                "slot_code": str(code),
                "occupied": bool(raw_occ),
                "yolo_conf": round(float(y_score), 3),
                "diff_score": d_score,
                "has_baseline": has_base,
                "polygon": poly,
            }
        )

    latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    h, w = frame_bgr.shape[:2]
    veh_boxes = [
        {
            "label": str(v.get("label", "Car")),
            "conf": round(float(v.get("conf", 0.0)), 3),
            "box": tuple(int(c) for c in v["box"]),
        }
        for v in vehicles
        if v.get("box") and int(v.get("class_id", -1)) in _SLOT_VEHICLE_CLASS_IDS
    ]
    return {
        "width": w,
        "height": h,
        "latency_ms": latency_ms,
        "yolo_threshold": yolo_thr,
        "diff_threshold": diff_thr,
        "yolo_vehicles": veh_boxes,
        "slots": results,
    }


class SlotCameraMonitor:
    """Worker nền chạy AI (YOLOv11n-seg + Calibrated Baseline) giám sát 4 ô camera B1..B4."""

    def __init__(
        self,
        db_session_factory,
        camera_manager: "CameraStreamManager",
        rfid_reader_manager: "RfidReaderManager | None" = None,
    ) -> None:
        self._db_session_factory = db_session_factory
        self._camera_manager = camera_manager
        self._rfid_reader_manager = rfid_reader_manager
        self._running = threading.Event()
        self._thread: threading.Thread | None = None
        self._preview_lock = threading.Lock()
        self._latest_previews: dict[int, bytes] = {}
        self._pinned_cam_ids: set[int] = set()

    def set_rfid_reader_manager(self, manager: "RfidReaderManager | None") -> None:
        self._rfid_reader_manager = manager

    def start(self) -> None:
        if not settings.slot_ai_enabled:
            print("[SLOT AI] Disabled by config (SLOT_AI_ENABLED=false)")
            return
        if self._thread and self._thread.is_alive():
            return
        self._running.set()
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="slot-camera-ai")
        self._thread.start()
        print(f"[SLOT AI] Monitor started (interval={settings.slot_ai_interval_seconds}s)")

    def stop(self) -> None:
        self._running.clear()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3)
        self._thread = None
        self._sync_pinned_viewers(set())

    def _sync_pinned_viewers(self, target_cam_ids: set[int]) -> None:
        to_add = target_cam_ids - self._pinned_cam_ids
        to_remove = self._pinned_cam_ids - target_cam_ids
        for cid in to_add:
            self._camera_manager.add_stream_viewer(cid, viewer_id=-9000 - cid)
        for cid in to_remove:
            self._camera_manager.remove_stream_viewer(cid, viewer_id=-9000 - cid)
        self._pinned_cam_ids = set(target_cam_ids)

    def get_latest_preview_jpeg(self, lot_id: int) -> bytes | None:
        with self._preview_lock:
            return self._latest_previews.get(lot_id)

    def _grab_camera_frame(self, camera_id: int) -> np.ndarray | None:
        if hasattr(self._camera_manager, "grab_latest_frame"):
            return self._camera_manager.grab_latest_frame(camera_id, timeout_sec=2.5)
        return None

    def calibrate_lot(self, db: Session, lot_id: int) -> tuple[bool, str]:
        lot = db.get(ParkingLot, lot_id)
        if not lot or not lot.slot_camera_id:
            return False, "Lot does not have a Slot Camera assigned"
        frame = self._grab_camera_frame(lot.slot_camera_id)
        if frame is None:
            return False, "Slot camera frame is not available yet"
        slots = ensure_default_slots_for_lot(db, lot_id)
        count = 0
        for slot in slots:
            if slot.detection_source != "camera_ai":
                continue
            poly = _parse_polygon(slot.polygon_json, slot.slot_code)
            sig = compute_polygon_signature(frame, poly)
            slot.baseline_json = json.dumps(sig)
            slot.occupied = False
            slot.pending_state = None
            slot.pending_hits = 0
            slot.diff_score = 0.0
            db.add(slot)
            count += 1
        db.commit()
        self._render_annotated_preview(lot_id, frame, slots, [], None, 0.0)
        push_pc_sync_to_hardware(db, lot_id, self._rfid_reader_manager, force=True)
        return True, f"Calibrated empty baseline for {count} camera slot(s)"

    def scan_lot_now(self, db: Session, lot_id: int, force_immediate_flip: bool = False) -> tuple[bool, float | None, str]:
        lot = db.get(ParkingLot, lot_id)
        if not lot or not lot.slot_camera_id:
            return False, None, "Lot does not have a Slot Camera assigned"
        frame = self._grab_camera_frame(lot.slot_camera_id)
        if frame is None:
            return False, None, "Slot camera frame is not available yet"
        latency_ms = self._process_lot_frame(db, lot, frame, force_immediate_flip=force_immediate_flip)
        return True, latency_ms, "Scanned camera slots"

    def _process_lot_frame(
        self,
        db: Session,
        lot: ParkingLot,
        frame_bgr: np.ndarray,
        force_immediate_flip: bool = False,
    ) -> float:
        slots = ensure_default_slots_for_lot(db, lot.id)
        cam_slots = [s for s in slots if s.detection_source == "camera_ai"]
        if not cam_slots:
            return 0.0

        t0 = time.perf_counter()
        vehicles, _pmask, _cmask = _detect_vehicles_and_people(frame_bgr)
        h, w = frame_bgr.shape[:2]

        yolo_thr = float(settings.slot_ai_yolo_threshold)
        diff_thr = float(settings.slot_ai_diff_threshold)
        req_hits = 1 if force_immediate_flip else max(1, int(settings.slot_ai_hysteresis_cycles))

        now = datetime.utcnow()
        occ_changed = False

        for slot in cam_slots:
            poly = _parse_polygon(slot.polygon_json, slot.slot_code)
            raw_occ, y_score, d_score, _ = score_slot_polygon(
                frame_bgr,
                vehicles,
                poly,
                slot.baseline_json,
                detect_mode=slot.detect_mode or "auto",
                yolo_thr=yolo_thr,
                diff_thr=diff_thr,
            )

            slot.yolo_conf = y_score
            slot.diff_score = d_score

            if raw_occ == slot.occupied:
                slot.pending_state = None
                slot.pending_hits = 0
            else:
                if slot.pending_state == raw_occ:
                    slot.pending_hits = int(slot.pending_hits or 0) + 1
                else:
                    slot.pending_state = raw_occ
                    slot.pending_hits = 1

                if slot.pending_hits >= req_hits:
                    slot.occupied = raw_occ
                    slot.pending_state = None
                    slot.pending_hits = 0
                    slot.last_changed_at = now
                    occ_changed = True
                    if raw_occ:
                        runtime_store.release_slot_if_occupied(lot.id, slot.slot_code)
            db.add(slot)

        latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        db.commit()
        runtime_store.set_slot_ai_latency(lot.id, latency_ms)

        guidance = build_guidance_summary(db, lot, slots)
        self._render_annotated_preview(lot.id, frame_bgr, cam_slots, vehicles, guidance.recommended_slot, latency_ms)

        if occ_changed:
            push_pc_sync_to_hardware(db, lot.id, self._rfid_reader_manager, force=True)
            try:
                from app.services.coreiot_gateway import notify_coreiot_telemetry_dirty
                notify_coreiot_telemetry_dirty()
            except Exception:
                pass
        return latency_ms

    def _render_annotated_preview(
        self,
        lot_id: int,
        frame_bgr: np.ndarray,
        cam_slots: list[ParkingSlot],
        vehicles: list[dict[str, Any]],
        recommended_slot: str | None,
        latency_ms: float,
    ) -> None:
        vis = frame_bgr.copy()
        h, w = vis.shape[:2]

        for veh in vehicles:
            if int(veh.get("class_id", -1)) not in _SLOT_VEHICLE_CLASS_IDS:
                continue
            x1, y1, x2, y2 = (int(v) for v in veh["box"])
            cv2.rectangle(vis, (x1, y1), (x2, y2), (255, 200, 0), 2)
            lbl = f"{veh.get('label', 'Car')} {float(veh.get('conf', 0.0)):.2f}"
            cv2.putText(vis, lbl, (x1, max(16, y1 - 6)), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 200, 0), 1, cv2.LINE_AA)

        for slot in cam_slots:
            if slot.detection_source != "camera_ai":
                continue
            poly = _parse_polygon(slot.polygon_json, slot.slot_code)
            pts = _polygon_to_px(poly, w, h)
            is_target = (recommended_slot == slot.slot_code) and not slot.occupied
            color = (0, 65, 255) if slot.occupied else ((255, 220, 0) if is_target else (34, 197, 94))
            cv2.polylines(vis, [pts], True, color, 3 if is_target else 2)
            if len(pts) > 0:
                tx, ty = int(pts[0][0]) + 4, int(pts[0][1]) + 18
                state_txt = "CAR" if slot.occupied else ("GUIDE>" if is_target else "FREE")
                metric_parts = []
                if slot.yolo_conf is not None:
                    metric_parts.append(f"Y:{slot.yolo_conf:.2f}")
                if slot.diff_score is not None:
                    metric_parts.append(f"D:{slot.diff_score:.2f}")
                tag = f"{slot.slot_code} [{state_txt}]"
                if metric_parts:
                    tag += " " + " ".join(metric_parts)
                cv2.putText(vis, tag, (tx, ty), cv2.FONT_HERSHEY_SIMPLEX, 0.48, color, 2, cv2.LINE_AA)

        cv2.putText(
            vis,
            f"Slot AI: {latency_ms:.0f}ms | Zone B (Camera ROI)",
            (10, h - 12),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.52,
            (240, 248, 255),
            2,
            cv2.LINE_AA,
        )
        ok, buf = cv2.imencode(".jpg", vis, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
        if ok:
            with self._preview_lock:
                self._latest_previews[lot_id] = buf.tobytes()

    def _run_loop(self) -> None:
        last_hb = 0.0
        while self._running.is_set():
            cycle_start = time.monotonic()
            try:
                with self._db_session_factory() as db:
                    lots = list(db.scalars(select(ParkingLot).order_by(ParkingLot.id.asc())).all())
                    target_cam_ids = {int(lot.slot_camera_id) for lot in lots if lot.slot_camera_id}
                    self._sync_pinned_viewers(target_cam_ids)
                    for lot in lots:
                        if not self._running.is_set():
                            break
                        if lot.slot_camera_id:
                            frame = self._grab_camera_frame(lot.slot_camera_id)
                            if frame is not None:
                                self._process_lot_frame(db, lot, frame, force_immediate_flip=False)

                    # Keep PC heartbeat & 8-slot state synced down to every lot's gate_node
                    if (cycle_start - last_hb) >= 2.0 and lots:
                        last_hb = cycle_start
                        for lot in lots:
                            push_pc_sync_to_hardware(db, lot.id, self._rfid_reader_manager, force=True)
            except Exception as exc:
                print(f"[SLOT AI] Worker cycle error: {exc}")

            elapsed = time.monotonic() - cycle_start
            sleep_sec = max(0.3, float(settings.slot_ai_interval_seconds) - elapsed)
            self._running.wait(timeout=sleep_sec)
