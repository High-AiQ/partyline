"""Purge logic for single lines, archived batches and whole live subtrees.

A purge answers once the line's own work is done: its processes, rows, uploads,
temp folders, auxiliary and managed worktrees and branch. Anything that sweeps a
shared location (the legacy temp walk, telemetry expiry) is requested once per
batch and runs in the background, so the person never waits on it.
"""

from __future__ import annotations

import asyncio
import threading
from contextlib import contextmanager

from fastapi import HTTPException

from . import docker_relay
from .attachment_tmp import reap_line_tmp
from .bridge_service import close_for_line
from .contracts import ConversationDeletedEvent, ConversationsChangedEvent
from .global_sweeps import request_sweep
from .hierarchy import ancestors, child_ids, descendants
from .line_rows import erase_line_rows
from .purge_refs import check_locks, clear_refs, erase_branches
from .purge_timing import purge_step
from .reports import purge_conversation as purge_reports
from .retirement_auxiliary import clear_preserved
from .review_worktrees import prune_review_worktrees
from .scratch_worktrees import prune_scratch_worktrees
from .storage_cleanup import automatic
from .storage_survey import planned_ids


async def _end_live_line(runtime, conv_id: str) -> None:
    """What archiving does to a running line, so the purge starts from a stopped one."""
    await close_for_line(runtime, conv_id, "line deleted")
    await runtime.broadcast(conv_id, ConversationDeletedEvent(conversation_id=conv_id))
    await docker_relay.stop(conv_id)
    if hub := getattr(runtime, "screen_hub", None):
        await hub.window_grants.expire()  # consent given to a line ends with the line


def preflight(db, convs: list[dict]) -> None:
    """Refuse a whole selection for any blocker known up front, before the first line changes."""
    selected = {conv["id"] for conv in convs}
    planned = planned_ids(db)
    for conv in convs:
        check_locks(db, conv)
        if any(child not in selected for child in child_ids(db, conv["id"])):
            raise HTTPException(409, "unlink or purge child lines first")
        if any(att["id"] in planned for att in db.list_attachments(conv["id"])):
            raise HTTPException(
                409, "line has attachments in the saved restart plan; clear the plan first")


def _keep_failed_auxiliary(db, conv_id: str) -> None:
    """A review or scratch checkout git would not release keeps its row, so the delete can be retried."""
    left = [row["path"] for table in ("review_worktrees", "scratch_worktrees") for row in db._exec(
        f"SELECT path FROM {table} WHERE conv_id=?", (conv_id,)).fetchall()]
    if left:
        raise HTTPException(
            409, "auxiliary worktree cleanup failed; retry the delete: " + ", ".join(left[:3]))


_OWNED = threading.Lock()


@contextmanager
def being_deleted(db, ids):
    """Mark lines as going away, so nothing new (a forward of their messages) starts from them.

    A live erase has marked them already (``retirement_force.admission``); the archive purge routes
    come here, and only what this call added is cleared again.
    """
    active = getattr(db, "retiring_lines", set())
    added = set(ids) - active
    db.retiring_lines = active | added
    try:
        yield
    finally:
        db.retiring_lines = getattr(db, "retiring_lines", set()) - added


def _erase_owned(db, media, conv_id: str, shared) -> None:
    """The line's uploads, reports, temp folders and rows, as one step no other erase interleaves with.

    A forwarded upload is handed to a line that exists; that line's own erase must not run between
    choosing it and recording the new owner, or the file would belong to a line that is gone.
    """
    with _OWNED:
        media.delete_conversation(conv_id, shared)
        purge_reports(db, conv_id)
        reap_line_tmp(db, conv_id)
        erase_line_rows(db, conv_id)


