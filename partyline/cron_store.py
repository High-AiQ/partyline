"""Transactional SQLite store, approval diffs, and policy helpers for cron jobs."""

from __future__ import annotations

import difflib
import time
from typing import Any
import uuid

from .cron_contracts import BOOL_CONFIG_FIELDS, CONFIG_FIELDS, CronJobIn, CronJobPatch
from .cron_expr import next_run_after
from .cron_store_runs import (
    _dumps,
    _loads,
    claim_due_jobs,
    complete_run,
    mark_run_started,
    next_wakeup_at,
    prune_old_runs,
    reconcile_interrupted_runs,
)

__all__ = [
    "build_approval_diff", "claim_due_jobs", "complete_run", "create_approval", "create_job",
    "delete_approval", "delete_job", "get_approval", "get_job", "get_job_by_subline",
    "list_approvals", "list_jobs", "mark_run_started", "next_wakeup_at", "prune_old_runs",
    "reconcile_interrupted_runs", "should_notify", "should_wake", "toggle_job", "update_job",
]

_ATTENTION_STATUSES = frozenset({"warning", "fail", "timed_out", "interrupted"})
_ERROR_STATUSES = frozenset({"fail", "timed_out", "interrupted"})


def _job_dict(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    record = dict(row)
    for key in (*BOOL_CONFIG_FIELDS, "approved"):
        if key in record and record[key] is not None:
            record[key] = bool(record[key])
    record["state"] = _loads(record.get("state_json"), {})
    return record


def _approval_dict(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    record = dict(row)
    record["payload"] = _loads(record.get("payload_json"), {})
    return record


def should_notify(
    notify_on: str, status: str, previous_status: str | None, override: bool | None
) -> bool:
    """Decide whether a completed run should send a notification."""
    if override is not None:
        return bool(override)
    if notify_on == "all":
        return True
    if notify_on == "warnings_and_errors":
        return status in _ATTENTION_STATUSES
    if notify_on == "errors_only":
        return status in _ERROR_STATUSES
    if notify_on == "on_change":
        return previous_status is None or status != previous_status
    return False


def should_wake(wake_captain: str, status: str, previous_status: str | None) -> bool:
    """Decide whether a completed run should wake the parent line's captain."""
    if wake_captain == "always":
        return True
    if wake_captain == "on_warning_or_fail":
        return status in _ATTENTION_STATUSES
    if wake_captain == "on_change":
        return previous_status is None or status != previous_status
    return False


def _instructions_diff(old_text: str, new_text: str) -> list[str]:
    return list(
        difflib.unified_diff(
            old_text.splitlines(),
            new_text.splitlines(),
            fromfile="current/instructions.md",
            tofile="proposed/instructions.md",
            lineterm="",
        )
    )


def build_approval_diff(existing_job: dict[str, Any] | None, proposed: dict[str, Any]) -> str:
    """Build a compact human-readable unified diff for a create/update approval."""
    lines: list[str] = []
    for key in CONFIG_FIELDS:
        if key not in proposed:
            continue
        raw_new = proposed[key]
        new_val = bool(raw_new) if (key in BOOL_CONFIG_FIELDS and raw_new is not None) else raw_new
        if existing_job is None:
            if key == "instructions":
                lines.extend(_instructions_diff("", str(new_val)))
            else:
                lines.append(f"+ {key}: {new_val!r}")
            continue
        raw_old = existing_job.get(key)
        old_val = bool(raw_old) if (key in BOOL_CONFIG_FIELDS and raw_old is not None) else raw_old
        if old_val == new_val:
            continue
        if key == "instructions":
            lines.extend(_instructions_diff(str(old_val or ""), str(new_val or "")))
        else:
            lines.append(f"- {key}: {old_val!r}")
            lines.append(f"+ {key}: {new_val!r}")
    return "\n".join(lines)


def create_job(
    db: Any,
    *,
    parent_conv_id: str,
    subline_conv_id: str,
    created_by: str,
    data: CronJobIn | dict[str, Any],
    approved: bool = True,
    job_id: str | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Insert a new cron job and compute its initial next_run_at deadline."""
    job = data if isinstance(data, CronJobIn) else CronJobIn.model_validate(data)
    ts = time.time() if now is None else now
    jid = job_id or uuid.uuid4().hex
    next_at = next_run_after(job.schedule, job.timezone, ts) if (job.enabled and approved) else None
    cols = (
        jid, parent_conv_id, subline_conv_id, job.name, job.schedule, job.timezone,
        job.preset, job.command, job.cwd, job.instructions, int(job.enabled), int(approved),
        int(job.include_global_prose), int(job.include_parent_notes), int(job.desktop_enabled),
        job.wake_captain, job.notify_on, job.timeout_seconds, job.max_retries,
        job.overlap_policy, next_at, created_by, ts, ts,
    )
    with db.lock, db.conn:
        db.conn.execute("BEGIN IMMEDIATE")
        db.conn.execute(
            """INSERT INTO cron_jobs(
                id, parent_conv_id, subline_conv_id, name, schedule, timezone, preset,
                command, cwd, instructions, enabled, approved, include_global_prose,
                include_parent_notes, desktop_enabled, wake_captain, notify_on,
                timeout_seconds, max_retries, overlap_policy, next_run_at,
                created_by, created_at, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            cols,
        )
        row = db.conn.execute("SELECT * FROM cron_jobs WHERE id=?", (jid,)).fetchone()
    return _job_dict(row)  # type: ignore[return-value]


def get_job(db: Any, job_id: str) -> dict[str, Any] | None:
    return _job_dict(db._exec("SELECT * FROM cron_jobs WHERE id=?", (job_id,)).fetchone())


def get_job_by_subline(db: Any, subline_conv_id: str) -> dict[str, Any] | None:
    row = db._exec("SELECT * FROM cron_jobs WHERE subline_conv_id=?", (subline_conv_id,)).fetchone()
    return _job_dict(row)


def list_jobs(db: Any, parent_conv_id: str) -> list[dict[str, Any]]:
    rows = db._exec(
        "SELECT * FROM cron_jobs WHERE parent_conv_id=? ORDER BY created_at, name",
        (parent_conv_id,),
    ).fetchall()
    return [_job_dict(r) for r in rows]  # type: ignore[misc]


def update_job(
    db: Any, job_id: str, patch: CronJobPatch | dict[str, Any], *, now: float | None = None
) -> dict[str, Any] | None:
    """Apply a partial patch to a cron job, re-validating config and recomputing next_run_at."""
    parsed = patch if isinstance(patch, CronJobPatch) else CronJobPatch.model_validate(patch)
    updates = parsed.model_dump(exclude_unset=True)
    ts = time.time() if now is None else now
    with db.lock, db.conn:
        db.conn.execute("BEGIN IMMEDIATE")
        row = db.conn.execute("SELECT * FROM cron_jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            return None
        current = _job_dict(row)
        assert current is not None
        merged = {key: current[key] for key in CONFIG_FIELDS}
        merged.update(updates)
        validated = CronJobIn.model_validate(merged)
        approved = bool(current["approved"])
        schedule_changed = (
            validated.schedule != current["schedule"]
            or validated.timezone != current["timezone"]
            or validated.enabled != current["enabled"]
        )
        if not (validated.enabled and approved):
            next_at = None
        elif schedule_changed or current["next_run_at"] is None:
            next_at = next_run_after(validated.schedule, validated.timezone, ts)
        else:
            next_at = current["next_run_at"]
        db.conn.execute(
            """UPDATE cron_jobs SET
                name=?, schedule=?, timezone=?, preset=?, command=?, cwd=?, instructions=?,
                enabled=?, include_global_prose=?, include_parent_notes=?, desktop_enabled=?,
                wake_captain=?, notify_on=?, timeout_seconds=?, max_retries=?,
                overlap_policy=?, next_run_at=?, updated_at=?
               WHERE id=?""",
            (
                validated.name, validated.schedule, validated.timezone, validated.preset,
                validated.command, validated.cwd, validated.instructions, int(validated.enabled),
                int(validated.include_global_prose), int(validated.include_parent_notes),
                int(validated.desktop_enabled), validated.wake_captain, validated.notify_on,
                validated.timeout_seconds, validated.max_retries, validated.overlap_policy,
                next_at, ts, job_id,
            ),
        )
        updated = db.conn.execute("SELECT * FROM cron_jobs WHERE id=?", (job_id,)).fetchone()
    return _job_dict(updated)


def toggle_job(
    db: Any, job_id: str, enabled: bool, *, now: float | None = None
) -> dict[str, Any] | None:
    """Enable or pause a cron job and update its next_run_at deadline accordingly."""
    return update_job(db, job_id, {"enabled": bool(enabled)}, now=now)


def delete_job(db: Any, job_id: str) -> bool:
    """Atomically delete a cron job along with its runs and pending approvals."""
    with db.lock, db.conn:
        db.conn.execute("BEGIN IMMEDIATE")
        db.conn.execute("DELETE FROM cron_runs WHERE job_id=?", (job_id,))
        db.conn.execute("DELETE FROM cron_approvals WHERE job_id=?", (job_id,))
        cur = db.conn.execute("DELETE FROM cron_jobs WHERE id=?", (job_id,))
    return cur.rowcount > 0


def create_approval(
    db: Any,
    *,
    parent_conv_id: str,
    action: str,
    requester: str,
    payload: dict[str, Any],
    job_id: str | None = None,
    existing_job: dict[str, Any] | None = None,
    diff_text: str | None = None,
    approval_id: str | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    if action not in ("create", "update"):
        raise ValueError(f"approval action must be 'create' or 'update', got {action!r}")
    aid = approval_id or uuid.uuid4().hex
    ts = time.time() if now is None else now
    diff = build_approval_diff(existing_job, payload) if diff_text is None else diff_text
    with db.lock, db.conn:
        db.conn.execute("BEGIN IMMEDIATE")
        db.conn.execute(
            """INSERT INTO cron_approvals(
                id, parent_conv_id, job_id, action, requester, payload_json, diff_text, created_at
            ) VALUES (?,?,?,?,?,?,?,?)""",
            (aid, parent_conv_id, job_id, action, requester, _dumps(payload), diff, ts),
        )
        row = db.conn.execute("SELECT * FROM cron_approvals WHERE id=?", (aid,)).fetchone()
    return _approval_dict(row)  # type: ignore[return-value]


def list_approvals(db: Any, parent_conv_id: str) -> list[dict[str, Any]]:
    rows = db._exec(
        "SELECT * FROM cron_approvals WHERE parent_conv_id=? ORDER BY created_at, id",
        (parent_conv_id,),
    ).fetchall()
    return [_approval_dict(r) for r in rows]  # type: ignore[misc]


def get_approval(db: Any, approval_id: str) -> dict[str, Any] | None:
    return _approval_dict(
        db._exec("SELECT * FROM cron_approvals WHERE id=?", (approval_id,)).fetchone()
    )


def delete_approval(db: Any, approval_id: str) -> bool:
    with db.lock, db.conn:
        db.conn.execute("BEGIN IMMEDIATE")
        cur = db.conn.execute("DELETE FROM cron_approvals WHERE id=?", (approval_id,))
    return cur.rowcount > 0
