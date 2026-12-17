from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.parking_lots.model import ParkingLot
from app.modules.parking_slots.model import ParkingSlot
from app.modules.parking_slots.schema import (
    GuidanceSummaryOut,
    MotoCounterAdjustIn,
    ParkingSlotMapOut,
    ParkingSlotOut,
    SlotOverrideIn,
    SlotPolygonItemIn,
)
from app.modules.sessions.model import ParkingSession

if TYPE_CHECKING:
    from app.services.rfid_usb_reader import RfidReaderManager

_DEFAULT_CAMERA_POLYGONS: dict[str, list[list[float]]] = {
    "B4": [[0.06, 0.34], [0.24, 0.34], [0.24, 0.86], [0.06, 0.86]],
    "B3": [[0.29, 0.34], [0.48, 0.34], [0.48, 0.86], [0.29, 0.86]],
    "B2": [[0.53, 0.34], [0.72, 0.34], [0.72, 0.86], [0.53, 0.86]],
    "B1": [[0.77, 0.34], [0.95, 0.34], [0.95, 0.86], [0.77, 0.86]],
}

_SLOT_DEFS: tuple[tuple[str, str, str, int], ...] = (
    ("A1", "Zone A (Ultrasonic)", "ultrasonic", 0),
    ("A2", "Zone A (Ultrasonic)", "ultrasonic", 1),
    ("A3", "Zone A (Ultrasonic)", "ultrasonic", 2),
    ("A4", "Zone A (Ultrasonic)", "ultrasonic", 3),
    ("B1", "Zone B (Camera AI)", "camera_ai", 4),
    ("B2", "Zone B (Camera AI)", "camera_ai", 5),
    ("B3", "Zone B (Camera AI)", "camera_ai", 6),
    ("B4", "Zone B (Camera AI)", "camera_ai", 7),
)

_RESERVATION_TTL_SECONDS = 20.0
_HW_ONLINE_TTL_SECONDS = 5.0


@dataclass
class LotHardwareRuntime:
    gate_state: str = "IDLE"
    entry_sensor: bool = False
    exit_sensor: bool = False
    entry_mm: int | None = None
    exit_mm: int | None = None
    relay_entry_on: bool = False
    relay_exit_on: bool = False
    esp_rx: int = 0
    esp_lost: int = 0
    last_gate_hw_monotonic: float = 0.0
    last_slots_hw_monotonic: float = 0.0
    ai_slot_latency_ms: float | None = None
    last_check_in_latency_ms: float | None = None
    coreiot_connected: bool = False
    last_sync_signature: str = ""
    reservations: dict[str, float] = field(default_factory=dict)  # slot_code -> expires_monotonic
    capture_reset_at: datetime | None = None
    capture_reset_loaded: bool = False


