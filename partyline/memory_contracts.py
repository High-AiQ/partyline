"""Memory controls and host-observed exit evidence."""

from typing import Any, Literal

from pydantic import BaseModel, Field


class ProcessExit(BaseModel):
    code: int
    reason: Literal["oom", "unverified", "exit"] = "exit"
    limit_bytes: int = Field(gt=0)
    peak_bytes: int | None = Field(default=None, ge=0)
    scope: str | None = None
    result: str | None = None
    startup: bool = False
    last_output: str | None = None
    # Set when the exit came from a signal (negative code or 128+N): its name, and
    # who sent it — partyline's own stop, or "external".
    signal: str | None = None
    sent_by: str | None = None


class MemoryIncident(ProcessExit):
    id: int
    created_at: float


class MemoryLimitRequest(BaseModel):
    limit: str | None = Field(default=None, pattern=r"^[1-9][0-9]{0,5}[KMG]$")


class MemorySettings(BaseModel):
    configured_limit: str | None = None
    effective_limit: str
    default_limit: str = "4G"
    maximum_bytes: int
    live: bool = False
    applied_live: bool | None = None
    last_incident: MemoryIncident | None = None


class MemoryRequestEvent(BaseModel):
    """The pending memory limit request on a line changed."""
    type: Literal["memory_request"] = "memory_request"
    request: Any = None


class MemoryUsageEvent(BaseModel):
    """Best-effort memory reading for one live attachment.

    ``usage_bytes`` is the advisory working set — ``memory.current`` minus
    file pages other than ``shmem``, clamped to at least ``anon`` — and
    ``raw_bytes`` keeps the raw ``memory.current`` beside it. ``anon_bytes``,
    ``kernel_bytes``, and ``file_bytes`` expose the raw-total breakdown when
    available.
    """
    type: Literal["memory_usage"] = "memory_usage"
    attachment_id: str
    usage_bytes: int
    cap_bytes: int
    raw_bytes: int | None = None
    anon_bytes: int | None = Field(default=None, ge=0)
    file_bytes: int | None = Field(default=None, ge=0)
    kernel_bytes: int | None = Field(default=None, ge=0)
    percent: int


MemoryEvent = MemoryRequestEvent | MemoryUsageEvent
