"""Purge logic for single lines, archived batches and whole live subtrees.

A purge answers once the line's own work is done: its processes, rows, uploads,
temp folders, auxiliary and managed worktrees and branch. Anything that sweeps a
shared location (the legacy temp walk, telemetry expiry) is requested once per
batch and runs in the background, so the person never waits on it.
"""

from __future__ import annotations

import asyncio
import os

from fastapi import HTTPException

from . import docker_relay
from .attachment_tmp import reap_line_tmp
from .bridge_service import close_for_line
from .contracts import ConversationDeletedEvent, ConversationsChangedEvent
from .global_sweeps import request_sweep
from .hierarchy import ancestors, child_ids, descendants
from .line_rows import erase_line_rows
from .line_worktree import _git
from .machine_scope import deny_purge_if_parent_refs
from .purge_timing import purge_step
from .reports import purge_conversation as purge_reports
from .retirement_auxiliary import clear_preserved
from .review_worktrees import prune_review_worktrees
from .scratch_worktrees import prune_scratch_worktrees
from .storage_cleanup import automatic
from .storage_survey import planned_ids
from .worktree_paths import branch_name, managed_root


async def _end_live_line(runtime, conv_id: str) -> None:
    """What archiving does to a running line, so the purge starts from a stopped one."""
    await close_for_line(runtime, conv_id, "line deleted")
    await runtime.broadcast(conv_id, ConversationDeletedEvent(conversation_id=conv_id))
    await docker_relay.stop(conv_id)
    if hub := getattr(runtime, "screen_hub", None):
        await hub.window_grants.expire()  # consent given to a line ends with the line


def _drop_branch(cwd: str) -> None:
    """The line's own branch, once its worktree is gone. Recovery refs already hold any tip."""
    root = managed_root(cwd)
    if root and not os.path.lexists(cwd):
        _git("branch", "-D", branch_name(cwd), cwd=root)


async def execute_purge(runtime, media, db, conv: dict, *, sweep: bool = True) -> dict:
    """Erase one line for good. ``sweep=False`` leaves the shared sweep to the batch caller."""
    conv_id = conv["id"]
    live = not conv.get("archived_at")
    deny_purge_if_parent_refs(db, conv_id)
    planned = planned_ids(db)
    if any(att['id'] in planned for att in db.list_attachments(conv_id)):
        raise HTTPException(409, "line has attachments in the saved restart plan; clear the plan first")
    if live:
        with purge_step("end_live_line", conv_id):
            await _end_live_line(runtime, conv_id)
    with purge_step("stop_attachments", conv_id):
        await runtime.stop_attachments(conv_id)
    clear_preserved(db, conv_id)
    with purge_step("media", conv_id):
        await asyncio.to_thread(media.delete_conversation, conv_id)
    purge_reports(db, conv_id)
    with purge_step("storage_cleanup", conv_id):
        report = await automatic(db, line=conv, purging=True)
    with purge_step("line_tmp", conv_id):
        await asyncio.to_thread(reap_line_tmp, db, conv_id)
    with purge_step("auxiliary_worktrees", conv_id):
        await asyncio.to_thread(prune_review_worktrees, db, conv_id)
        await asyncio.to_thread(prune_scratch_worktrees, db, conv_id)
    cwd = conv.get("cwd") or ""
    kept = next((item["reason"] for item in report["skipped"] if item["path"] == cwd), None)
    if cwd:
        with purge_step("branch", conv_id):
            await asyncio.to_thread(_drop_branch, cwd)
    with purge_step("rows", conv_id):
        erase_line_rows(db, conv_id)
    runtime.sockets.pop(conv_id, None)
    if sweep:
        request_sweep(db)
    return {"worktree_kept_reason": kept}


async def purge_lines(runtime, media, db, convs: list[dict]) -> list[str]:
    """Purge each line in the order given, with one shared sweep afterwards."""
    purged: list[str] = []
    try:
        for conv in convs:
            await execute_purge(runtime, media, db, conv, sweep=False)
            purged.append(conv["id"])
    finally:
        if purged:
            request_sweep(db)
    return purged


async def execute_purge_all_archived(runtime, media, db) -> dict:
    archived = db.list_conversations(archived=True)
    if not archived:
        return {"purged": [], "skipped": []}

    skipped: list[dict[str, str]] = []
    to_purge: dict[str, dict] = {}
    for conv in archived:
        to_purge[conv["id"]] = conv

    changed = True
    while changed:
        changed = False
        for cid in list(to_purge):
            if any(child not in to_purge for child in child_ids(db, cid)):
                del to_purge[cid]
                skipped.append({"id": cid, "reason": "line has a child that is not archived"})
                changed = True

    targets = sorted(
        to_purge.values(), key=lambda c: len(ancestors(db, c["id"])), reverse=True
    )
    purged = await purge_lines(runtime, media, db, targets)
    if purged:
        await runtime.broadcast_all(ConversationsChangedEvent())
    return {"purged": purged, "skipped": skipped}


def erase_order(db, conv_id: str, include_children: bool) -> list[dict]:
    """The lines to erase, deepest first. A parent that keeps a child is refused."""
    ids = [conv_id]
    if include_children:
        ids = [*reversed(descendants(db, conv_id)), conv_id]
    elif child_ids(db, conv_id):
        raise HTTPException(409, "line has child lines; include them or unlink them first")
    return [db.get_conversation(line_id) for line_id in ids]