class _HardwareRuntimeStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_lot: dict[int, LotHardwareRuntime] = {}
        self._coreiot_connected: bool = False

    def for_lot(self, lot_id: int) -> LotHardwareRuntime:
        with self._lock:
            rt = self._by_lot.get(lot_id)
            if rt is None:
                rt = LotHardwareRuntime()
                rt.coreiot_connected = self._coreiot_connected
                self._by_lot[lot_id] = rt
            return rt

    def snapshot(self, lot_id: int) -> LotHardwareRuntime:
        with self._lock:
            rt = self._by_lot.get(lot_id)
            if rt is None:
                return LotHardwareRuntime(coreiot_connected=self._coreiot_connected)
            now = time.monotonic()
            active_res = {k: v for k, v in rt.reservations.items() if v > now}
            rt.reservations = active_res
            return LotHardwareRuntime(
                gate_state=rt.gate_state,
                entry_sensor=rt.entry_sensor,
                exit_sensor=rt.exit_sensor,
                entry_mm=rt.entry_mm,
                exit_mm=rt.exit_mm,
                relay_entry_on=rt.relay_entry_on,
                relay_exit_on=rt.relay_exit_on,
                esp_rx=rt.esp_rx,
                esp_lost=rt.esp_lost,
                last_gate_hw_monotonic=rt.last_gate_hw_monotonic,
                last_slots_hw_monotonic=rt.last_slots_hw_monotonic,
                ai_slot_latency_ms=rt.ai_slot_latency_ms,
                last_check_in_latency_ms=rt.last_check_in_latency_ms,
                coreiot_connected=self._coreiot_connected,
                last_sync_signature=rt.last_sync_signature,
                reservations=dict(active_res),
            )

    def update_hw_telemetry(self, lot_id: int, hw: dict[str, Any]) -> None:
        with self._lock:
            rt = self._by_lot.setdefault(lot_id, LotHardwareRuntime())
            now = time.monotonic()
            rt.last_gate_hw_monotonic = now
            rt.gate_state = str(hw.get("gate") or rt.gate_state)
            rt.entry_sensor = bool(int(hw.get("entry_us", 0)))
            rt.exit_sensor = bool(int(hw.get("exit_us", 0)))
            e_mm = int(hw.get("entry_mm", 65535))
            x_mm = int(hw.get("exit_mm", 65535))
            rt.entry_mm = None if e_mm >= 65535 else e_mm
            rt.exit_mm = None if x_mm >= 65535 else x_mm
            relay_mask = int(hw.get("relay", 0))
            rt.relay_entry_on = bool(relay_mask & 0x01)
            rt.relay_exit_on = bool(relay_mask & 0x02)
            prev_rx = rt.esp_rx
            new_rx = int(hw.get("esp_rx", prev_rx))
            rt.esp_rx = new_rx
            rt.esp_lost = int(hw.get("esp_lost", rt.esp_lost))
            a_fault = int(hw.get("a_fault", 15))
            if (new_rx > prev_rx) or (new_rx > 0 and a_fault != 15):
                rt.last_slots_hw_monotonic = now

    def set_slot_ai_latency(self, lot_id: int, latency_ms: float) -> None:
        with self._lock:
            rt = self._by_lot.setdefault(lot_id, LotHardwareRuntime())
            rt.ai_slot_latency_ms = round(float(latency_ms), 1)

    def set_checkin_latency(self, lot_id: int, latency_ms: float) -> None:
        with self._lock:
            rt = self._by_lot.setdefault(lot_id, LotHardwareRuntime())
            rt.last_check_in_latency_ms = round(float(latency_ms), 1)

    def reserve_slot(self, lot_id: int, slot_code: str) -> None:
        with self._lock:
            rt = self._by_lot.setdefault(lot_id, LotHardwareRuntime())
            rt.reservations[slot_code] = time.monotonic() + _RESERVATION_TTL_SECONDS

    def release_slot_if_occupied(self, lot_id: int, slot_code: str) -> None:
        with self._lock:
            rt = self._by_lot.get(lot_id)
            if rt:
                rt.reservations.pop(slot_code, None)

    def clear_lot_state(self, lot_id: int, reset_at: datetime | None = None) -> None:
        with self._lock:
            rt = self._by_lot.setdefault(lot_id, LotHardwareRuntime())
            rt.reservations.clear()
            rt.last_sync_signature = ""
            rt.gate_state = "IDLE"
            if reset_at is not None:
                rt.capture_reset_at = reset_at
                rt.capture_reset_loaded = True

    def get_capture_reset_state(self, lot_id: int) -> tuple[bool, datetime | None]:
        with self._lock:
            rt = self._by_lot.get(lot_id)
            if rt is None:
                return False, None
            return rt.capture_reset_loaded, rt.capture_reset_at

    def set_capture_reset_at(self, lot_id: int, reset_at: datetime | None) -> None:
        with self._lock:
            rt = self._by_lot.setdefault(lot_id, LotHardwareRuntime())
            rt.capture_reset_at = reset_at
            rt.capture_reset_loaded = True

    def set_coreiot_connected(self, connected: bool) -> None:
        with self._lock:
            self._coreiot_connected = bool(connected)


