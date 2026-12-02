"""Authenticated stream of MCP tool-list revisions, pushed as they change."""

import asyncio
import json

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from .auth_guard import request_principal
from .orchestrator_handles import capabilities_for
from .screen_capabilities import for_request


def _capability_snapshot(runtime, request):
    """Read liveness and all canonical target capabilities off the event loop."""
    principal = request.state.principal
    versions = runtime.capability_versions
    versions._remember_attachment(principal.attachment_id)
    current = runtime.db.get_attachment(principal.attachment_id)
    if current is None or current["status"] not in ("starting", "running"):
        return None
    while True:
        generation = versions.generation(principal.attachment_id)
        targets = [row["id"] for row in runtime.db._exec(
            "SELECT id FROM conversations ORDER BY id").fetchall()]
        states = {}
        for target in targets:
            state = for_request(runtime, runtime.db, request, target, capabilities_for,
                                observe=False, remember=False)
            states[target] = versions._state_fingerprint(state)
        if generation == versions.generation(principal.attachment_id):
            return states, generation


def router_for(runtime):
    router = APIRouter()

    @router.get("/api/capability-stream")
    async def capability_stream(request: Request):
        """One JSON line now and one per change. The server never times the stream out;
        it ends when the client goes away or the server stops."""
        principal = request_principal(request)
        if principal.kind != "machine" or not principal.attachment_id:
            raise HTTPException(403, "capability versions are attachment-specific")
        versions = runtime.capability_versions

        async def lines():
            first = True
            async for _version in versions.changes(principal.attachment_id):
                snapshot = await asyncio.to_thread(_capability_snapshot, runtime, request)
                if snapshot is None:
                    return  # its credential died with it; the bridge's next request gets the 401
                states, generation = snapshot
                version, changed = versions.observe_snapshot(
                    principal.attachment_id, states, generation)
                if version is None:
                    continue  # a later bump is already queued by the generation check
                if first or changed:
                    yield json.dumps({"version": version}) + "\n"
                first = False

        return StreamingResponse(lines(), media_type="application/x-ndjson",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    return router
