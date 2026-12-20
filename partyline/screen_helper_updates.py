"""Durable update pauses and event-driven release/setting pushes."""
import asyncio
import time

from pydantic import BaseModel, ConfigDict, Field
from typing import Literal

from partyline_helper import __version__
from partyline_helper.update_timing import SERVER_DEADLINE
from .helper_release import installer_info, parse, update_available
from .op_timing import pushed


class AutoUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


class PublishedRelease(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str


class UpdateStarted(BaseModel):
    type: Literal["helper_updating"]
    version: str = Field(max_length=40)


class UpdateRestored(BaseModel):
    type: Literal["helper_update_restored"]
    failed: bool = False


class HelperUpdates:
    def __init__(self, hub):
        self.hub, self.timers = hub, {}
        self.db = hub.runtime.db

    def start(self):
        for row in self.db._exec("SELECT device_id,deadline FROM screen_helper_updates").fetchall():
            self.arm(row["device_id"], row["deadline"])

    def close(self):
        for timer in self.timers.values():
            timer.cancel()
        self.timers.clear()

    def paused(self, ident):
        return self.db._exec("SELECT * FROM screen_helper_updates WHERE device_id=?", (ident,)).fetchone()

    def audit(self, ident, actor, detail):
        self.db._exec("INSERT INTO screen_helper_update_audit(device_id,actor,detail,created_at) "
                      "VALUES(?,?,?,?)", (ident, actor, detail, time.time()))

    def arm(self, ident, deadline):
        timer = self.timers.pop(ident, None)
        if timer:
            timer.cancel()
        # no-poll (b): one deadline for this update; failure never schedules a retry.
        self.timers[ident] = asyncio.get_running_loop().call_later(
            max(0, deadline - time.time()),
            lambda: asyncio.create_task(self.finish(ident, failed=True)))

    def begin(self, device, version, previous):
        deadline = time.time() + SERVER_DEADLINE
        self.db._exec("INSERT OR REPLACE INTO screen_helper_updates VALUES(?,?,?,?,?)",
                      (device["id"], version, previous, deadline, "[]"))
        self.arm(device["id"], deadline)

    async def connected(self, device, hello):
        ident = device["id"]
        if hello.update_check and not hello.update_recovery:
            await pushed("screen", device["socket"].send_json({"type": "ping", "helper_update": {
                **installer_info(), "available": update_available(hello.helper_version)}}))
        row = self.db._exec("SELECT * FROM screen_helper_preferences WHERE device_id=?", (ident,)).fetchone()
        if row and row["pending"]:
            await pushed("screen",
                device["socket"].send_json({"type": "set_auto_update", "enabled": bool(row["enabled"])}))
        else:
            self.preference(ident, hello.auto_update, "helper connected")
        if self.paused(ident) or hello.update_recovery:
            pause = self.paused(ident)
            if pause:
                self.arm(ident, pause["deadline"])
            # Older protocol v1 helpers expect an empty list on recovery.
            await pushed("screen",
                device["socket"].send_json({"type": "helper_update_restore", "grants": []}))

    def preference(self, ident, enabled, actor):
        old = self.db._exec("SELECT enabled FROM screen_helper_preferences WHERE device_id=?",
                            (ident,)).fetchone()
        self.db._exec("INSERT INTO screen_helper_preferences VALUES(?,?,0) ON CONFLICT(device_id) "
                      "DO UPDATE SET enabled=excluded.enabled,pending=0", (ident, int(enabled)))
        if bool(old and old["enabled"]) != enabled:
            self.audit(ident, actor, f"auto_update={enabled}")

    async def receive(self, device, message):
        ident, kind = device["id"], message["type"]
        if kind == "auto_update_changed":
            body = AutoUpdate.model_validate({"enabled": message.get("enabled")})
            row = self.db._exec("SELECT * FROM screen_helper_preferences WHERE device_id=?",
                                (ident,)).fetchone()
            if row and row["pending"] and bool(row["enabled"]) != body.enabled:
                await pushed("screen",
                    device["socket"].send_json({"type": "set_auto_update", "enabled": bool(row["enabled"])}))
                return
            self.preference(ident, body.enabled, "helper")
        elif kind == "helper_updating":
            version = UpdateStarted.model_validate(message).version
            if version != __version__ or not parse(device["helper_version"]) or (
                    parse(version) <= parse(device["helper_version"])):
                raise ValueError("invalid update version")
            self.begin(device, version, device["helper_version"])
            self.audit(ident, "helper", f"updating to {version}")
            await pushed("screen", device["socket"].send_json({"type": "helper_update_paused"}))
        elif kind == "helper_update_restored":
            restored = UpdateRestored.model_validate(message)
            pause = self.paused(ident)
            failed = (restored.failed or
                      (pause is not None and device["helper_version"] != pause["version"]))
            await self.finish(ident, failed=failed)
            await pushed("screen", device["socket"].send_json({"type": "helper_update_finished"}))
        elif kind == "helper_update_failed":
            await self.finish(ident, failed=True)
        await self.hub._device_event(device, True)

    async def finish(self, ident, failed=False):
        pause = self.paused(ident)
        if not pause:
            return
        self.db._exec("DELETE FROM screen_helper_updates WHERE device_id=?", (ident,))
        timer = self.timers.pop(ident, None)
        if timer:
            timer.cancel()
        text = "helper update failed" if failed else f"helper updated to {pause['version']}"
        self.audit(ident, "helper", text)
        device = self.hub.devices.get(ident)
        if device:
            await self.hub._device_event(device, True)
        else:
            row = self.db._exec("SELECT id,owner_id FROM screen_devices WHERE id=?", (ident,)).fetchone()
            if row:
                await self.hub._device_event(dict(row), False)

    async def published(self):
        sent = 0
        for device in list(self.hub.devices.values()):
            try:
                await pushed("screen",
                    device["socket"].send_json({"type": "helper_release_published", "helper_update": {
                    **installer_info(), "available": update_available(device["helper_version"])}}))
                sent += 1
            except (OSError, RuntimeError):
                pass
        return sent


MESSAGES = {"auto_update_changed", "helper_updating", "helper_update_restored", "helper_update_failed"}
