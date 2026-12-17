from __future__ import annotations

from fastapi import Request

from app.services.camera_stream import CameraStreamManager
from app.services.coreiot_gateway import CoreIotGatewayService
from app.services.rfid_usb_reader import RfidReaderManager
from app.services.slot_camera_monitor import SlotCameraMonitor


def get_camera_manager(request: Request) -> CameraStreamManager:
    return request.app.state.camera_manager


def get_rfid_reader_manager(request: Request) -> RfidReaderManager:
    return request.app.state.rfid_reader_manager


def get_slot_monitor(request: Request) -> SlotCameraMonitor:
    return request.app.state.slot_monitor


def get_coreiot_gateway(request: Request) -> CoreIotGatewayService:
    return request.app.state.coreiot_gateway
