"""Streaming vision requests. Only fixed vendor endpoints receive vendor credentials."""

import base64
import json
from urllib.parse import quote

from .desktop_drive_commands import GRAMMAR
from .desktop_drive_settings import key_for


def _request(settings, vendor, model, prompt, image):
    key = key_for(vendor)
    if not key and vendor != "openai-compatible":
        raise ValueError("missing provider key")
    if vendor == "anthropic":
        content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                  "data": image}}, {"type": "text", "text": prompt}]
        return ("https://api.anthropic.com/v1/messages",
                {"x-api-key": key, "anthropic-version": "2023-06-01"},
                {"model": model, "stream": True, "system": GRAMMAR, "max_tokens": 1024,
                 "messages": [{"role": "user", "content": content}]})
    if vendor == "gemini":
        parts = [{"inlineData": {"mimeType": "image/jpeg", "data": image}}, {"text": prompt}]
        return ("https://generativelanguage.googleapis.com/v1beta/models/"
                + quote(model, safe="") + ":streamGenerateContent?alt=sse",
                {"x-goog-api-key": key}, {"systemInstruction": {"parts": [{"text": GRAMMAR}]},
                                           "contents": [{"role": "user", "parts": parts}]})
    base = {"openai": "https://api.openai.com/v1", "openrouter": "https://openrouter.ai/api/v1",
            "openai-compatible": settings.planner_base_url}[vendor]
    content = [{"type": "text", "text": prompt},
               {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + image}}]
    return (base.rstrip("/") + "/chat/completions", {"Authorization": f"Bearer {key}"} if key else {},
            {"model": model, "stream": True, "messages": [{"role": "system", "content": GRAMMAR},
                                                         {"role": "user", "content": content}]})


def _delta(vendor, event):
    if "error" in event:
        raise ValueError("planner stream failed")
    if vendor == "anthropic":
        return event.get("delta", {}).get("text")
    if vendor == "gemini":
        candidates = event.get("candidates")
        if candidates:
            return "".join(p.get("text", "") for p in candidates[0].get("content", {}).get("parts", [])
                           if not p.get("thought"))
    elif event.get("choices"):
        return event["choices"][0]["delta"].get("content")


async def stream_plan(client, settings, prompt, jpeg):
    vendor, model = settings.planner_model.split(":", 1)
    if vendor == "fake":
        yield 'say "Ready"\n'
        yield 'done "Complete"\n'
        return
    image = base64.b64encode(jpeg).decode("ascii")
    url, headers, body = _request(settings, vendor, model, prompt, image)
    async with client.stream("POST", url, headers=headers, json=body) as response:
        response.raise_for_status()
        async for line in response.aiter_lines():
            if line.startswith("data:"):
                data = line[5:].strip()
                if data == "[DONE]":
                    return
                if data and (delta := _delta(vendor, json.loads(data))):
                    yield delta
