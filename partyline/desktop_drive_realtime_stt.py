"""Live streaming Realtime WebSocket transcription for OpenAI and OpenAI-compatible servers."""

import asyncio
import base64
import json
from collections import deque
from contextlib import suppress

import websockets

from .desktop_drive_settings import DEFAULT_LOCAL_VOXTRAL_URL, DriveSettings, key_for
from .desktop_drive_usage_capture import SpeechMeter
from .desktop_drive_stt import (
    RealtimeSTTError,
    pcm16_mono, pcm16_rms, realtime_ws_url, resample_pcm16,
)

OPENAI_REALTIME_URL = "wss://api.openai.com/v1/realtime?intent=transcription"
OPENAI_SAMPLE_RATE = 24000
COMPATIBLE_SAMPLE_RATE = 16000
DEFAULT_SILENCE_S = 0.55
DEFAULT_SILENCE_RMS = 300.0
DELTA_EVENTS = frozenset({
    "conversation.item.input_audio_transcription.delta", "transcription.delta", "delta",
})
DONE_EVENTS = frozenset({
    "conversation.item.input_audio_transcription.completed", "transcription.done", "done",
})
__all__ = (
    "COMPATIBLE_SAMPLE_RATE", "DEFAULT_SILENCE_RMS", "DEFAULT_SILENCE_S", "OPENAI_REALTIME_URL",
    "OPENAI_SAMPLE_RATE", "RealtimeSTTError", "RealtimeTranscriptionStream",
    "pcm16_mono", "pcm16_rms", "realtime_ws_url", "resample_pcm16",
)


