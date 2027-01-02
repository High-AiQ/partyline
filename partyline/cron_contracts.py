"""Pydantic contracts, status sets, and YAML/JSON config import/export for cron jobs."""

from __future__ import annotations

import json
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field
import yaml

from .cron_expr import default_timezone_name, parse_cron, validate_timezone

CronRunStatus = Literal[
    "queued", "running", "success", "warning", "fail",
    "timed_out", "interrupted", "cancelled", "skipped_overlap",
]
TERMINAL_RUN_STATUSES: frozenset[str] = frozenset({
    "success", "warning", "fail", "timed_out", "interrupted", "cancelled", "skipped_overlap",
})
INFRA_FAILURE_STATUSES: frozenset[str] = frozenset({"timed_out", "interrupted"})

WakePolicy = Literal["always", "on_warning_or_fail", "on_change", "never"]
NotifyPolicy = Literal["all", "warnings_and_errors", "errors_only", "on_change", "never"]
OverlapPolicy = Literal["skip"]

MAX_NAME_CHARS = 80
MAX_INSTRUCTIONS_CHARS = 32_000
MAX_SUMMARY_CHARS = 2_000
MAX_JSON_PAYLOAD_BYTES = 8 * 1024

CONFIG_FIELDS: tuple[str, ...] = (
    "name", "schedule", "timezone", "preset", "command", "cwd", "instructions",
    "enabled", "include_global_prose", "include_parent_notes", "desktop_enabled",
    "wake_captain", "notify_on", "timeout_seconds", "max_retries", "overlap_policy",
)
BOOL_CONFIG_FIELDS: frozenset[str] = frozenset({
    "enabled", "include_global_prose", "include_parent_notes", "desktop_enabled",
})


def _require_non_blank(
    value: str, label: str, *, max_len: int | None = None, strip: bool = True
) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a string")
    result = value.strip() if strip else value
    if not result.strip():
        raise ValueError(f"{label} must not be blank")
    if max_len is not None and len(result) > max_len:
        raise ValueError(f"{label} must be at most {max_len} characters")
    return result


def _optional_trimmed(value: str | None) -> str | None:
    if value is None:
        return None
    return value.strip() or None


def _check_schedule(value: str) -> str:
    cleaned = _require_non_blank(value, "schedule")
    parse_cron(cleaned)
    return cleaned


def _check_timezone(value: str) -> str:
    cleaned = _require_non_blank(value, "timezone")
    validate_timezone(cleaned)
    return cleaned


