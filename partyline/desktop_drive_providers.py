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
_CHAT_TOOL_FINISH = frozenset({"tool_calls", "stop", "function_call"})
_CHAT_BAD_FINISH, _ANTHROPIC_BAD_STOP = {"length", "content_filter"}, {"max_tokens", "refusal"}
_ANTHROPIC_GOOD_STOP = frozenset({"tool_use", "end_turn", "stop_sequence"})
_GEMINI_BAD_FINISH = frozenset({"MAX_TOKENS", "SAFETY", "RECITATION", "MALFORMED_FUNCTION_CALL"})
MAX_TOOL_ARG_CHARS = 32768


class MissingProviderKeyError(ValueError):
    def __init__(self, vendor: str):
        self.vendor = vendor
        super().__init__(f"missing provider key for {vendor}")


def _zoom_caption(region: dict | None) -> str:
    if not isinstance(region, dict):
        return "Zoomed high-resolution crop. Still use full-screen pixel coordinates for all actions."
    x, y, w, h = region.get("x", 0), region.get("y", 0), region.get("width", 0), region.get("height", 0)
    return (f"Zoomed high-resolution crop covering full-screen rectangle x={x}, y={y}, width={w}, "
            f"height={h}. Map all click, drag, scroll, and zoom coordinates back to full-screen pixels.")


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
                 "tools": tools, "tool_choice": "auto", "input": [
                     {"role": "system", "content": [{"type": "input_text", "text": GRAMMAR}]},
                     {"role": "user", "content": user}]})
    if vendor == "anthropic":
        content = [_img_part(vendor, image), *zoom_items, {"type": "text", "text": prompt}]
        return ("https://api.anthropic.com/v1/messages",
                {"x-api-key": key, "anthropic-version": "2023-06-01"},
                {"model": model, "stream": True, "system": GRAMMAR, "max_tokens": 1024,
                 "tools": tools, "tool_choice": {"type": "auto"},
                 "messages": [{"role": "user", "content": content}]})
    if vendor == "gemini":
        parts = [_img_part(vendor, image), *zoom_items, {"text": prompt}]
        return ("https://generativelanguage.googleapis.com/v1beta/models/"
                + quote(model, safe="") + ":streamGenerateContent?alt=sse", {"x-goog-api-key": key},
                {"systemInstruction": {"parts": [{"text": GRAMMAR}]}, "tools": tools,
                 "contents": [{"role": "user", "parts": parts}]})
    base = "https://openrouter.ai/api/v1" if vendor == "openrouter" else settings.planner_base_url
    content = [{"type": "text", "text": prompt}, _img_part(vendor, image), *zoom_items]
    return (base.rstrip("/") + "/chat/completions", {"Authorization": f"Bearer {key}"} if key else {},
            {"model": model, "stream": True, "tools": tools, "tool_choice": "auto",
             "stream_options": {"include_usage": True},
             "messages": [{"role": "system", "content": GRAMMAR}, {"role": "user", "content": content}]})


def _num(val, as_float=False):
    valid = isinstance(val, (int, float)) and not isinstance(val, bool) and val >= 0
    return (float(val) if as_float else int(val)) if valid else None


