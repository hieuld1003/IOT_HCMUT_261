from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, utcnow


class ParkingSlot(Base):
    """Từng ô đỗ ô tô cụ thể (Khu A: A1..A4 cảm biến siêu âm, Khu B: B1..B4 Camera AI)."""

    __tablename__ = "parking_slots"
    __table_args__ = (Index("ix_parking_slots_lot_order", "lot_id", "sort_order"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    lot_id: Mapped[int] = mapped_column(ForeignKey("parking_lots.id", ondelete="CASCADE"), nullable=False, index=True)
    slot_code: Mapped[str] = mapped_column(String(16), nullable=False)
    zone_name: Mapped[str] = mapped_column(String(64), default="Zone A", nullable=False)
    detection_source: Mapped[str] = mapped_column(String(32), default="ultrasonic", nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    polygon_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    baseline_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    detect_mode: Mapped[str] = mapped_column(String(24), default="auto", nullable=False)
    occupied: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    fault: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    distance_mm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    yolo_conf: Mapped[float | None] = mapped_column(Float, nullable=True)
    diff_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    pending_state: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    pending_hits: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_changed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)
