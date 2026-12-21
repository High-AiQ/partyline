"""Pairing and authenticated helper WebSocket."""

import time

from fastapi import APIRouter, HTTPException, Request, WebSocket
from pydantic import ValidationError

from .auth_guard import bearer_token, request_principal
from .machine_scope import is_human
from .media import MediaStore
from .screen_connections import revoke as revoke_device
from .local_tools_audit import recover as recover_tools
from .local_tools_routes import tools_router
from .render_check_routes import render_check_router
from .helper_release import installer_info
from .screen_hub import ScreenHub
from .device_events import owner_devices
from .screen_protocol import PAIR_CODE_TTL, PairClaim


def register_screen_routes(app, runtime, store: MediaStore) -> ScreenHub:
    recover_tools(runtime.db)
    hub = ScreenHub(runtime)
    app.state.screen_hub = hub
    runtime.screen_hub = hub
    router = APIRouter()

    @router.post("/api/screen/pair")
    async def pair(request: Request, conv_id: str | None = None):
        principal = request_principal(request)
        if not is_human(principal):
            raise HTTPException(403, "screen helper pairing is available to people")
        if not hub.limits.issue(principal.user_id):
            raise HTTPException(429, "too many pairing codes; try again later")
        if conv_id:
            line = runtime.db.get_conversation(conv_id)
            if not line:
                raise HTTPException(404, "line not found")
            if line.get("archived_at"):
                raise HTTPException(409, "cannot pair a helper to an archived line")
        code = hub.issue_pair_code(principal.user_id, conv_id)
        return {"code": code, "expires_in": PAIR_CODE_TTL}

    @router.post("/api/screen/pair/claim")
    async def claim(request: Request):
        ip = request.client.host if request.client else "unknown"
        if not hub.limits.claim(ip, ""):
            raise HTTPException(429, "too many pairing attempts; try again later")
        try:
            payload = await request.json()
        except ValueError as exc:
            raise HTTPException(400, "invalid pairing request") from exc
        code = payload.get("code") if isinstance(payload, dict) else None
        code = code if isinstance(code, str) and 0 < len(code) <= 8 else ""
        if code and hub.limits.locked(code):
            raise HTTPException(429, "too many pairing attempts; try again later")
        try:
            body = PairClaim.model_validate(payload)
        except ValidationError as exc:
            if code:
                hub.limits.failed(code)
            raise HTTPException(400, "invalid pairing request") from exc
        if not body.device_name.strip() or not body.os.strip():
            hub.limits.failed(body.code)
            raise HTTPException(400, "device name and OS are required")
        result = hub.claim_pair_code(body.code, body.device_name, body.os)
        if not result:
            hub.limits.failed(body.code)
            raise HTTPException(400, "pairing code is invalid, expired, or already used")
        device_id, token, owner_id, _ = result
        await hub._device_event({"id": device_id, "owner_id": owner_id}, False)
        return {"device_id": device_id, "token": token}

    @router.get("/api/screen/helper-installer")
    async def helper_installer(request: Request):
        request_principal(request)
        return installer_info()

    @router.get("/api/screen/devices")
    async def devices(request: Request, conv_id: str | None = None):
        principal = request_principal(request)
        if not is_human(principal):
            raise HTTPException(403, "screen devices are visible to their owner")
        return {"devices": owner_devices(hub, principal.user_id)}

    @router.delete("/api/screen/devices/{device_id}")
    async def revoke(device_id: str, request: Request):
        principal = request_principal(request)
        if not is_human(principal):
            raise HTTPException(403, "screen devices are managed by their owner")
        row = runtime.db._exec(
            "SELECT id FROM screen_devices WHERE id=? AND owner_id=? AND revoked_at IS NULL",
            (device_id, principal.user_id),
        ).fetchone()
        if not row:
            raise HTTPException(404, "computer not found")
        runtime.db._exec("UPDATE screen_devices SET revoked_at=? WHERE id=?",
                         (time.time(), device_id))
        await revoke_device(hub, device_id)
        await hub._device_event({"id": device_id, "owner_id": principal.user_id}, False)
        return {"ok": True}

    @app.websocket("/api/screen/helper")
    async def helper_socket(ws: WebSocket):
        token = bearer_token(ws.headers, ws.query_params)
        digest = hub.digest(token)
        row = runtime.db._exec(
            "SELECT * FROM screen_devices WHERE token_hash=? AND revoked_at IS NULL", (digest,)
        ).fetchone()
        if not row:
            await ws.accept()
            await ws.close(code=4401, reason="invalid helper token")
            return
        await hub.connect(ws, dict(row))

    from .screen_helper_update_routes import router_for as updates_router
    app.include_router(updates_router(runtime, hub))
    app.include_router(router)
    app.include_router(tools_router(runtime, hub, store))
    app.include_router(render_check_router(runtime, hub, store))
    return hub
