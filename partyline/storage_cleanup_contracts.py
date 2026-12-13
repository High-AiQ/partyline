"""Full storage sweep status shared by REST and WebSocket."""

from typing import Literal

from pydantic import BaseModel, ConfigDict

SweepTrigger = Literal["startup", "manual"]


class StorageCleanupStatus(BaseModel):
    model_config = ConfigDict(frozen=True)

    running: bool = False
    trigger: SweepTrigger | None = None
    phase: str = ""
    processed: int = 0
    total: int = 0
    removed_count: int = 0
    skipped_count: int = 0
    freed_bytes: int = 0
    started_at: float | None = None
    finished_at: float | None = None
    error: str | None = None


class StorageCleanupStatusEvent(BaseModel):
    type: Literal["storage_cleanup_status"] = "storage_cleanup_status"
    status: StorageCleanupStatus
