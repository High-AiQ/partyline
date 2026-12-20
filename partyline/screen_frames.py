"""Frame metadata and pending walkthrough capture."""

from dataclasses import dataclass, field


@dataclass
class BufferedFrame:
    data: bytes
    ts_ms: int
    region: dict
    out_width: int
    out_height: int
    pointer: dict | None
    mime: str


@dataclass
class ShareBuffer:
    share_id: str
    conv_id: str
    device_id: str
    owner_id: int
    requested_by: str
    region: dict
    status: str = "waiting"
    frames: list[BufferedFrame] = field(default_factory=list)
