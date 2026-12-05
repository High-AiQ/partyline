"""DELETE /api/conversations/{id}/erase: delete a live line, and optionally its subtree, for good."""

from __future__ import annotations

import asyncio

from fastapi import FastAPI, HTTPException, Request

from .auth_guard import request_principal
from .contracts import ConversationsChangedEvent
from .conversation_contracts import EraseResponse
from .conversation_purge import erase_order, execute_purge, preflight
from .global_sweeps import request_sweep
from .machine_scope import deny_unless, is_human
from .retirement_force import admission


def register_erase_route(app: FastAPI, server):
    """Mount the person-only erase route; ``server`` is a callable returning the server module."""

    @app.delete("/api/conversations/{conv_id}/erase", response_model=EraseResponse)
    async def erase_conversation(request: Request, conv_id: str, include_children: bool = False):
        s = server()
        runtime, db = s.runtime, s.runtime.db
        principal = request_principal(request)
        if not is_human(principal):
            raise HTTPException(403, "only a person can delete a line for good")
        deny_unless(db, principal, conv_id, "archive")
        purged: list[str] = []
        kept: list[dict[str, str]] = []
        with admission(db, conv_id, include_children):
            lines = erase_order(db, conv_id, include_children)
            await asyncio.to_thread(preflight, db, lines)  # every known blocker, before any change
            shared = await asyncio.to_thread(
                s.media.forwarded_elsewhere, {conv["id"] for conv in lines})
            try:
                for conv in lines:
                    result = await execute_purge(runtime, s.media, db, conv, sweep=False, shared=shared)
                    purged.append(conv["id"])
                    if result["worktree_kept_reason"]:
                        kept.append({"id": conv["id"], "reason": result["worktree_kept_reason"]})
            finally:
                if purged:
                    request_sweep(db)
                    await runtime.broadcast_all(ConversationsChangedEvent())
        return {"ok": True, "purged": purged, "worktrees_kept": kept}

    return erase_conversation
