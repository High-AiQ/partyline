"""Drive lifecycle on the paired socket. Native threads only post events to this loop."""
import asyncio
import sys
import time
from contextlib import suppress
from dataclasses import replace

from .drive_audio import Microphone
from .drive_capture import Encoder, capture, select_monitor
from .drive_hooks import Hooks
from .drive_hud import Card
from .drive_hud_win32 import Window
from .drive_input import Actions, Injector
from .drive_overlay import Note
from .drive_uia import read_foreground_elements, reply

MESSAGES = {"drive_overlay", "drive_start", "drive_stop", "drive_hud", "drive_cmd", "drive_capture_config",
            "drive_uia_request"}


class Drive:
    def __init__(self, session, window=Window, hooks=Hooks, injector=Injector, frames=capture,
                 microphone=Microphone, uia_reader=read_foreground_elements):
        self.session = session
        self.window, self.hooks, self.injector = window, hooks, injector
        self.frames, self.microphone, self.uia_reader = frames, microphone, uia_reader
        self.hud = self.active = None
        self.tasks, self.last_id = set(), ""

    @property
    def pending_release(self):
        # serve() reuses the physical desktop across socket and Session replacements.
        return getattr(self.session.desktop, "drive_pending_release", None)

    def retry_release(self):
        if self.pending_release:
            with suppress(OSError):
                self.pending_release.release_all()
                self.session.desktop.drive_pending_release = None

    def open(self):
        if sys.platform != "win32" and self.window is Window:
            return []
        self.retry_release()
        self.loop = asyncio.get_running_loop()
        self.hud = self.window(lambda event: self.loop.call_soon_threadsafe(self.control, event))
        try:
            self.hud.start()
        except Exception:
            self.hud = None
            self.session.status.attention("Desktop Drive requires capture-excluded controls.")
            return []
        self.session.status.drive_toggle = lambda: self.loop.call_soon_threadsafe(
            self.control, {"toggle": True})
        return ["drive", "drive_needs_input", "drive_realtime_input", "drive_uia"]

    def spawn(self, coroutine, grant=None):
        def finished(task):
            self.tasks.discard(task)
            if not task.cancelled() and task.exception() and grant and grant is self.active:
                self.disconnect("Desktop Drive failed")

        task = asyncio.create_task(coroutine)
        self.tasks.add(task)
        task.add_done_callback(finished)
        return task

    def control(self, event):
        if not self.hud:
            return
        if event.get("failed"):
            self.disconnect("Desktop controls closed")
            self.hud = self.session.status.drive_toggle = None
            self.session.status.changed()
        elif event.get("display_changed"):
            self.disconnect("Monitor layout changed")
        elif self.active and (event.get("toggle") or event.get("disconnect")):
            self.disconnect("Disconnected")
        elif not self.active and (event.get("toggle") or event.get("connect")):
            self.spawn(self.session.send("drive_connect"))

    def utterance(self, text):
        if self.active and text.strip() and len(text) <= 4096:
            return self.spawn(self.session.send("drive_utterance", session_id=self.active.id, text=text),
                              self.active)

    def disconnect(self, reason, emergency=False):
        grant = self.active
        if grant:
            self.stop(reason)
            if emergency:
                self.spawn(self.session.send("drive_user_input", session_id=grant.id, kind="escape_double",
                                             ts=time.time()))
            else:
                self.spawn(self.session.send("drive_disconnect", session_id=grant.id))

    def stop(self, reason):
        grant = self.active
        if not grant:
            self.retry_release()
        else:
            self.last_id = grant.id
            grant.stop()
            self.active = None
            if grant.actions.held:
                self.session.desktop.drive_pending_release = grant.actions
                reason = "Windows refused input release. Check held keys and mouse buttons."
                self.session.status.attention(reason)
            self.session.status.drive_active = False
            self.session.status.changed()
            if self.hud:
                self.hud.overlay(None)
                self.hud.update(Card(text=reason))

    async def close(self):
        self.stop("Disconnected")
        self.session.status.drive_toggle = None
        if self.hud:
            self.hud.close()
            self.hud = None
        for task in self.tasks:
            if not task.cancelling():
                task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    async def dispatch(self, message):
        kind, ident = message["type"], message["session_id"]
        if kind == "drive_start":
            self.stop("Replaced")
            if not self.hud or self.pending_release or self.session.updates.installing:
                await self.session.send("drive_disconnect", session_id=ident)
                return
            try:
                self.active = Grant(self, message)
                self.active.start()
                self.session.status.drive_active = True
                self.session.status.changed()
                self.active.show_card()
            except Exception:
                self.stop("Could not start desktop control")
                await self.session.send("drive_disconnect", session_id=ident)
        elif self.active and ident == self.active.id:
            if kind == "drive_stop":
                self.stop(message["reason"])
            elif kind == "drive_hud":
                self.active.update(Card.from_hud(message))
            elif kind == "drive_overlay":
                self.hud.overlay(Note.from_message(message, self.active.encoder))
            elif kind == "drive_capture_config":
                self.active.configure_capture(message)
            elif kind == "drive_cmd":
                self.active.command(message)
            elif kind == "drive_uia_request":
                self.active.read_uia(message)
        elif (not self.active and kind == "drive_hud" and message["status"] == "disconnected"
              and ident in ("", self.last_id) and self.hud):
            self.hud.update(Card.from_hud(message))

