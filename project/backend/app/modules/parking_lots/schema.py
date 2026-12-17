from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.config import get_settings


class ParkingLotCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    # default_factory (không phải literal) để đọc ĐÚNG giá trị .env hiện tại (PARKING_
    # DEFAULT_CAPACITY/PARKING_DEFAULT_LOT_FEE) mỗi lần validate request, không đóng băng
    # theo giá trị lúc import module - xem core/config.py.
    capacity: int = Field(default_factory=lambda: get_settings().parking_default_capacity, ge=0, le=100000)
    entry_camera_id: int | None = None
    exit_camera_id: int | None = None
    slot_camera_id: int | None = None
    moto_capacity: int = Field(default=30, ge=0, le=100000)
    moto_occupied: int = Field(default=0, ge=0, le=100000)
    ai_enabled: bool = False
    auto_gate_enabled: bool = False
    # Cổng USB/COM đầu đọc RFID riêng cho bãi này (vd /dev/ttyACM0). None/rỗng = không
    # có đầu đọc riêng, fallback cổng mặc định trong .env.
    rfid_usb_port: str | None = Field(default=None, max_length=64)
    # Giá gửi xe CỐ ĐỊNH mỗi lượt (không tính theo giờ/block - theo yêu cầu người dùng).
    fee: int = Field(default_factory=lambda: get_settings().parking_default_lot_fee, ge=0)


class ParkingLotUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    capacity: int | None = Field(default=None, ge=0, le=100000)
    entry_camera_id: int | None = None
    exit_camera_id: int | None = None
    slot_camera_id: int | None = None
    moto_capacity: int | None = Field(default=None, ge=0, le=100000)
    moto_occupied: int | None = Field(default=None, ge=0, le=100000)
    ai_enabled: bool | None = None
    auto_gate_enabled: bool | None = None
    rfid_usb_port: str | None = Field(default=None, max_length=64)
    fee: int | None = Field(default=None, ge=0)


class ParkingLotOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    capacity: int = 0
    entry_camera_id: int | None
    exit_camera_id: int | None
    slot_camera_id: int | None = None
    moto_capacity: int = 30
    moto_occupied: int = 0
    ai_enabled: bool = False
    auto_gate_enabled: bool = False
    rfid_usb_port: str | None = None
    fee: int = 3000
    # Đơn vị tiền tệ (PARKING_CURRENCY, .env) - gắn kèm theo TỪNG lot để FE hiển thị đúng
    # đơn vị cạnh giá (fmtMoney), khớp pattern currency đã dùng ở ParkingSessionOut/dashboard
    # summary/stats (không hardcode "đ" cứng ở FE - xem parking_lots/service.py::lot_to_out).
    currency: str = ""
    created_at: datetime
    updated_at: datetime
    # Computed occupancy (None khi không tính, ví dụ ở create/update response).
    occupied: int | None = None
    available: int | None = None


class SnapshotItemOut(BaseModel):
    session_id: int
    lot_id: int | None
    plate: str | None
    rfid_card: str
    direction: str
    camera_id: int | None
    timestamp: datetime
    # None khi dùng ở get_lot_capture_status với require_image=False: RFID service commit
    # session NGAY lúc quét thẻ, ảnh chốt sau qua tác vụ nền (xem
    # rfid/service.py:_finalize_check_in/_finalize_check_out) nên có thể chưa có ảnh tại
    # thời điểm poll. list_snapshot_items (require_image=True, mặc định) luôn có giá trị.
    image_path: str | None
    image_url: str | None
    vehicle_color: str | None = None
    vehicle_type: str | None = None
    gate_decision: str | None = None
    decision_reason: str | None = None


class ParkingSessionBriefOut(BaseModel):
    session_id: int
    lot_id: int | None
    plate: str | None
    rfid_card: str
    entry_time: datetime
    exit_time: datetime | None
    status: str
    entry_camera_id: int | None
    exit_camera_id: int | None
    entry_snapshot_path: str | None
    exit_snapshot_path: str | None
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


class RejectedRfidEventOut(BaseModel):
    """Lượt quẹt thẻ BỊ TỪ CHỐI (already_in/not_found) tại bãi này - không tạo
    ParkingSession nên không nằm trong `sessions`/`snapshots` ở trên, phải lấy riêng từ
    RfidEvent để trang "Chi tiết bãi xe" hiển thị được (chip vàng, phân biệt với xanh =
    thành công, đỏ = đang không quét)."""

    card_id: str
    direction: str
    result_status: str
    received_at: datetime


class ParkingLotOverviewOut(BaseModel):
    lot: ParkingLotOut
    sessions: list[ParkingSessionBriefOut]
    snapshots: list[SnapshotItemOut]
    rejected_events: list[RejectedRfidEventOut] = []


class LotCaptureStatusOut(BaseModel):
    """Phiên bản NHẸ của overview - chỉ đủ dữ liệu cho 2 ô capture + chip trạng thái ở
    trang "Chi tiết bãi xe", để FE poll tần suất CAO (gần realtime) mà không phải tính lại
    occupancy/log/AI toggle như `/overview` (nặng hơn, giữ nhịp poll chậm hơn như cũ)."""

    latest_in: SnapshotItemOut | None = None
    latest_out: SnapshotItemOut | None = None
    paired_in_for_out: SnapshotItemOut | None = None
    rejected_in: RejectedRfidEventOut | None = None
    rejected_out: RejectedRfidEventOut | None = None


class RemoteGateIn(BaseModel):
    direction: Literal["in", "out"] = "out"
    action: Literal["open", "hold"] = "open"
    note: str | None = Field(default=None, max_length=255)


class RemoteGateOut(BaseModel):
    ok: bool = True
    lot_id: int
    direction: str
    action: str
    hardware_sent: bool = False
    message: str


class AnprGateIn(BaseModel):
    direction: Literal["in", "out"] = "in"
    plate_override: str | None = Field(default=None, max_length=32)
    session_id: int | None = None


class AnprGateOut(BaseModel):
    ok: bool = True
    status: str
    gate_decision: str
    decision_reason: str
    session_id: int | None = None
    plate: str | None = None
    matched_plate: str | None = None
    vehicle_type: str | None = None
    vehicle_color: str | None = None
    hardware_sent: bool = False
    fee: int | None = None
    currency: str | None = None


class ParkingLotResetIn(BaseModel):
    mode: Literal["active", "wipe_all"] = "active"


class ParkingLotResetOut(BaseModel):
    ok: bool = True
    lot_id: int
    mode: str
    closed_sessions: int = 0
    cleared_pending: int = 0
    cleared_orphans: int = 0
    deleted_sessions: int = 0
    deleted_events: int = 0
    message: str
