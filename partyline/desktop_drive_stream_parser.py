"""Stateful SSE parser for planner tool calls, deferred text fallback, and usage."""

from __future__ import annotations

import json

from .desktop_drive_tools import ToolCall

OPENAI_RESPONSE_ERRORS = {"error", "response.failed", "response.incomplete", "response.refusal.done"}
_CHAT_TOOL_FINISH = frozenset({"tool_calls", "stop", "function_call"})
_CHAT_BAD_FINISH = frozenset({"length", "content_filter"})
_ANTHROPIC_GOOD_STOP = frozenset({"tool_use", "end_turn", "stop_sequence"})
_ANTHROPIC_BAD_STOP = frozenset({"max_tokens", "refusal"})
_GEMINI_BAD_FINISH = frozenset({"MAX_TOKENS", "SAFETY", "RECITATION", "MALFORMED_FUNCTION_CALL"})
MAX_TOOL_ARG_CHARS = 32768


def _num(val, as_float: bool = False):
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


class StreamParser:
    def __init__(self, vendor: str, *, tools_enabled: bool = True):
        self.vendor, self.tools_enabled = vendor, tools_enabled
        self.blocks: dict[int, dict] = {}
        self.chat_tools: dict[int, dict] = {}
        self.emitted: set[str] = set()
        self.ready: list[ToolCall] = []
        self.usage: dict = {}
        self.saw_tool = False
        self.text_buf: list[str] = []
        self.text_size = 0

    def _mark_tool(self) -> None:
        self.saw_tool = True
        self.text_buf.clear()

    def _add_text(self, text, items: list) -> None:
        if self.saw_tool or not isinstance(text, str) or not text:
            return
        if not self.tools_enabled:
            items.append(text)
            return
        self.text_size += len(text)
        if self.text_size > MAX_TOOL_ARG_CHARS:
            raise ValueError("planner turn too large")
        self.text_buf.append(text)

    def flush_text(self) -> list[str]:
        out = [] if self.saw_tool else list(self.text_buf)
        self.text_buf.clear()
        return out

    def _note_usage(self, **fields) -> None:
        self.usage.update({k: v for k, v in fields.items() if v is not None})

    def usage_dict(self) -> dict | None:
        if not (u := self.usage):
            return None
        return {
            "input_tokens": u.get("input_tokens", 0),
            "cached_tokens": u.get("cached_tokens", 0),
            "output_tokens": u.get("output_tokens", 0),
            "provider_cost_usd": u.get("provider_cost_usd"),
        }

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
        if self.vendor == "openai":
            return self._openai(event, event_name)
        if self.vendor == "anthropic":
            return self._anthropic(event, event_name)
        if self.vendor == "gemini":
            return self._gemini(event)
        return self._chat(event)

    def _openai(self, event: dict, event_name: str | None):
        kind, items = event.get("type") or event_name, []
        if kind in OPENAI_RESPONSE_ERRORS:
            raise ValueError("planner stream failed")
        if kind == "response.output_text.delta":
            self._add_text(event.get("delta"), items)
        elif kind == "response.output_item.added":
            if (event.get("item") or {}).get("type") == "function_call":
                self._mark_tool()
        elif kind == "response.output_item.done":
            if tool := self._emit_openai_fn(event.get("item"), str(len(self.emitted))):
                self._mark_tool()
                self.ready.append(tool)
        elif kind == "response.completed":
            resp = event.get("response") or {}
            for pos, item in enumerate(resp.get("output") or ()):
                if tool := self._emit_openai_fn(item, f"out-{pos}"):
                    self._mark_tool()
                    self.ready.append(tool)
            items, self.ready = (list(self.ready) if self.saw_tool else self.flush_text()), []
            if isinstance(u := resp.get("usage"), dict):
                cached = (u.get("input_tokens_details") or {}).get("cached_tokens")
                self._note_usage(
                    input_tokens=_num(u.get("input_tokens")),
                    cached_tokens=_num(cached),
                    output_tokens=_num(u.get("output_tokens")),
                )
            return items, True
        return items, False

    def _anthropic(self, event: dict, event_name: str | None):
        kind, items = event.get("type") or event_name, []
        if kind in ("message_start", "message_delta"):
            u = (event.get("message") or {}).get("usage") if kind == "message_start" else event.get("usage")
            if isinstance(u, dict):
                self._note_usage(
                    input_tokens=_num(u.get("input_tokens")),
                    cached_tokens=_num(u.get("cache_read_input_tokens")),
                    output_tokens=_num(u.get("output_tokens")),
                )
            if kind == "message_delta" and (reason := (event.get("delta") or {}).get("stop_reason")):
                if reason in _ANTHROPIC_BAD_STOP or (self.ready and reason not in _ANTHROPIC_GOOD_STOP):
                    raise ValueError("planner stream failed")
                if reason in _ANTHROPIC_GOOD_STOP:
                    items, self.ready = (list(self.ready) if self.saw_tool else self.flush_text()), []
        elif kind == "content_block_start":
            block = event.get("content_block") or {}
            if block.get("type") == "tool_use":
                self._mark_tool()
                idx = int(event.get("index", 0))
                self.blocks[idx] = {
                    "name": str(block.get("name") or ""), "chunks": [],
                    "size": 0, "initial": block.get("input"),
                }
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
            else:
                self._add_text(delta.get("text"), items)
        return items, False

    def _gemini(self, event: dict):
        items: list[str | ToolCall] = []
        if isinstance(um := event.get("usageMetadata"), dict):
            self._note_usage(
                input_tokens=_num(um.get("promptTokenCount")),
                cached_tokens=_num(um.get("cachedContentTokenCount")),
                output_tokens=_num(um.get("candidatesTokenCount")),
            )
        for cand in (event.get("candidates") or ())[:1]:
            if cand.get("finishReason") in _GEMINI_BAD_FINISH:
                raise ValueError("planner stream failed")
            for part in (cand.get("content") or {}).get("parts") or ():
                if part.get("thought"):
                    continue
                if isinstance(fc := part.get("functionCall"), dict):
                    self._mark_tool()
                    items.append(ToolCall(str(fc.get("name") or ""), _parse_args(fc.get("args") or {})))
                else:
                    self._add_text(part.get("text"), items)
        return items, False

    def _chat(self, event: dict):
        items: list[str | ToolCall] = []
        if isinstance(u := event.get("usage"), dict):
            inp = u["prompt_tokens"] if u.get("prompt_tokens") is not None else u.get("input_tokens")
            out = u["completion_tokens"] if u.get("completion_tokens") is not None else u.get("output_tokens")
            self._note_usage(
                input_tokens=_num(inp), output_tokens=_num(out),
                cached_tokens=_num((u.get("prompt_tokens_details") or {}).get("cached_tokens")),
                provider_cost_usd=_num(u.get("cost"), as_float=True),
            )
        if choices := (event.get("choices") or ()):
            choice, delta = choices[0], choices[0].get("delta") or {}
            for tc in delta.get("tool_calls") or ():
                self._mark_tool()
                entry = self.chat_tools.setdefault(
                    int(tc.get("index", 0)), {"name": "", "chunks": [], "size": 0},
                )
                fn = tc.get("function") or {}
                if isinstance(fn.get("name"), str) and fn["name"]:
                    entry["name"] += fn["name"]
                _append_chunk(entry, fn.get("arguments"))
            self._add_text(delta.get("content"), items)
            if reason := choice.get("finish_reason"):
                if reason in _CHAT_BAD_FINISH or (self.chat_tools and reason not in _CHAT_TOOL_FINISH):
                    raise ValueError("planner stream failed")
                items.extend(self.flush_chat_tools())
        return items, False
