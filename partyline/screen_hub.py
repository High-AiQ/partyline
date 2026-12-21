"""Authenticated native helper connections."""

import asyncio
import hashlib
import json
import secrets
import time
import uuid
from weakref import WeakValueDictionary

from pydantic import ValidationError

from fastapi import WebSocket, WebSocketDisconnect

from .desktop_drive_hub import DesktopDriveHub, capable
from .screen_connections import device_valid
from .local_tools import TOOL_MESSAGES, LocalTools
from .screen_device_access import connected_device
from .screen_pair_limits import PairLimits
from .screen_protocol import (
    HEARTBEAT_SECONDS, HEARTBEAT_TIMEOUT, PAIR_CODE_TTL, PROTOCOL_VERSION, HelperHello,
)
from .op_timing import pushed
from .screen_helper_updates import HelperUpdates, MESSAGES as UPDATE_MESSAGES


class ScreenHub:
    def __init__(self, runtime):
        self.runtime = runtime
        self.devices: dict[str, dict] = {}
        self.pending_sockets: dict[str, set[WebSocket]] = {}
        self.registrations: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        self.limits = PairLimits()
        self.pending_codes: dict[str, tuple[int, str | None, float]] = {}
        self.drive = DesktopDriveHub(self)
        self.tools = LocalTools(self)
        self.updates = HelperUpdates(self)

    @staticmethod
    def digest(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    def issue_pair_code(self, owner_id: int, conv_id: str | None = None) -> str:
        code = secrets.token_hex(4).upper()
        self.pending_codes = {k: v for k, v in self.pending_codes.items() if v[2] > time.time()}
        while code in self.pending_codes:
            code = secrets.token_hex(4).upper()
        self.pending_codes[code] = (owner_id, conv_id, time.time() + PAIR_CODE_TTL)
        return code

    def claim_pair_code(self, code: str, name: str, os_name: str) -> tuple[str, str, int, None] | None:
        row = self.pending_codes.pop(code.upper(), None)
        if not row or row[2] <= time.time():
            return None
        owner_id, _, _ = row
        device_id, token = str(uuid.uuid4()), secrets.token_urlsafe(32)
        self.runtime.db._exec("INSERT INTO screen_devices(id,owner_id,conv_id,name,os,token_hash,created_at) "
                              "VALUES(?,?,?,?,?,?,?)",
                              (device_id, owner_id, None, name[:120], os_name[:40], self.digest(token),
                               time.time()))
        return device_id, token, owner_id, None

    async def connect(self, ws: WebSocket, device: dict) -> None:
        ident = device["id"]
        self.pending_sockets.setdefault(ident, set()).add(ws)
        try:
            await ws.accept()
            first = await asyncio.wait_for(ws.receive_text(), HEARTBEAT_TIMEOUT)
            hello = HelperHello.model_validate_json(first)
            if hello.protocol != PROTOCOL_VERSION:
                await ws.close(code=4400, reason="unsupported helper protocol")
                return
            # Replacing a socket can yield during cleanup. Serialize through publication
            # so an older attempt cannot overwrite a newly granted connection.
            async with self.registrations.setdefault(ident, asyncio.Lock()):
                if not device_valid(self, ident):
                    await ws.close(code=4403, reason="device revoked")
                    return
                current = {**connected_device(device, ws, hello), "capabilities": hello.capabilities,
                           "last_seen": time.monotonic()}
                old = self.devices.get(ident)
                if old:
                    if capable(old):
                        # Keep the socket registered for revocation until replacement succeeds.
                        old["capabilities"] = []
                        self.drive.changed(old["owner_id"])
                        await self.drive.invalidate(device=old, online=True)
                    await old["socket"].close(code=4409, reason="reconnected")
                    await self.tools.end_device(ident, "the computer reconnected")
                if not device_valid(self, ident):
                    await ws.close(code=4403, reason="device revoked")
                    return
                self.devices[ident] = current
                self.pending_sockets.get(ident, set()).discard(ws)
                if capable(current):
                    self.drive.changed(current["owner_id"])
                await self.updates.connected(current, hello)
                await self._device_event(current, True)
            last_ping = time.monotonic()
            while True:
                try:
                    packet = await asyncio.wait_for(ws.receive(), HEARTBEAT_SECONDS)
                    if packet["type"] == "websocket.disconnect":
                        break
                except TimeoutError:
                    if time.monotonic() - current["last_seen"] >= HEARTBEAT_TIMEOUT:
                        break
                    await pushed("screen", ws.send_json({"type": "ping"}))
                    last_ping = time.monotonic()
                    continue
                current["last_seen"] = time.monotonic()
                if current["last_seen"] - last_ping >= HEARTBEAT_SECONDS:
                    await pushed("screen", ws.send_json({"type": "ping"}))
                    last_ping = current["last_seen"]
                if packet.get("bytes") is not None:
                    await self.drive.receive(current, packet["bytes"])
                    continue
                message = json.loads(packet["text"])
                if not isinstance(message, dict):
                    break
                kind = message.get("type")
                if isinstance(kind, str) and kind.startswith("drive_"):
                    await self.drive.receive(current, message)
                    continue
                if kind == "ping":
                    await pushed("screen", ws.send_json({"type": "pong"}))
                    continue
                if kind == "pong":
                    continue
                if kind in UPDATE_MESSAGES:
                    await self.updates.receive(current, message)
                    continue
                if kind in TOOL_MESSAGES:
                    await self.tools.from_helper(current, message)
        except (WebSocketDisconnect, asyncio.CancelledError, TimeoutError,
                ValidationError, ValueError, KeyError, RuntimeError):
            pass
        finally:
            pending = self.pending_sockets.get(ident)
            if pending is not None:
                pending.discard(ws)
                if not pending:
                    self.pending_sockets.pop(ident, None)
            if self.devices.get(ident, {}).get("socket") is ws:
                self.devices.pop(ident, None)
                await self.drive.invalidate(device=current)
                await self._device_event(device, False)
                await self.tools.end_device(ident, "the computer disconnected")

    async def _device_event(self, device: dict, online: bool) -> None:
        payload = {"type": "screen_devices_changed", "device_id": device["id"],
                   "online": online}
        from .device_events import owner_devices, snapshot

        state = None
        for sockets in list(self.runtime.sockets.values()):
            for ws in list(sockets):
                if getattr(ws, "screen_owner_id", None) != device["owner_id"]:
                    continue
                try:
                    if state is None:
                        state = owner_devices(self, device["owner_id"])
                    await pushed("screen", ws.send_json(payload))
                    await pushed("screen", ws.send_json(snapshot(state)))
                except Exception:
                    pass
