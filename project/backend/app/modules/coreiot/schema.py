from __future__ import annotations

from pydantic import BaseModel, Field


class CoreIotConfigUpdateIn(BaseModel):
    enabled: bool = False
    host: str = Field(default="app.coreiot.io", min_length=1, max_length=255)
    port: int = Field(default=1883, ge=1, le=65535)
    token: str | None = Field(default=None, max_length=256)
    use_tls: bool = False
    telemetry_interval_seconds: float = Field(default=3.0, ge=1.0, le=60.0)


class CoreIotStatusOut(BaseModel):
    paho_available: bool = True
    enabled: bool = False
    host: str
    port: int
    use_tls: bool
    telemetry_interval_seconds: float
    has_token: bool
    token_masked: str = ""
    connected: bool = False
    connecting: bool = False
    last_error: str | None = None
    last_tx_at: str | None = None
    last_rpc_at: str | None = None
    last_rpc_summary: str | None = None
    tx_count: int = 0
    rx_rpc_count: int = 0
    soc_alert_active: bool = False
    soc_alert_message: str | None = None
    sub_devices: list[str] = Field(default_factory=list)
