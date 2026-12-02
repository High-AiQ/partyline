"""Authenticated stream of MCP tool-list revisions, pushed as they change."""

import asyncio
import hashlib
import json

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from .auth_guard import request_principal
from .orchestrator_handles import capabilities_for
from .screen_capabilities import for_request


def _fingerprint(state):
    """The capability response excluding its invalidation token."""
    value = {key: item for key, item in state.items() if key != "capability_version"}
    packed = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(packed.encode()).digest()


def _capability_snapshot(runtime, request):
    """Read both liveness and capabilities off the event loop."""
    current = runtime.db.get_attachment(request.state.principal.attachment_id)
    if current is None or current["status"] not in ("starting", "running"):
        return None
    return for_request(runtime, runtime.db, request, None, capabilities_for)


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
            last_fingerprint = None
            async for _version in versions.changes(principal.attachment_id):
                state = await asyncio.to_thread(_capability_snapshot, runtime, request)
                if state is None:
                    return  # its credential died with it; the bridge's next request gets the 401
                fingerprint = _fingerprint(state)
                if last_fingerprint is None or fingerprint != last_fingerprint:
                    last_fingerprint = fingerprint
                    # Use the stable revision paired with this state. A later write during
                    # computation is observed by for_request or by the next stream wake.
                    yield json.dumps({"version": state["capability_version"]}) + "\n"

        return StreamingResponse(lines(), media_type="application/x-ndjson",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    return router
