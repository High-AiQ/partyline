"""Push-to-talk audio stays in memory and uses Partyline's default Voice preset."""

import asyncio
import io
import wave

from .asr_presets import Broken, shared_registry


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


async def transcribe(db, data):
    backend = shared_registry(db).get(None)
    status = backend.status()
    if isinstance(backend, Broken) or not status.get("available"):
        raise ValueError(status.get("reason") or "voice preset unavailable")
    return (await asyncio.to_thread(backend.transcribe, data, "audio/wav")).text.strip()
