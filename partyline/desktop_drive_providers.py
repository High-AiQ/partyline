"""Streaming vision requests with native tool calls, ROI zoom, and usage hooks."""

from __future__ import annotations

import base64
import json
from contextlib import suppress
from urllib.parse import quote

from .desktop_drive_commands import GRAMMAR
from .desktop_drive_settings import key_for
from .desktop_drive_tools import ToolCall, tools_for_vendor

OPENAI_RESPONSE_ERRORS = {"error", "response.failed", "response.incomplete", "response.refusal.done"}
MAX_TOOL_ARG_CHARS = 32768


class MissingProviderKeyError(ValueError):
    def __init__(self, vendor: str):
        self.vendor = vendor
        super().__init__(f"missing provider key for {vendor}")


def _zoom_caption(region: dict | None) -> str:
    if not isinstance(region, dict):
        return "Zoomed high-resolution crop. Still use full-screen pixel coordinates for all actions."
    return (
        f"Zoomed high-resolution crop covering full-screen rectangle x={region.get('x', 0)}, "
        f"y={region.get('y', 0)}, width={region.get('width', 0)}, height={region.get('height', 0)}. "
        "Map all click, drag, scroll, and zoom coordinates back to full-screen pixels."
    )


def _request(settings, vendor, model, prompt, image, zoom_b64=None, zoom_region=None):
    key = key_for(vendor)
    if not key and vendor != "openai-compatible":
        raise MissingProviderKeyError(vendor)
    caption = _zoom_caption(zoom_region) if zoom_b64 else None
    tools = tools_for_vendor(vendor)
    if vendor == "openai":
        user = [{"type": "input_text", "text": prompt},
                {"type": "input_image", "image_url": "data:image/jpeg;base64," + image}]
        if zoom_b64:
            user += [{"type": "input_text", "text": caption},
                     {"type": "input_image", "image_url": "data:image/jpeg;base64," + zoom_b64}]
        return ("https://api.openai.com/v1/responses", {"Authorization": f"Bearer {key}"},
                {"model": model, "stream": True, "store": False, "max_output_tokens": 1024,
                 "tools": tools, "tool_choice": "auto", "input": [
                     {"role": "system", "content": [{"type": "input_text", "text": GRAMMAR}]},
                     {"role": "user", "content": user}]})
    if vendor == "anthropic":
        def img(b64):
            return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b64}}
        content = [img(image), *([{"type": "text", "text": caption}, img(zoom_b64)] if zoom_b64 else []),
                   {"type": "text", "text": prompt}]
        return ("https://api.anthropic.com/v1/messages",
                {"x-api-key": key, "anthropic-version": "2023-06-01"},
                {"model": model, "stream": True, "system": GRAMMAR, "max_tokens": 1024,
                 "tools": tools, "tool_choice": {"type": "auto"},
                 "messages": [{"role": "user", "content": content}]})
    if vendor == "gemini":
        def img(b64):
            return {"inlineData": {"mimeType": "image/jpeg", "data": b64}}
        parts = [img(image), *([{"text": caption}, img(zoom_b64)] if zoom_b64 else []), {"text": prompt}]
        return ("https://generativelanguage.googleapis.com/v1beta/models/"
                + quote(model, safe="") + ":streamGenerateContent?alt=sse",
                {"x-goog-api-key": key},
                {"systemInstruction": {"parts": [{"text": GRAMMAR}]}, "tools": tools,
                 "contents": [{"role": "user", "parts": parts}]})
    base = {"openrouter": "https://openrouter.ai/api/v1",
            "openai-compatible": settings.planner_base_url}[vendor]
    def img(b64):
        return {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64}}
    content = [{"type": "text", "text": prompt}, img(image),
               *([{"type": "text", "text": caption}, img(zoom_b64)] if zoom_b64 else [])]
    return (base.rstrip("/") + "/chat/completions", {"Authorization": f"Bearer {key}"} if key else {},
            {"model": model, "stream": True, "tools": tools, "tool_choice": "auto",
             "stream_options": {"include_usage": True},
             "messages": [{"role": "system", "content": GRAMMAR}, {"role": "user", "content": content}]})


def _num(val, as_float=False):
    if isinstance(val, (int, float)) and not isinstance(val, bool) and val >= 0:
        return float(val) if as_float else int(val)
    return None


