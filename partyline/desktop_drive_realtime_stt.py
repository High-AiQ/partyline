"""Live streaming Realtime WebSocket transcription for OpenAI and OpenAI-compatible servers."""

import asyncio
import base64
import json
from collections import deque
from contextlib import suppress

import websockets

from .desktop_drive_log import log_stt, text_stats
from .desktop_drive_realtime_vad import (
    COMPATIBLE_SAMPLE_RATE, DEFAULT_MAX_IDLE_AUDIO_S, DEFAULT_SILENCE_RMS, DEFAULT_SILENCE_S,
    DEFAULT_TRANSCRIPT_IDLE_S, DELTA_EVENTS, DONE_EVENTS, OPENAI_REALTIME_URL, OPENAI_SAMPLE_RATE,
    AdaptiveEndpoint, event_has_turn_detection, openai_session_update)
from .desktop_drive_settings import DEFAULT_LOCAL_NEMOTRON_URL, DriveSettings, key_for
from .desktop_drive_stt import RealtimeSTTError, pcm16_mono, pcm16_rms, realtime_ws_url, resample_pcm16
from .desktop_drive_usage_capture import SpeechMeter

__all__ = (
    "AdaptiveEndpoint", "COMPATIBLE_SAMPLE_RATE", "DEFAULT_MAX_IDLE_AUDIO_S", "DEFAULT_SILENCE_RMS",
    "DEFAULT_SILENCE_S", "DEFAULT_TRANSCRIPT_IDLE_S", "OPENAI_REALTIME_URL", "OPENAI_SAMPLE_RATE",
    "RealtimeSTTError", "RealtimeTranscriptionStream", "pcm16_mono", "pcm16_rms", "realtime_ws_url",
    "resample_pcm16")


