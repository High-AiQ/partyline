"""Authenticated stream of MCP tool-list revisions, pushed as they change."""

import asyncio
import json

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from .auth_guard import request_principal
from .capability_fingerprints import state_fingerprint
from .orchestrator_handles import capabilities_for
from .screen_capabilities import for_request


def _capability_snapshot(runtime, request):
    """Read liveness and all canonical target capabilities off the event loop."""
    principal = request.state.principal
    versions = runtime.capability_versions
    while True:
        generation = versions.generation(principal.attachment_id)
        current = runtime.db.get_attachment(principal.attachment_id)
        if current is None or current["status"] not in ("starting", "running"):
            return None
        versions._remember_attachment(principal.attachment_id)
        targets = versions.targets_for_attachment(principal.attachment_id, current["conv_id"])
        ordered = sorted(targets)
        fetch_marks = versions.fetch_marks(principal.attachment_id, targets)
        marks = ",".join("?" * len(ordered))
        available = {row["id"] for row in runtime.db._exec(
            f"SELECT id FROM conversations WHERE archived_at IS NULL AND id IN ({marks})",
            ordered).fetchall()} if ordered else set()
        states = {}
        for target in sorted(targets & available):
            try:
                state = for_request(runtime, runtime.db, request, target, capabilities_for,
                                    observe=False, remember=False)
            except HTTPException as exc:
                if exc.status_code == 404:  # a cached target disappeared after enumeration
                    continue
                raise
            states[target] = state_fingerprint(state)
        if generation == versions.generation(principal.attachment_id):
            return states, generation, targets, current["conv_id"], fetch_marks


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
            last_home = None
            last_targets = {}
            async for _version in versions.changes(principal.attachment_id):
                snapshot = await asyncio.to_thread(_capability_snapshot, runtime, request)
                if snapshot is None:
                    return  # its credential died with it; the bridge's next request gets the 401
                states, generation, targets, home, fetch_marks = snapshot
                home_version, target_versions, target_revisions = versions.observe_snapshot(
                    principal.attachment_id, states, generation, targets, home, fetch_marks)
                if home_version is None:
                    continue  # a later bump is already queued by the generation check
                changed = (last_home is None or home_version != last_home or any(
                    target_versions[target] != last_targets.get(target)
                    and (target in last_targets or target_revisions[target] > 0)
                    for target in target_versions))
                last_home, last_targets = home_version, target_versions
                if changed:
                    yield json.dumps({"version": home_version, "targets": target_versions}) + "\n"

        return StreamingResponse(lines(), media_type="application/x-ndjson",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    return router
