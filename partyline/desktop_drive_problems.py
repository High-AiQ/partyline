"""Recoverable planner step problems and the fixed, privacy-safe codes they are logged under."""

from __future__ import annotations

_REASONS = {
    "unknown tool": "unknown_tool", "invalid coordinate": "bad_coord", "invalid button": "bad_button",
    "invalid key": "bad_key", "invalid wait": "bad_wait", "invalid numeric argument": "bad_wait",
    "invalid scroll": "bad_scroll", "invalid zoom": "bad_zoom", "invalid text argument": "bad_text",
}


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


def tool_error_reason(exc: ValueError, args) -> str:
    """Classify a tool validation error as a fixed token; the error's own text is never returned."""
    if isinstance(exc, UnicodeError):  # its message quotes the text that failed to encode
        return "bad_text"
    message = str(exc)
    if message == "invalid tool arguments":
        return "bad_keys" if isinstance(args, dict) else "bad_args"
    if message.startswith("invalid overlay"):
        return "bad_overlay"
    return _REASONS.get(message, "bad_args")


def invalid_tool_problem(name: str, specs) -> StepProblem:
    """Tell the planner how to call a tool, from its (name, description, properties, required) spec."""
    spec = next((spec for spec in specs if spec[0] == name), None)
    if spec is None:  # never echo a name the model made up
        return StepProblem("Unknown tool. Call only the provided tools.", code="invalid")
    fields = f"{{{', '.join(key if key in spec[3] else f'{key}?' for key in spec[2])}}}"
    other = " or use click_element(name=...) when elements lists the control" if "click" in name else ""
    return StepProblem(f"Invalid {name} tool arguments: {name} requires {fields}. "
                       f"Retry with valid arguments{other}.", code="invalid")
