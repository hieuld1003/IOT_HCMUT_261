from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class ParkingSlotOut(BaseModel):
    id: int
    lot_id: int
    slot_code: str
    zone_name: str
    detection_source: str
    sort_order: int
    polygon: list[list[float]] = Field(default_factory=list)
    has_baseline: bool = False
    detect_mode: str = "auto"
    occupied: bool = False
    fault: bool = False
    reserved: bool = False
    distance_cm: float | None = None
    yolo_conf: float | None = None
    diff_score: float | None = None
    last_changed_at: datetime | None = None
    updated_at: datetime


class GuidanceSummaryOut(BaseModel):
    lot_id: int
    is_full: bool = False
    recommended_slot: str = "FULL"
    recommended_idx: int = 255
    turn_hint: str = ""
    total_car_slots: int = 8
    free_car_slots: int = 0
    occupied_car_slots: int = 0
    zone_a_free: int = 0
    zone_a_total: int = 4
    zone_b_free: int = 0
    zone_b_total: int = 4
    moto_occupied: int = 0
    moto_capacity: int = 30
    moto_free: int = 30
    pc_online: bool = True
    slots_node_online: bool = False
    gate_node_online: bool = False
    coreiot_connected: bool = False
    gate_state: str = "IDLE"
    entry_sensor: bool = False
    exit_sensor: bool = False
    entry_dist_cm: float | None = None
    exit_dist_cm: float | None = None
    relay_entry_on: bool = False
    relay_exit_on: bool = False
    espnow_rx: int = 0
    espnow_lost: int = 0
    espnow_loss_pct: float = 0.0
    ai_slot_latency_ms: float | None = None
    last_check_in_latency_ms: float | None = None


class ParkingSlotMapOut(BaseModel):
    lot_id: int
    lot_name: str
    slot_camera_id: int | None = None
    slots: list[ParkingSlotOut] = Field(default_factory=list)
    guidance: GuidanceSummaryOut


class SlotPolygonItemIn(BaseModel):
    slot_code: str = Field(min_length=1, max_length=16)
    polygon: list[list[float]] = Field(min_length=3, max_length=12)
    detect_mode: Literal["auto", "yolo", "baseline"] | None = None


class SlotPolygonsUpdateIn(BaseModel):
    items: list[SlotPolygonItemIn]


class SlotScanModeIn(BaseModel):
    detect_mode: Literal["auto", "yolo", "baseline"] = "auto"


class MotoCounterAdjustIn(BaseModel):
    delta: int | None = Field(default=None, ge=-500, le=500)
    occupied: int | None = Field(default=None, ge=0, le=100000)
    capacity: int | None = Field(default=None, ge=0, le=100000)


class SlotOverrideIn(BaseModel):
    occupied: bool
    fault: bool = False
