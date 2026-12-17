from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ParkingSessionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    plate: str | None
    rfid_card: str
    entry_time: datetime
    exit_time: datetime | None
    status: str
    lot_id: int | None
    lot_name: str | None = None
    entry_camera_id: int | None
    exit_camera_id: int | None
    entry_camera_name: str | None = None
    exit_camera_name: str | None = None
    entry_snapshot_path: str | None
    exit_snapshot_path: str | None
    entry_snapshot_url: str | None = None
    exit_snapshot_url: str | None = None
    ai_plate_match: bool | None = None
    ai_exit_plate: str | None = None
    entry_vehicle_color: str | None = None
    exit_vehicle_color: str | None = None
    entry_vehicle_type: str | None = None
    exit_vehicle_type: str | None = None
    ai_color_match: bool | None = None
    gate_decision: str | None = None
    decision_reason: str | None = None
    auth_method: str | None = None
    assigned_slot: str | None = None
    soc_resolved_at: datetime | None = None
    soc_resolved_by: str | None = None
    soc_note: str | None = None
    # Computed
    duration_minutes: int = 0
    fee: int = 0
    currency: str = ""


class SocActionIn(BaseModel):
    action: Literal["approve_open", "reject_hold"]
    note: str | None = Field(default=None, max_length=255)
    corrected_plate: str | None = Field(default=None, max_length=32)


class SocActionOut(BaseModel):
    ok: bool = True
    session: ParkingSessionOut
    gate_command_sent: bool = False
    message: str


class SocQueueOut(BaseModel):
    pending_count: int
    items: list[ParkingSessionOut]
