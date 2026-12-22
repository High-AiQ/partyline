"""Send-when-done speech: transcribe one finished utterance, locally or with the Voice preset."""

import asyncio
import base64
import io
import json
import wave
from contextlib import suppress

import websockets

from .desktop_drive_local_realtime import LocalRealtimeSupervisor
from .desktop_drive_realtime_vad import COMPATIBLE_SAMPLE_RATE, DELTA_EVENTS, DONE_EVENTS
from .desktop_drive_settings import DriveSettings
from .desktop_drive_stt import RealtimeSTTError, realtime_ws_url, resample_pcm16, transcribe
from .desktop_drive_usage_capture import report_usage

CHUNK_BYTES = 32 * 1024
HANDSHAKE_TIMEOUT_S = 10.0
RESULT_TIMEOUT_S = 15.0


def uses_local_batch(session, settings: DriveSettings) -> bool:
    """Follow the mode negotiated with the helper at connect, not a newer saved preference."""
    live = getattr(session, "live_audio", settings.realtime_stt_streaming)
    return bool(not live and settings.realtime_stt_model.startswith("openai-compatible:")
                and settings.realtime_stt_base_url)


def decode_wav(audio: bytes) -> tuple[bytes, float]:
    """Return 16 kHz mono PCM16 and its duration in seconds."""
    try:
        with wave.open(io.BytesIO(audio)) as source:
            if source.getsampwidth() != 2:
                raise ValueError("unsupported sample width")
            raw = source.readframes(source.getnframes())
            rate, channels = source.getframerate(), source.getnchannels()
    except (wave.Error, EOFError) as exc:
        raise RealtimeSTTError("Could not read the recorded audio.") from exc
    pcm, _tail = resample_pcm16(raw, rate, COMPATIBLE_SAMPLE_RATE, channels)
    return pcm, len(pcm) / (2 * COMPATIBLE_SAMPLE_RATE)


async def _await_created(ws) -> None:
    async with asyncio.timeout(HANDSHAKE_TIMEOUT_S):
        while True:
            if isinstance(raw := await ws.recv(), str):
                kind = json.loads(raw).get("type")
                if kind == "session.created":
                    return
                if kind == "error":
                    raise RealtimeSTTError("Speech server rejected the session.")


async def _collect(ws) -> str:
    deltas: list[str] = []
    async with asyncio.timeout(RESULT_TIMEOUT_S):
        async for raw in ws:
            if not isinstance(raw, str):
                continue
            try:
                event = json.loads(raw)
            except ValueError:
                continue
            kind = event.get("type")
            if kind in DONE_EVENTS:
                text = event.get("transcript")
                text = text if isinstance(text, str) else event.get("text")
                return text if isinstance(text, str) and text.strip() else "".join(deltas)
            if kind in DELTA_EVENTS:
                delta = event.get("delta") if isinstance(event.get("delta"), str) else event.get("text")
                deltas.append(delta if isinstance(delta, str) else "")
            elif kind == "error":
                raise RealtimeSTTError("Speech server returned an error.")
    raise RealtimeSTTError("Speech server closed before finishing.")


async def _transcribe_local(settings: DriveSettings, pcm: bytes) -> str:
    model = settings.realtime_stt_model.partition(":")[2]
    try:
        async with websockets.connect(
                realtime_ws_url(settings.realtime_stt_base_url), open_timeout=HANDSHAKE_TIMEOUT_S,
                close_timeout=5) as ws:
            await _await_created(ws)
            for payload in ({"type": "session.update", "model": model},
                            {"type": "input_audio_buffer.commit"}):
                await ws.send(json.dumps(payload))
            for start in range(0, len(pcm), CHUNK_BYTES):
                chunk = base64.b64encode(pcm[start:start + CHUNK_BYTES]).decode("ascii")
                await ws.send(json.dumps({"type": "input_audio_buffer.append", "audio": chunk}))
            await ws.send(json.dumps({"type": "input_audio_buffer.commit", "final": True}))
            return await _collect(ws)
    except (OSError, TimeoutError, websockets.WebSocketException) as exc:
        raise RealtimeSTTError("Could not reach the local speech server.") from exc


async def transcribe_drive_audio(session, settings: DriveSettings, audio: bytes,
                                 mime: str = "audio/wav") -> str:
    """Transcribe a finished utterance with the selected speech model, else the Voice preset."""
    if not uses_local_batch(session, settings):
        return await transcribe(session.db, audio, mime=mime, on_usage=session.record_usage)
    pcm, seconds = decode_wav(audio)
    supervisor = getattr(session.hub, "realtime_supervisor", None)
    lease = None
    try:
        if isinstance(supervisor, LocalRealtimeSupervisor):
            lease = await supervisor.acquire(settings.realtime_stt_model, settings.realtime_stt_base_url)
        text = (await _transcribe_local(settings, pcm)).strip()
        report_usage(session.record_usage, "stt", settings.realtime_stt_model, {"audio_seconds": seconds})
        return text
    finally:
        if lease:
            with suppress(Exception):
                await asyncio.shield(supervisor.release(lease))