def _validate_json_dict(value: dict[str, Any], label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be a JSON object")
    try:
        encoded = json.dumps(value, allow_nan=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be strictly JSON-serializable") from exc
    if len(encoded) > MAX_JSON_PAYLOAD_BYTES:
        raise ValueError(f"{label} exceeds {MAX_JSON_PAYLOAD_BYTES} bytes limit")
    return value


JobName = Annotated[str, AfterValidator(lambda v: _require_non_blank(v, "name", max_len=MAX_NAME_CHARS))]
ScheduleExpr = Annotated[str, AfterValidator(_check_schedule)]
TimezoneName = Annotated[str, AfterValidator(_check_timezone)]
PresetName = Annotated[str, AfterValidator(lambda v: _require_non_blank(v, "preset"))]
InstructionsMd = Annotated[
    str,
    AfterValidator(
        lambda v: _require_non_blank(v, "instructions", max_len=MAX_INSTRUCTIONS_CHARS, strip=False)
    ),
]
OptionalTrimmed = Annotated[str | None, AfterValidator(_optional_trimmed)]
SummaryText = Annotated[
    str, AfterValidator(lambda v: _require_non_blank(v, "summary", max_len=MAX_SUMMARY_CHARS))
]
FindingText = Annotated[str, AfterValidator(lambda v: _require_non_blank(v, "finding field"))]
DataDict = Annotated[dict[str, Any], AfterValidator(lambda v: _validate_json_dict(v, "data"))]
StateDict = Annotated[dict[str, Any], AfterValidator(lambda v: _validate_json_dict(v, "state"))]


class CronJobIn(BaseModel):
    """Input schema for creating a cron job."""

    model_config = ConfigDict(extra="forbid")

    name: JobName
    schedule: ScheduleExpr
    timezone: TimezoneName = Field(default_factory=default_timezone_name)
    preset: PresetName
    command: OptionalTrimmed = None
    cwd: OptionalTrimmed = None
    instructions: InstructionsMd
    enabled: bool = True
    include_global_prose: bool = True
    include_parent_notes: bool = True
    desktop_enabled: bool = False
    wake_captain: WakePolicy = "always"
    notify_on: NotifyPolicy = "all"
    timeout_seconds: int = Field(default=600, ge=60, le=3600)
    max_retries: int = Field(default=1, ge=0, le=3)
    overlap_policy: OverlapPolicy = "skip"


class CronJobPatch(BaseModel):
    """Partial update schema for modifying an existing cron job."""

    model_config = ConfigDict(extra="forbid")

    name: JobName | None = None
    schedule: ScheduleExpr | None = None
    timezone: TimezoneName | None = None
    preset: PresetName | None = None
    command: OptionalTrimmed = None
    cwd: OptionalTrimmed = None
    instructions: InstructionsMd | None = None
    enabled: bool | None = None
    include_global_prose: bool | None = None
    include_parent_notes: bool | None = None
    desktop_enabled: bool | None = None
    wake_captain: WakePolicy | None = None
    notify_on: NotifyPolicy | None = None
    timeout_seconds: int | None = Field(default=None, ge=60, le=3600)
    max_retries: int | None = Field(default=None, ge=0, le=3)
    overlap_policy: OverlapPolicy | None = None


class CronFinding(BaseModel):
    """Structured finding reported by a cron run."""

    id: FindingText
    severity: Literal["info", "warning", "error"]
    title: FindingText


class CronReportIn(BaseModel):
    """Structured report submitted by a running cron job."""

    status: Literal["success", "warning", "fail"]
    summary: SummaryText
    report_path: OptionalTrimmed = None
    data: DataDict | None = None
    findings: list[CronFinding] = Field(default_factory=list)
    state: StateDict | None = None
    notify: bool | None = None


class CronJobResponse(BaseModel):
    """API response model for a cron job."""

    id: str
    parent_conv_id: str
    subline_conv_id: str
    name: str
    schedule: str
    timezone: str
    preset: str
    command: str | None = None
    cwd: str | None = None
    instructions: str
    enabled: bool
    approved: bool
    include_global_prose: bool
    include_parent_notes: bool
    desktop_enabled: bool
    wake_captain: WakePolicy
    notify_on: NotifyPolicy
    timeout_seconds: int
    max_retries: int
    overlap_policy: OverlapPolicy
    state: dict[str, Any] = Field(default_factory=dict)
    last_run_id: str | None = None
    last_run_status: CronRunStatus | None = None
    last_success_at: float | None = None
    last_report_path: str | None = None
    consecutive_failures: int = 0
    next_run_at: float | None = None
    created_by: str
    created_at: float
    updated_at: float


class CronRunResponse(BaseModel):
    """API response model for a cron run."""

    id: str
    job_id: str
    parent_conv_id: str
    subline_conv_id: str
    trigger: str
    dry_run: bool
    attempt: int
    status: CronRunStatus
    previous_status: CronRunStatus | None = None
    summary: str | None = None
    report_path: str | None = None
    data: dict[str, Any] | None = None
    findings: list[CronFinding] = Field(default_factory=list)
    notified: bool = False
    attachment_id: str | None = None
    scheduled_at: float
    started_at: float | None = None
    finished_at: float | None = None
    retry_after: float | None = None
    error_reason: str | None = None


class CronApprovalResponse(BaseModel):
    """API response model for a pending cron approval."""

    id: str
    parent_conv_id: str
    job_id: str | None = None
    action: Literal["create", "update"]
    requester: str
    payload: dict[str, Any]
    diff_text: str = ""
    created_at: float


def export_job_config(job: dict[str, Any], fmt: Literal["yaml", "json"] = "yaml") -> str:
    """Serialize portable cron job configuration fields to YAML or JSON."""
    if fmt not in ("yaml", "json"):
        raise ValueError(f"unsupported export format {fmt!r} (expected 'yaml' or 'json')")
    payload: dict[str, Any] = {}
    for key in CONFIG_FIELDS:
        if key not in job:
            continue
        val = job[key]
        payload[key] = bool(val) if (key in BOOL_CONFIG_FIELDS and val is not None) else val
    if fmt == "json":
        return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    return yaml.safe_dump(payload, sort_keys=False, allow_unicode=True)


def import_job_config(raw: str, fmt: Literal["yaml", "json", "auto"] = "auto") -> CronJobIn:
    """Parse and validate a cron job configuration from YAML or JSON text."""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("config text must be a non-empty string")
    if fmt not in ("yaml", "json", "auto"):
        raise ValueError(f"unsupported import format {fmt!r} (expected 'yaml', 'json', or 'auto')")
    try:
        if fmt == "json":
            parsed = json.loads(raw)
        elif fmt == "yaml":
            parsed = yaml.safe_load(raw)
        elif raw.lstrip().startswith("{"):
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                parsed = yaml.safe_load(raw)
        else:
            parsed = yaml.safe_load(raw)
    except (json.JSONDecodeError, yaml.YAMLError) as exc:
        raise ValueError(f"invalid {fmt.upper()} config: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError(f"{fmt.upper()} config must decode to a mapping/object")
    return CronJobIn.model_validate(parsed)