class Grant:
    def __init__(self, drive, options):
        self.drive, self.id = drive, options["session_id"]
        self.encoder = Encoder(select_monitor(drive.session.desktop), options)
        geo = self.encoder.geometry
        self.actions = Actions(geo, drive.injector())
        self.hooks = drive.hooks(geo, drive.hud, lambda e: drive.loop.call_soon_threadsafe(self.event, e))
        self.card = Card("idle", "Connected")
        self.live_audio = options.get("live_audio") is True
        self.can_listen = self.live_audio or options.get("audio_cancel") is True
        self.mic = drive.microphone(self.id, drive.session.send_binary, live_audio=self.live_audio)
        self.workers = []
        self.action = self.move = None
        self.paused = self.busy = self.awaiting_pause = False

    def configure_capture(self, options):
        self.encoder.reconfigure(options)
        self.actions.geometry = self.encoder.geometry
        for field in ("width", "height"):
            object.__setattr__(self.hooks.geometry, field, getattr(self.encoder.geometry, field))

    def start(self):
        self.hooks.start()
        self.workers.append(self.drive.spawn(self.drive.frames(self.encoder, self.drive.session.send_binary),
                                             self))
        self.workers.append(self.drive.spawn(self.mic.stream(), self))

    def cancel_actions(self):
        if self.action and not self.action.done():
            self.action.cancel()
        self.actions.release_all()

    def interrupt(self):
        try:
            self.cancel_actions()
        except OSError:
            self.drive.disconnect("Could not release input")

    def stop(self):
        # Shutdown owns cleanup directly. Never recurse through disconnect on failure.
        with suppress(OSError):
            self.cancel_actions()
        for worker in self.workers:
            worker.cancel()
        with suppress(OSError):
            self.mic.close()
        self.hooks.stop()

    def update(self, card):
        if card.status == "disconnected":
            self.drive.stop(card.text)
            return
        if card.status in ("paused", "needs_input", "speaking", "listening", "idle"):
            self.busy = self.awaiting_pause = False
            self.paused = card.status != "idle"
            self.interrupt()
        elif card.status in ("driving", "thinking"):
            self.busy = True
            # A targeting HUD may already be in flight when physical input arrives.
            if card.status == "driving" and not self.awaiting_pause:
                self.paused = False
        self.card = card
        self.show_card()

    def read_uia(self, message):
        self.drive.spawn(reply(self, message), self)

    def show_card(self):
        if self.drive.active is self:
            phase = "Speaking" if self.mic.speaking else "Listening" if self.mic.hands_free else ""
            self.drive.hud.update(replace(self.card, mic=phase, hands_free=self.can_listen))

    def mic_changed(self):
        # Only the server can decide whether hands-free speech is addressed to Drive.
        self.show_card()

    def event(self, event):
        if self.drive.active is not self:
            return
        if "talk" in event or "hands_free" in event:
            try:
                if "hands_free" in event:
                    if self.can_listen:
                        self.mic.toggle(self.mic_changed)
                elif not self.mic.hands_free:
                    if event["talk"]:
                        self.paused = True
                        self.interrupt()
                    if self.drive.active is self:
                        self.mic.hold("keyboard", event["talk"])
            except Exception:
                self.drive.disconnect("Microphone unavailable")
            return
        if event["kind"] == "escape_double":
            self.drive.disconnect("Emergency stop", emergency=True)
            return
        moving = event["kind"] == "move"
        # Idle clicks never pause (the server keeps idle grants); active turns, held keys, actions do.
        if (not moving and self.busy) or self.actions.held or (self.action and not self.action.done()):
            self.awaiting_pause = self.busy
            self.paused = True
        self.interrupt()
        if self.drive.active is not self or (moving and self.move and not self.move.done()):
            return
        sent = self.drive.spawn(self.drive.session.send("drive_user_input", session_id=self.id,
                                                       ts=time.time(), **event), self)
        if moving:
            self.move = sent

    def command(self, message):
        verb, args = message["verb"], message["args"]
        action, error = None, "Interrupted"
        if verb == "release":
            # Never queue cleanup behind typing or reject it while paused.
            if self.action and not self.action.done():
                self.interrupt()
            try:
                self.actions.chord("release", args["key"])
                error = None
            except Exception:
                error = "Release failed"
                self.interrupt()
        elif (not self.paused and not self.mic.holds
              and (not self.action or self.action.done())):
            action = self.action = asyncio.create_task(self.actions.execute_visible(
                verb, args, self.drive.hud.avoid, self.drive.session.desktop.pointer))
        self.drive.spawn(self.ack(message["cmd_id"], action, error), self)

    async def ack(self, cmd_id, action, error):
        if action:
            try:
                await action
                error = None
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise
            except Exception:
                error = "Input failed"
                self.interrupt()
        if self.drive.active is self:
            await self.drive.session.send("drive_cmd_ack", session_id=self.id, cmd_id=cmd_id,
                                          ok=error is None, error=error)