runtime_store = _HardwareRuntimeStore()


def _parse_polygon(raw: str | None, slot_code: str) -> list[list[float]]:
    if raw:
        try:
            pts = json.loads(raw)
            if isinstance(pts, list) and len(pts) >= 3:
                return [[float(p[0]), float(p[1])] for p in pts]
        except Exception:
            pass
    return [list(pt) for pt in _DEFAULT_CAMERA_POLYGONS.get(slot_code, [])]


def ensure_default_slots_for_lot(db: Session, lot_id: int) -> list[ParkingSlot]:
    existing = list(
        db.scalars(
            select(ParkingSlot).where(ParkingSlot.lot_id == lot_id).order_by(ParkingSlot.sort_order.asc())
        ).all()
    )
    existing_codes = {s.slot_code for s in existing}
    created_any = False
    for code, zone, source, order in _SLOT_DEFS:
        if code in existing_codes:
            continue
        poly = _DEFAULT_CAMERA_POLYGONS.get(code)
        slot = ParkingSlot(
            lot_id=lot_id,
            slot_code=code,
            zone_name=zone,
            detection_source=source,
            sort_order=order,
            polygon_json=json.dumps(poly) if poly else None,
            detect_mode="auto",
        )
        db.add(slot)
        created_any = True
    if created_any:
        db.commit()
        existing = list(
            db.scalars(
                select(ParkingSlot).where(ParkingSlot.lot_id == lot_id).order_by(ParkingSlot.sort_order.asc())
            ).all()
        )
    return existing


def resolve_lot_id_for_hardware(db: Session, lot_id: int | None) -> int | None:
    if lot_id is not None:
        return lot_id
    first_lot = db.scalar(select(ParkingLot.id).order_by(ParkingLot.id.asc()).limit(1))
    return int(first_lot) if first_lot is not None else None


def _slot_to_out(slot: ParkingSlot, reserved_codes: set[str]) -> ParkingSlotOut:
    dist_cm = round(slot.distance_mm / 10.0, 1) if slot.distance_mm is not None and slot.distance_mm < 65535 else None
    return ParkingSlotOut(
        id=slot.id,
        lot_id=slot.lot_id,
        slot_code=slot.slot_code,
        zone_name=slot.zone_name,
        detection_source=slot.detection_source,
        sort_order=slot.sort_order,
        polygon=_parse_polygon(slot.polygon_json, slot.slot_code),
        has_baseline=bool(slot.baseline_json),
        detect_mode=slot.detect_mode or "auto",
        occupied=bool(slot.occupied),
        fault=bool(slot.fault),
        reserved=slot.slot_code in reserved_codes and not slot.occupied,
        distance_cm=dist_cm,
        yolo_conf=round(slot.yolo_conf, 3) if slot.yolo_conf is not None else None,
        diff_score=round(slot.diff_score, 3) if slot.diff_score is not None else None,
        last_changed_at=slot.last_changed_at,
        updated_at=slot.updated_at,
    )


