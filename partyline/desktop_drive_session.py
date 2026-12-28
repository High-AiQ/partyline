"""Ephemeral state tied to one grant and one authenticated helper connection."""

import asyncio
import time
from collections import deque
from contextlib import suppress
from uuid import uuid4

from fastapi import HTTPException, WebSocketDisconnect

from .desktop_drive_audio_stream import SessionAudioBridge
from .desktop_drive_local_realtime import LocalRealtimeSupervisor
from .desktop_drive_loop import Result, execute
from .desktop_drive_motor import RT_VERBS, RealtimeMixin, fallback_steps, rt_keys, rt_wire
from .desktop_drive_protocol import (
    HUD_CHAT_ENTRIES, MAX_CHAT_ENTRY_CHARS, ChatEntry, Command, Hud, Overlay, Start, Stop,
)
from .desktop_drive_settings import DriveSettings, realtime_stt_streaming_enabled
from .desktop_drive_subgoal import VOICE, final_screen
from .desktop_drive_takeover import agent_active, hand_to_human, paused_owner_label, record_input
from .desktop_drive_usage import SessionMeter, session_usage

SOCKET_ERRORS = (OSError, RuntimeError, WebSocketDisconnect, TimeoutError)
MAX_TYPE_CHUNK = 250  # At 15 ms per character, allow 3.75 s of the 8 s ACK window for typing.


