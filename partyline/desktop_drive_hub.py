"""One server-wide desktop grant. All transitions run on the helper event loop."""

import asyncio
from uuid import uuid4

from fastapi import HTTPException

from .desktop_drive_events import Approval, BrowserUpdates, DesktopEvent, Owner
from .desktop_drive_local_realtime import LocalRealtimeSupervisor
from .desktop_drive_protocol import Ack, Frame, Hud, UserInput, Utterance, decode_binary
from .desktop_drive_session import SOCKET_ERRORS, DriveSession
from .desktop_drive_uia import cancel_uia, resolve_uia
from .desktop_drive_voice_bridge import is_agent_owned, queue_voice, utterance_for_agent
from .mention_relay import post_private
from .op_timing import pushed
from .screen_device_access import line_devices
from .system_notice import post_system_notice


def capable(device):
    return "drive" in device.get("capabilities", ())


class DesktopDriveHub:
    def __init__(self, screen):
        self.screen = screen
        self.runtime = screen.runtime
        self.active = None
        self.pending = {}
        self.lock = asyncio.Lock()
        self.changed = BrowserUpdates(self).changed
        self.cleanup = set()
        self.realtime_supervisor = LocalRealtimeSupervisor(on_change=self._notify_realtime_state)

    def _notify_realtime_state(self):
        owners = set()
        if self.active is not None:
            owners.add(self.active.owner.user_id)
        for group in getattr(self.runtime, "sockets", {}).values():
            for ws in group:
                if owner := getattr(ws, "screen_owner_id", None):
                    owners.add(owner)
        for owner in owners:
            self.changed(owner)

    async def close(self):
        await self.realtime_supervisor.close()

    def status(self, user_id):
        devices = [{"device_id": d["id"], "name": d["name"], "os": d["os"]}
                   for d in self.screen.devices.values() if capable(d) and d["owner_id"] == user_id]
        active = self.active
        return DesktopEvent(type="desktop_status", devices=devices,
                            active=active.view() if active and active.owner.user_id == user_id else None,
                            pending=[req for req in self.pending.values() if req.user_id == user_id],
                            realtime_stt_states=self.realtime_supervisor.states())

    def connected(self, device):
        return self.screen.devices.get(device["id"]) is device and capable(device)

    def available(self):
        if self.active:
            raise HTTPException(409, f"Desktop controlled by {self.active.owner.owner_label}")

    def choose(self, devices, ident):
        matches = [d for d in devices if capable(d) and (ident is None or ident == d["id"])]
        if not matches:
            raise HTTPException(404, "No matching drive-capable computer online")
        if len(matches) != 1:
            raise HTTPException(409, "Choose a device_id when several computers are online")
        return matches[0]

    def line(self, conv_id):
        if conv_id is None:
            return None
        conv = self.runtime.db.get_conversation(conv_id)
        if not conv or conv.get("archived_at"):
            raise HTTPException(404, "Active line required")
        return conv["name"]

    async def request(self, agent, reason, device_id):
        self.available()
        self.line(agent.conv_id)
        device = self.choose(line_devices(self.screen, agent.conv_id), device_id)
        if any(r.attachment_id == agent.attachment_id for r in self.pending.values()):
            raise HTTPException(409, "An approval request is already pending")
        row = self.runtime.db.get_attachment(agent.attachment_id)
        if not row or row["status"] not in ("starting", "running"):
            raise HTTPException(403, "Requesting process is no longer attached")
        req = Approval(req_id=uuid4().hex, device_id=device["id"], user_id=device["owner_id"],
                       conv_id=agent.conv_id, attachment_id=agent.attachment_id, owner_label=agent.name,
                       activation=row["runtime_owner"], reason=reason)
        self.pending[req.req_id] = req
        self.changed(req.user_id, True)
        await post_system_notice(self.runtime, req.conv_id,
                                 f"{agent.name} requested exclusive desktop control. "
                                 "The computer owner can approve or decline.", actor=agent)
        return {**req.view(), "status": "pending"}

    async def notify(self, req, decision):
        if req.valid(self.runtime.db):
            await post_private(self.runtime, req.conv_id, "system", "system",
                               f"Desktop control {decision}.", audience=req.attachment_id,
                               private=True, route_first=True)

    async def decide(self, user_id, req_id, approve):
        async with self.lock:
            req = self.pending.get(req_id)
            if not req or req.user_id != user_id:
                raise HTTPException(404, "Approval request not found")
            if approve:
                self.available()
                if not req.valid(self.runtime.db):
                    del self.pending[req_id]
                    self.changed(user_id, True)
                    raise HTTPException(409, "Requesting process is no longer attached")
                session = await self._start(req)
            self.pending.pop(req_id, None)
            self.changed(user_id, True)
        await self.notify(req, "approved" if approve else "declined")
        return session.view() if approve else {"status": "declined"}

    async def connect(self, user_id, label, device_id=None, conv_id=None):
        async with self.lock:
            self.available()
            device = self.choose((d for d in self.screen.devices.values() if d["owner_id"] == user_id),
                                 device_id)
            return await self._start(Owner(owner_label=label, device_id=device["id"], user_id=user_id,
                                           conv_id=conv_id))

    async def _start(self, owner):
        device = self.choose(self.screen.devices.values(), owner.device_id)
        session = DriveSession(self, device, owner, self.line(owner.conv_id))
        self.active = session
        try:
            await session.start()
            if not self.connected(device) or not owner.valid(self.runtime.db):
                raise RuntimeError("connection changed")
        except (*SOCKET_ERRORS, asyncio.CancelledError) as exc:
            self.active = None
            await session.stop("Connection failed", True)
            self.changed(owner.user_id)
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise HTTPException(409, "Could not start desktop drive") from exc
        return session

    def session(self, principal):
        active = self.active
        if active:
            owner = active.owner
            if principal.kind == "user" and principal.user_id == owner.user_id:
                return active
            if (principal.attachment_id and principal.attachment_id == owner.attachment_id
                    and principal.conv_id == owner.conv_id and owner.valid(self.runtime.db)):
                return active
            previous = active.previous_owner
            if (principal.attachment_id and owner.attachment_id is None and previous is not None
                    and principal.attachment_id == previous.attachment_id):
                raise HTTPException(409, f"Desktop taken over by {owner.owner_label}. Ask them to click "
                                         f"'Hand back to {principal.name}' in the desktop bar, or "
                                         "Disconnect to re-approve.")
            self.available()
        raise HTTPException(403 if principal.kind == "machine" else 409, "No approved desktop session")

    async def resume(self, user_id):
        """Hand the desktop back to the agent a person took it from."""
        async with self.lock:
            session = self.active
            if session is None or session.owner.user_id != user_id:
                raise HTTPException(409, "No approved desktop session")
            previous = session.previous_owner
            if session.owner.attachment_id is not None or previous is None:
                raise HTTPException(409, "No paused agent to hand control back to")
            if not previous.valid(self.runtime.db):
                session.previous_owner = None
                self.changed(user_id)
                raise HTTPException(409, "Previous agent is no longer attached")
            if session.stopped or session.busy or session.held or session.audio_meta is not None:
                raise HTTPException(409, "Desktop is currently busy")
            # A copy, not the object the agent saw before the takeover, so work that was
            # interrupted by the person stays invalidated (it compares owners by identity).
            session.owner, session.previous_owner = previous.model_copy(), None
            await session.hud("idle", f"Handed back to {previous.owner_label}")
        if previous.valid(self.runtime.db):
            await post_private(self.runtime, previous.conv_id, "system", "system",
                               "Desktop control handed back to you.", audience=previous.attachment_id,
                               private=True, route_first=True)
        return session.view()

    async def stop(self, session, reason, online=True):
        async with self.lock:
            if self.active is session:
                self.active = None
                cancel_uia(session)
                try:
                    await session.stop(reason, online)
                finally:
                    self.changed(session.owner.user_id)
        return {"ok": True, "status": "disconnected"}

    def drop(self, session):
        task = asyncio.create_task(self.stop(session, "Connection error"))
        self.cleanup.add(task)
        task.add_done_callback(self.cleanup.discard)

    async def invalidate(self, *, device=None, attachment=None, online=False):
        def invalid(owner):
            if device is not None:
                return owner.device_id == device["id"]
            return owner.attachment_id == attachment and not owner.valid(self.runtime.db)

        if self.active and invalid(self.active.owner):
            await self.stop(self.active, "Connection ended", online=online or device is None)
        for req in list(self.pending.values()):
            if invalid(req):
                self.pending.pop(req.req_id, None)
                self.changed(req.user_id, True)
                await self.notify(req, "cancelled")
        paused = self.active.previous_owner if self.active else None
        if attachment is not None and paused and paused.attachment_id == attachment \
                and not paused.valid(self.runtime.db):
            self.active.previous_owner = None
            self.changed(self.active.owner.user_id)
        if device and capable(device):
            self.changed(device["owner_id"])

    async def receive(self, device, message):
        if not self.connected(device):
            return
        session = self.active
        if isinstance(message, bytes):
            if session and session.device is device:
                meta, data = decode_binary(message)
                if meta.session_id == session.id:
                    if isinstance(meta, Frame):
                        session.frame(meta, data)
                    else:
                        await session.audio_chunk(meta, data)
            return
        kind = message["type"]
        if kind == "drive_connect":
            try:
                await self.connect(device["owner_id"], "Human", device["id"])
            except HTTPException as exc:
                if session and session.device is device:
                    await session.hud(session.status, exc.detail)
                else:
                    hud = Hud(session_id="", status="disconnected", text=exc.detail, owner_label="",
                              line_name=None)
                    await pushed("screen", device["socket"].send_json(hud.model_dump()))
            return
        if not session or session.device is not device:
            return
        if kind == "drive_disconnect" and message.get("session_id", session.id) == session.id:
            await self.stop(session, "Disconnected")
        elif message.get("session_id") == session.id:
            if kind == "drive_uia_result":
                resolve_uia(session, message)
            elif kind == "drive_cmd_ack":
                session.ack(Ack.model_validate(message))
            elif kind == "drive_user_input":
                event = UserInput.model_validate(message)
                if event.kind == "escape_double":
                    await self.stop(session, "Emergency stop")
                else:
                    await session.user_input(event)
            elif kind == "drive_utterance":
                text = Utterance.model_validate(message).text
                if is_agent_owned(session):
                    queue_voice(session, lambda: utterance_for_agent(session, text))
                else:
                    await session.submit_hud(text=text)