async def _purge_one(runtime, media, db, conv: dict, *, sweep: bool = True,
                     shared: dict[str, list[str]] | None = None) -> dict:
    """Erase one line for good. ``sweep=False`` leaves the shared sweep to the batch caller.

    Everything that can refuse and be retried (preflight, a review checkout or a Git ref git will not
    release, a branch Git has locked) comes before anything that cannot be undone (the checkout,
    uploads, reports, rows); only branch deletion follows the checkout, and says so when refused.
    ``shared`` is the batch answer from ``media.forwarded_elsewhere``.
    """
    conv_id = conv["id"]
    live = not conv.get("archived_at")
    await asyncio.to_thread(preflight, db, [conv])
    if live:
        with purge_step("end_live_line", conv_id):
            await _end_live_line(runtime, conv_id)
    with purge_step("stop_attachments", conv_id):
        await runtime.stop_attachments(conv_id)
    clear_preserved(db, conv_id)
    with purge_step("auxiliary_worktrees", conv_id):
        await asyncio.to_thread(prune_review_worktrees, db, conv_id)
        await asyncio.to_thread(prune_scratch_worktrees, db, conv_id)
        _keep_failed_auxiliary(db, conv_id)
    with purge_step("git_refs", conv_id):
        await asyncio.to_thread(clear_refs, db, conv)
    with purge_step("storage_cleanup", conv_id):
        report = await automatic(db, line=conv, purging=True)
    cwd = conv.get("cwd") or ""
    kept = next((item["reason"] for item in report["skipped"] if item["path"] == cwd), None)
    with purge_step("git_branches", conv_id):
        await asyncio.to_thread(erase_branches, db, conv)
    with purge_step("erase_owned", conv_id):
        await asyncio.to_thread(_erase_owned, db, media, conv_id, shared)
    runtime.sockets.pop(conv_id, None)
    if sweep:
        request_sweep(db)
    return {"worktree_kept_reason": kept}


async def execute_purge(runtime, media, db, conv: dict, **options) -> dict:
    """Erase one line for good; its messages cannot be forwarded while it goes."""
    with being_deleted(db, [conv["id"]]):
        return await _purge_one(runtime, media, db, conv, **options)


async def purge_lines(runtime, media, db, convs: list[dict]) -> tuple[list[str], list[dict[str, str]]]:
    """Purge each line in the order given; no line of the batch can be forwarded from meanwhile."""
    with being_deleted(db, [conv["id"] for conv in convs]):
        return await _purge_batch(runtime, media, db, convs)


async def _purge_batch(runtime, media, db, convs: list[dict]) -> tuple[list[str], list[dict[str, str]]]:
    """Purge each line in the order given, with one shared sweep afterwards.

    A line that cannot be purged (a checkout git will not release) is reported and left in place;
    so is every line above it, since a parent cannot go before its children.
    """
    purged: list[str] = []
    skipped: list[dict[str, str]] = []
    blocked: set[str] = set()
    shared = await asyncio.to_thread(media.forwarded_elsewhere, {conv["id"] for conv in convs})
    try:
        for conv in convs:
            if conv["id"] in blocked:
                skipped.append({"id": conv["id"], "reason": "a child line could not be purged"})
                blocked.update(ancestors(db, conv["id"]))
                continue
            try:
                await _purge_one(runtime, media, db, conv, sweep=False, shared=shared)
            except HTTPException as exc:
                skipped.append({"id": conv["id"], "reason": str(exc.detail)})
                blocked.update(ancestors(db, conv["id"]))
                continue
            purged.append(conv["id"])
    finally:
        if purged:
            request_sweep(db)
    return purged, skipped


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
    purged, failed = await purge_lines(runtime, media, db, targets)
    skipped += failed
    if purged:
        await runtime.broadcast_all(ConversationsChangedEvent())
    return {"purged": purged, "skipped": skipped}


def erase_order(db, conv_id: str, include_children: bool) -> list[dict]:
    """The lines to erase, deepest first.

    Children, live or archived, go only when ``include_children`` is set: the preview shows the
    same set, and without the flag a line that has any child is refused.
    """
    lines = [db.get_conversation(line_id) for line_id in descendants(db, conv_id)]
    if lines and not include_children:
        raise HTTPException(409, "line has child lines; include them or unlink them first")
    return [*reversed(lines), db.get_conversation(conv_id)]
