"""Streaming vision requests with native tool calls, ROI zoom, and usage hooks."""

from __future__ import annotations

import base64
import json
from contextlib import suppress
from urllib.parse import quote

from .desktop_drive_commands import GRAMMAR
from .desktop_drive_settings import key_for
from .desktop_drive_stream_parser import OPENAI_RESPONSE_ERRORS, StreamParser
from .desktop_drive_tools import tools_for_vendor

__all__ = ["MissingProviderKeyError", "OPENAI_RESPONSE_ERRORS", "stream_plan"]


class MissingProviderKeyError(ValueError):
    def __init__(self, vendor: str):
        self.vendor = vendor
        super().__init__(f"missing provider key for {vendor}")


def _zoom_caption(region: dict | None) -> str:
    if not isinstance(region, dict):
        return "Zoomed high-resolution crop. Still use full-screen pixel coordinates for all actions."
    x, y, w, h = region.get("x", 0), region.get("y", 0), region.get("width", 0), region.get("height", 0)
    return (
        f"Zoomed high-resolution crop covering full-screen rectangle x={x}, y={y}, width={w}, "
        f"height={h}. Map all click, drag, scroll, and zoom coordinates back to full-screen pixels."
    )


def _img_part(vendor: str, b64: str) -> dict:
    return {
        "openai": {"type": "input_image", "image_url": "data:image/jpeg;base64," + b64},
        "anthropic": {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b64}},
        "gemini": {"inlineData": {"mimeType": "image/jpeg", "data": b64}},
    }.get(vendor) or {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64}}


def _request(settings, vendor, model, prompt, image, zoom_b64=None, zoom_region=None):
    key = key_for(vendor)
    if not key and vendor != "openai-compatible":
        raise MissingProviderKeyError(vendor)
    caption, tools = (_zoom_caption(zoom_region) if zoom_b64 else None), tools_for_vendor(vendor)
    z_txt = {"openai": "input_text", "gemini": None}.get(vendor, "text")
    zoom_items = ([{"text": caption} if z_txt is None else {"type": z_txt, "text": caption},
                   _img_part(vendor, zoom_b64)] if zoom_b64 else [])
    if vendor == "openai":
        user = [{"type": "input_text", "text": prompt}, _img_part(vendor, image), *zoom_items]
        return ("https://api.openai.com/v1/responses", {"Authorization": f"Bearer {key}"},
                {"model": model, "stream": True, "store": False, "max_output_tokens": 1024,
                 "tools": tools, "tool_choice": "required", "input": [
                     {"role": "system", "content": [{"type": "input_text", "text": GRAMMAR}]},
                     {"role": "user", "content": user}]})
    if vendor == "anthropic":
        content = [_img_part(vendor, image), *zoom_items, {"type": "text", "text": prompt}]
        return ("https://api.anthropic.com/v1/messages",
                {"x-api-key": key, "anthropic-version": "2023-06-01"},
                {"model": model, "stream": True, "system": GRAMMAR, "max_tokens": 1024,
                 "tools": tools, "tool_choice": {"type": "any"},
                 "messages": [{"role": "user", "content": content}]})
    if vendor == "gemini":
        parts = [_img_part(vendor, image), *zoom_items, {"text": prompt}]
        return ("https://generativelanguage.googleapis.com/v1beta/models/"
                + quote(model, safe="") + ":streamGenerateContent?alt=sse", {"x-goog-api-key": key},
                {"systemInstruction": {"parts": [{"text": GRAMMAR}]}, "tools": tools,
                 "toolConfig": {"functionCallingConfig": {"mode": "ANY"}},
                 "contents": [{"role": "user", "parts": parts}]})
    base = "https://openrouter.ai/api/v1" if vendor == "openrouter" else settings.planner_base_url
    content = [{"type": "text", "text": prompt}, _img_part(vendor, image), *zoom_items]
    tool_choice = "required" if vendor == "openrouter" else "auto"
    return (base.rstrip("/") + "/chat/completions", {"Authorization": f"Bearer {key}"} if key else {},
            {"model": model, "stream": True, "tools": tools, "tool_choice": tool_choice,
             "stream_options": {"include_usage": True},
             "messages": [{"role": "system", "content": GRAMMAR}, {"role": "user", "content": content}]})


def _emit_usage(on_usage, usage: dict) -> None:
    if on_usage is not None:
        with suppress(Exception):
            on_usage(usage)


async def stream_plan(client, settings, prompt, jpeg, *, zoom_jpeg=None, zoom_region=None, on_usage=None):
    vendor, model = settings.planner_model.split(":", 1)
    if vendor == "fake":
        _emit_usage(on_usage, {})
        yield 'say "Ready"\ndone "Complete"\n'
        return
    image = base64.b64encode(jpeg).decode("ascii")
    zoom_b64 = base64.b64encode(zoom_jpeg).decode("ascii") if zoom_jpeg else None
    url, headers, body = _request(settings, vendor, model, prompt, image, zoom_b64, zoom_region)
    fallback = ({k: v for k, v in body.items() if k not in ("tools", "tool_choice", "stream_options")}
                if vendor == "openai-compatible" else None)
    for attempt in (body, fallback) if fallback is not None else (body,):
        parser = StreamParser(vendor, tools_enabled=("tools" in attempt))
        event_name, completed, usage_pending = None, False, False
        try:
            async with client.stream("POST", url, headers=headers, json=attempt) as response:
                if fallback is not None and attempt is body and response.status_code in (400, 422):
                    continue
                response.raise_for_status()
                usage_pending = True
                async for line in response.aiter_lines():
                    if not line:
                        event_name = None
                    elif line.startswith("event:"):
                        event_name = line[6:].strip()
                    elif line.startswith("data:") and (data := line[5:].strip()):
                        if data == "[DONE]":
                            completed = True
                            break
                        items, done = parser.feed(json.loads(data), event_name)
                        if done:
                            _emit_usage(on_usage, parser.usage_dict() or {})
                            usage_pending = False
                        for item in items:
                            yield item
                        if done:
                            completed = True
                            break
            if parser.has_pending_tools() or (vendor == "openai" and not completed):
                raise ValueError("planner stream truncated")
            if usage_pending:
                _emit_usage(on_usage, parser.usage_dict() or {})
                usage_pending = False
            for chunk in parser.flush_text():
                yield chunk
            return
        finally:
            if usage_pending:
                _emit_usage(on_usage, parser.usage_dict() or {})
