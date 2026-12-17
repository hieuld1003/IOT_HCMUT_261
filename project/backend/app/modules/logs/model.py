from __future__ import annotations

from datetime import datetime
from enum import Enum

from sqlalchemy import DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, utcnow


class LogType(str, Enum):
    RFID_IN = "rfid_in"
    RFID_OUT = "rfid_out"
    PLATE_READ = "plate_read"
    SESSION_IN = "session_in"
    SESSION_OUT = "session_out"
    CAMERA_ADDED = "camera_added"
    CAMERA_REMOVED = "camera_removed"
    REMOTE_GATE = "remote_gate"
    SOC_ACTION = "soc_action"
    COREIOT_RPC = "coreiot_rpc"


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    event_type: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    actor: Mapped[str] = mapped_column(String(64), default="system", nullable=False)
    message: Mapped[str] = mapped_column(String(255), nullable=False)
    details_json: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True, nullable=False)


class LogEntry:
    def __init__(
        self,
        timestamp: datetime,
        log_type: LogType,
        message: str,
        details: dict | None = None,
    ):
        self.timestamp = timestamp
        self.log_type = log_type
        self.message = message
        self.details = details or {}

    def to_dict(self) -> dict:
        return {
            "timestamp": self.timestamp.isoformat(),
            "type": self.log_type.value,
            "message": self.message,
            "details": self.details,
        }