class DriveSession(SessionMeter, RealtimeMixin):
    def __init__(self, hub, device, owner, line_name):
        self.hub, self.db = hub, hub.runtime.db
        self.device = device
        self.owner = owner
        self.line_name = line_name
        self.id = uuid4().hex
        self.status, self.text, self.caption = "idle", "", ""
        self.active_overlay, self.realtime_stt_model, self.realtime_stt_streaming = None, "off", True
        self.stopped = self.releasing = self.awaiting_input = self.live_audio = False
        self.task = self.result = self.queued = self.latest = self.audio_meta = None
        self.held, self.pending, self.ack_seq, self.realtime_active = set(), {}, -1, False
        self.in_flight, self.previous_owner, self.dispatch_seq = 0, None, -1
        self._steer = deque(maxlen=8)
        self.changed = asyncio.Event()
        self.clicks, self.chat = deque(maxlen=16), deque(maxlen=24)
        self.audio, self.audio_stream = bytearray(), SessionAudioBridge(self)

    def record_chat(self, role, text, kind="message"):
        cleaned = text.strip()
        if not cleaned:
            return
        if len(cleaned) > MAX_CHAT_ENTRY_CHARS:
            cleaned = cleaned[:MAX_CHAT_ENTRY_CHARS - 1].rstrip() + "…"
        self.chat.append(ChatEntry(role=role, text=cleaned, kind=kind, ts=time.time()))

    def recent_messages(self, limit=HUD_CHAT_ENTRIES):
        return list(self.chat)[-limit:]

    def conversation_history(self, limit=HUD_CHAT_ENTRIES):
        return [{"role": entry.role, "kind": entry.kind, "text": entry.text}
                for entry in self.recent_messages(limit)]

    def view(self):
        supervisor = getattr(self.hub, "realtime_supervisor", None)
        rt_state = (supervisor.state_for(self.realtime_stt_model)
                    if isinstance(supervisor, LocalRealtimeSupervisor) else None)
        return {**self.owner.view(), "session_id": self.id, "line_name": self.line_name,
                "usage": session_usage(self.db, self.device["owner_id"], self.id),
                "status": self.status, "text": self.text, "caption": self.caption,
                "paused_owner_label": paused_owner_label(self),
                "realtime_stt_model": self.realtime_stt_model, "realtime_stt_state": rt_state,
                "messages": [entry.model_dump() for entry in self.recent_messages()]}

    async def send(self, message):
        await self._send_raw(message.model_dump())

    async def start(self):
        cfg = DriveSettings.load(self.db, self.device["owner_id"])
        # live_audio is the mode negotiated with the helper; it only changes on reconnect.
        self.realtime_stt_model, self.realtime_stt_streaming, self.live_audio = (
            cfg.realtime_stt_model, cfg.realtime_stt_streaming, realtime_stt_streaming_enabled(cfg))
        await self.send(Start(session_id=self.id, live_audio=self.live_audio))
        await self.hud("idle", "Connected")

    async def stop(self, reason, online):
        self.stopped, self.caption, self.active_overlay = True, "", None
        self.interrupt("aborted", reason)
        await self.audio_stream.close()
        if online:
            with suppress(*SOCKET_ERRORS):
                await self.send(Overlay(session_id=self.id, action="clear"))
                await self.send(Stop(session_id=self.id, reason=reason))
                await self.hud("disconnected", reason, caption="")

    async def set_overlay(self, *, text, x=None, y=None, color="white", size="md", theme="dark"):
        if self.stopped:
            return
        self.active_overlay = {"text": text, "x": x, "y": y, "color": color, "size": size, "theme": theme}
        await self.send(Overlay(session_id=self.id, action="set", **self.active_overlay))

    async def clear_overlay(self):
        self.active_overlay = None
        if not self.stopped:
            await self.send(Overlay(session_id=self.id, action="clear"))

    async def set_caption(self, caption: str):
        cleaned = caption.strip()
        if cleaned == self.caption:
            return
        await self.hud(self.status, self.text, caption=cleaned)

    async def hud(self, status, text, target=None, caption=None):
        if self.stopped and status != "disconnected":
            return
        if caption is not None:
            self.caption = caption
        self.status, self.text = status, text
        wire_status = ("idle" if status == "needs_input"
                       and "drive_needs_input" not in self.device.get("capabilities", ()) else status)
        await self.send(Hud(status=wire_status, text=text, session_id=self.id, target=target,
                            owner_label=self.owner.owner_label, line_name=self.line_name,
                            messages=self.recent_messages(), caption=self.caption))
        self.hub.changed(self.device["owner_id"])

    def frame(self, meta, data):
        if self.latest is None or meta.seq > self.latest[0].seq:
            self.latest = meta, data
            self.changed.set()

    async def frame_for_turn(self, turn, timeout=0.20):
        if self.latest is None:
            await asyncio.wait_for(self.changed.wait(), 2)
        elif turn:
            # A stationary desktop may produce no new frame.
            with suppress(TimeoutError):
                await asyncio.wait_for(self.changed.wait(), timeout)
        self.changed.clear()
        return self.latest

    async def audio_chunk(self, meta, data):
        await self.audio_stream.ingest(meta, data)

    def breadcrumbs(self):
        now = time.monotonic()
        return [{**point, "age_s": round(now - when, 3)} for when, point in self.clicks]

    async def user_input(self, event):
        record_input(self, event)
        # An agent that is only waiting between turns keeps its grant (Double Escape still stops it).
        if event.kind != "move" and agent_active(self):
            await self.pause()

    @property
    def busy(self):
        return self.task is not None and not self.task.done()

    def interrupt(self, status, message):
        if self.busy:
            self.result.ok = False
            self.result.status, self.result.summary = status, message
            self.result.paused_by_user = status == "paused"
            self.result.user_clicks = self.breadcrumbs()
            # A hard stop delegates all remaining key releases to drive_stop.
            # A pause must leave the directive's finally block running.
            if self.stopped or not (self.releasing or self.task.cancelling()):
                self.task.cancel()

    async def pause(self):
        # A paused HUD is transient. Transfer authority before yielding, keeping
        # the warm frame and human context even after the next directive finishes.
        hand_to_human(self)
        self.queued = None
        self.interrupt("paused", "Paused by user")
        # The same socket reader must remain free for release ACKs and Escape.
        await self.hud("paused", "Paused by user")

    async def submit_hud(self, **kwargs):
        # Allow one immediate human follow-up while a paused directive unwinds.
        if self.busy and self.result.paused_by_user and self.queued is None and self.audio_meta is None:
            self.queued = kwargs
            return
        try:
            self.submit(**kwargs)
        except HTTPException as exc:
            if not kwargs.get("hands_free"):
                await self.hud(self.status, exc.detail)

    def submit(self, text=None, audio=None, timeout=240, mime="audio/wav", hands_free=False, goal=VOICE):
        if self.stopped or self.busy or self.held or self.audio_meta is not None:
            raise HTTPException(409, f"Desktop busy with {self.owner.owner_label}")
        self.queued = None
        self.result = Result()
        self.task = asyncio.create_task(
            execute(self, text, audio, timeout, self.result, mime, hands_free, goal))
        self.task.add_done_callback(self._finished)
        return self.task, self.result

    def _finished(self, task):
        error = not task.cancelled() and task.exception()
        if self.stopped or task is not self.task:
            return
        if error or self.held:
            # Fail closed if cleanup or the HUD failed. The helper also releases on stop.
            self.hub.drop(self)
        elif self.queued is not None and self.audio_meta is None:
            self.submit(**self.queued)

    async def _watch_disconnect(self, task, receive):
        # The upload has been consumed. ASGI now blocks until the client leaves.
        while (await receive())["type"] != "http.disconnect":
            pass
        if self.task is task and self.busy and not self.stopped and not self.result.paused_by_user:
            self.interrupt("aborted", "Request cancelled")
            return True
        return False

    async def run(self, *, receive=None, **kwargs):
        task, result = self.submit(**kwargs)
        watcher = asyncio.create_task(self._watch_disconnect(task, receive)) if receive else None
        try:
            await asyncio.shield(task)
        except SOCKET_ERRORS:
            result.ok, result.status, result.summary = False, "error", "Lost desktop connection"
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                if self.task is task:
                    self.interrupt("aborted", "Request cancelled")
                raise
        finally:
            if watcher:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)
        if (watcher and not watcher.cancelled() and watcher.result() and self.task is task
                and not result.paused_by_user and not self.held and self.audio_meta is None):
            await self.hud("idle", "Request cancelled")
        await final_screen(self, result, task, kwargs.get("goal"))
        return result

    def ack(self, message):
        future = self.pending.get(message.cmd_id)
        if future and not future.done():
            # Mark the boundary in receive order. A frame may arrive immediately
            # after the ACK, before the command coroutine gets scheduled again.
            if message.ok:
                self.changed.clear()
                self.ack_seq = self.latest[0].seq if self.latest is not None else -1
            future.set_result(message.ok)

    async def command(self, verb, args):
        if verb in RT_VERBS and not self.realtime_input:
            for step_verb, step_args in fallback_steps(self.held, verb, args):
                await self._checked_dispatch(step_verb, step_args)
        elif verb == "type" and len(args["text"]) > MAX_TYPE_CHUNK:
            text = args["text"]
            for start in range(0, len(text), MAX_TYPE_CHUNK):
                await self._checked_dispatch(verb, {"text": text[start:start + MAX_TYPE_CHUNK]})
        else:
            await self._checked_dispatch(verb, args)

    async def _checked_dispatch(self, verb, args):
        if not self.hub.connected(self.device) or not self.owner.valid(self.db):
            self.hub.drop(self)
            raise asyncio.CancelledError
        if self.stopped or self.task.cancelling():
            raise asyncio.CancelledError
        await self._dispatch(verb, args)

    async def _dispatch(self, verb, args):
        cmd_id, keys = uuid4().hex, rt_keys(verb, args)
        future = self.pending[cmd_id] = asyncio.get_running_loop().create_future()
        if verb == "hold":
            self.held.add(args["key"])
        elif keys is not None:
            self.held |= keys  # fail closed until the helper ACKs the new key set
        try:
            # Only a frame newer than this one can show what the command did, even before its ACK.
            self.dispatch_seq = self.latest[0].seq if self.latest is not None else -1
            if verb in RT_VERBS:
                await self._send_raw(rt_wire(self.id, cmd_id, verb, args))
            else:
                await self.send(Command(session_id=self.id, cmd_id=cmd_id, verb=verb, args=args))
            if not await asyncio.wait_for(future, 8):
                raise ValueError("helper rejected command")
            if verb == "release":
                self.held.discard(args["key"])
            elif keys is not None:
                self.held = keys
        finally:
            self.pending.pop(cmd_id, None)

    async def release_keys(self):
        if not self.held or self.stopped:
            return
        self.releasing = True
        try:
            async with asyncio.timeout(3):
                for key in tuple(self.held):
                    # _dispatch removes a key only on a matching positive ACK.
                    await self._dispatch("release", {"key": key})
        except ValueError as exc:
            raise RuntimeError("Helper could not release held keys") from exc
        finally:
            self.releasing = False