class RealtimeTranscriptionStream:
    """Bidirectional WebSocket client for OpenAI and OpenAI-compatible Realtime STT."""

    def __init__(self, settings: DriveSettings, *, on_partial, on_final, on_error=None, on_usage=None,
                 silence_duration_s: float = DEFAULT_SILENCE_S,
                 silence_rms: float = DEFAULT_SILENCE_RMS,
                 handshake_timeout: float = 10.0, openai_url: str = OPENAI_REALTIME_URL):
        self.meter = SpeechMeter(settings.realtime_stt_model, on_usage)
        self.settings, self.on_partial = settings, on_partial
        self.on_final, self.on_error = on_final, on_error
        self.silence_duration_s, self.silence_rms = silence_duration_s, silence_rms
        self.handshake_timeout, self.openai_url = handshake_timeout, openai_url
        self.provider, _, self.model = settings.realtime_stt_model.partition(":")
        self.target_rate = OPENAI_SAMPLE_RATE if self.provider == "openai" else COMPATIBLE_SAMPLE_RATE
        self.ws = self.recv_task = self.commit_task = self.silence_timer = None
        self.closed, self.partial, self._tail = False, "", None
        self._has_audio = self._has_speech = self._generation_open = False
        self._awaiting_done = self._flushing = self._deferred_final = False
        self._silent_s, self._deferred_pcm = 0.0, deque(maxlen=64)

    def _endpoint(self) -> tuple[str, dict[str, str]]:
        if self.provider == "openai":
            if not (key := key_for("openai")):
                raise RealtimeSTTError(
                    "Missing API key for openai on the server. Check Settings → Desktop Drive."
                )
            return self.openai_url, {"Authorization": f"Bearer {key}"}
        if self.provider == "openai-compatible":
            return realtime_ws_url(self.settings.realtime_stt_base_url or DEFAULT_LOCAL_VOXTRAL_URL), {}
        raise RealtimeSTTError("Unsupported live transcription provider. Check Settings → Desktop Drive.")

    async def start(self) -> None:
        uri, headers = self._endpoint()
        try:
            self.ws = await websockets.connect(
                uri, additional_headers=headers or None,
                open_timeout=self.handshake_timeout, close_timeout=5,
            )
            if self.provider == "openai":
                await self._send_json({
                    "type": "session.update",
                    "session": {
                        "type": "transcription",
                        "audio": {"input": {
                            "format": {"type": "audio/pcm", "rate": OPENAI_SAMPLE_RATE},
                            "transcription": {"model": self.model},
                            "turn_detection": {"type": "server_vad", "silence_duration_ms": 450},
                        }},
                    },
                })
            else:
                await self._await_session_created()
                await self._send_json({"type": "session.update", "model": self.model})
                await self._send_json({"type": "input_audio_buffer.commit"})
                self._generation_open = True
        except RealtimeSTTError:
            await self.close()
            raise
        except Exception as exc:
            await self.close()
            raise RealtimeSTTError("Could not connect to the live transcription server.") from exc
        self.recv_task = asyncio.create_task(self._recv_loop())

    async def _await_session_created(self) -> None:
        async with asyncio.timeout(self.handshake_timeout):
            while True:
                raw = await self.ws.recv()
                if not isinstance(raw, str):
                    continue
                kind = json.loads(raw).get("type")
                if kind == "session.created":
                    return
                if kind == "error":
                    raise RealtimeSTTError("Live transcription server rejected the session.")

    async def _send_json(self, payload: dict) -> None:
        if self.ws is not None and not self.closed:
            await self.ws.send(json.dumps(payload))

    def _cancel_silence_timer(self) -> None:
        if self.silence_timer is not None:
            self.silence_timer.cancel()
            self.silence_timer = None

    def _arm_silence_timer(self) -> None:
        self._cancel_silence_timer()
        if not self.closed and self.provider != "openai":
            self.silence_timer = asyncio.get_running_loop().call_later(
                self.silence_duration_s, self._schedule_commit,
            )

    def _schedule_commit(self) -> None:
        self.silence_timer = None
        if self.closed or not self._has_audio:
            return
        if self.commit_task is None or self.commit_task.done():
            self.commit_task = asyncio.create_task(self._commit_safe())

    async def _commit_safe(self) -> None:
        try:
            await self.commit()
        except Exception:
            await self._fail("Live transcription connection interrupted.")

    @property
    def has_pending_audio(self) -> bool:
        return self._has_audio

    async def commit(self) -> None:
        self._cancel_silence_timer()
        if not self._has_audio or self.closed:
            return
        self._has_audio = self._has_speech = False
        self.meter.commit()
        self._silent_s = 0.0
        if self.provider != "openai":
            self._generation_open = False
            self._awaiting_done = True
            await self._send_json({"type": "input_audio_buffer.commit", "final": True})
        else:
            await self._send_json({"type": "input_audio_buffer.commit"})

    async def _append_pcm(self, pcm: bytes) -> None:
        if self.provider != "openai" and not self._generation_open:
            await self._send_json({"type": "input_audio_buffer.commit"})
            self._generation_open = True
        self._has_audio = True
        encoded = base64.b64encode(pcm).decode("ascii")
        await self._send_json({"type": "input_audio_buffer.append", "audio": encoded})
        self.meter.seconds += len(pcm) / (2 * self.target_rate)
        if self.provider != "openai":
            self._track_silence(pcm)

    async def send_audio(self, data: bytes, sample_rate: int, channels: int, *, final: bool = False) -> None:
        if self.closed or self.ws is None:
            return
        if data:
            pcm, self._tail = resample_pcm16(data, sample_rate, self.target_rate, channels, self._tail)
            if pcm:
                if self.provider != "openai" and (self._awaiting_done or self._flushing):
                    self._deferred_pcm.append(pcm)
                    if final:
                        self._deferred_final = True
                    return
                await self._append_pcm(pcm)
        if final:
            if self.provider != "openai" and (self._awaiting_done or self._flushing):
                self._deferred_final = True
                return
            await self.commit()

    def _track_silence(self, pcm: bytes) -> None:
        if pcm16_rms(pcm) >= self.silence_rms:
            self._has_speech = True
            self._silent_s = 0.0
            self._arm_silence_timer()
            return
        if not self._has_speech:
            return
        self._silent_s += len(pcm) / (2 * self.target_rate)
        if self._silent_s >= self.silence_duration_s:
            self._cancel_silence_timer()
            self._schedule_commit()
        else:
            self._arm_silence_timer()

    async def cancel(self) -> None:
        self._cancel_silence_timer()
        self.partial = ""
        self._tail = None
        self._has_audio = self._has_speech = self._awaiting_done = self._deferred_final = False
        self._silent_s = 0.0
        self._deferred_pcm.clear()
        if self.provider == "openai" and not self.closed:
            with suppress(Exception):
                await self._send_json({"type": "input_audio_buffer.clear"})
        await self.on_partial("")

    async def _recv_loop(self) -> None:
        try:
            async for raw in self.ws:
                if self.closed or not isinstance(raw, str):
                    continue
                try:
                    event = json.loads(raw)
                except ValueError:
                    continue
                await self._handle_event(event)
                if self.closed:
                    break
            if not self.closed:
                await self._fail("Live transcription connection closed.")
        except asyncio.CancelledError:
            raise
        except Exception:
            if not self.closed:
                await self._fail("Live transcription connection lost.")

    async def _handle_event(self, event: dict) -> None:
        kind = event.get("type")
        self.meter.event(event, kind in DONE_EVENTS)
        if kind == "input_audio_buffer.speech_started":
            self.partial = ""
            return
        if kind in DELTA_EVENTS:
            delta = event.get("delta") if isinstance(event.get("delta"), str) else event.get("text")
            if isinstance(delta, str) and delta:
                self.partial += delta
                await self.on_partial(self.partial.strip())
            return
        if kind in DONE_EVENTS:
            text = event.get("transcript") if isinstance(event.get("transcript"), str) else event.get("text")
            final_text = (text if isinstance(text, str) and text.strip() else self.partial).strip()
            self.partial = ""
            await self.on_partial("")
            if final_text:
                await self.on_final(final_text)
            if self.provider != "openai" and not self.closed:
                self._awaiting_done = False
                self._flushing = True
                try:
                    if self._deferred_pcm:
                        await self._send_json({"type": "input_audio_buffer.commit"})
                        self._generation_open = True
                        while self._deferred_pcm and not self.closed and not self._awaiting_done:
                            await self._append_pcm(self._deferred_pcm.popleft())
                        if self._deferred_final and not self._awaiting_done:
                            self._deferred_final = False
                            await self.commit()
                    else:
                        self._deferred_final = False
                finally:
                    self._flushing = False
            return
        if kind == "error":
            await self._fail("Live transcription server returned an error.")

    async def _fail(self, message: str) -> None:
        if self.closed:
            return
        await self.close()
        if self.on_error is not None:
            await self.on_error(message)

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.meter.flush()
        self._cancel_silence_timer()
        self._deferred_pcm.clear()
        self._awaiting_done = self._flushing = self._deferred_final = False
        current = asyncio.current_task()
        tasks = [t for t in (self.commit_task, self.recv_task) if t is not None and t is not current]
        for task in tasks:
            if not task.done():
                task.cancel()
        ws, self.ws = self.ws, None
        if ws is not None:
            with suppress(Exception):
                await ws.close()
        for task in tasks:
            with suppress(Exception, asyncio.CancelledError):
                await task
        self.commit_task = self.recv_task = None
