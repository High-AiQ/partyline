"""Start the process for one cron run: a new process with a new session, on the job's own line."""

from __future__ import annotations

import os
import time
import uuid

from fastapi import HTTPException

from . import cron_briefing, cron_subline
from .agent_connection import remove_connection
from .attachment_commands import validated_attachment_command
from .attachment_lifecycle import remove_stopped_record
from .contracts import AttachmentRemovedEvent, ConversationsChangedEvent
from .cron_finish import stop_worker
from .cron_run_queue import get_run
from .cron_store import get_job, mark_run_started
from .line_worktree import line_cwd, slug
from .mention_relay import LIVE
from .preset_roles import named_preset
from .resource_budget import reserve_new_attachment
from .system_notice import post_system_notice

# Enough stopped cards to look back at; each run adds one, and retirement refuses a crowded line.
KEEP_WORKERS = 5


class Misconfigured(Exception):
    """The job cannot start until somebody edits it, so a retry would fail the same way."""


def _plan(db, job: dict) -> tuple[dict, list[str], str]:
    """The preset, command line and folder this job runs with, checked before anything starts."""
    from . import server
    try:
        preset = named_preset(db, job["preset"])
        command = validated_attachment_command(
            preset["adapter"], job["command"] or preset["command"], server.ADAPTERS, server.ADAPTER_METADATA)
    except (HTTPException, ValueError) as exc:
        raise Misconfigured(getattr(exc, "detail", None) or str(exc)) from exc
    cwd = os.path.abspath(os.path.expanduser(
        job["cwd"] or line_cwd(db, job["parent_conv_id"]) or os.getcwd()))
    if not os.path.isdir(cwd):
        raise Misconfigured(f"working directory does not exist: {cwd}")
    return preset, command, cwd


async def _forget_old_workers(runtime, line_id: str) -> None:
    stopped = [att for att in runtime.db.list_attachments(line_id) if att["status"] not in LIVE]
    for att in stopped[:-KEEP_WORKERS]:
        await remove_stopped_record(runtime.db, att["id"], missing_ok=True)
        remove_connection(runtime.db.path, att["id"])
        await runtime.broadcast(line_id, AttachmentRemovedEvent(
            attachment_id=att["id"], conversation_id=line_id))


async def _start(runtime, job: dict, run: dict, clock) -> None:
    from . import server
    from .conversation_routes import unique_handle
    db, line_id = runtime.db, job["subline_conv_id"]
    preset, command, cwd = _plan(db, job)
    await _forget_old_workers(runtime, line_id)
    await post_system_notice(runtime, line_id, cron_briefing.started(job, run))
    ident, owner = str(uuid.uuid4()), str(uuid.uuid4())
    await reserve_new_attachment(
        db, att_id=ident, conv_id=line_id, name=unique_handle(db, line_id, f"cron-{slug(job['name'])[:20]}"),
        adapter=preset["adapter"], command=command, cwd=cwd, runtime_owner=owner, start_after_history=True)
    db._exec("UPDATE attachments SET preset=? WHERE id=?", (preset["name"], ident))
    # The run knows its process before that process can report.
    if mark_run_started(db, run["id"], attachment_id=ident, now=clock()) is None:
        await db.set_attachment_status_async(ident, "exited", owner)
        return  # stopped or deleted while this was being prepared
    reports = str(cron_subline.reports_dir(db, job["id"], create=True))
    # A start always opens a new session in a new context epoch; the briefing is all it knows.
    await server._start_attachment(
        db.get_attachment(ident), checkpoint=cron_briefing.render(db, job, run, reports))
    await runtime.broadcast_all(ConversationsChangedEvent())
    current = get_run(db, run["id"])
    if current is None or current["status"] != "running":
        await stop_worker(runtime, ident, "cron.start_superseded")


async def start(runtime, run: dict, *, clock=time.time) -> None:
    """Start a queued run. What it raises says how the run ends: see ``failure``."""
    job = get_job(runtime.db, run["job_id"])
    if job is not None:
        await _start(runtime, job, run, clock)


def failure(exc: Exception) -> dict:
    """How a run that could not start ends. Only the host's own trouble is worth a retry."""
    detail = getattr(exc, "detail", None) or str(exc) or type(exc).__name__
    summary = f"The run could not start: {detail}"
    if isinstance(exc, Misconfigured):
        return {"status": "fail", "summary": summary, "error_reason": "misconfigured"}
    return {"status": "interrupted", "summary": summary, "error_reason": "start_failed"}
