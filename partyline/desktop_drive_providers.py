"""Streaming vision requests with native tool calls, ROI zoom, and usage hooks."""

from __future__ import annotations

import asyncio
import base64
import json
from contextlib import suppress
from urllib.parse import quote, urlsplit, urlunsplit

from .desktop_drive_coords import uses_normalized_coords
from .desktop_drive_realtime_grammar import planner_grammar, realtime_dispatch_ready
from .desktop_drive_settings import key_for
from .desktop_drive_stream_parser import OPENAI_RESPONSE_ERRORS, PlannerStreamError, StreamParser
from .desktop_drive_tools import tools_for_vendor

__all__ = ["MissingProviderKeyError", "OPENAI_RESPONSE_ERRORS", "PlannerStreamError", "stream_plan"]


class MissingProviderKeyError(ValueError):
    def __init__(self, vendor: str):
        self.vendor = vendor
        super().__init__(f"missing provider key for {vendor}")


def _zoom_caption(region: dict | None, *, normalized: bool = False) -> str:
    if normalized:
        if not isinstance(region, dict):
            return ("Zoomed high-resolution crop. Still use full-screen 0..1000 normalized "
                    "coordinates for all actions.")
        x, y, w, h = region.get("x", 0), region.get("y", 0), region.get("width", 0), region.get("height", 0)
        return (
            f"Zoomed high-resolution crop covering full-screen native rectangle x={x}, y={y}, width={w}, "
            f"height={h}. Emit all click, drag, scroll, and zoom coordinates in full-screen 0..1000 "
            "normalized coordinates."
        )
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


def _request(
    settings, vendor, model, prompt, image, zoom_b64=None, zoom_region=None, *,
    system_prompt: str | None = None,
    max_output_tokens: int | None = None,
    tools_override: list | None = None,
):
    key = key_for(vendor)
    if not key and vendor != "openai-compatible":
        raise MissingProviderKeyError(vendor)
    rt_ready = realtime_dispatch_ready()
    grammar = planner_grammar(include_realtime=rt_ready) if system_prompt is None else system_prompt
    is_norm = uses_normalized_coords(settings.planner_model)
    caption = _zoom_caption(zoom_region, normalized=is_norm) if zoom_b64 else None
    tools = tools_for_vendor(vendor, include_realtime=rt_ready) if tools_override is None else tools_override
    z_txt = {"openai": "input_text", "gemini": None}.get(vendor, "text")
    zoom_items = ([{"text": caption} if z_txt is None else {"type": z_txt, "text": caption},
                   _img_part(vendor, zoom_b64)] if zoom_b64 else [])
    out_tokens = 1024 if max_output_tokens is None else max_output_tokens
    if vendor == "openai":
        user = [{"type": "input_text", "text": prompt}, _img_part(vendor, image), *zoom_items]
        return ("https://api.openai.com/v1/responses", {"Authorization": f"Bearer {key}"},
                {"model": model, "stream": True, "store": False, "max_output_tokens": out_tokens,
                 "tools": tools, "tool_choice": "required", "input": [
                     {"role": "system", "content": [{"type": "input_text", "text": grammar}]},
                     {"role": "user", "content": user}]})
    if vendor == "anthropic":
        content = [_img_part(vendor, image), *zoom_items, {"type": "text", "text": prompt}]
        return ("https://api.anthropic.com/v1/messages",
                {"x-api-key": key, "anthropic-version": "2023-06-01"},
                {"model": model, "stream": True, "system": grammar, "max_tokens": out_tokens,
                 "tools": tools, "tool_choice": {"type": "any"},
                 "messages": [{"role": "user", "content": content}]})
    if vendor == "gemini":
        parts = [_img_part(vendor, image), *zoom_items, {"text": prompt}]
        body = {"systemInstruction": {"parts": [{"text": grammar}]}, "tools": tools,
                "toolConfig": {"functionCallingConfig": {"mode": "ANY"}},
                "contents": [{"role": "user", "parts": parts}]}
        if max_output_tokens is not None:
            body["generationConfig"] = {"maxOutputTokens": max_output_tokens}
        return ("https://generativelanguage.googleapis.com/v1beta/models/"
                + quote(model, safe="") + ":streamGenerateContent?alt=sse", {"x-goog-api-key": key}, body)
    base = "https://openrouter.ai/api/v1" if vendor == "openrouter" else settings.planner_base_url
    content = [{"type": "text", "text": prompt}, _img_part(vendor, image), *zoom_items]
    tool_choice = "required" if vendor == "openrouter" else "auto"
    body = {"model": model, "stream": True, "tools": tools, "tool_choice": tool_choice,
            "stream_options": {"include_usage": True},
            "messages": [{"role": "system", "content": grammar}, {"role": "user", "content": content}]}
    if max_output_tokens is not None:
        body["max_tokens"] = max_output_tokens
    return (chat_completions_url(base), {"Authorization": f"Bearer {key}"} if key else {}, body)


