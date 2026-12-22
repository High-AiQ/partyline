"""Bridge between a DriveSession's binary audio packets and batch or Realtime STT."""
import asyncio
import time
from collections import deque
from contextlib import suppress
import httpx
from fastapi import WebSocketDisconnect

from .desktop_drive_batch_stt import transcribe_drive_audio
from .desktop_drive_decisions import evaluate_addressed
from .desktop_drive_instant import (
    cancel_task, is_stop_command, live_steer, pause_and_settle, stop_driving, wait_shielded)
from .desktop_drive_live_session import live_callbacks, realtime_ready, stream_class
from .desktop_drive_local_realtime import LocalRealtimeSupervisor
from .desktop_drive_log import elapsed_ms, log_gate, session_tag, text_stats
from .desktop_drive_loop import Result
from .desktop_drive_realtime_stt import RealtimeSTTError
from .desktop_drive_settings import DriveSettings
from .desktop_drive_stt import as_wav
from .desktop_drive_voice_bridge import (
    confirmed_voice_stop, deliver_voice_to_agent, grant_current, interrupt_for_voice, is_agent_owned,
    queue_voice, reset_stale_stream, transcribe_for_agent, voice_stale)
from .transcriber import DEFAULT_MAX_BYTES
_SOCKET_ERRORS = (OSError, RuntimeError, WebSocketDisconnect, TimeoutError)
MAX_PENDING_CHUNKS = 64
def create_realtime_stream(settings: DriveSettings, **callbacks):
    return stream_class(settings)(settings, **callbacks)
def _take_wav(buf: bytearray, expected, meta, data: bytes) -> bytes | None:
    if (expected.model_dump(exclude={"final"}) != meta.model_dump(exclude={"final"})
            or len(buf) + len(data) > DEFAULT_MAX_BYTES):
        raise ValueError("invalid audio stream")
    buf.extend(data)
    if meta.final:
        audio = as_wav(bytes(buf), meta) if buf else None
        buf.clear()
        return audio
    return None