def build_guidance_summary(db: Session, lot: ParkingLot, slots: list[ParkingSlot]) -> GuidanceSummaryOut:
    rt = runtime_store.snapshot(lot.id)
    now_mono = time.monotonic()
    reserved_codes = set(rt.reservations.keys())

    a_slots = [s for s in slots if s.detection_source == "ultrasonic"]
    b_slots = [s for s in slots if s.detection_source == "camera_ai"]

    a_free = sum(1 for s in a_slots if not s.occupied and not s.fault and s.slot_code not in reserved_codes)
    b_free = sum(1 for s in b_slots if not s.occupied and not s.fault and s.slot_code not in reserved_codes)
    total_free = a_free + b_free
    total_slots = len(slots) or 8
    occ_physical = sum(1 for s in slots if s.occupied)

    active_sessions = int(
        db.scalar(
            select(func.count(ParkingSession.id)).where(
                ParkingSession.lot_id == lot.id,
                ParkingSession.exit_time.is_(None),
            )
        )
        or 0
    )

    best_slot: ParkingSlot | None = None
    for s in slots:
        if not s.occupied and not s.fault and s.slot_code not in reserved_codes:
            best_slot = s
            break

    if best_slot is not None:
        rec_label = best_slot.slot_code
        rec_idx = int(best_slot.sort_order)
        turn_hint = "QUEO TRAI" if best_slot.detection_source == "ultrasonic" else "DI THANG"
        is_full = False
    else:
        rec_label = "FULL"
        rec_idx = 255
        turn_hint = "BAI DAY"
        is_full = True

    total_esp = rt.esp_rx + rt.esp_lost
    loss_pct = round((rt.esp_lost / total_esp) * 100.0, 2) if total_esp > 0 else 0.0

    moto_cap = int(lot.moto_capacity or 0)
    moto_occ = min(int(lot.moto_occupied or 0), moto_cap) if moto_cap else 0
    moto_free = max(0, moto_cap - moto_occ)

    return GuidanceSummaryOut(
        lot_id=lot.id,
        is_full=is_full,
        recommended_slot=rec_label,
        recommended_idx=rec_idx,
        turn_hint=turn_hint,
        total_car_slots=total_slots,
        free_car_slots=total_free,
        occupied_car_slots=max(occ_physical, min(total_slots, active_sessions)),
        zone_a_free=a_free,
        zone_a_total=len(a_slots) or 4,
        zone_b_free=b_free,
        zone_b_total=len(b_slots) or 4,
        moto_occupied=moto_occ,
        moto_capacity=moto_cap,
        moto_free=moto_free,
        pc_online=True,
        slots_node_online=(now_mono - rt.last_slots_hw_monotonic) <= _HW_ONLINE_TTL_SECONDS if rt.last_slots_hw_monotonic else False,
        gate_node_online=(now_mono - rt.last_gate_hw_monotonic) <= _HW_ONLINE_TTL_SECONDS if rt.last_gate_hw_monotonic else False,
        coreiot_connected=rt.coreiot_connected,
        gate_state=rt.gate_state,
        entry_sensor=rt.entry_sensor,
        exit_sensor=rt.exit_sensor,
        entry_dist_cm=round(rt.entry_mm / 10.0, 1) if rt.entry_mm is not None else None,
        exit_dist_cm=round(rt.exit_mm / 10.0, 1) if rt.exit_mm is not None else None,
        relay_entry_on=rt.relay_entry_on,
        relay_exit_on=rt.relay_exit_on,
        espnow_rx=rt.esp_rx,
        espnow_lost=rt.esp_lost,
        espnow_loss_pct=loss_pct,
        ai_slot_latency_ms=rt.ai_slot_latency_ms,
        last_check_in_latency_ms=rt.last_check_in_latency_ms,
    )


def get_lot_slot_map(db: Session, lot_id: int) -> ParkingSlotMapOut | None:
    lot = db.get(ParkingLot, lot_id)
    if not lot:
        return None
    slots = ensure_default_slots_for_lot(db, lot_id)
    rt = runtime_store.snapshot(lot_id)
    reserved_codes = set(rt.reservations.keys())
    guidance = build_guidance_summary(db, lot, slots)
    return ParkingSlotMapOut(
        lot_id=lot.id,
        lot_name=lot.name,
        slot_camera_id=lot.slot_camera_id,
        slots=[_slot_to_out(s, reserved_codes) for s in slots],
        guidance=guidance,
    )


