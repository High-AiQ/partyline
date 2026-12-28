"""Recoverable planner step problems and the fixed, privacy-safe codes they are logged under."""

from __future__ import annotations

import math

import httpx

_REASONS = {
    "unknown tool": "unknown_tool", "invalid coordinate": "bad_coord", "invalid button": "bad_button",
    "invalid key": "bad_key", "invalid wait": "bad_wait", "invalid numeric argument": "bad_wait",
    "invalid scroll": "bad_scroll", "invalid zoom": "bad_zoom", "invalid text argument": "bad_text",
}
STREAM_ERROR_REASONS = frozenset({
    "stream_error",
    "bad_finish_length",
    "bad_finish_filter",
    "bad_finish_other",
    "bad_tool_args_json",
    "bad_tool_args_type",
    "bad_tool_args_size",
    "turn_too_large",
    "stream_truncated",
    "bad_sse_json",
})


class PlannerStreamError(ValueError):
    """Stream parsing or framing error carrying a fixed privacy-safe reason code."""

    def __init__(self, message: str, *, reason: str = "stream_error"):
        self.reason = reason if reason in STREAM_ERROR_REASONS else "stream_error"
        super().__init__(message)


class ToolCallError(ValueError):
    """Tool validation error carrying a fixed privacy-safe reason code."""

    def __init__(self, message: str, *, reason: str):
        super().__init__(message)
        self.reason = reason


class StepProblem(str):
    """Actionable failure message carrying a fixed privacy-safe category code."""

    def __new__(cls, message: str, *, code: str = "error"):
        obj = super().__new__(cls, message)
        obj.code = code
        return obj


def problem_code(problem: str | None) -> str | None:
    return (None if not problem else problem.code if isinstance(problem, StepProblem) else (
        "refused" if problem.startswith("Refused ") else "error"))


def exc_problem(exc: Exception) -> StepProblem:
    return StepProblem("error", code="timeout" if isinstance(exc, TimeoutError) else "error")


def _bad_coord_reason(args) -> str:
    if not isinstance(args, dict):
        return "bad_coord"
    for key in ("x", "y", "x1", "y1", "x2", "y2"):
        if key not in args:
            continue
        val = args[key]
        if val is None:
            return "bad_coord_null"
        if isinstance(val, bool):
            return "bad_coord_bool"
        if isinstance(val, int):
            continue
        if isinstance(val, float):
            if not math.isfinite(val):
                return "bad_coord_nan"
            continue
        if isinstance(val, str):
            return "bad_coord_str"
        if isinstance(val, (list, tuple)):
            return "bad_coord_list"
        return "bad_coord"
    return "bad_coord"


def tool_error_reason(exc: ValueError, args) -> str:
    """Classify a tool validation error as a fixed token; the error's own text is never returned."""
    if isinstance(exc, UnicodeError):  # its message quotes the text that failed to encode
        return "bad_text"
    message = str(exc)
    if message == "invalid tool arguments":
        return "bad_keys" if isinstance(args, dict) else "bad_args"
    if message == "invalid coordinate":
        return _bad_coord_reason(args)
    if message.startswith("invalid overlay"):
        return "bad_overlay"
    return _REASONS.get(message, "bad_args")


def invalid_tool_problem(
    name: str, specs, reason: str | None = None, *, normalized: bool = False,
) -> StepProblem:
    """Tell the planner how to call a tool, from its (name, description, properties, required) spec."""
    spec = next((spec for spec in specs if spec[0] == name), None)
    if spec is None:  # never echo a name the model made up
        return StepProblem("Unknown tool. Call only the provided tools.", code="invalid")
    other = " or use click_element(name=...) when elements lists the control" if "click" in name else ""
    if isinstance(reason, str) and reason.startswith("bad_coord"):
        coords = tuple(k for k in ("x", "y", "x1", "y1", "x2", "y2") if k in spec[2]) or ("x", "y")
        axes = f"{', '.join(coords[:-1])} and {coords[-1]}" if len(coords) > 1 else coords[0]
        if normalized:
            vals = (200, 300, 500, 300) if len(coords) == 4 else (500, 300)
            example = ", ".join(f"{k}={v}" for k, v in zip(coords, vals, strict=True))
            msg = (f"Invalid {name} coordinates: {axes} must be plain integers in 0..1000 "
                   f"(not strings, null, or lists), e.g. {name}({example}). "
                   f"Retry with integer coordinates{other}.")
        else:
            msg = (f"Invalid {name} coordinates: {axes} must be plain integer pixels "
                   f"(not strings, null, or lists). Retry with integer coordinates{other}.")
        return StepProblem(msg, code="invalid")
    fields = f"{{{', '.join(key if key in spec[3] else f'{key}?' for key in spec[2])}}}"
    return StepProblem(f"Invalid {name} tool arguments: {name} requires {fields}. "
                       f"Retry with valid arguments{other}.", code="invalid")


