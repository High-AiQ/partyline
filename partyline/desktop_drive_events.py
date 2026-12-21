"""Account-scoped browser updates. Slow browsers never block helper input."""

import asyncio
from typing import Literal

from pydantic import BaseModel, Field

from .op_timing import pushed


class Owner(BaseModel):
    owner_label: str
    device_id: str
    user_id: int = Field(exclude=True)
    conv_id: str | None = None
    attachment_id: str | None = None
    activation: str | None = Field(default=None, exclude=True)

    def view(self):
        return self.model_dump()

    def valid(self, db):
        if not self.attachment_id:
            return True
        row = db.get_attachment(self.attachment_id)
        return bool(row and row["status"] in ("starting", "running") and row["conv_id"] == self.conv_id
                    and row["runtime_owner"] == self.activation)


class Approval(Owner):
    req_id: str
    reason: str


class DesktopEvent(BaseModel):
    type: Literal["desktop_status", "desktop_approval"]
    devices: list[dict]
    active: dict | None
    pending: list[Approval]
    realtime_stt_states: dict[str, dict] = Field(default_factory=dict)


class BrowserUpdates:
    def __init__(self, hub):
        self.hub = hub
        self.tasks = {}
        self.dirty = set()
        self.approvals = set()

    def changed(self, owner, approval=False):
        self.dirty.add(owner)
        if approval:
            self.approvals.add(owner)
        if owner not in self.tasks:
            self.tasks[owner] = asyncio.create_task(self._flush(owner))

    async def _flush(self, owner):
        try:
            while owner in self.dirty:
                self.dirty.remove(owner)
                event = self.hub.status(owner)
                payloads = [event.model_dump()]
                if owner in self.approvals:
                    self.approvals.remove(owner)
                    event.type = "desktop_approval"
                    payloads.append(event.model_dump())
                sockets = [ws for group in self.hub.runtime.sockets.values() for ws in group
                           if getattr(ws, "screen_owner_id", None) == owner]
                await asyncio.gather(*(self._send(ws, payloads) for ws in sockets), return_exceptions=True)
        finally:
            self.tasks.pop(owner, None)

    @staticmethod
    async def _send(ws, payloads):
        async with asyncio.timeout(3):
            for payload in payloads:
                await pushed("screen", ws.send_json(payload))
