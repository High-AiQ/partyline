"""Archive a line together with everything beneath it, deepest line first.

A person at the root of a finished project should not have to unlink or
archive each child by hand; the delete dialog offers the whole tree in one
checkbox. Children go first so that at no point does an archived parent hold
a live child, which is the state the one-line route refuses.
"""

from __future__ import annotations

import asyncio

from . import docker_relay
from .bridge_service import close_for_line
from .cron_retirement import switch_off
from .cron_scope import cron_lines
from .contracts import ConversationArchivedEvent, ConversationDeletedEvent
from .hierarchy import descendants


async def _archive_line(runtime, conv_id: str) -> list[str]:
    """Archive one line: announce it, stop its processes, mark it. Returns handles stopped."""
    await switch_off(runtime, conv_id)
    await close_for_line(runtime, conv_id, "line archived")
    await runtime.broadcast(conv_id, ConversationArchivedEvent(conversation_id=conv_id))
    await runtime.broadcast(conv_id, ConversationDeletedEvent(conversation_id=conv_id))
    stopped = await runtime.stop_attachments(conv_id)
    await docker_relay.stop(conv_id)
    runtime.db.archive_conversation(conv_id)
    runtime.sockets.pop(conv_id, None)
    return stopped


async def archive_line(runtime, conv_id: str, *, recover: bool = True) -> list[str]:
    """Archive one line; batch callers can defer recovery until their work ends."""
    stopped = await _archive_line(runtime, conv_id)
    if recover:
        from .worktree_recovery import heal_lines
        await asyncio.to_thread(heal_lines, runtime.db, [conv_id])
    return stopped


async def archive_subtree(runtime, conv_id: str, *, crons_only: bool = False) -> tuple[list[str], list[str]]:
    """Archive every live descendant, deepest first, then the line itself.

    ``crons_only`` takes just the cron sublines along, for a line with no other child.

    Returns ``(handles stopped, line ids archived)`` in the order taken.
    """
    stopped: list[str] = []
    archived: list[str] = []
    wanted = cron_lines(runtime.db) if crons_only else None
    below = [
        line_id for line_id in reversed(descendants(runtime.db, conv_id))
        if not (runtime.db.get_conversation(line_id) or {}).get("archived_at")
        and (wanted is None or line_id in wanted)
    ]
    for line_id in [*below, conv_id]:
        stopped.extend(await _archive_line(runtime, line_id))
        archived.append(line_id)
    from .worktree_recovery import heal_lines
    await asyncio.to_thread(heal_lines, runtime.db, archived)
    return stopped, archived