def push_pc_sync_to_hardware(
    db: Session,
    lot_id: int,
    rfid_reader_manager: "RfidReaderManager | None",
    force: bool = False,
) -> bool:
    if rfid_reader_manager is None:
        return False
    lot = db.get(ParkingLot, lot_id)
    if not lot:
        return False
    slots = ensure_default_slots_for_lot(db, lot_id)
    guidance = build_guidance_summary(db, lot, slots)
    b_slots = sorted([s for s in slots if s.detection_source == "camera_ai"], key=lambda s: s.sort_order)
    b_mask = 0
    for idx, s in enumerate(b_slots[:4]):
        if s.occupied:
            b_mask |= (1 << idx)

    active_sessions = int(
        db.scalar(
            select(func.count(ParkingSession.id)).where(
                ParkingSession.lot_id == lot.id,
                ParkingSession.exit_time.is_(None),
            )
        )
        or 0
    )
    total_occ_display = max(active_sessions, sum(1 for s in slots if s.occupied))
    sig = f"{len(b_slots)}:{b_mask}:{total_occ_display}:{len(slots)}:{guidance.recommended_idx}:{lot.moto_occupied}:{lot.moto_capacity}"
    rt = runtime_store.for_lot(lot_id)
    if not force and rt.last_sync_signature == sig:
        return False
    rt.last_sync_signature = sig
    return rfid_reader_manager.send_pc_sync(
        lot_id=lot_id,
        b_count=min(4, len(b_slots)),
        b_mask=b_mask,
        active_sessions=total_occ_display,
        max_capacity=len(slots) or 8,
        assigned_idx=guidance.recommended_idx,
        moto_occupied=lot.moto_occupied,
        moto_capacity=lot.moto_capacity,
    )


def apply_ultrasonic_telemetry(
    db: Session,
    lot_id: int | None,
    hw: dict[str, Any],
    rfid_reader_manager: "RfidReaderManager | None" = None,
) -> None:
    resolved_lot_id = resolve_lot_id_for_hardware(db, lot_id)
    if resolved_lot_id is None:
        return

    prev_rx = runtime_store.for_lot(resolved_lot_id).esp_rx
    runtime_store.update_hw_telemetry(resolved_lot_id, hw)
    slots = ensure_default_slots_for_lot(db, resolved_lot_id)
    a_slots = sorted([s for s in slots if s.detection_source == "ultrasonic"], key=lambda s: s.sort_order)

    a_occ = int(hw.get("a_occ", 0))
    a_fault = int(hw.get("a_fault", 15))
    dists = [int(hw.get(f"d{i}", 65535)) for i in range(4)]

    now = datetime.utcnow()
    any_dirty = False
    occ_changed = False

    new_rx = int(hw.get("esp_rx", prev_rx))
    slots_fresh_packet = new_rx > prev_rx
    slots_alive = slots_fresh_packet or (new_rx > 0 and a_fault != 15)
    if slots_alive:
        for idx, slot in enumerate(a_slots[:4]):
            new_occ = bool((a_occ >> idx) & 1)
            new_fault = bool((a_fault >> idx) & 1)
            new_dist = None if dists[idx] >= 65535 else dists[idx]

            slot_dirty = False
            if slot.occupied != new_occ:
                slot.occupied = new_occ
                slot.last_changed_at = now
                slot_dirty = True
                occ_changed = True
                if new_occ:
                    runtime_store.release_slot_if_occupied(resolved_lot_id, slot.slot_code)
            if slot.fault != new_fault:
                slot.fault = new_fault
                slot_dirty = True
            dist_changed = (
                (slot.distance_mm is None) != (new_dist is None)
                or (new_dist is not None and slot.distance_mm is not None and abs(slot.distance_mm - new_dist) >= 3)
            )
            if dist_changed:
                slot.distance_mm = new_dist
                slot_dirty = True
            if slot_dirty:
                db.add(slot)
                any_dirty = True

    if any_dirty:
        db.commit()
    if occ_changed:
        push_pc_sync_to_hardware(db, resolved_lot_id, rfid_reader_manager, force=True)
        try:
            from app.services.coreiot_gateway import notify_coreiot_telemetry_dirty
            notify_coreiot_telemetry_dirty()
        except Exception:
            pass