def chat_completions_url(base: str) -> str:
    """OpenAI-compatible chat endpoint for a base URL; a bare host root implies /v1."""
    parsed = urlsplit((base or "").strip())
    path = parsed.path.rstrip("/")
    if not path:
        path = "/v1/chat/completions"
    elif not path.endswith("/chat/completions"):
        path += "/chat/completions"
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def _request_attempts(vendor: str, body: dict, *, fast: bool,
                      require_tools: bool = False) -> tuple[dict, ...]:
    model = str(body.get("model") or "")
    if vendor == "openai":
        efforts = ("none", "low") if fast or model == "gpt-6-luna" else ("low",)
        return (*({**body, "reasoning": {"effort": effort}} for effort in efforts), body)
    if vendor == "openrouter":
        if model.startswith("google/gemini-"):
            return ({**body, "reasoning": {"effort": "minimal"}}, body)
        if model.startswith("deepseek/"):
            return ({**body, "reasoning": {"effort": "none"}}, body)
        return (body,)
    if vendor == "gemini":
        gen_cfg = dict(body.get("generationConfig") or {})
        fast_body = {**body, "generationConfig": {**gen_cfg, "thinkingConfig": {"thinkingBudget": 0}}}
        return (fast_body, body)
    if vendor == "openai-compatible":
        fallback = {k: v for k, v in body.items() if k not in ("tools", "tool_choice", "stream_options")}
        if fast or require_tools:  # local vision models drift into prose when tools are optional
            body = {**body, "temperature": 0.1}
            fallback = {**fallback, "temperature": 0.1}
            return ({**body, "tool_choice": "required"}, {**body, "tool_choice": "auto"}, fallback)
        return (body, fallback)
    return (body,)


def _emit_usage(on_usage, usage: dict) -> None:
    if on_usage is not None:
        with suppress(Exception):
            on_usage(usage)


async def stream_plan(
    client, settings, prompt, jpeg, *,
    zoom_jpeg=None, zoom_region=None, on_usage=None,
    fast: bool = False,
    system_prompt: str | None = None,
    max_output_tokens: int | None = None,
    tools_override: list | None = None,
):
    vendor, model = settings.planner_model.split(":", 1)
    if vendor == "fake":
        _emit_usage(on_usage, {})
        yield 'say "Ready"\ndone "Complete"\n'
        return
    image = base64.b64encode(jpeg).decode("ascii")
    zoom_b64 = base64.b64encode(zoom_jpeg).decode("ascii") if zoom_jpeg else None
    url, headers, body = _request(
        settings, vendor, model, prompt, image, zoom_b64, zoom_region,
        system_prompt=system_prompt, max_output_tokens=max_output_tokens, tools_override=tools_override,
    )
    attempts = _request_attempts(
        vendor, body, fast=fast, require_tools=uses_normalized_coords(settings.planner_model))
    for idx, attempt in enumerate(attempts):
        has_fallback = idx + 1 < len(attempts)
        parser = StreamParser(vendor, tools_enabled=bool(attempt.get("tools")))
        event_name, completed, usage_pending = None, False, False
        try:
            async with client.stream("POST", url, headers=headers, json=attempt) as response:
                if has_fallback and response.status_code in (400, 422):
                    continue
                response.raise_for_status()
                usage_pending = True
                lines = response.aiter_lines()
                try:
                    async for line in lines:
                        if not line:
                            event_name = None
                        elif line.startswith("event:"):
                            event_name = line[6:].strip()
                        elif line.startswith("data:") and (data := line[5:].strip()):
                            if data == "[DONE]":
                                completed = True
                                break
                            try:
                                event = json.loads(data)
                            except ValueError as exc:
                                raise PlannerStreamError(
                                    "invalid planner stream event", reason="bad_sse_json") from exc
                            if not isinstance(event, dict):
                                raise PlannerStreamError(
                                    "invalid planner stream event", reason="bad_sse_json")
                            items, done = parser.feed(event, event_name)
                            if done:
                                _emit_usage(on_usage, parser.usage_dict() or {})
                                usage_pending = False
                            for item in items:
                                yield item
                            if done:
                                completed = True
                                break
                except GeneratorExit:
                    if (vendor == "openai" and on_usage is not None
                            and usage_pending and not completed and parser.usage_dict() is None):
                        with suppress(Exception):
                            async with asyncio.timeout(0.5):
                                async for line in lines:
                                    if not line:
                                        event_name = None
                                    elif line.startswith("event:"):
                                        event_name = line[6:].strip()
                                    elif line.startswith("data:") and (data := line[5:].strip()):
                                        if data == "[DONE]":
                                            break
                                        _, done = parser.feed(json.loads(data), event_name)
                                        if done or parser.usage_dict() is not None:
                                            break
                    raise
            if parser.has_pending_tools() or (vendor == "openai" and not completed):
                raise PlannerStreamError("planner stream truncated", reason="stream_truncated")
            if usage_pending:
                _emit_usage(on_usage, parser.usage_dict() or {})
                usage_pending = False
            for chunk in parser.flush_text():
                yield chunk
            return
        finally:
            if usage_pending:
                _emit_usage(on_usage, parser.usage_dict() or {})
