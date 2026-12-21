"""Push-to-talk audio stays in memory."""

import asyncio
import io
import os
import wave

import httpx

from .asr_presets import shared_registry
from .transcriber import TranscribeSettings, Transcriber

_fallback = Transcriber(TranscribeSettings.from_env())


def local_backend(db):
    registry = shared_registry(db)
    default = registry.get(None)
    if isinstance(default, Transcriber):
        return default
    return next((entry for entry in registry.entries.values() if isinstance(entry, Transcriber)), _fallback)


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


async def transcribe(db, selection, data):
    provider, model = selection.split(":", 1)
    if provider == "local":
        def local():
            return local_backend(db).transcribe(data, "audio/wav", model=model).text
        return await asyncio.to_thread(local)
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(
            "https://api.openai.com/v1/audio/transcriptions",
            headers={"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"]},
            data={"model": model}, files={"file": ("voice.wav", data, "audio/wav")})
        response.raise_for_status()
        return response.json()["text"].strip()
