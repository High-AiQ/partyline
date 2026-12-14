"""Wire contracts for attach presets and lead-scoped staffing."""

from typing import Literal

from pydantic import BaseModel, Field


class StaffingTraits(BaseModel):
    reads_images: bool = False
    can_manage: bool = False
    implements: bool = True
    emitter: bool = False


class PresetIn(StaffingTraits):
    title: str
    name: str
    adapter: str = "opencode"
    command: str = ""
    # 5.3: how many instances of this preset may run at once. 0 means
    # unlimited — a captain preset can hold a live instance per line, the
    # same as a worker preset always could.
    max_instances: int = Field(default=0, ge=0)
    # §2.13: an explicit auto-compact threshold in tokens, the CLIs' own
    # native unit. 0 means unset, so the CLI's tuned default applies.
    auto_compact_tokens: int = Field(default=0, ge=0)
    # Compactions a process of this preset may have before it is rotated to a
    # fresh instance. Unset inherits the instance setting; 0 turns it off here.
    max_compactions: int | None = Field(default=None, ge=0, le=20)


class PresetResponse(StaffingTraits):
    id: str
    title: str
    name: str
    adapter: str
    command: str
    created_at: float
    max_instances: int = 0
    auto_compact_tokens: int = 0
    max_compactions: int | None = None


class StaffingPreset(StaffingTraits):
    id: str
    title: str
    name: str
    adapter: str


class MatchedPreset(BaseModel):
    id: str
    name: str
    title: str


class StaffingProcess(BaseModel):
    line_id: str
    line: str
    handle: str
    adapter: str
    captain: bool
    matched_preset: MatchedPreset | None = None
    traits: StaffingTraits | None = None


class StaffingLine(BaseModel):
    id: str
    name: str
    accepted_sha: str
    retired: bool = False


class StaffingQueued(BaseModel):
    emitter: bool = False
    line_id: str
    handle: str
    adapter: str


class StaffingResponse(BaseModel):
    presets_in_use: bool
    presets: list[StaffingPreset] = Field(default_factory=list)
    processes: list[StaffingProcess] = Field(default_factory=list)
    lines: list[StaffingLine] = Field(default_factory=list)
    lines_total: int = 0
    # Set while more accepted lines follow: pass it back as lines_offset.
    lines_next_offset: int | None = None
    reattaching: list[StaffingQueued] = Field(default_factory=list)


class PresetStatus(BaseModel):
    path: str
    valid: bool
    error: str | None
    using_fallback: bool
    count: int
    mtime: float | None


class PresetExport(BaseModel):
    toml: str
    filename: str
    count: int


ImportMode = Literal["merge", "replace"]


class PresetImport(BaseModel):
    toml: str
    mode: ImportMode = "merge"


class ImportItem(BaseModel):
    action: Literal["add", "update", "unchanged", "remove"]
    id: str
    name: str
    title: str
    changed_fields: list[str]


class ImportSummary(BaseModel):
    add: int = 0
    update: int = 0
    unchanged: int = 0
    remove: int = 0


class ImportPreview(BaseModel):
    valid: bool
    errors: list[str]
    mode: ImportMode
    items: list[ImportItem]
    summary: ImportSummary


class ImportResult(BaseModel):
    presets: list[PresetResponse]
    summary: ImportSummary
