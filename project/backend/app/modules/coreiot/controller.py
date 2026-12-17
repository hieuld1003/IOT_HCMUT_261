from __future__ import annotations

from fastapi import APIRouter, Depends

from app.dependencies import get_coreiot_gateway
from app.modules.coreiot.schema import CoreIotConfigUpdateIn, CoreIotStatusOut
from app.services.coreiot_gateway import CoreIotGatewayService, CoreIotRuntimeConfig, load_coreiot_config

router = APIRouter(prefix="/coreiot", tags=["coreiot"])


@router.get("/status", response_model=CoreIotStatusOut)
def get_coreiot_status_endpoint(
    gw: CoreIotGatewayService = Depends(get_coreiot_gateway),
) -> CoreIotStatusOut:
    return CoreIotStatusOut(**gw.get_status())


@router.put("/config", response_model=CoreIotStatusOut)
def update_coreiot_config_endpoint(
    payload: CoreIotConfigUpdateIn,
    gw: CoreIotGatewayService = Depends(get_coreiot_gateway),
) -> CoreIotStatusOut:
    current = load_coreiot_config()
    next_token = current.token if payload.token is None or not payload.token.strip() else payload.token.strip()
    new_cfg = CoreIotRuntimeConfig(
        enabled=bool(payload.enabled),
        host=payload.host.strip(),
        port=int(payload.port),
        token=next_token,
        use_tls=bool(payload.use_tls),
        telemetry_interval_seconds=float(payload.telemetry_interval_seconds),
    )
    gw.update_config(new_cfg)
    return CoreIotStatusOut(**gw.get_status())


@router.post("/reconnect", response_model=CoreIotStatusOut)
def reconnect_coreiot_endpoint(
    gw: CoreIotGatewayService = Depends(get_coreiot_gateway),
) -> CoreIotStatusOut:
    gw.reconnect_now()
    return CoreIotStatusOut(**gw.get_status())


@router.post("/push-now")
def push_coreiot_now_endpoint(
    gw: CoreIotGatewayService = Depends(get_coreiot_gateway),
) -> dict[str, object]:
    pushed = gw.publish_now()
    return {"ok": pushed, "status": gw.get_status()}