def update_slot_polygons(db: Session, lot_id: int, items: list[SlotPolygonItemIn]) -> ParkingSlotMapOut | None:
    lot = db.get(ParkingLot, lot_id)
    if not lot:
        return None
    slots = ensure_default_slots_for_lot(db, lot_id)
    by_code = {s.slot_code: s for s in slots}
    for item in items:
        slot = by_code.get(item.slot_code.strip().upper())
        if not slot:
            continue
        cleaned_pts = [[round(max(0.0, min(1.0, float(p[0]))), 4), round(max(0.0, min(1.0, float(p[1]))), 4)] for p in item.polygon]
        new_poly_json = json.dumps(cleaned_pts)
        if slot.polygon_json != new_poly_json:
            slot.polygon_json = new_poly_json
            slot.baseline_json = None
            slot.diff_score = None
            slot.pending_state = None
            slot.pending_hits = 0
        if item.detect_mode is not None:
            slot.detect_mode = item.detect_mode
        db.add(slot)
    db.commit()
    return get_lot_slot_map(db, lot_id)


def update_lot_slots_detect_mode(db: Session, lot_id: int, detect_mode: str) -> ParkingSlotMapOut | None:
    lot = db.get(ParkingLot, lot_id)
    if not lot:
        return None
    slots = ensure_default_slots_for_lot(db, lot_id)
    for slot in slots:
        if slot.detection_source == "camera_ai":
            slot.detect_mode = detect_mode
            db.add(slot)
    db.commit()
    return get_lot_slot_map(db, lot_id)


def override_slot_state(
    db: Session,
    lot_id: int,
    slot_code: str,
    payload: SlotOverrideIn,
    rfid_reader_manager: "RfidReaderManager | None" = None,
) -> ParkingSlotMapOut | None:
    lot = db.get(ParkingLot, lot_id)
    if not lot:
        return None
    slots = ensure_default_slots_for_lot(db, lot_id)
    code_upper = slot_code.strip().upper()
    target = next((s for s in slots if s.slot_code == code_upper), None)
    if not target:
        return None
    target.occupied = bool(payload.occupied)
    target.fault = bool(payload.fault)
    target.last_changed_at = datetime.utcnow()
    db.add(target)
    db.commit()
    if payload.occupied:
        runtime_store.release_slot_if_occupied(lot_id, code_upper)
    push_pc_sync_to_hardware(db, lot_id, rfid_reader_manager, force=True)
    try:
        from app.services.coreiot_gateway import notify_coreiot_telemetry_dirty
        notify_coreiot_telemetry_dirty()
    except Exception:
        pass
    return get_lot_slot_map(db, lot_id)


def adjust_moto_counter(
    db: Session,
    lot_id: int,
    payload: MotoCounterAdjustIn,
    rfid_reader_manager: "RfidReaderManager | None" = None,
) -> GuidanceSummaryOut | None:
    lot = db.get(ParkingLot, lot_id)
    if not lot:
        return None
    if payload.capacity is not None:
        lot.moto_capacity = max(0, payload.capacity)
    if payload.occupied is not None:
        lot.moto_occupied = max(0, min(payload.occupied, lot.moto_capacity))
    elif payload.delta is not None:
        lot.moto_occupied = max(0, min((lot.moto_occupied or 0) + payload.delta, lot.moto_capacity))
    db.add(lot)
    db.commit()
    db.refresh(lot)
    slots = ensure_default_slots_for_lot(db, lot_id)
    if rfid_reader_manager is not None:
        rfid_reader_manager.send_moto_state(lot.id, int(lot.moto_occupied or 0), int(lot.moto_capacity or 0))
        push_pc_sync_to_hardware(db, lot_id, rfid_reader_manager, force=True)
    try:
        from app.services.coreiot_gateway import notify_coreiot_telemetry_dirty
        notify_coreiot_telemetry_dirty()
    except Exception:
        pass
    return build_guidance_summary(db, lot, slots)
