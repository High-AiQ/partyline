"""Stateful MCP response diet for desktop_look and desktop_act snapshots.

Tracks per-session click watermarks and UIA element baselines (bounded to at most
MAX_SESSIONS sessions) so consecutive calls avoid repeating stale clicks, noise keys,
or unchanged UIA control lists.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
import json
import re

MAX_SESSIONS = 8
MAX_SUMMARY_ELEMENTS = 10
MAX_NO_TS_SIGS = 64
DIFF_RATIO_THRESHOLD = 0.6

_FLAGS_RE = re.compile(r"\s+\[([^\]]+)\]$")
_VALUE_RE = re.compile(r' ="(.*)"$')
_ALERT_ROLES = frozenset({"alert", "alertdialog", "dialog", "infobar", "notification", "statusbar"})
_ALERT_WORD_RE = re.compile(
    r"\b(alert|dialog|error|warning|failed|invalid|denied|exception)\b", re.IGNORECASE
)


@dataclass
class _SessionState:
    last_click_ts: float | None = None
    last_click_sigs: set[str] = field(default_factory=set)
    seen_no_ts_sigs: OrderedDict[str, None] = field(default_factory=OrderedDict)
    page_key: tuple[str, str, str] | None = None
    baseline: list[str] | None = None


def _click_ts(event) -> float | None:
    if isinstance(event, dict):
        ts = event.get("ts")
        if isinstance(ts, (int, float)) and not isinstance(ts, bool):
            return float(ts)
    return None


def _click_signature(event) -> str:
    if isinstance(event, dict):
        stable = {key: val for key, val in event.items() if key != "age_s"}
        return json.dumps(stable, sort_keys=True, separators=(",", ":"), default=str)
    return json.dumps(event, sort_keys=True, separators=(",", ":"), default=str)


def _watermark_clicks(state: _SessionState, value: dict) -> None:
    clicks = value.get("user_clicks")
    if not isinstance(clicks, list):
        return
    fresh = []
    for event in clicks:
        ts = _click_ts(event)
        sig = _click_signature(event)
        if ts is not None:
            if state.last_click_ts is None or ts > state.last_click_ts:
                fresh.append((ts, sig, event))
            elif ts == state.last_click_ts and sig not in state.last_click_sigs:
                fresh.append((ts, sig, event))
        elif sig not in state.seen_no_ts_sigs:
            fresh.append((None, sig, event))

    for ts, sig, _ in fresh:
        if ts is not None:
            if state.last_click_ts is None or ts > state.last_click_ts:
                state.last_click_ts = ts
                state.last_click_sigs = {sig}
            elif ts == state.last_click_ts:
                state.last_click_sigs.add(sig)
        else:
            state.seen_no_ts_sigs[sig] = None
            while len(state.seen_no_ts_sigs) > MAX_NO_TS_SIGS:
                state.seen_no_ts_sigs.popitem(last=False)

    if fresh:
        value["user_clicks"] = [event for _, _, event in fresh]
    else:
        value.pop("user_clicks", None)


def _is_document(line: str) -> bool:
    return line == "Document" or line.startswith("Document ")


def _is_focused(line: str) -> bool:
    match = _FLAGS_RE.search(line)
    return bool(match and "focused" in match.group(1).split(","))


def _is_alert_like(line: str) -> bool:
    role = line.split(" ", 1)[0].lower()
    return role in _ALERT_ROLES or bool(_ALERT_WORD_RE.search(line))


def _summarize_elements(elements: list[str]) -> list[str]:
    high = [line for line in elements
            if _is_document(line) or _is_focused(line) or _is_alert_like(line)]
    if len(high) <= MAX_SUMMARY_ELEMENTS:
        return high
    picked = []
    seen = set()
    for predicate in (_is_document, _is_focused, _is_alert_like):
        for line in high:
            if len(picked) >= MAX_SUMMARY_ELEMENTS:
                return picked
            if line not in seen and predicate(line):
                seen.add(line)
                picked.append(line)
    return picked


def _window_title(value: dict) -> str:
    window = value.get("window")
    if isinstance(window, dict):
        title = window.get("title") or window.get("name") or ""
        return title if isinstance(title, str) else ""
    return ""


def _document_url(elements: list[str]) -> str:
    for line in elements:
        if _is_document(line):
            body = _FLAGS_RE.sub("", line)
            match = _VALUE_RE.search(body)
            return match.group(1) if match else ""
    return ""


class DesktopMcpFormatter:
    """Per-process stateful desktop MCP response formatter keyed by session_id."""

    def __init__(self, max_sessions: int = MAX_SESSIONS):
        self._max_sessions = max(1, int(max_sessions))
        self._sessions: OrderedDict[str, _SessionState] = OrderedDict()

    def reset(self) -> None:
        self._sessions.clear()

    def _session_for(self, value: dict) -> tuple[str, _SessionState] | tuple[None, None]:
        sid = value.get("session_id")
        if not isinstance(sid, str) or not sid:
            return None, None
        state = self._sessions.get(sid)
        if state is not None:
            self._sessions.move_to_end(sid)
            return sid, state
        state = _SessionState()
        self._sessions[sid] = state
        while len(self._sessions) > self._max_sessions:
            self._sessions.popitem(last=False)
        return sid, state

    def trim_noise(self, value: dict, *, op: str | None = None) -> None:
        if op == "desktop_act" and value.get("ok") is True and not value.get("paused_by_user"):
            value.pop("executed", None)
        file_ref = value.get("file")
        if isinstance(file_ref, dict) and "id" in file_ref:
            value["file"] = {"id": file_ref["id"]}
        _, state = self._session_for(value)
        if state is not None:
            _watermark_clicks(state, value)

    def format_elements(self, value: dict, *, op: str | None = None, explicit_image: bool = False,
                        explicit_elements: bool = False, cropped: bool = False) -> None:
        elements = value.get("elements")
        if not isinstance(elements, list) or value.get("elements_error"):
            return
        if not all(isinstance(line, str) for line in elements):
            return
        if explicit_image and not explicit_elements:
            value["elements"] = _summarize_elements(elements)
            value["elements_mode"] = "summary"
            return
        if cropped:
            return
        sid, state = self._session_for(value)
        if state is None or sid is None:
            return
        page_key = (sid, _window_title(value), _document_url(elements))
        if op == "desktop_look":
            state.page_key, state.baseline = page_key, list(elements)
            return
        if op != "desktop_act":
            return
        if state.baseline is not None and state.page_key == page_key:
            prev = state.baseline
            prev_set, curr_set = set(prev), set(elements)
            added = [e for e in elements if e not in prev_set]
            removed = [e for e in prev if e not in curr_set]
            state.baseline = list(elements)
            if not added and not removed:
                value.pop("elements", None)
                value["elements_unchanged"] = True
            elif len(added) + len(removed) < int(len(elements) * DIFF_RATIO_THRESHOLD):
                value.pop("elements", None)
                value["elements_diff"] = {"added": added, "removed": removed}
            return
        state.page_key, state.baseline = page_key, list(elements)

    def format(self, value: dict, *, op: str | None = None, explicit_image: bool = False,
               explicit_elements: bool = False, cropped: bool = False) -> dict:
        self.trim_noise(value, op=op)
        self.format_elements(value, op=op, explicit_image=explicit_image,
                             explicit_elements=explicit_elements, cropped=cropped)
        return value


default_formatter = DesktopMcpFormatter()


def reset_tracker() -> None:
    default_formatter.reset()
