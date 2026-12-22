"""Stateful MCP response diet for desktop_look and desktop_act snapshots.

Tracks per-session click watermarks and UIA element baselines (bounded to
MAX_SESSIONS) so consecutive calls skip stale clicks, noise, and unchanged UIA lists.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
import json
import re

MAX_SESSIONS, MAX_SUMMARY_ELEMENTS, MAX_NO_TS_SIGS = 8, 10, 64
DIFF_RATIO_THRESHOLD, DIFF_BUDGET_BYTES = 0.6, 19_000
_FLAGS_RE = re.compile(r"\s+\[([^\]]+)\]$")
_VALUE_RE = re.compile(r' ="(.*)"$')
_ALERT_ROLES = frozenset({"alert", "alertdialog", "dialog", "infobar", "notification", "statusbar"})
_ALERT_WORD_RE = re.compile(r"\b(alert|dialog|error|warning|failed|invalid|denied|exception)\b", re.I)


@dataclass
class _SessionState:
    last_click_ts: float | None = None
    last_click_sigs: set[str] = field(default_factory=set)
    seen_no_ts_sigs: OrderedDict[str, None] = field(default_factory=OrderedDict)
    page_key: tuple[str, str, str] | None = None
    baseline: list[str] | None = None


def _click_ts(event) -> float | None:
    ts = event.get("ts") if isinstance(event, dict) else None
    return float(ts) if isinstance(ts, (int, float)) and not isinstance(ts, bool) else None


def _click_signature(event) -> str:
    stable = {k: v for k, v in event.items() if k != "age_s"} if isinstance(event, dict) else event
    return json.dumps(stable, sort_keys=True, separators=(",", ":"), default=str)


def _encoded_size(value: dict) -> int:
    return len(json.dumps(json.dumps(value, ensure_ascii=True), ensure_ascii=True))


def _watermark_clicks(state: _SessionState, value: dict) -> None:
    clicks = value.get("user_clicks")
    if not isinstance(clicks, list):
        return
    fresh = []
    for event in clicks:
        ts, sig = _click_ts(event), _click_signature(event)
        if ts is not None:
            is_new = (state.last_click_ts is None or ts > state.last_click_ts
                      or (ts == state.last_click_ts and sig not in state.last_click_sigs))
        else:
            is_new = sig not in state.seen_no_ts_sigs
        if is_new:
            fresh.append((ts, sig, event))
    for ts, sig, _ in fresh:
        if ts is not None:
            if state.last_click_ts is None or ts > state.last_click_ts:
                state.last_click_ts, state.last_click_sigs = ts, {sig}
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
    return line.split(" ", 1)[0].lower() in _ALERT_ROLES or bool(_ALERT_WORD_RE.search(line))


def _summarize_elements(elements: list[str]) -> list[str]:
    high = [ln for ln in elements if _is_document(ln) or _is_focused(ln) or _is_alert_like(ln)]
    if len(high) <= MAX_SUMMARY_ELEMENTS:
        return high
    picked, seen = [], set()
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
    title = (window.get("title") or window.get("name") or "") if isinstance(window, dict) else ""
    return title if isinstance(title, str) else ""


def _document_url(elements: list[str]) -> str:
    for line in elements:
        if _is_document(line):
            match = _VALUE_RE.search(_FLAGS_RE.sub("", line))
            return match.group(1) if match else ""
    return ""


def extract_raw_document_url(value: dict) -> str | None:
    """Return unclipped Document value when raw UIA dicts are present, else None."""
    elements = value.get("elements")
    if not isinstance(elements, list):
        return None
    for elem in elements:
        if isinstance(elem, dict) and elem.get("role") == "Document":
            raw = elem.get("value")
            return " ".join(raw.split()) if isinstance(raw, str) else ""
    return None


class DesktopMcpFormatter:
    """Per-process stateful desktop MCP response formatter keyed by session_id."""

    def __init__(self, max_sessions: int = MAX_SESSIONS):
        self._max_sessions = max(1, int(max_sessions))
        self._sessions: OrderedDict[str, _SessionState] = OrderedDict()
        self._active_session_id: str | None = None
        self._pending_state: _SessionState | None = None

    def reset(self) -> None:
        self._sessions.clear()
        self.clear_active_session()

    def clear_active_session(self) -> None:
        self._active_session_id = self._pending_state = None

    def _session_for(self, value: dict) -> tuple[str, _SessionState] | tuple[None, None]:
        sid = value.get("session_id")
        if not isinstance(sid, str) or not sid:
            return None, None
        self._active_session_id = sid
        state = self._sessions.get(sid)
        if state is not None:
            self._sessions.move_to_end(sid)
            return sid, state
        state = self._pending_state or _SessionState()
        self._pending_state = None
        self._sessions[sid] = state
        while len(self._sessions) > self._max_sessions:
            self._sessions.popitem(last=False)
        return sid, state

    def _click_state_for(self, value: dict, *, op: str | None) -> _SessionState | None:
        _, state = self._session_for(value)
        if state is not None:
            return state
        if op not in ("desktop_act", "desktop_look"):
            return None
        if self._active_session_id and self._active_session_id in self._sessions:
            return self._sessions[self._active_session_id]
        if op == "desktop_act":
            self._pending_state = self._pending_state or _SessionState()
            return self._pending_state
        return None

    def trim_noise(self, value: dict, *, op: str | None = None) -> None:
        if op == "desktop_act" and value.get("ok") is True and not value.get("paused_by_user"):
            value.pop("executed", None)
        file_ref = value.get("file")
        if isinstance(file_ref, dict) and "id" in file_ref:
            value["file"] = {"id": file_ref["id"]}
        state = self._click_state_for(value, op=op)
        if state is not None:
            _watermark_clicks(state, value)

    def format_elements(self, value: dict, *, op: str | None = None, explicit_image: bool = False,
                        explicit_elements: bool = False, cropped: bool = False,
                        document_url: str | None = None) -> None:
        elements = value.get("elements")
        if (not isinstance(elements, list) or value.get("elements_error")
                or not all(isinstance(line, str) for line in elements)):
            return
        if explicit_image and not explicit_elements:
            value["elements"], value["elements_mode"] = _summarize_elements(elements), "summary"
            return
        sid, state = self._session_for(value)
        if state is None or sid is None:
            return
        if cropped:
            if op == "desktop_look":
                state.page_key = state.baseline = None
            return
        doc_url = _document_url(elements) if document_url is None else document_url
        if document_url is None and doc_url.endswith("\u2026"):
            state.page_key = state.baseline = None
            return
        page_key = (sid, _window_title(value), doc_url)
        if op == "desktop_look":
            state.page_key, state.baseline = page_key, list(elements)
            return
        if op != "desktop_act":
            return
        if state.baseline is None or state.page_key != page_key:
            state.page_key, state.baseline = page_key, list(elements)
            return
        prev, prev_set, curr_set = state.baseline, set(state.baseline), set(elements)
        added = [e for e in elements if e not in prev_set]
        removed = [e for e in prev if e not in curr_set]
        state.baseline = list(elements)
        if not added and not removed:
            value.pop("elements", None)
            value["elements_unchanged"] = True
        elif len(added) + len(removed) < int(len(elements) * DIFF_RATIO_THRESHOLD):
            diff = {"added": added, "removed": removed}
            candidate = {k: v for k, v in value.items() if k != "elements"} | {"elements_diff": diff}
            if _encoded_size(candidate) <= DIFF_BUDGET_BYTES:
                value.pop("elements", None)
                value["elements_diff"] = diff

    def format(self, value: dict, **kwargs) -> dict:
        self.trim_noise(value, op=kwargs.get("op"))
        self.format_elements(value, **kwargs)
        return value


default_formatter = DesktopMcpFormatter()
reset_tracker = default_formatter.reset
