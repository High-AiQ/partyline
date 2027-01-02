"""Shared, authorized child creation for tree captains and orchestrators."""

import asyncio
import uuid

from fastapi import HTTPException

from . import checkout_health
from .contracts import ConversationsChangedEvent
from .conversation_contracts import LineStatus
from .cron_scope import deny_cron_line
from .hierarchy import HierarchyError, create_child_conversation
from .hierarchy_contracts import ChildCreatedResponse
from .line_worktree import describe, line_cwd, place_child, placement_root, repo_root
from .machine_scope import deny_staffed_split, deny_unless, is_human
from .task_placement import run_placement
from .task_workspaces import WorkspaceUnavailable, describe as task_describe, place_task, prepare_task
from .workspace_bases import InvalidSelector, UpstreamUnavailable, resolve_start
from .system_notice import post_system_notice


async def create_child(runtime, principal, conv_id, body, workspace=False, reserve=None):
    db = runtime.db
    from .orchestrator_store import task
    if task(db, conv_id):
        raise HTTPException(409, "task lines cannot create child lines")
    deny_cron_line(db, conv_id, 'have child lines')
    deny_staffed_split(db, principal, conv_id)  # the loud reason first
    capability = "create_task" if workspace else "create_child"
    deny_unless(db, principal, conv_id, capability)
    cwd = line_cwd(db, conv_id)
    target, target_error = await asyncio.to_thread(placement_root, body.repository)
    if target_error:
        raise HTTPException(400, target_error)
    plan = base_health = base_ref = None
    try:
        if workspace:
            plan = await asyncio.to_thread(
                prepare_task, db, conv_id, body.base, body.bases, is_human(principal))
        elif body.base == "default":
            if not (target or cwd):
                raise UpstreamUnavailable("no repository to cut from the remote default")
            base_ref = await asyncio.to_thread(resolve_start, target or cwd, body.base)
        else:
            base_health = await asyncio.to_thread(checkout_health.inspect, target or cwd)
            base_ref, base_error = await asyncio.to_thread(
                checkout_health.child_base_ref, target or cwd, body.base == "upstream",
                is_human(principal), base_health)
            if base_error:
                raise HTTPException(409, base_error)
    except InvalidSelector as exc:
        raise HTTPException(400, str(exc)) from exc
    except UpstreamUnavailable as exc:
        raise HTTPException(409, str(exc)) from exc
    name = body.name.strip() or "untitled"
    try:
        # A person can link the parent into another tree during workspace preparation.
        async with db._runtime_serialized_async():
            deny_unless(db, principal, conv_id, capability)
            conv = create_child_conversation(db, conv_id, str(uuid.uuid4()), name,
                                             goal=body.goal.strip(), topic=body.topic.strip())
    except HierarchyError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    placed = None
    if workspace:
        # Persist the identity and pins before yielding. A cancelled request
        # can then resume the same task even if placement never started.
        if reserve is not None:
            reserve(conv, plan)
        try:
            placed = await run_placement(place_task, db, conv_id, conv["id"], body.base, body.bases, plan)
        except OSError as exc:
            if reserve is None:
                db.delete_conversation(conv['id'])
            if isinstance(exc, WorkspaceUnavailable):
                raise
            raise WorkspaceUnavailable(f'workspace for {repo_root(cwd) or cwd}: {exc}') from exc
    placed = placed or place_child(db, conv_id, conv["id"], base=base_ref, root=target)
    if (base_ref or target) and not placed.get("branch"):
        # A failed placement must not silently inherit the parent checkout — not
        # for an explicit upstream base, not for an explicit repository — so the
        # line is rolled back and the caller is told instead of left seated there.
        db.delete_conversation(conv["id"])
        raise HTTPException(
            409, f"the child worktree could not be created on {base_ref or target}")
    if where := (task_describe(placed) if placed.get("workspaces") else describe(placed)):
        await post_system_notice(runtime, conv["id"], where, actor=principal)
    if placed.get("branch"):
        if plan:
            for notice in plan.notices:
                await post_system_notice(runtime, conv["id"], notice, actor=principal)
        if notice := checkout_health.describe(base_health):
            notice = notice.replace("☏ checkout:", "☏ base checkout:", 1)
            await post_system_notice(runtime, conv["id"], notice, actor=principal)
    conv = db.get_conversation(conv["id"])
    goal, topic = body.goal.strip(), body.topic.strip()
    if goal or topic:
        # Born briefed: the goal rides the child manager's wakes, the topic
        # is standing context for everyone on the child line. Both are
        # announced there so the hand-off is on the record.
        who = f"@{principal.name}"
        if topic:
            await post_system_notice(
                runtime, conv["id"], f"☏ topic set by {who}: {topic}", actor=principal)
        if goal:
            await post_system_notice(
                runtime, conv["id"], f"☏ goal set by {who}: {goal}", actor=principal)
    await runtime.broadcast_all(ConversationsChangedEvent())
    return ChildCreatedResponse(
        conversation=LineStatus.of(conv), stale_repositories=plan.stale if plan else []
    )
