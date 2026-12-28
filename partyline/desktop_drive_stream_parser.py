"""Stateful SSE parser for planner tool calls, deferred text fallback, and usage."""

from __future__ import annotations

import json

from .desktop_drive_problems import PlannerStreamError
from .desktop_drive_tools import ToolCall
from .desktop_drive_usage import extract_provider_usage

__all__ = ["MAX_TOOL_ARG_CHARS", "OPENAI_RESPONSE_ERRORS", "PlannerStreamError", "StreamParser"]

OPENAI_RESPONSE_ERRORS = {"error", "response.failed", "response.incomplete", "response.refusal.done"}
_BAD_FINISH_LENGTH = frozenset({"length", "max_tokens", "MAX_TOKENS"})
_BAD_FINISH_FILTER = frozenset({"content_filter", "refusal", "SAFETY", "RECITATION"})
_CHAT_TOOL_FINISH = frozenset({"tool_calls", "stop", "function_call"})
_CHAT_BAD_FINISH = _BAD_FINISH_LENGTH | _BAD_FINISH_FILTER
_ANTHROPIC_GOOD_STOP = frozenset({"tool_use", "end_turn", "stop_sequence"})
_ANTHROPIC_BAD_STOP = frozenset({"max_tokens", "refusal"})
_GEMINI_BAD_FINISH = frozenset({"MAX_TOKENS", "SAFETY", "RECITATION", "MALFORMED_FUNCTION_CALL"})
MAX_TOOL_ARG_CHARS = 32768


def _finish_error_reason(reason) -> str:
    if reason in _BAD_FINISH_LENGTH:
        return "bad_finish_length"
    if reason in _BAD_FINISH_FILTER:
        return "bad_finish_filter"
    return "bad_finish_other"


def _parse_object_args(raw) -> dict:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise PlannerStreamError("invalid tool call arguments", reason="bad_tool_args_type")
    return raw


def _parse_args(raw) -> dict:
    if not isinstance(raw, str):
        raise PlannerStreamError("invalid tool call arguments", reason="bad_tool_args_type")
    if len(raw) > MAX_TOOL_ARG_CHARS:
        raise PlannerStreamError("tool call arguments too large", reason="bad_tool_args_size")
    try:
        parsed = json.loads(raw) if raw.strip() else {}
    except ValueError as exc:
        raise PlannerStreamError("invalid tool call arguments", reason="bad_tool_args_json") from exc
    if not isinstance(parsed, dict):
        raise PlannerStreamError("invalid tool call arguments", reason="bad_tool_args_type")
    return parsed


def _append_chunk(entry: dict, part) -> None:
    if part is None or part == "":
        return
    if not isinstance(part, str):
        raise PlannerStreamError("invalid tool call arguments", reason="bad_tool_args_type")
    entry["size"] += len(part)
    if entry["size"] > MAX_TOOL_ARG_CHARS:
        raise PlannerStreamError("tool call arguments too large", reason="bad_tool_args_size")
    entry["chunks"].append(part)


def _try_parse_ready_args(entry: dict) -> dict | None:
    if not entry["name"]:
        return None
    raw = "".join(entry["chunks"]).strip()
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


