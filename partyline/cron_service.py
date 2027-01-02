"""Create, change, approve and delete cron jobs, for people directly and for captains by approval."""

from __future__ import annotations

import os
import sqlite3
import uuid

from fastapi import HTTPException

from . import cron_store as store
from .approval_bubble import broadcast_approval_change, bubble_approval
from .contracts import ConversationsChangedEvent
from .cron_contracts import CONFIG_FIELDS, CronJobIn, CronJobPatch
from .cron_finish import finish_run
from .cron_run_queue import active_runs
from .cron_scope import deny_cron_line
from .cron_subline import create_subline, remove_reports, rename_subline
from .hierarchy import lead_attachment
from .line_subtree import archive_line
from .line_worktree import line_cwd
from .mention_relay import live_manager, post_private
from .preset_roles import named_preset
from .system_notice import post_system_notice

NO_CAPTAIN = "cron jobs need a line with an appointed captain; appoint one first"


def parent_line(db, conv_id: str, *, captain: bool = False) -> dict:
    conv = db.get_conversation(conv_id)
    if conv is None:
        raise HTTPException(404)
    deny_cron_line(db, conv_id, "have cron jobs of its own")
    if conv.get("archived_at"):
        raise HTTPException(409, "restore the line before changing its cron jobs")
    if captain and lead_attachment(db, conv_id) is None:
        raise HTTPException(409, NO_CAPTAIN)
    return conv


def job_on(db, conv_id: str, job_id: str) -> dict:
    """The job, only when it belongs to this line: an id from another line reads as missing."""
    job = store.get_job(db, job_id)
    if job is None or job["parent_conv_id"] != conv_id:
        raise HTTPException(404, "no such cron job on this line")
    return job


def approval_on(db, conv_id: str, approval_id: str) -> dict:
    row = store.get_approval(db, approval_id)
    if row is None or row["parent_conv_id"] != conv_id:
        raise HTTPException(404, "no such pending cron approval on this line")
    return row


