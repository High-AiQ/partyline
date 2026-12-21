"""Shared JSON contracts and limits for the native screen helper protocol."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

PROTOCOL_VERSION = 1
MAX_FRAME_BYTES = 4 * 1024 * 1024
PAIR_CODE_TTL = 300
HEARTBEAT_SECONDS = 15
HEARTBEAT_TIMEOUT = 45


class PairResponse(BaseModel):
    code: str
    expires_in: int


class PairClaim(BaseModel):
    code: str = Field(min_length=1, max_length=8)
    device_name: str = Field(max_length=120)
    os: str = Field(max_length=40)


class PairClaimResponse(BaseModel):
    device_id: str
    token: str


class Monitor(BaseModel):
    id: str | int
    x: int
    y: int
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    scale: float = Field(gt=0)
    primary: bool


class HelperMessage(BaseModel):
    model_config = ConfigDict(extra="allow")
    type: str


class HelperHello(HelperMessage):
    type: Literal["hello"]
    protocol: Literal[1]
    device_name: str
    os: str
    helper_version: str
    monitors: list[Monitor]
    capabilities: list[str] = Field(default_factory=list)
    tools: int = 0  # local-tools protocol version; absent on helpers that predate it
    update_check: bool = False
    auto_update: bool = False
    update_recovery: bool = False