class StreamParser:
    def __init__(self, vendor: str, *, tools_enabled: bool = True):
        self.vendor, self.tools_enabled = vendor, tools_enabled
        self.blocks: dict[int, dict] = {}
        self.chat_tools: dict[int, dict] = {}
        self.chat_emitted: set[int] = set()
        self.chat_next_idx = 0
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
            raise PlannerStreamError("planner turn too large", reason="turn_too_large")
        self.text_buf.append(text)

    def flush_text(self) -> list[str]:
        out = [] if self.saw_tool else list(self.text_buf)
        self.text_buf.clear()
        return out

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
        indices = sorted(self.chat_tools)
        out = [ToolCall(self.chat_tools[i]["name"], _parse_args("".join(self.chat_tools[i]["chunks"])))
               for i in indices]
        self.chat_emitted.update(indices)
        if indices:
            self.chat_next_idx = max(self.chat_next_idx, indices[-1] + 1)
        self.chat_tools.clear()
        return out

    def has_pending_tools(self) -> bool:
        return bool(self.chat_tools or self.blocks or self.ready)

    def _emit_openai_fn(self, item, fallback_key: str) -> ToolCall | None:
        if not isinstance(item, dict) or item.get("type") != "function_call":
            return None
        if (status := item.get("status")) is not None and status != "completed":
            raise PlannerStreamError("planner stream failed", reason="stream_error")
        key = str(item.get("id") or item.get("call_id") or fallback_key)
        if key in self.emitted:
            return None
        self.emitted.add(key)
        return ToolCall(str(item.get("name") or ""), _parse_args(item.get("arguments", "{}")))

    def feed(self, event: dict, event_name: str | None = None) -> tuple[list[str | ToolCall], bool]:
        if event.get("error") or event.get("type") == "error" or event_name == "error":
            raise PlannerStreamError("planner stream failed", reason="stream_error")
        self.usage.update(extract_provider_usage(self.vendor, event))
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
            raise PlannerStreamError("planner stream failed", reason="stream_error")
        if kind == "response.output_text.delta":
            self._add_text(event.get("delta"), items)
        elif kind == "response.output_item.added":
            if (event.get("item") or {}).get("type") == "function_call":
                self._mark_tool()
        elif kind == "response.output_item.done":
            if tool := self._emit_openai_fn(event.get("item"), str(len(self.emitted))):
                self._mark_tool()
                items.append(tool)
        elif kind == "response.completed":
            resp = event.get("response") or {}
            for pos, item in enumerate(resp.get("output") or ()):
                if tool := self._emit_openai_fn(item, f"out-{pos}"):
                    self._mark_tool()
                    items.append(tool)
            if not self.saw_tool:
                items = self.flush_text()
            return items, True
        return items, False

    def _anthropic(self, event: dict, event_name: str | None):
        kind, items = event.get("type") or event_name, []
        if kind in ("message_start", "message_delta"):
            if kind == "message_delta" and (reason := (event.get("delta") or {}).get("stop_reason")):
                if reason in _ANTHROPIC_BAD_STOP or (self.ready and reason not in _ANTHROPIC_GOOD_STOP):
                    raise PlannerStreamError("planner stream failed", reason=_finish_error_reason(reason))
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
                arg = _parse_args(raw) if raw.strip() else _parse_object_args(block["initial"])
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
        for cand in (event.get("candidates") or ())[:1]:
            if (finish := cand.get("finishReason")) in _GEMINI_BAD_FINISH:
                raise PlannerStreamError("planner stream failed", reason=_finish_error_reason(finish))
            for part in (cand.get("content") or {}).get("parts") or ():
                if part.get("thought"):
                    continue
                if isinstance(fc := part.get("functionCall"), dict):
                    self._mark_tool()
                    items.append(ToolCall(str(fc.get("name") or ""), _parse_object_args(fc.get("args"))))
                else:
                    self._add_text(part.get("text"), items)
        return items, False

    def _emit_ready_chat_tools(self, before_idx: int, items: list[str | ToolCall]) -> None:
        if any(i < self.chat_next_idx for i in self.chat_tools):
            return
        while self.chat_next_idx < before_idx and self.chat_next_idx in self.chat_tools:
            args = _try_parse_ready_args(self.chat_tools[self.chat_next_idx])
            if args is None:
                break
            entry = self.chat_tools.pop(self.chat_next_idx)
            self.chat_emitted.add(self.chat_next_idx)
            self.chat_next_idx += 1
            items.append(ToolCall(entry["name"], args))

    def _chat(self, event: dict):
        items: list[str | ToolCall] = []
        if choices := (event.get("choices") or ()):
            choice, delta = choices[0], choices[0].get("delta") or {}
            for tc in delta.get("tool_calls") or ():
                if not isinstance(tc, dict):
                    raise PlannerStreamError("invalid tool call arguments", reason="bad_tool_args_type")
                self._mark_tool()
                raw_idx = tc.get("index")
                try:
                    idx = int(raw_idx) if raw_idx is not None else 0
                except (TypeError, ValueError, OverflowError) as exc:
                    raise PlannerStreamError("invalid tool call arguments",
                                             reason="bad_tool_args_type") from exc
                if idx in self.chat_emitted:
                    raise PlannerStreamError("invalid tool call arguments", reason="bad_tool_args_type")
                fn = tc.get("function")
                if fn is None:
                    fn = {}
                if not isinstance(fn, dict):
                    raise PlannerStreamError("invalid tool call arguments", reason="bad_tool_args_type")
                entry = self.chat_tools.setdefault(idx, {"name": "", "chunks": [], "size": 0})
                if isinstance(fn.get("name"), str) and fn["name"]:
                    entry["name"] += fn["name"]
                _append_chunk(entry, fn.get("arguments"))
                self._emit_ready_chat_tools(idx, items)
            self._add_text(delta.get("content"), items)
            if reason := choice.get("finish_reason"):
                if reason in _CHAT_BAD_FINISH or (
                    (self.saw_tool or self.chat_tools) and reason not in _CHAT_TOOL_FINISH
                ):
                    raise PlannerStreamError("planner stream failed", reason=_finish_error_reason(reason))
                items.extend(self.flush_chat_tools())
        return items, False