def _inside(path: str, root: str) -> bool:
    path, root = os.path.realpath(path), os.path.realpath(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _checked(db, conv_id: str, values: dict, *, person: bool, job: dict | None = None) -> CronJobIn:
    """The whole job ``values`` would leave, or the reason it is refused. Normalises ``cwd`` in place."""
    base = line_cwd(db, conv_id)
    if not person and values.get("command") is not None:
        raise HTTPException(403, "only a person may set a custom command on a cron job")
    if (cwd := (values.get("cwd") or "").strip()):
        path = os.path.normpath(os.path.join(base or os.getcwd(), os.path.expanduser(cwd)))
        if not person and not (base and _inside(path, base)):
            raise HTTPException(403, "only a person may set a working directory outside this line's folder")
        if not os.path.isdir(path):
            raise HTTPException(422, f"working directory does not exist: {path}")
        values["cwd"] = path
    merged = {key: job[key] for key in CONFIG_FIELDS} | values if job else values
    try:
        data = CronJobIn.model_validate(merged)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if job is None or "preset" in values:
        try:
            named_preset(db, data.preset)
        except HTTPException as exc:
            raise HTTPException(422, exc.detail) from exc
    if any(other["name"] == data.name and other["id"] != (job or {}).get("id")
           for other in store.list_jobs(db, conv_id)):
        raise HTTPException(409, f"this line already has a cron job named {data.name!r}")
    return data


def _insert(db, conv_id: str, data: CronJobIn, created_by: str) -> dict:
    """The job and its line, or neither."""
    job_id = uuid.uuid4().hex
    line = None
    try:
        line = create_subline(db, conv_id, job_id, data.name)
        return store.create_job(db, parent_conv_id=conv_id, subline_conv_id=line["id"],
                                created_by=created_by, data=data, job_id=job_id)
    except BaseException as exc:
        if line:
            db.delete_conversation(line["id"])
        remove_reports(db, job_id)
        if isinstance(exc, OSError):
            raise HTTPException(503, f"cannot create the reports folder: {exc.strerror or exc}") from exc
        if isinstance(exc, sqlite3.IntegrityError):
            raise HTTPException(409, f"this line already has a cron job named {data.name!r}") from exc
        raise


def _apply(db, job: dict, values: dict) -> dict:
    updated = store.update_job(db, job["id"], CronJobPatch.model_validate(values))
    if updated is None:
        raise HTTPException(404, "no such cron job on this line")
    rename_subline(db, updated, job["name"])
    return updated


async def create(runtime, conv_id: str, data: CronJobIn, principal) -> dict:
    """A person's job exists at once. Raises what ``_checked`` refuses."""
    db = runtime.db
    parent_line(db, conv_id, captain=True)
    job = _insert(db, conv_id, _checked(db, conv_id, data.model_dump(), person=True), principal.name)
    await post_system_notice(runtime, conv_id, f"⏱ cron job «{job['name']}» created by @{principal.name}",
                             actor=principal)
    await runtime.broadcast_all(ConversationsChangedEvent())
    return job


async def update(runtime, job: dict, patch: CronJobPatch) -> dict:
    values = patch.model_dump(exclude_unset=True)
    _checked(runtime.db, job["parent_conv_id"], values, person=True, job=job)
    updated = _apply(runtime.db, job, values)
    await runtime.broadcast_all(ConversationsChangedEvent())
    return updated


async def propose(runtime, conv_id: str, principal, *, data: CronJobIn | None = None,
                  job: dict | None = None, patch: CronJobPatch | None = None) -> dict:
    """File a captain's create or update; nothing runs or changes until a person approves it."""
    db = runtime.db
    parent_line(db, conv_id, captain=True)
    values = data.model_dump() if data else patch.model_dump(exclude_unset=True)
    checked = _checked(db, conv_id, values, person=False, job=job)
    if job is not None and not store.build_approval_diff(job, values):
        raise HTTPException(422, "this update changes nothing")
    action = "update" if job else "create"
    row = store.create_approval(db, parent_conv_id=conv_id, action=action, requester=principal.name,
                                payload=values, job_id=job["id"] if job else None, existing_job=job)
    await post_system_notice(
        runtime, conv_id, f"⚑ @{principal.name} asks to {action} cron job «{checked.name}» "
        f"({checked.schedule} {checked.timezone}) — a person decides", actor=principal)
    await bubble_approval(
        runtime, conv_id, kind="cron", requester=principal.name, detail=describe(db, row),
        approve=f"POST /api/conversations/{conv_id}/crons/approvals/{row['id']}/approve",
        actor=principal, human_only=True)
    await broadcast_approval_change(runtime, conv_id)
    return row


def describe(db, row: dict) -> str:
    """One line for the approval banner."""
    job = store.get_job(db, row["job_id"]) if row["job_id"] else None
    name = (job or row["payload"]).get("name", "cron job")
    if row["action"] == "create":
        new = row["payload"]
        return f"create cron job «{name}»: {new['schedule']} ({new['timezone']}) with {new['preset']}"
    return f"update cron job «{name}»: {', '.join(sorted(row['payload']))}"


async def approve(runtime, conv_id: str, approval_id: str, principal) -> dict:
    """Apply a pending change. It is checked again, because time passed since it was filed."""
    db = runtime.db
    row = approval_on(db, conv_id, approval_id)
    parent_line(db, conv_id, captain=row["action"] == "create")
    values, job = dict(row["payload"]), None
    if row["action"] == "update":
        job = job_on(db, conv_id, row["job_id"])
        if (diff := store.build_approval_diff(job, values)) != row["diff_text"]:
            db._exec("UPDATE cron_approvals SET diff_text=? WHERE id=?", (diff, approval_id))
            await broadcast_approval_change(runtime, conv_id)
            raise HTTPException(409, "the job changed since this was filed; review the updated diff")
    data = _checked(db, conv_id, values, person=False, job=job)
    # Nothing awaits between the claim and the change, so a second click finds no approval.
    if not store.delete_approval(db, approval_id):
        raise HTTPException(404, "no such pending cron approval on this line")
    try:
        applied = _apply(db, job, values) if job else _insert(db, conv_id, data, row["requester"])
    except BaseException:
        store.create_approval(db, **{key: row[key] for key in (
            "parent_conv_id", "action", "requester", "payload", "job_id", "diff_text")},
            approval_id=approval_id, now=row["created_at"])
        raise
    await _decided(runtime, conv_id, f"cron job «{applied['name']}»: {row['action']} approved", principal)
    await runtime.broadcast_all(ConversationsChangedEvent())
    return applied


async def decline(runtime, conv_id: str, approval_id: str, principal) -> None:
    row = approval_on(runtime.db, conv_id, approval_id)
    text = describe(runtime.db, row)
    if not store.delete_approval(runtime.db, approval_id):
        raise HTTPException(404, "no such pending cron approval on this line")
    await _decided(runtime, conv_id, f"declined: {text}", principal)


async def _decided(runtime, conv_id: str, text: str, principal) -> None:
    """Tell the captain that asked, if it is running, and clear the banner."""
    await broadcast_approval_change(runtime, conv_id)
    body = f"⏱ {text} by @{principal.name}"
    if captain := live_manager(runtime, conv_id):
        await post_private(runtime, conv_id, "system", "system", f"@{captain['name']} {body}",
                           audience=captain["id"])
    else:
        await post_system_notice(runtime, conv_id, body)


async def toggle(runtime, job: dict, enabled: bool) -> dict:
    db = runtime.db
    if enabled:
        parent_line(db, job["parent_conv_id"])
        line = db.get_conversation(job["subline_conv_id"])
        if line is None:
            raise HTTPException(409, "this job's line was deleted; delete the job and create it again")
        if line.get("archived_at"):
            db.restore_conversation(line["id"])
    updated = store.toggle_job(db, job["id"], enabled)
    if updated is None:
        raise HTTPException(404, "no such cron job on this line")
    await runtime.broadcast_all(ConversationsChangedEvent())
    return updated


async def delete(runtime, job: dict, principal) -> None:
    """Stop a live run, drop the job, and archive its line with the messages and reports it holds."""
    db = runtime.db
    store.toggle_job(db, job["id"], False)  # nothing new is claimed while the run stops
    for run in active_runs(db, "job_id", job["id"]):
        await finish_run(runtime, run["id"], "cancelled", summary=f"Job deleted by @{principal.name}",
                         source="cron.job_deleted")
    store.delete_job(db, job["id"])
    line = db.get_conversation(job["subline_conv_id"])
    if line and not line.get("archived_at"):
        await archive_line(runtime, line["id"])
    await broadcast_approval_change(runtime, job["parent_conv_id"])
    await runtime.broadcast_all(ConversationsChangedEvent())