def _parse_args(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or len(raw) > MAX_TOOL_ARG_CHARS:
        raise ValueError("invalid tool call arguments")
    parsed = json.loads(raw) if raw.strip() else {}
    if not isinstance(parsed, dict):
        raise ValueError("invalid tool call arguments")
    return parsed


class _StreamParser:
    def __init__(self, vendor: str):
        self.vendor = vendor
        self.blocks: dict[int, dict] = {}
        self.chat_tools: dict[int, dict] = {}
        self.emitted: set[str] = set()
        self.usage: dict = {}

    def _note_usage(self, **fields):
        for k, v in fields.items():
            if v is not None:
                self.usage[k] = v

    def usage_dict(self) -> dict | None:
        if not self.usage:
            return None
        return {"input_tokens": self.usage.get("input_tokens", 0),
                "cached_tokens": self.usage.get("cached_tokens", 0),
                "output_tokens": self.usage.get("output_tokens", 0),
                "provider_cost_usd": self.usage.get("provider_cost_usd")}

    def flush_chat_tools(self) -> list[ToolCall]:
        out = [ToolCall(self.chat_tools[i]["name"], _parse_args("".join(self.chat_tools[i]["chunks"])))
               for i in sorted(self.chat_tools)]
        self.chat_tools.clear()
        return out

    def _emit_openai_fn(self, item, fallback_key: str) -> ToolCall | None:
        if not isinstance(item, dict) or item.get("type") != "function_call":
            return None
        key = str(item.get("id") or item.get("call_id") or fallback_key)
        if key in self.emitted:
            return None
        self.emitted.add(key)
        return ToolCall(str(item.get("name") or ""), _parse_args(item.get("arguments", "{}")))

    def feed(self, event: dict, event_name: str | None = None) -> tuple[list[str | ToolCall], bool]:
        if "error" in event:
            raise ValueError("planner stream failed")
        if self.vendor == "openai":
            return self._openai(event, event_name)
        if self.vendor == "anthropic":
            return self._anthropic(event, event_name)
        if self.vendor == "gemini":
            return self._gemini(event)
        return self._chat(event)

    def _openai(self, event: dict, event_name: str | None):
        kind = event.get("type") or event_name
        if kind in OPENAI_RESPONSE_ERRORS:
            raise ValueError("planner stream failed")
        items: list[str | ToolCall] = []
        if kind == "response.output_text.delta":
            if isinstance(delta := event.get("delta"), str) and delta:
                items.append(delta)
        elif kind == "response.output_item.done":
            if tool := self._emit_openai_fn(event.get("item"), str(len(self.emitted))):
                items.append(tool)
        elif kind == "response.completed":
            resp = event.get("response") or {}
            for pos, item in enumerate(resp.get("output") or ()):
                if tool := self._emit_openai_fn(item, f"out-{pos}"):
                    items.append(tool)
            if isinstance(u := resp.get("usage"), dict):
                self._note_usage(
                    input_tokens=_num(u.get("input_tokens")),
                    cached_tokens=_num((u.get("input_tokens_details") or {}).get("cached_tokens")),
                    output_tokens=_num(u.get("output_tokens")),
                )
            return items, True
        return items, False

    def _anthropic(self, event: dict, event_name: str | None):
        kind = event.get("type") or event_name
        items: list[str | ToolCall] = []
        if kind in ("message_start", "message_delta"):
            u = ((event.get("message") or {}).get("usage") if kind == "message_start" else event.get("usage"))
            if isinstance(u, dict):
                self._note_usage(input_tokens=_num(u.get("input_tokens")),
                                 cached_tokens=_num(u.get("cache_read_input_tokens")),
                                 output_tokens=_num(u.get("output_tokens")))
        elif kind == "content_block_start":
            block = event.get("content_block") or {}
            if block.get("type") == "tool_use":
                self.blocks[int(event.get("index", 0))] = {
                    "name": str(block.get("name") or ""), "chunks": [],
                    "size": 0, "initial": block.get("input"),
                }
        elif kind == "content_block_stop":
            if block := self.blocks.pop(int(event.get("index", 0)), None):
                raw = "".join(block["chunks"])
                arg_src = raw if raw.strip() else (block["initial"] or {})
                items.append(ToolCall(block["name"], _parse_args(arg_src)))
        else:
            delta = event.get("delta") or {}
            if delta.get("type") == "input_json_delta":
                block, part = self.blocks.get(int(event.get("index", 0))), delta.get("partial_json")
                if block is not None and isinstance(part, str):
                    block["size"] += len(part)
                    if block["size"] > MAX_TOOL_ARG_CHARS:
                        raise ValueError("tool call arguments too large")
                    block["chunks"].append(part)
            elif isinstance(delta.get("text"), str) and delta["text"]:
                items.append(delta["text"])
        return items, False

    def _gemini(self, event: dict):
        items: list[str | ToolCall] = []
        if isinstance(um := event.get("usageMetadata"), dict):
            self._note_usage(input_tokens=_num(um.get("promptTokenCount")),
                             cached_tokens=_num(um.get("cachedContentTokenCount")),
                             output_tokens=_num(um.get("candidatesTokenCount")))
        for cand in (event.get("candidates") or ())[:1]:
            for part in (cand.get("content") or {}).get("parts") or ():
                if part.get("thought"):
                    continue
                if isinstance(fc := part.get("functionCall"), dict):
                    items.append(ToolCall(str(fc.get("name") or ""), _parse_args(fc.get("args") or {})))
                elif isinstance(part.get("text"), str) and part["text"]:
                    items.append(part["text"])
        return items, False

    def _chat(self, event: dict):
        items: list[str | ToolCall] = []
        if isinstance(u := event.get("usage"), dict):
            inp = u.get("prompt_tokens") if u.get("prompt_tokens") is not None else u.get("input_tokens")
            out = (u.get("completion_tokens") if u.get("completion_tokens") is not None
                   else u.get("output_tokens"))
            self._note_usage(input_tokens=_num(inp), output_tokens=_num(out),
                             cached_tokens=_num((u.get("prompt_tokens_details") or {}).get("cached_tokens")),
                             provider_cost_usd=_num(u.get("cost"), as_float=True))
        if choices := (event.get("choices") or ()):
            choice, delta = choices[0], choices[0].get("delta") or {}
            if isinstance(delta.get("content"), str) and delta["content"]:
                items.append(delta["content"])
            for tc in delta.get("tool_calls") or ():
                idx = int(tc.get("index", 0))
                entry = self.chat_tools.setdefault(idx, {"name": "", "chunks": [], "size": 0})
                fn = tc.get("function") or {}
                if isinstance(fn.get("name"), str) and fn["name"]:
                    entry["name"] += fn["name"]
                if isinstance(fn.get("arguments"), str) and fn["arguments"]:
                    entry["size"] += len(fn["arguments"])
                    if entry["size"] > MAX_TOOL_ARG_CHARS:
                        raise ValueError("tool call arguments too large")
                    entry["chunks"].append(fn["arguments"])
            if choice.get("finish_reason") and self.chat_tools:
                items.extend(self.flush_chat_tools())
        return items, False


def _emit_usage(on_usage, parser: _StreamParser) -> None:
    if on_usage is not None and (usage := parser.usage_dict()):
        with suppress(Exception):
            on_usage(usage)


async def stream_plan(client, settings, prompt, jpeg, *, zoom_jpeg=None, zoom_region=None, on_usage=None):
    vendor, model = settings.planner_model.split(":", 1)
    if vendor == "fake":
        yield 'say "Ready"\n'
        yield 'done "Complete"\n'
        return
    image = base64.b64encode(jpeg).decode("ascii")
    zoom_b64 = base64.b64encode(zoom_jpeg).decode("ascii") if zoom_jpeg else None
    url, headers, body = _request(settings, vendor, model, prompt, image, zoom_b64, zoom_region)
    parser, event_name, completed = _StreamParser(vendor), None, False
    async with client.stream("POST", url, headers=headers, json=body) as response:
        response.raise_for_status()
        async for line in response.aiter_lines():
            if not line:
                event_name = None
            elif line.startswith("event:"):
                event_name = line[6:].strip()
            elif line.startswith("data:"):
                data = line[5:].strip()
                if data == "[DONE]":
                    for tool in parser.flush_chat_tools():
                        yield tool
                    _emit_usage(on_usage, parser)
                    return
                if not data:
                    continue
                items, done = parser.feed(json.loads(data), event_name)
                for item in items:
                    yield item
                if done:
                    _emit_usage(on_usage, parser)
                    completed = True
                    return
    for tool in parser.flush_chat_tools():
        yield tool
    _emit_usage(on_usage, parser)
    if vendor == "openai" and not completed:
        raise ValueError("planner stream truncated")
