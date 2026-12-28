"""Drive extension of the authenticated helper socket. Coordinates are JPEG pixels."""

from typing import Literal

from pydantic import BaseModel, Field

from .screen_protocol import MAX_FRAME_BYTES
from .transcriber import DEFAULT_MAX_BYTES


class SessionMessage(BaseModel):
    session_id: str


class Frame(SessionMessage):
    seq: int = Field(ge=0)
    width: int = Field(gt=0, le=16384)
    height: int = Field(gt=0, le=16384)
    monitor_left: int
    monitor_top: int
    monitor_width: int = Field(gt=0)
    monitor_height: int = Field(gt=0)
    ts: float


class Audio(SessionMessage):
    sample_rate: int = Field(ge=8000, le=192000)
    channels: Literal[1, 2]
    format: Literal["pcm16", "wav"]
    final: bool
    cancel: bool = False
    stream: bool = False
    hands_free: bool = False
    stop_listening: bool = False


def decode_binary(packet: bytes) -> tuple[Frame | Audio, bytes]:
    if len(packet) < 5 or packet[0] not in (1, 2):
        raise ValueError("invalid drive packet")
    size = int.from_bytes(packet[1:5], "big")
    length = len(packet) - 5 - size
    frame = packet[0] == 1
    if size > 8192 or length < int(frame) or length > (MAX_FRAME_BYTES if frame else DEFAULT_MAX_BYTES):
        raise ValueError("invalid drive packet size")
    meta = (Frame if frame else Audio).model_validate_json(packet[5:5+size])
    return meta, packet[5+size:]


class UserInput(SessionMessage):
    kind: Literal["click", "double", "right", "move", "key", "escape_double"]
    x: int | None = None
    y: int | None = None
    button: str | None = None
    ts: float | None = None


class Ack(SessionMessage):
    cmd_id: str
    ok: bool
    error: str | None = None


class Utterance(BaseModel):
    text: str = Field(min_length=1, max_length=4096, pattern=r"\S")


class Start(SessionMessage):
    type: Literal["drive_start"] = "drive_start"
    max_long_edge: int = 1280
    jpeg_quality: int = 75
    min_change: float = 0.00002
    max_fps: int = 12
    audio_cancel: bool = True
    live_audio: bool = False


class CaptureConfig(SessionMessage):
    type: Literal["drive_capture_config"] = "drive_capture_config"
    max_long_edge: int = 1280
    jpeg_quality: int = 75
    min_change: float = 0.00002
    max_fps: int = 12


class Overlay(SessionMessage):
    type: Literal["drive_overlay"] = "drive_overlay"
    action: Literal["set", "clear"]
    text: str = ""
    x: int | None = None
    y: int | None = None
    color: str = "white"
    size: Literal["sm", "md", "lg", "xl"] = "md"
    theme: Literal["dark", "light"] = "dark"


class Stop(SessionMessage):
    type: Literal["drive_stop"] = "drive_stop"
    reason: str


class Command(SessionMessage):
    type: Literal["drive_cmd"] = "drive_cmd"
    cmd_id: str
    verb: Literal["move", "click", "double", "drag", "scroll", "type", "press", "hold", "release", "wait",
                  "move_relative", "key_burst", "set_keys", "game_tick"]
    args: dict


MAX_CHAT_ENTRY_CHARS = 500
HUD_CHAT_ENTRIES = 12


class ChatEntry(BaseModel):
    role: Literal["user", "assistant"]
    text: str
    kind: Literal["message", "reply", "question", "error"] = "message"
    ts: float


class Hud(SessionMessage):
    type: Literal["drive_hud"] = "drive_hud"
    status: Literal["disconnected", "idle", "listening", "thinking", "driving", "paused", "needs_input"]
    text: str
    target: dict | None = None
    owner_label: str
    line_name: str | None
    messages: list[ChatEntry] = Field(default_factory=list)
    caption: str = ""
