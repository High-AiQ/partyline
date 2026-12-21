"""Bridge between a DriveSession's binary audio packets and batch or Realtime STT."""

import asyncio
from collections import deque
from contextlib import suppress

import httpx
from fastapi import WebSocketDisconnect

from .desktop_drive_decisions import evaluate_addressed
from .desktop_drive_local_realtime import LocalRealtimeSupervisor
from .desktop_drive_loop import Result
from .desktop_drive_realtime_stt import RealtimeSTTError, RealtimeTranscriptionStream
from .desktop_drive_settings import DriveSettings, realtime_stt_configured
from .desktop_drive_stt import as_wav, transcribe
from .transcriber import DEFAULT_MAX_BYTES

_SOCKET_ERRORS = (OSError, RuntimeError, WebSocketDisconnect, TimeoutError)
MAX_PENDING_CHUNKS = 64


def create_realtime_stream(settings: DriveSettings, **callbacks):
    return RealtimeTranscriptionStream(settings, **callbacks)


async def _cancel_task(task: asyncio.Task | None) -> None:
    if task is not None and task is not asyncio.current_task() and not task.done():
        task.cancel()
        with suppress(Exception, asyncio.CancelledError):
            await task


class SessionAudioBridge:
    """Manages batch, ordered live streaming audio, and serialized Hands-Free gating."""

    def __init__(self, session):
        self.session = session
        self.stream = self.lease_key = self.start_task = None
        self._send_queue = deque(maxlen=MAX_PENDING_CHUNKS)
        self._send_event = asyncio.Event()
        self._gen = self._hf_gen = 0
        self._hf_audio, self._hf_meta = bytearray(), None
        self._hf_queue: deque[tuple[str | None, bytes | None]] = deque(maxlen=16)
        self._hf_worker: asyncio.Task | None = None

    async def ingest(self, meta, data: bytes) -> None:
        if meta.stream:
            await self.handle_chunk(meta, data)
            return
        if meta.hands_free:
            await self._ingest_hands_free_batch(meta, data)
            return
        session = self.session
        if meta.cancel:
            if session.audio_meta is not None:
                session.audio.clear()
                session.audio_meta = None
                await session.hud("idle", "Voice instruction cancelled")
            return
        if session.audio_meta is None:
            session.audio_meta = meta
            if session.busy:
                await session.pause()
            await session.hud("listening", "Listening")
        if (session.audio_meta.model_dump(exclude={"final"}) != meta.model_dump(exclude={"final"})
                or len(session.audio) + len(data) > DEFAULT_MAX_BYTES):
            raise ValueError("invalid audio stream")
        session.audio.extend(data)
        if meta.final:
            audio = as_wav(bytes(session.audio), meta) if session.audio else None
            session.audio.clear()
            session.audio_meta = None
            await (session.submit_hud(audio=audio, hands_free=False)
                   if audio else session.hud("idle", "No audio"))

    async def _ingest_hands_free_batch(self, meta, data: bytes) -> None:
        session = self.session
        if meta.cancel:
            had_partial = self._hf_meta is not None
            self._hf_audio, self._hf_meta = bytearray(), None
            if meta.stop_listening or not had_partial:
                await self._cancel_undecided_hands_free()
            if not session.busy and session.status == "listening":
                await session.hud("idle", "Listening stopped" if meta.stop_listening else "Connected")
            return
        if self._hf_meta is None:
            self._hf_meta = meta
            if not session.busy:
                await session.hud("listening", "Listening")
        if (self._hf_meta.model_dump(exclude={"final"}) != meta.model_dump(exclude={"final"})
                or len(self._hf_audio) + len(data) > DEFAULT_MAX_BYTES):
            raise ValueError("invalid audio stream")
        self._hf_audio.extend(data)
        if meta.final:
            audio = as_wav(bytes(self._hf_audio), meta) if self._hf_audio else None
            self._hf_audio, self._hf_meta = bytearray(), None
            if audio:
                self._enqueue_hands_free(audio=audio)
            elif not session.busy and session.status == "listening":
                await session.hud("idle", "Connected")

    def _enqueue_hands_free(self, *, text: str | None = None, audio: bytes | None = None) -> None:
        self._hf_queue.append((text, audio))
        if self._hf_worker is None or self._hf_worker.done():
            self._hf_worker = asyncio.create_task(self._drain_hands_free(self._hf_gen))

    async def _cancel_undecided_hands_free(self) -> None:
        self._hf_gen += 1
        self._hf_audio, self._hf_meta = bytearray(), None
        self._hf_queue.clear()
        worker, self._hf_worker = self._hf_worker, None
        await _cancel_task(worker)

    async def _drain_hands_free(self, gen: int) -> None:
        try:
            while self._hf_queue and not self.session.stopped and gen == self._hf_gen:
                await self._process_hands_free_item(gen, *self._hf_queue.popleft())
        finally:
            if self._hf_worker is asyncio.current_task():
                self._hf_worker = None

    async def _process_hands_free_item(self, gen: int, text: str | None, audio: bytes | None) -> None:
        session = self.session
        try:
            settings = DriveSettings.load(session.db, session.device["owner_id"])
            if audio is not None:
                text = await transcribe(session.db, audio, mime="audio/wav", on_usage=session.record_usage)
            if session.stopped or gen != self._hf_gen:
                return
            if not text or not text.strip() or len(text) > 4096:
                return await self._record_ignored()
            jpeg = session.latest[1] if session.latest is not None else b""
            async with httpx.AsyncClient(timeout=15) as client:
                addressed = await evaluate_addressed(
                    client, settings, transcript=text, instruction_context=session.conversation_history(),
                    awaiting_input=session.awaiting_input, jpeg=jpeg, on_usage=session.record_usage,
                )
            if session.stopped or gen != self._hf_gen:
                return
            if not addressed:
                return await self._record_ignored()
            if session.busy:
                prev_task = session.task
                await session.pause()
                if prev_task is not None and not prev_task.done():
                    with suppress(BaseException):
                        await asyncio.shield(prev_task)
            if session.stopped or gen != self._hf_gen:
                return
            await session.submit_hud(text=text, hands_free=False)
            if session.task is not None and not session.task.done():
                with suppress(BaseException):
                    await asyncio.shield(session.task)
        except asyncio.CancelledError:
            raise
        except Exception:
            await self._record_ignored()

    async def _record_ignored(self) -> None:
        session = self.session
        if session.stopped or session.busy:
            return
        session.result = Result(ok=True, status="ignored", summary="", needs_input=session.awaiting_input)
        if session.caption or session.status == "listening":
            restore = "needs_input" if session.awaiting_input else "idle"
            text = session.text if session.text not in ("Listening", "Transcribing") else "Connected"
            with suppress(*_SOCKET_ERRORS):
                await session.hud(restore, text, caption="")

    async def wait_hands_free(self) -> None:
        if self._hf_worker is not None and not self._hf_worker.done():
            await asyncio.shield(self._hf_worker)

    async def handle_chunk(self, meta, data: bytes) -> None:
        if self.session.stopped:
            return
        if meta.cancel:
            await self.close(cancel_hands_free=True)
            await self.session.set_caption("")
            if not self.session.busy and self.session.status == "listening":
                await self.session.hud("idle", "Listening stopped", caption="")
            return
        self._send_queue.append((data, meta.sample_rate, meta.channels, meta.final))
        self._send_event.set()
        if self.start_task is None or self.start_task.done():
            settings = DriveSettings.load(self.session.db, self.session.device["owner_id"])
            self.session.realtime_stt_model = settings.realtime_stt_model
            if not realtime_stt_configured(settings):
                self._send_queue.clear()
                if not meta.final:
                    msg = "Live transcription is not configured. Check Settings → Desktop Drive."
                    await self.session.hud("idle", msg, caption="")
                return
            self._gen += 1
            self.start_task = asyncio.create_task(self._run_stream(self._gen, settings))

    def _stale(self, gen: int) -> bool:
        return self.session.stopped or gen != self._gen

    async def _cleanup_partial(self, stream, supervisor, lease_key) -> None:
        if stream is not None:
            with suppress(Exception):
                await asyncio.shield(stream.close())
        if isinstance(supervisor, LocalRealtimeSupervisor) and lease_key:
            with suppress(Exception):
                await asyncio.shield(supervisor.release(lease_key))

    async def _run_stream(self, gen: int, settings: DriveSettings) -> None:
        supervisor = getattr(self.session.hub, "realtime_supervisor", None)
        lease_key = stream = None
        try:
            if isinstance(supervisor, LocalRealtimeSupervisor):
                lease_key = await supervisor.acquire(
                    settings.realtime_stt_model, settings.realtime_stt_base_url,
                    on_status=lambda msg: self._safe_status(gen, msg),
                )
            if self._stale(gen):
                return await self._cleanup_partial(None, supervisor, lease_key)
            stream = create_realtime_stream(
                settings, on_usage=self.session.record_usage, on_partial=lambda t: self._on_partial(t, gen),
                on_final=lambda t: self._on_final(t, gen), on_error=lambda m: self._on_error(m, gen),
            )
            await stream.start()
            if self._stale(gen):
                return await self._cleanup_partial(stream, supervisor, lease_key)
            self.lease_key, self.stream = lease_key, stream
            lease_key = stream = None
            if (not self.session.busy and self.session.status == "listening"
                    and self.session.text == "Loading speech model…"):
                with suppress(*_SOCKET_ERRORS):
                    await self.session.hud("listening", "Listening")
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
            await self._cleanup_partial(stream, supervisor, lease_key)
            await self._release_active()
            self._send_queue.clear()
            if not self._stale(gen):
                msg = str(exc) if isinstance(exc, RealtimeSTTError) else "Live transcription connection lost."
                with suppress(*_SOCKET_ERRORS):
                    await self.session.hud("idle", msg, caption="")
        finally:
            if self.start_task is asyncio.current_task():
                self.start_task = None

    async def _release_active(self) -> None:
        stream, self.stream = self.stream, None
        lease_key, self.lease_key = self.lease_key, None
        await self._cleanup_partial(stream, getattr(self.session.hub, "realtime_supervisor", None), lease_key)

    async def _safe_status(self, gen: int, message: str) -> None:
        if not self._stale(gen) and not self.session.busy:
            with suppress(*_SOCKET_ERRORS):
                await self.session.hud("listening", message, caption="")

    async def _on_partial(self, text: str, gen: int | None = None) -> None:
        if not self._stale(self._gen if gen is None else gen):
            with suppress(*_SOCKET_ERRORS):
                await self.session.set_caption(text)

    async def _on_final(self, transcript: str, gen: int | None = None) -> None:
        active = self._gen if gen is None else gen
        if not self._stale(active):
            with suppress(*_SOCKET_ERRORS):
                await self.session.set_caption("")
                if not self._stale(active):
                    self._enqueue_hands_free(text=transcript)

    async def _on_error(self, message: str, gen: int | None = None) -> None:
        active = self._gen if gen is None else gen
        if not self._stale(active):
            await self.close(cancel_hands_free=False)
            if not self.session.stopped and self._gen == active + 1:
                with suppress(*_SOCKET_ERRORS):
                    await self.session.hud("idle", message, caption="")

    async def close(self, *, cancel_hands_free: bool = True) -> None:
        self._gen += 1
        self._send_queue.clear()
        self._send_event.set()
        task, self.start_task = self.start_task, None
        stream, self.stream, lease_key, self.lease_key = self.stream, None, self.lease_key, None
        if cancel_hands_free:
            await self._cancel_undecided_hands_free()
        await _cancel_task(task)
        await self._cleanup_partial(stream, getattr(self.session.hub, "realtime_supervisor", None), lease_key)