def _format_candidate(element: dict, compact_fn) -> str:
    """Format one ranked match, preserving role and center even when compact_elements drops it."""
    if compacted := compact_fn([element]):
        return compacted[0]
    role = element.get("role") if isinstance(element.get("role"), str) else ""
    role = role or "Element"
    auto_id = element.get("automation_id")
    label = (
        " ".join(auto_id.split())
        if isinstance(auto_id, str) and not auto_id.startswith("view_")
        else ""
    )
    if len(label) > 40:
        label = label[:39] + "\u2026"
    line = f'{role} "{label}"' if label else role
    cx, cy = element.get("cx"), element.get("cy")
    return f"{line} ({cx},{cy})" if cx is not None and cy is not None else line


def truncated_match_error(name: str, matches: list, compact_fn) -> tuple[str, str]:
    """Return (message, code) for an unresolved click_element on a truncated UIA snapshot."""
    if not matches:
        return (
            f"No clickable element matching {name!r} appeared in the truncated UI elements list; "
            "use click(x, y) or a narrow crop.",
            "truncated_no_match",
        )
    candidates = "; ".join(_format_candidate(e, compact_fn) for e in matches[:5])
    return (
        f"UI elements truncated ({len(matches)} matches for {name!r}; native pixel coords): "
        f"{candidates}. Pass index, role, a narrow crop, or click(x, y) in the click tool's "
        "coordinate space.",
        "truncated",
    )


def recovery_nudge(problem: str) -> str:
    """Word the next turn's nudge after a failed step; name exact tools, as small models copy them."""
    code = problem.code if isinstance(problem, StepProblem) else None
    if code == "no_match":
        advice = ("That control is NOT in the UIA elements list. Do NOT call click_element for that label "
                  "again: locate it visually on the screenshot and call click(x, y) at its center. If it is "
                  "off-screen or too small to see, call scroll or zoom first.")
    elif code == "out_of_range":
        advice = ("index is 0-based and counts only the controls matching that exact name; it is NOT a row "
                  "or position in a menu or list. Retry click_element without index (or with index=0).")
    elif code == "truncated_no_match":
        advice = ("That label did NOT appear in the truncated UI elements list. Do NOT retry "
                  "click_element with index=0 for that label: locate it visually on the screenshot and "
                  "call click(x, y), or pass a narrow crop around the target (or scroll/zoom if off-screen).")
    elif code == "truncated":
        advice = ("Pass index=0 (e.g. click_element(name=..., index=0)), role, a narrow crop, or call "
                  "click(x, y) in the click tool's coordinate space (candidate (cx, cy) above are native "
                  "pixels; do not copy them into normalized 0..1000 clicks).")
    else:
        advice = ("Do not retry the exact same failed call unchanged — check elements/window and adapt: "
                  "another control, role/index/crop, pixel coordinates, or done/ask.")
    return f"{problem} The rest of that batch did not run. {advice}"


def stream_error_reason(exc: Exception) -> str | None:
    """Return an allowlisted stream error reason, or None for other exceptions."""
    if isinstance(exc, PlannerStreamError):
        return exc.reason if exc.reason in STREAM_ERROR_REASONS else "stream_error"
    if isinstance(exc, ValueError) and str(exc) == "planner turn too large":
        return "turn_too_large"
    return None


def stream_error_problem(reason: str) -> StepProblem:
    """Actionable recoverable problem for a planner stream error on a bounded sub-goal."""
    safe = reason if reason in STREAM_ERROR_REASONS else "stream_error"
    return StepProblem(
        f"Planner returned malformed or truncated tool call output ({safe}). "
        "Emit a concise, valid JSON tool call (e.g. click_element(name=...) or click(x, y)) and retry.",
        code="invalid",
    )


def execute_error(exc: Exception, planner_vendor: str | None, failure: str, logger) -> str:
    """Log a privacy-safe error line for execute() and return the user-facing summary."""
    if isinstance(exc, httpx.HTTPStatusError):
        return (f"Planner {planner_vendor} returned HTTP {exc.response.status_code}. "
                "Check the model ID and provider account." if planner_vendor else failure)
    if isinstance(exc, httpx.HTTPError):
        logger.warning("desktop drive error type=%s reason=transport", type(exc).__name__)
        return (f"Planner {planner_vendor} connection failed ({type(exc).__name__})."
                if planner_vendor else failure)
    reason = stream_error_reason(exc) if isinstance(exc, PlannerStreamError) else "unexpected"
    logger.warning("desktop drive error type=%s reason=%s", type(exc).__name__, reason)
    return failure