class RealtimeTranscriptionStream:
    """Bidirectional WebSocket client for OpenAI and OpenAI-compatible Realtime STT."""

    def __init__(self, settings: DriveSettings, *, on_partial, on_final, on_error=None, on_usage=None,
                 silence_duration_s: float = DEFAULT_SILENCE_S, silence_rms: float = DEFAULT_SILENCE_RMS,
                 transcript_idle_s: float = DEFAULT_TRANSCRIPT_IDLE_S,
                 max_idle_audio_s: float = DEFAULT_MAX_IDLE_AUDIO_S,
                 handshake_timeout: float = 10.0, openai_url: str = OPENAI_REALTIME_URL, call_later=None):
        self.meter = SpeechMeter(settings.realtime_stt_model, on_usage)
        self.settings, self.on_partial, self.on_final = settings, on_partial, on_final
        self.on_error, self.silence_duration_s = on_error, silence_duration_s
        self.transcript_idle_s, self.handshake_timeout = transcript_idle_s, handshake_timeout
        self.openai_url, self._call_later = openai_url, call_later
        self.provider, _, self.model = settings.realtime_stt_model.partition(":")
        self.target_rate = OPENAI_SAMPLE_RATE if self.provider == "openai" else COMPATIBLE_SAMPLE_RATE
        self.vad = AdaptiveEndpoint(
            silence_duration_s=silence_duration_s, base_rms=silence_rms, max_idle_audio_s=max_idle_audio_s)
        self.ws = self.recv_task = self.commit_task = self.silence_timer = self.transcript_idle_timer = None
        self.closed = self._has_audio = self._generation_open = self._server_turn_detection = False
        self._awaiting_done = self._flushing = self._deferred_final = False
        self.partial, self._tail, self._deferred_pcm = "", None, deque(maxlen=64)
        self._send_lock = asyncio.Lock()

    def _endpoint(self) -> tuple[str, dict[str, str]]:
        if self.provider == "openai":
            if (key := key_for("openai")):
                return self.openai_url, {"Authorization": f"Bearer {key}"}
            raise RealtimeSTTError(
                "Missing API key for openai on the server. Check Settings → Desktop Drive.")
        if self.provider == "openai-compatible":
            return realtime_ws_url(self.settings.realtime_stt_base_url or DEFAULT_LOCAL_NEMOTRON_URL), {}
        raise RealtimeSTTError("Unsupported live transcription provider. Check Settings → Desktop Drive.")

    async def start(self) -> None:
        uri, headers = self._endpoint()
        try:
            self.ws = await websockets.connect(uri, additional_headers=headers or None,
                                               open_timeout=self.handshake_timeout, close_timeout=5)
            if self.provider == "openai":
                await self._send_json(openai_session_update(self.model))
            else:
                await self._await_session_created()
                await self._send_json({"type": "session.update", "model": self.model})
                await self._send_json({"type": "input_audio_buffer.commit"})
                self._generation_open = True
        except Exception as exc:
            self._log("fail", reason="connect", exc=exc)
            await self.close()
            raise exc if isinstance(exc, RealtimeSTTError) else RealtimeSTTError(
                "Could not connect to the live transcription server.") from exc
        self._log("connect")
        self.recv_task = asyncio.create_task(self._recv_loop())

    def _log(self, event: str, **kw) -> None:
        log_stt(event=event, provider=self.provider, model=self.model, **kw)

    async def send_audio(self, data: bytes, sample_rate: int, channels: int, *, final: bool = False) -> None:
        if self.closed or self.ws is None:
            return
        defer = self.provider != "openai" and (self._awaiting_done or self._flushing)
        if data:
            pcm, self._tail = resample_pcm16(data, sample_rate, self.target_rate, channels, self._tail)
            if pcm:
                if defer:
                    self._deferred_pcm.append(pcm)
                    self._deferred_final = self._deferred_final or final
                    return
                await self._append_pcm(pcm)
        if final and defer:
            self._deferred_final = True
        elif final:
            await self.commit()

    def _track_silence(self, pcm: bytes) -> None:
        has_text = bool(self.partial.strip())
        action = self.vad.feed(pcm16_rms(pcm), len(pcm) / (2 * self.target_rate), has_transcript=has_text)
        can_reset = action == "reset" and not has_text and not self.vad.has_speech and not self._awaiting_done
        if can_reset or (action == "commit" and not self._server_turn_detection):
            self.vad.arm_commit(action)
            if not self.closed and self._has_audio and (self.commit_task is None or self.commit_task.done()):
                self.commit_task = asyncio.create_task(self._commit_safe())
        elif not self._server_turn_detection and self.vad.has_speech:
            self._arm_timer("silence_timer", max(0.01, self.silence_duration_s - self.vad.silent_s))
        else:
            self._cancel_timers("silence_timer")

    async def cancel(self) -> None:
        self._cancel_timers()
        self.partial, self._tail = "", None
        self._has_audio = self._awaiting_done = self._deferred_final = False
        self.meter.clear_discard()
        self.vad.reset_utterance()
        self._deferred_pcm.clear()
        if self.provider == "openai" and not self.closed:
            with suppress(Exception):
                await self._send_json({"type": "input_audio_buffer.clear"})
        await self.on_partial("")

    async def _await_session_created(self) -> None:
        async with asyncio.timeout(self.handshake_timeout):
            while True:
                if isinstance(raw := await self.ws.recv(), str):
                    if (kind := json.loads(raw).get("type")) == "session.created":
                        return
                    if kind == "error":
                        raise RealtimeSTTError("Live transcription server rejected the session.")

    async def _send_json(self, payload: dict) -> None:
        if self.ws is not None and not self.closed:
            await self.ws.send(json.dumps(payload))

    def _cancel_timers(self, *names: str) -> None:
        for name in names or ("silence_timer", "transcript_idle_timer"):
            if (timer := getattr(self, name)) is not None:
                timer.cancel()
                setattr(self, name, None)

    def _arm_timer(self, attr: str, delay: float) -> None:
        self._cancel_timers(attr)
        if not self.closed and self.provider != "openai":
            sched = self._call_later or asyncio.get_running_loop().call_later
            setattr(self, attr, sched(max(0.0, delay), lambda: self._on_timer(attr)))

    def _on_timer(self, attr: str) -> None:
        setattr(self, attr, None)
        is_idle = attr == "transcript_idle_timer"
        if not self.closed and self._has_audio and not (is_idle and not self.partial.strip()):
            self.vad.arm_commit("idle" if is_idle else "silence")
            if not self.closed and self._has_audio and (self.commit_task is None or self.commit_task.done()):
                self.commit_task = asyncio.create_task(self._commit_safe())

    async def _commit_safe(self) -> None:
        try:
            await self.commit(_from_timer=True)
        except Exception as exc:
            await self._fail("Live transcription connection interrupted.", reason="commit", exc=exc)

    has_pending_audio = property(lambda self: self._has_audio)

    def _arm_idle(self) -> None:
        if self.partial.strip() and not self._awaiting_done and self.transcript_idle_s > 0:
            s = self.transcript_idle_s
            self._arm_timer("transcript_idle_timer", max(3.5, s * 2.5) if self._server_turn_detection else s)

    async def commit(self, *, _from_timer: bool = False) -> None:
        async with self._send_lock:
            reason = self.vad.consume_commit(
                has_transcript=bool(self.partial.strip()), allow_acoustic=not self._server_turn_detection)
            if (_from_timer and not reason) or not self._has_audio or self.closed or self._awaiting_done:
                return self._cancel_timers() if not (_from_timer and not reason) else None
            self._cancel_timers()
            self._has_audio = False
            self.vad.reset_utterance()
            dead_air = _from_timer and reason == "reset" and self.provider != "openai"
            self._log("commit", reason=reason or ("flush" if self._flushing else "final"),
                      dead_air=dead_air, audio_s=round(self.meter.seconds, 3))
            self.meter.discard() if dead_air else self.meter.commit()
            payload: dict = {"type": "input_audio_buffer.commit"}
            if self.provider != "openai":
                self._generation_open, self._awaiting_done, payload["final"] = False, True, True
            await self._send_json(payload)

    async def _append_pcm(self, pcm: bytes) -> None:
        async with self._send_lock:
            if self.closed:
                return
            if self.provider != "openai" and self._awaiting_done:
                return self._deferred_pcm.append(pcm)
            if self.provider != "openai" and not self._generation_open:
                await self._send_json({"type": "input_audio_buffer.commit"})
                self._generation_open = True
            await self._send_json({"type": "input_audio_buffer.append",
                                   "audio": base64.b64encode(pcm).decode("ascii")})
            self._has_audio = True
            self.meter.seconds += len(pcm) / (2 * self.target_rate)
            if self.provider != "openai" and not self._awaiting_done:
                self._track_silence(pcm)

    async def _recv_loop(self) -> None:
        try:
            async for raw in self.ws:
                if not self.closed and isinstance(raw, str):
                    try:
                        event = json.loads(raw)
                    except ValueError:
                        continue
                    await self._handle_event(event)
                if self.closed:
                    return
            await self._fail("Live transcription connection closed.", reason="eof")
        except Exception as exc:
            await self._fail("Live transcription connection lost.", reason="recv", exc=exc)

    async def _handle_event(self, event: dict) -> None:
        kind = event.get("type")
        if kind in DONE_EVENTS:
            text = event.get("transcript") if isinstance(event.get("transcript"), str) else event.get("text")
            final_text = (text if isinstance(text, str) and text.strip() else self.partial).strip()
            proactive = self.provider != "openai" and not self._awaiting_done
            if proactive:
                self._awaiting_done = True
                async with self._send_lock:
                    if self.closed:
                        return
                    if self._has_audio:
                        self.meter.commit() if final_text else self.meter.discard()
                    self._has_audio = self._generation_open = False
            self._cancel_timers()
            self.vad.reset_utterance()
            self.meter.event(event, True, has_text=bool(final_text))
            self._log("done", chars=(st := text_stats(final_text))[0], words=st[1], proactive=proactive)
            self.partial = ""
            await self.on_partial("")
            if final_text:
                await self.on_final(final_text)
            if self.provider != "openai" and not self.closed:
                await self._flush_deferred()
            return
        self.meter.event(event, False)
        if kind == "input_audio_buffer.speech_started":
            self.partial = ""
        elif kind == "session.updated":
            self._log("session_updated", server_eot=(eot := event_has_turn_detection(event)))
            if self.provider != "openai":
                self._server_turn_detection = eot
                if eot:
                    self._cancel_timers("silence_timer")
                    self.vad.cancel_client_commits()
                self._arm_idle()
        elif kind in DELTA_EVENTS:
            delta = event.get("delta") if isinstance(event.get("delta"), str) else event.get("text")
            if isinstance(delta, str) and delta:
                self.partial += delta
                if self.provider != "openai" and delta.strip():
                    self.vad.note_transcript()
                    self._arm_idle()
                await self.on_partial(self.partial.strip())
        elif kind == "error":
            await self._fail("Live transcription server returned an error.", reason="server_error")

    async def _flush_deferred(self) -> None:
        self._awaiting_done, self._flushing = False, True
        try:
            while self._deferred_pcm and not self.closed and not self._awaiting_done:
                await self._append_pcm(self._deferred_pcm.popleft())
            if not self._awaiting_done and self._deferred_final:
                self._deferred_final = False
                if self._has_audio:
                    await self.commit()
        finally:
            self._flushing = False

    async def _fail(self, message: str, *, reason: str = "error", exc: BaseException | None = None) -> None:
        if not self.closed:
            self._log("fail", reason=reason, exc=exc, error_type=None if exc else "ServerError")
            await self.close()
            if self.on_error is not None:
                await self.on_error(message)

    async def close(self) -> None:
        if not self.closed:
            self.closed, self._awaiting_done, self._flushing, self._deferred_final = True, False, False, False
            self.meter.flush()
            self._cancel_timers()
            self._deferred_pcm.clear()
            tasks = [t for t in (self.commit_task, self.recv_task) if t and t is not asyncio.current_task()]
            [t.cancel() for t in tasks]
            ws, self.ws = self.ws, None
            if ws is not None:
                with suppress(Exception):
                    await ws.close()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            self.commit_task = self.recv_task = None