class SessionAudioBridge:
    def __init__(self, session):
        self.session, self.stream, self.lease_key, self.start_task = session, None, None, None
        self._send_queue, self._send_event = deque(maxlen=MAX_PENDING_CHUNKS), asyncio.Event()
        self._gen, self._hf_gen, self._hf_audio, self._hf_meta = 0, 0, bytearray(), None
        self._hf_worker, self._hf_retired = None, set()
    def _log(self, event: str, **kw) -> None:
        log_gate(event=event, session=session_tag(self.session.id), **kw)
    async def ingest(self, meta, data: bytes) -> None:
        if meta.stream:
            return await self.handle_chunk(meta, data)
        if meta.hands_free:
            return await self._ingest_hands_free_batch(meta, data)
        session = self.session
        if meta.cancel:
            if session.audio_meta is not None:
                session.audio.clear()
                session.audio_meta = None
                await session.hud("idle", "Voice instruction cancelled")
            return
        if session.audio_meta is None:
            session.audio_meta = meta
            self._ptt_owner = session.owner if is_agent_owned(session) else None
            if session.busy:
                if is_agent_owned(session):
                    queue_voice(session, lambda: interrupt_for_voice(session))
                else:
                    await session.pause()
            await session.hud("listening", "Listening")
        audio = _take_wav(session.audio, session.audio_meta, meta, data)
        if meta.final:
            session.audio_meta = None
            owner, self._ptt_owner = self._ptt_owner, None
            if owner and not grant_current(session, owner):
                return
            if audio and owner:
                queue_voice(session, lambda: transcribe_for_agent(session, audio))
            else:
                await (session.submit_hud(audio=audio, hands_free=False) if audio else
                       session.hud("idle", "No audio"))
    async def _ingest_hands_free_batch(self, meta, data: bytes) -> None:
        session = self.session
        if meta.cancel:
            had_partial, self._hf_audio, self._hf_meta = self._hf_meta is not None, bytearray(), None
            if meta.stop_listening or not had_partial:
                await self._cancel_undecided_hands_free()
            if not session.busy and session.status == "listening":
                await session.hud("idle", "Listening stopped" if meta.stop_listening else "Connected")
            return
        if self._hf_meta is None:
            self._hf_meta, self._hf_owner = meta, getattr(session, "owner", None)
            if not session.busy:
                await session.hud("listening", "Listening")
        audio = _take_wav(self._hf_audio, self._hf_meta, meta, data)
        if meta.final:
            self._hf_meta = None
            if audio:
                self._enqueue_hands_free(audio=audio, owner=self._hf_owner)
            elif not session.busy and session.status == "listening":
                await session.hud("idle", "Connected")
    def _enqueue_hands_free(self, *, text: str | None = None, audio: bytes | None = None, owner=None) -> None:
        if not self.session.stopped:
            self._hf_gen += 1
            if (prev := self._hf_worker) is not None and not prev.done():
                self._hf_retired.add(prev)
                prev.add_done_callback(self._hf_retired.discard)
                prev.cancel()
            self._hf_worker = asyncio.create_task(self._process_hands_free_item(
                self._hf_gen, text, audio, owner or getattr(self.session, "owner", None)))
    async def _cancel_undecided_hands_free(self) -> None:
        self._hf_gen += 1
        self._hf_audio, self._hf_meta = bytearray(), None
        tasks, self._hf_worker = [t for t in (self._hf_worker, *self._hf_retired) if t], None
        self._hf_retired.clear()
        for task in tasks:
            await cancel_task(task)
    async def _process_hands_free_item(
            self, gen: int, text: str | None, audio: bytes | None, owner=None) -> None:
        session, started = self.session, time.monotonic()
        owner = owner or getattr(session, "owner", None)
        try:
            settings = DriveSettings.load(session.db, session.device["owner_id"])
            if audio is not None:
                text = await transcribe_drive_audio(session, settings, audio, mime="audio/wav")
            if session.stopped or gen != self._hf_gen or voice_stale(session, owner):
                return
            if not (text and text.strip()) or len(text) > 4096:
                self._log("hands_free_drop", reason="too_long" if text and len(text) > 4096 else "empty",
                          chars=len(text or ""))
                return await self._record_ignored(gen)
            stats = dict(chars=(n := text_stats(text))[0], words=n[1], awaiting_input=session.awaiting_input)
            if is_stop_command(text) and (session.busy or session.held):  # No is_for_me or planner.
                self._log("hands_free", **stats, addressed=True, barge_in=True, ms=elapsed_ms(started))
                owned = is_agent_owned(session)
                if owned:
                    return await asyncio.shield(confirmed_voice_stop(session, text, owner))
                await stop_driving(session)
                if (not session.stopped and gen == self._hf_gen
                      and not voice_stale(session, owner)):
                    await self._safe_hud("idle", "Stopped", caption="")
                return
            jpeg = session.latest[1] if session.latest is not None else b""
            async with httpx.AsyncClient(timeout=15) as client:  # Steering is gated like any other speech.
                addressed = await evaluate_addressed(
                    client, settings, transcript=text, instruction_context=session.conversation_history(),
                    awaiting_input=session.awaiting_input, jpeg=jpeg, on_usage=session.record_usage,
                    busy=session.busy)
            if session.stopped or gen != self._hf_gen or voice_stale(session, owner):
                return
            steer = live_steer(session)  # Read after the decision: the run may have ended meanwhile.
            self._log("hands_free", **stats, addressed=bool(addressed),
                      barge_in=bool(addressed and session.busy and not steer), ms=elapsed_ms(started))
            if not addressed:
                return await self._record_ignored(gen)
            if steer:  # Live steering: redirect the running loop without pausing or tearing it down.
                return await steer(text)
            owned = is_agent_owned(session)
            if session.busy:
                await (interrupt_for_voice(session) if owned else pause_and_settle(session))
            if not session.stopped and gen == self._hf_gen and not voice_stale(session, owner):
                await (deliver_voice_to_agent(session, text) if owned else
                       session.submit_hud(text=text, hands_free=False))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._log("hands_free_error", ms=elapsed_ms(started), exc=exc)
            if not voice_stale(session, owner):
                await self._record_ignored(gen)
        finally:
            if self._hf_worker is asyncio.current_task():
                self._hf_worker = None
    async def _safe_hud(self, status: str, text: str, caption: str | None = None) -> None:
        with suppress(*_SOCKET_ERRORS):
            await self.session.hud(status, text, caption=caption)
    async def _idle_error(self, message: str) -> None:
        if not self.session.busy:  # An idle HUD would tell the helper to drop the running action.
            await self._safe_hud("idle", message, caption="")
    async def _record_ignored(self, gen: int) -> None:
        if not (s := self.session).stopped and not s.busy and gen == self._hf_gen:
            s.result = Result(ok=True, status="ignored", summary="", needs_input=s.awaiting_input)
            if s.caption or s.status == "listening":
                text = s.text if s.text not in ("Listening", "Transcribing") else "Connected"
                await self._safe_hud("needs_input" if s.awaiting_input else "idle", text, caption="")
    async def wait_hands_free(self) -> None:
        while (worker := self._hf_worker) is not None and not worker.done():
            await wait_shielded(worker)
    async def handle_chunk(self, meta, data: bytes) -> None:
        if self.session.stopped:
            return
        if meta.cancel:
            await self.close(cancel_hands_free=True)
            await self.session.set_caption("")
            if not self.session.busy and self.session.status == "listening":
                await self.session.hud("idle", "Listening stopped", caption="")
            return
        if reset_stale_stream(self):
            return
        self._send_queue.append((data, meta.sample_rate, meta.channels, meta.final))
        self._send_event.set()
        if self.start_task is None or self.start_task.done():
            settings = DriveSettings.load(self.session.db, self.session.device["owner_id"])
            self.session.realtime_stt_model = settings.realtime_stt_model
            if not realtime_ready(settings):
                self._send_queue.clear()
                if not meta.final:
                    await self._idle_error(
                        "Live transcription is not configured. Check Settings → Desktop Drive.")
                return
            self._gen += 1
            self._stream_owner = getattr(self.session, "owner", None)
            self.start_task = asyncio.create_task(self._run_stream(self._gen, settings))
    def _stale(self, gen: int) -> bool:
        return (self.session.stopped or gen != self._gen or
                voice_stale(self.session, getattr(self, "_stream_owner", None)))
    async def _cleanup_partial(self, stream, supervisor, lease_key) -> None:
        for fn in ([stream.close] if stream else []) + (
                [lambda: supervisor.release(lease_key)]
                if isinstance(supervisor, LocalRealtimeSupervisor) and lease_key else []):
            with suppress(Exception):
                await asyncio.shield(fn())
    async def _run_stream(self, gen: int, settings: DriveSettings) -> None:
        supervisor, lease_key, stream = getattr(self.session.hub, "realtime_supervisor", None), None, None
        try:
            if isinstance(supervisor, LocalRealtimeSupervisor):
                lease_key = await supervisor.acquire(
                    settings.realtime_stt_model, settings.realtime_stt_base_url,
                    on_status=lambda msg: self._safe_status(gen, msg))
            if self._stale(gen):
                return await self._cleanup_partial(None, supervisor, lease_key)
            stream = create_realtime_stream(settings, **{
                "on_usage": self.session.record_usage, "on_partial": lambda t: self._on_partial(t, gen),
                "on_final": lambda t: self._on_final(t, gen), "on_error": lambda m: self._on_error(m, gen),
                **live_callbacks(self, settings, gen)})
            await stream.start()
            if self._stale(gen):
                return await self._cleanup_partial(stream, supervisor, lease_key)
            self.lease_key, self.stream, lease_key, stream = lease_key, stream, None, None
            self._log("stream_start", model=settings.realtime_stt_model)
            s = self.session
            if not s.busy and s.status == "listening" and s.text == "Loading speech model…":
                await self._safe_hud("listening", "Listening")
            while not self._stale(gen) and self.stream is not None and not self.stream.closed:
                while self._send_queue and not self._stale(gen) and self.stream is not None:
                    data, rate, channels, final = self._send_queue.popleft()
                    had_audio = self.stream.has_pending_audio
                    await self.stream.send_audio(data, rate, channels, final=final)
                    if final and not data and not had_audio:
                        return await self._release_active()
                if self._stale(gen) or self.stream is None or self.stream.closed:
                    break
                self._send_event.clear()
                if not self._send_queue:
                    await self._send_event.wait()
        except asyncio.CancelledError:
            await self._cleanup_partial(stream, supervisor, lease_key)
            raise
        except Exception as exc:
            self._log("stream_fail", model=settings.realtime_stt_model, exc=exc)
            await self._cleanup_partial(stream, supervisor, lease_key)
            await self._release_active()
            self._send_queue.clear()
            if not self._stale(gen):
                msg = str(exc) if isinstance(exc, RealtimeSTTError) else "Live transcription connection lost."
                await self._idle_error(msg)
        finally:
            if self.start_task is asyncio.current_task():
                self.start_task = None
    async def _release_active(self) -> None:
        stream, self.stream, lease_key, self.lease_key = self.stream, None, self.lease_key, None
        await self._cleanup_partial(stream, getattr(self.session.hub, "realtime_supervisor", None), lease_key)
    async def _safe_status(self, gen: int, message: str) -> None:
        if not self._stale(gen) and not self.session.busy:
            await self._safe_hud("listening", message, caption="")
    async def _on_partial(self, text: str, gen: int | None = None) -> None:
        if not self._stale(self._gen if gen is None else gen):
            with suppress(*_SOCKET_ERRORS):
                await self.session.set_caption(text)
    async def _on_final(self, transcript: str, gen: int | None = None) -> None:
        if not self._stale(active := (self._gen if gen is None else gen)):
            self._log("on_final", chars=text_stats(transcript)[0], words=text_stats(transcript)[1])
            owner = getattr(self, "_stream_owner", getattr(self.session, "owner", None))
            with suppress(*_SOCKET_ERRORS):
                await self.session.set_caption("")
                if not self._stale(active):
                    self._enqueue_hands_free(text=transcript, owner=owner)
    async def _on_error(self, message: str, gen: int | None = None) -> None:
        if not self._stale(active := (self._gen if gen is None else gen)):
            self._log("stream_error", reason="realtime_error", error_type="RealtimeError")
            await self.close(cancel_hands_free=False)
            if not self.session.stopped and self._gen == active + 1:
                await self._idle_error(message)
    async def close(self, *, cancel_hands_free: bool = True) -> None:
        self._gen += 1
        self._send_queue.clear()
        self._send_event.set()
        task, self.start_task = self.start_task, None
        if cancel_hands_free:
            if self.session.stopped:
                for voice_task in tuple(getattr(self, "_voice_tasks", ())):
                    await cancel_task(voice_task)
            await self._cancel_undecided_hands_free()
        await cancel_task(task)
        await self._release_active()
