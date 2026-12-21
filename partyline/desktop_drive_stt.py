"""Desktop voice input uses Partyline's default Voice preset."""

import asyncio
import io
import math
import wave
from array import array
from urllib.parse import urlsplit, urlunsplit

from .asr_presets import Broken, shared_registry
from .desktop_drive_usage_capture import report_usage


class RealtimeSTTError(RuntimeError):
    """Credential-safe user-facing realtime transcription error."""


def realtime_ws_url(base_url: str) -> str:
    """Normalize an HTTP(S) or WS(S) base URL to a Realtime WebSocket endpoint."""
    parsed = urlsplit(base_url.strip())
    scheme = {"http": "ws", "https": "wss", "ws": "ws", "wss": "wss"}.get(parsed.scheme)
    if not scheme or not parsed.hostname or parsed.username is not None or parsed.password is not None:
        raise RealtimeSTTError("Live transcription URL is invalid. Check Settings → Desktop Drive.")
    path = parsed.path.rstrip("/")
    if not path.endswith("/v1/realtime"):
        path = f"{path}/realtime" if path.endswith("/v1") else f"{path}/v1/realtime"
    return urlunsplit((scheme, parsed.netloc, path, "", ""))

VOICE_REASON_CONFIG = "voice preset configuration is invalid (check Settings → Voice)"
VOICE_REASON_KEY = "missing API key for the default voice preset (check Settings → Voice)"
VOICE_REASON_COMMAND = "voice transcription command is not installed (check Settings → Voice)"
VOICE_REASON_DEVICE = "invalid local voice device setting (check Settings → Voice)"
VOICE_REASON_LOCAL_MISSING = "local speech recognizer is not installed (check Settings → Voice)"
VOICE_REASON_LOCAL = "local speech recognizer is unavailable (check Settings → Voice)"
VOICE_REASON_UNAVAILABLE = "default voice preset is unavailable (check Settings → Voice)"
SAFE_VOICE_REASONS = frozenset({
    VOICE_REASON_CONFIG,
    VOICE_REASON_KEY,
    VOICE_REASON_COMMAND,
    VOICE_REASON_DEVICE,
    VOICE_REASON_LOCAL_MISSING,
    VOICE_REASON_LOCAL,
    VOICE_REASON_UNAVAILABLE,
})


class VoicePresetUnavailableError(ValueError):
    def __init__(self, reason: str):
        self.reason = reason if reason in SAFE_VOICE_REASONS else VOICE_REASON_UNAVAILABLE
        super().__init__(self.reason)


def safe_voice_reason(backend, status: dict) -> str:
    if isinstance(backend, Broken):
        return VOICE_REASON_CONFIG
    raw = str(status.get("reason") or "").strip().lower()
    kind = getattr(backend, "kind", None)
    if kind == "openai-compatible":
        if "environment variable" in raw or "api key" in raw:
            return VOICE_REASON_KEY
        return VOICE_REASON_UNAVAILABLE
    if kind == "command":
        return VOICE_REASON_COMMAND if "command not found" in raw else VOICE_REASON_UNAVAILABLE
    if kind == "faster-whisper":
        if "unknown transcribe device" in raw:
            return VOICE_REASON_DEVICE
        if "not installed" in raw or "faster-whisper" in raw:
            return VOICE_REASON_LOCAL_MISSING
        return VOICE_REASON_LOCAL
    return VOICE_REASON_UNAVAILABLE


def voice_preset_summary(db) -> dict:
    registry = shared_registry(db)
    name = registry.default
    backend = registry.get(None)
    status = backend.status()
    return {
        "name": name,
        "kind": backend.kind,
        "model": status.get("model"),
        "available": bool(status.get("available")),
        "reason": status.get("reason"),
    }


def as_wav(data, meta):
    if meta.format == "wav":
        return data
    if len(data) % (meta.channels * 2):
        raise ValueError("incomplete PCM sample")
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(meta.channels)
        wav.setframerate(meta.sample_rate)
        wav.setsampwidth(2)
        wav.writeframes(data)
    return out.getvalue()


def pcm16_mono(data: bytes, channels: int) -> array:
    """Decode little-endian signed PCM16 bytes into mono samples."""
    frame_bytes = channels * 2
    if len(data) % frame_bytes:
        raise ValueError("incomplete PCM sample")
    samples = array("h")
    samples.frombytes(data)
    if channels == 1:
        return samples
    return array("h", ((samples[i] + samples[i + 1]) // 2 for i in range(0, len(samples), 2)))


def resample_pcm16(data: bytes, src_rate: int, dst_rate: int, channels: int = 1,
                   tail: int | None = None) -> tuple[bytes, int | None]:
    """Resample PCM16 audio to mono dst_rate in pure Python using linear interpolation."""
    if not data:
        return b"", tail
    mono = pcm16_mono(data, channels)
    if not mono:
        return b"", tail
    last = int(mono[-1])
    if src_rate == dst_rate:
        return mono.tobytes(), last
    src = array("h", [tail, *mono]) if tail is not None else mono
    n_out = max(1, round(len(mono) * dst_rate / src_rate))
    offset = 1.0 if tail is not None else 0.0
    step = src_rate / dst_rate
    max_idx = len(src) - 1
    out = array("h")
    for idx in range(n_out):
        pos = offset + idx * step
        lo = int(pos)
        if lo >= max_idx:
            val = src[max_idx]
        else:
            frac = pos - lo
            val = round(src[lo] * (1.0 - frac) + src[lo + 1] * frac)
        out.append(max(-32768, min(32767, val)))
    return out.tobytes(), last


def pcm16_rms(data: bytes) -> float:
    """Return RMS amplitude of mono little-endian signed PCM16 bytes."""
    if len(data) < 2:
        return 0.0
    samples = array("h")
    samples.frombytes(data[:len(data) - (len(data) % 2)])
    if not samples:
        return 0.0
    return math.sqrt(sum(sample * sample for sample in samples) / len(samples))


async def transcribe(db, data, mime="audio/wav", *, on_usage=None):
    backend = shared_registry(db).get(None)
    status = backend.status()
    if isinstance(backend, Broken) or not status.get("available"):
        raise VoicePresetUnavailableError(safe_voice_reason(backend, status))
    result = await asyncio.to_thread(backend.transcribe, data, mime)
    if on_usage:
        duration = getattr(result, "duration", 0.)
        try:
            with wave.open(io.BytesIO(data)) as source:
                duration = source.getnframes() / source.getframerate()
        except (wave.Error, EOFError, ValueError, OSError):
            pass  # Compressed formats use the recognizer's reported duration.
        vendor = "openai" if getattr(backend, "_openai", False) is True else "local"
        model = status.get("model") or backend.kind
        report_usage(on_usage, "stt", f"{vendor}:{model}", {"audio_seconds": duration})
    return result.text.strip()