def _parse_args(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or len(raw) > MAX_TOOL_ARG_CHARS:
        raise ValueError("invalid tool call arguments")
    parsed = json.loads(raw) if raw.strip() else {}
    if not isinstance(parsed, dict):
        raise ValueError("invalid tool call arguments")
    return parsed


def _append_chunk(entry: dict, part) -> None:
    if isinstance(part, str) and part:
        entry["size"] += len(part)
        if entry["size"] > MAX_TOOL_ARG_CHARS:
            raise ValueError("tool call arguments too large")
        entry["chunks"].append(part)


class _StreamParser:
    def __init__(self, vendor: str):
        self.vendor, self.blocks, self.chat_tools = vendor, {}, {}
        self.emitted, self.ready, self.usage, self.saw_tool = set(), [], {}, False

    def _note_usage(self, **fields):
        self.usage.update({k: v for k, v in fields.items() if v is not None})

    def usage_dict(self) -> dict | None:
        if not (u := self.usage):
            return None
        return {"input_tokens": u.get("input_tokens", 0), "cached_tokens": u.get("cached_tokens", 0),
                "output_tokens": u.get("output_tokens", 0), "provider_cost_usd": u.get("provider_cost_usd")}

    def flush_chat_tools(self) -> list[ToolCall]:
        out = [ToolCall(self.chat_tools[i]["name"], _parse_args("".join(self.chat_tools[i]["chunks"])))
               for i in sorted(self.chat_tools)]
        self.chat_tools.clear()
        return out

    def has_pending_tools(self) -> bool:
        return bool(self.chat_tools or self.blocks or self.ready)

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
        if self.vendor in ("openai", "anthropic"):
            return (self._openai if self.vendor == "openai" else self._anthropic)(event, event_name)
        return (self._gemini if self.vendor == "gemini" else self._chat)(event)

    def _openai(self, event: dict, event_name: str | None):
        kind = event.get("type") or event_name
        if kind in OPENAI_RESPONSE_ERRORS:
            raise ValueError("planner stream failed")
        items: list[str | ToolCall] = []
        if kind == "response.output_text.delta":
            if not self.saw_tool and isinstance(delta := event.get("delta"), str) and delta:
                items.append(delta)
        elif kind == "response.output_item.added":
            self.saw_tool = self.saw_tool or (event.get("item") or {}).get("type") == "function_call"
        elif kind == "response.output_item.done":
            if tool := self._emit_openai_fn(event.get("item"), str(len(self.emitted))):
                self.saw_tool = True
                self.ready.append(tool)
        elif kind == "response.completed":
            resp = event.get("response") or {}
            for pos, item in enumerate(resp.get("output") or ()):
                if tool := self._emit_openai_fn(item, f"out-{pos}"):
                    self.ready.append(tool)
            items, self.ready = list(self.ready), []
            if isinstance(u := resp.get("usage"), dict):
                cached = (u.get("input_tokens_details") or {}).get("cached_tokens")
                self._note_usage(input_tokens=_num(u.get("input_tokens")), cached_tokens=_num(cached),
                                 output_tokens=_num(u.get("output_tokens")))
            return items, True
        return items, False

    def _anthropic(self, event: dict, event_name: str | None):
        kind, items = event.get("type") or event_name, []
        if kind in ("message_start", "message_delta"):
            u = (event.get("message") or {}).get("usage") if kind == "message_start" else event.get("usage")
            if isinstance(u, dict):
                self._note_usage(input_tokens=_num(u.get("input_tokens")),
                                 cached_tokens=_num(u.get("cache_read_input_tokens")),
                                 output_tokens=_num(u.get("output_tokens")))
            if kind == "message_delta" and (reason := (event.get("delta") or {}).get("stop_reason")):
                if reason in _ANTHROPIC_BAD_STOP or (self.ready and reason not in _ANTHROPIC_GOOD_STOP):
                    raise ValueError("planner stream failed")
                if reason in _ANTHROPIC_GOOD_STOP and self.ready:
                    items, self.ready = list(self.ready), []
        elif kind == "content_block_start":
            block = event.get("content_block") or {}
            if block.get("type") == "tool_use":
                self.saw_tool = True
                idx = int(event.get("index", 0))
                self.blocks[idx] = {"name": str(block.get("name") or ""), "chunks": [],
                                    "size": 0, "initial": block.get("input")}
        elif kind == "content_block_stop":
            if block := self.blocks.pop(int(event.get("index", 0)), None):
                raw = "".join(block["chunks"])
                arg = _parse_args(raw if raw.strip() else (block["initial"] or {}))
                self.ready.append(ToolCall(block["name"], arg))
        else:
            delta = event.get("delta") or {}
            if delta.get("type") == "input_json_delta":
                if (block := self.blocks.get(int(event.get("index", 0)))) is not None:
                    _append_chunk(block, delta.get("partial_json"))
            elif not self.saw_tool and isinstance(delta.get("text"), str) and delta["text"]:
                items.append(delta["text"])
        return items, False

    def _gemini(self, event: dict):
        items: list[str | ToolCall] = []
        if isinstance(um := event.get("usageMetadata"), dict):
            self._note_usage(input_tokens=_num(um.get("promptTokenCount")),
                             cached_tokens=_num(um.get("cachedContentTokenCount")),
                             output_tokens=_num(um.get("candidatesTokenCount")))
        for cand in (event.get("candidates") or ())[:1]:
            if cand.get("finishReason") in _GEMINI_BAD_FINISH:
                raise ValueError("planner stream failed")
            for part in (cand.get("content") or {}).get("parts") or ():
                if part.get("thought"):
                    continue
                if isinstance(fc := part.get("functionCall"), dict):
                    self.saw_tool = True
                    items.append(ToolCall(str(fc.get("name") or ""), _parse_args(fc.get("args") or {})))
                elif not self.saw_tool and isinstance(part.get("text"), str) and part["text"]:
                    items.append(part["text"])
        return items, False

    def _chat(self, event: dict):
        items: list[str | ToolCall] = []
        if isinstance(u := event.get("usage"), dict):
            inp = u["prompt_tokens"] if u.get("prompt_tokens") is not None else u.get("input_tokens")
            out = u["completion_tokens"] if u.get("completion_tokens") is not None else u.get("output_tokens")
            self._note_usage(input_tokens=_num(inp), output_tokens=_num(out),
                             cached_tokens=_num((u.get("prompt_tokens_details") or {}).get("cached_tokens")),
                             provider_cost_usd=_num(u.get("cost"), as_float=True))
        if choices := (event.get("choices") or ()):
            choice, delta = choices[0], choices[0].get("delta") or {}
            for tc in delta.get("tool_calls") or ():
                self.saw_tool = True
                entry = self.chat_tools.setdefault(int(tc.get("index", 0)),
                                                   {"name": "", "chunks": [], "size": 0})
                fn = tc.get("function") or {}
                if isinstance(fn.get("name"), str) and fn["name"]:
                    entry["name"] += fn["name"]
                _append_chunk(entry, fn.get("arguments"))
            if not self.saw_tool and isinstance(delta.get("content"), str) and delta["content"]:
                items.append(delta["content"])
            if reason := choice.get("finish_reason"):
                if reason in _CHAT_BAD_FINISH or (self.chat_tools and reason not in _CHAT_TOOL_FINISH):
                    raise ValueError("planner stream failed")
                items.extend(self.flush_chat_tools())
        return items, False


def _emit_usage(on_usage, parser: _StreamParser) -> None:
    if on_usage is not None and (usage := parser.usage_dict()):
        with suppress(Exception):
            on_usage(usage)


async def stream_plan(client, settings, prompt, jpeg, *, zoom_jpeg=None, zoom_region=None, on_usage=None):
    vendor, model = settings.planner_model.split(":", 1)
    if vendor == "fake":
        yield 'say "Ready"\ndone "Complete"\n'
        return
    image = base64.b64encode(jpeg).decode("ascii")
    zoom_b64 = base64.b64encode(zoom_jpeg).decode("ascii") if zoom_jpeg else None
    url, headers, body = _request(settings, vendor, model, prompt, image, zoom_b64, zoom_region)
    fallback = ({k: v for k, v in body.items() if k not in ("tools", "tool_choice", "stream_options")}
                if vendor == "openai-compatible" else None)
    for attempt in (body, fallback) if fallback is not None else (body,):
        parser, event_name = _StreamParser(vendor), None
        completed = usage_sent = failed = False
        try:
            async with client.stream("POST", url, headers=headers, json=attempt) as response:
                if fallback is not None and attempt is body and response.status_code in (400, 422):
                    continue
                response.raise_for_status()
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
                        if done and not usage_sent and parser.usage:
                            _emit_usage(on_usage, parser)
                            usage_sent = True
                        for item in items:
                            yield item
                        if done:
                            completed = True
                            break
            if parser.has_pending_tools() or (vendor == "openai" and not completed):
                raise ValueError("planner stream truncated")
            return
        except Exception:
            failed = True
            raise
        finally:
            if not failed and not usage_sent:
                _emit_usage(on_usage, parser)
