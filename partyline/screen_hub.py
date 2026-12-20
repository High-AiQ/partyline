"""Authenticated native helper connections and walkthrough recording."""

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
from .screen_frames import BufferedFrame, ShareBuffer
from .screen_device_access import connected_device
from .screen_pair_limits import PairLimits
from .walkthrough_takes import Takes
from .screen_protocol import (
    DEFAULT_LONG_EDGE, DEFAULT_MAX_FPS, DEFAULT_MIN_CHANGE, HEARTBEAT_SECONDS,
    HEARTBEAT_TIMEOUT, MAX_FRAME_BYTES, PAIR_CODE_TTL, PROTOCOL_VERSION, HelperFrame,
    HelperHello, ShareAccepted, ShareCommand, ShareEnded,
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
        self.shares: dict[str, ShareBuffer] = {}
        self.walkthroughs = Takes(self)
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
                    share = next((v for v in self.shares.values() if v.device_id == ident), None)
                    if share:
                        await self.stop_share(share.share_id, "device reconnected")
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
                if kind == "frame":
                    meta = HelperFrame.model_validate(message)
                    data = await asyncio.wait_for(ws.receive_bytes(), HEARTBEAT_TIMEOUT)
                    if len(data) > MAX_FRAME_BYTES:
                        await pushed("screen", ws.send_json({"type": "error", "request_id": meta.request_id,
                                            "message": "frame exceeds 4 MB"}))
                        continue
                    self._frame(current, meta, data)
                elif kind == "share_accepted":
                    result = ShareAccepted.model_validate(message)
                    share = self._share(result.share_id, ident)
                    if share and share.status == "waiting":
                        share.status = "active"
                        await self._line_event(share.conv_id, self._share_view(share, current))
                elif kind in ("share_declined", "share_stopped"):
                    result = ShareEnded.model_validate(message)
                    share = self._share(result.share_id, ident)
                    if share:
                        await self.stop_share(share.share_id, result.reason)
                elif kind in TOOL_MESSAGES:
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
                share = next((item for item in self.shares.values() if item.device_id == ident), None)
                if share:
                    await self.stop_share(share.share_id, "device disconnected")

    def _share(self, share_id: str | None, device_id: str) -> ShareBuffer | None:
        return next((share for share in self.shares.values()
                     if share.share_id == share_id and share.device_id == device_id), None)

    def _frame(self, device, meta, data):
        share = self._share(meta.share_id, device["id"])
        if not share or share.status != "active" or meta.region.model_dump() != share.region:
            return
        frame = BufferedFrame(data, meta.ts_ms, share.region, meta.out_width, meta.out_height,
                              meta.pointer.model_dump(exclude_defaults=True) if meta.pointer else None,
                              meta.mime)
        share.frames[:] = [frame]
        self.walkthroughs.add(share, frame)

    async def start_share(self, conv_id: str, owner_id: int, requested_by: str,
                          device_id: str, region: dict, line_name: str) -> ShareBuffer:
        device = self.devices.get(device_id)
        if not device or device["owner_id"] != owner_id:
            raise ValueError("choose one of your online computers")
        if conv_id in self.shares or any(item.device_id == device_id for item in self.shares.values()):
            raise ValueError("this line or computer already has an active share")
        if not any(region["x"] >= m["x"] and region["y"] >= m["y"]
                   and region["x"] + region["width"] <= m["x"] + m["width"]
                   and region["y"] + region["height"] <= m["y"] + m["height"]
                   for m in device["monitors"]):
            raise ValueError("region must fit inside a monitor")
        share = ShareBuffer(str(uuid.uuid4()), conv_id, device_id, owner_id, requested_by, region)
        self.shares[conv_id] = share
        self.walkthroughs.create(share)
        command = ShareCommand(type="start_share", share_id=share.share_id, conv_id=conv_id,
                               line_name=line_name, requested_by=requested_by,
                               region=region, max_fps=DEFAULT_MAX_FPS,
                               long_edge=DEFAULT_LONG_EDGE, min_change=DEFAULT_MIN_CHANGE)
        try:
            await pushed("screen", device["socket"].send_json(command.model_dump()))
        except Exception:
            self.shares.pop(conv_id, None)
            self.walkthroughs.discard(share.share_id)
            raise
        await self._line_event(conv_id, self._share_view(share, device))
        return share

    async def stop_share(self, share_id: str | None, reason: str = "stopped") -> None:
        share = next((item for item in self.shares.values() if item.share_id == share_id), None)
        if not share:
            return
        self.shares.pop(share.conv_id)
        self.walkthroughs.share_ended(share_id)
        device = self.devices.get(share.device_id)
        if device:
            try:
                await pushed("screen", device["socket"].send_json({
                    "type": "stop_share", "share_id": share_id}))
            except (RuntimeError, OSError, WebSocketDisconnect):
                pass
        if share.status == "waiting" and device:
            view = self._share_view(share, device)
            view["share"].update(status="declined", reason=reason)
        else:
            view = {"type": "screen_share", "share": None}
        await self._line_event(share.conv_id, view)

    async def _line_event(self, conv_id: str, payload: dict) -> None:
        share = self.shares.get(conv_id)
        if share:
            await self._device_event({"id": share.device_id, "owner_id": share.owner_id},
                                     share.device_id in self.devices)
        for ws in list(self.runtime.sockets.get(conv_id, ())):
            try:
                await pushed("screen", ws.send_json(payload))
            except Exception:
                pass

    async def _device_event(self, device: dict, online: bool) -> None:
        payload = {"type": "screen_devices_changed", "device_id": device["id"],
                   "online": online}
        from .device_events import owner_devices, snapshot

        state = None
        for conv_id, sockets in list(self.runtime.sockets.items()):
            for ws in list(sockets):
                if getattr(ws, "screen_owner_id", None) != device["owner_id"]:
                    continue
                try:
                    if state is None:
                        state = owner_devices(self, device["owner_id"])
                    await pushed("screen", ws.send_json(payload))
                    await pushed("screen", ws.send_json(snapshot(self, device["owner_id"], conv_id, state)))
                except Exception:
                    pass

    def _share_view(self, share: ShareBuffer, device: dict) -> dict:
        take = self.walkthroughs.items.get(share.share_id)
        return {"type": "screen_share", "share": {
            "share_id": share.share_id, "handle": share.requested_by,
            "device_name": device["name"], "region": share.region,
            "status": share.status,
            "walkthrough": take is not None,
            "recording": bool(take and take.started is not None and not take.stopped),
        }}
