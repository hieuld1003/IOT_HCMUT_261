from __future__ import annotations

# Import all SQLAlchemy models once so metadata is fully registered.
from app.modules.auth.model import AdminUser
from app.modules.cameras.model import Camera
from app.modules.logs.model import AuditLog
from app.modules.parking_lots.model import ParkingLot
from app.modules.parking_slots.model import ParkingSlot
from app.modules.plates.model import PlateRead
from app.modules.rfid.model import RfidCard, RfidEvent
from app.modules.sessions.model import ParkingSession

__all__ = [
    "Camera",
    "PlateRead",
    "ParkingSession",
    "RfidEvent",
    "RfidCard",
    "ParkingLot",
    "ParkingSlot",
    "AdminUser",
    "AuditLog",
]
