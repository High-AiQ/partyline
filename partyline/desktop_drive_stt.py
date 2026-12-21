"""Desktop voice input uses Partyline's default Voice preset."""

import asyncio
import io
import wave

from .asr_presets import Broken, shared_registry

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


async def transcribe(db, data, mime="audio/wav"):
    backend = shared_registry(db).get(None)
    status = backend.status()
    if isinstance(backend, Broken) or not status.get("available"):
        raise VoicePresetUnavailableError(safe_voice_reason(backend, status))
    return (await asyncio.to_thread(backend.transcribe, data, mime)).text.strip()
