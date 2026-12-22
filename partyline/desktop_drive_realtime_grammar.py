"""Compact real-time control grammar, tool specs, provider formatters, and validators."""

from __future__ import annotations

from .desktop_drive_commands import GRAMMAR, MAX_NOTE_TEXT, validate_key

MAX_REL_MOVE = 4000
MIN_KEY_BURST_MS, MAX_KEY_BURST_MS = 10, 2000
MAX_SET_KEYS = 8

REALTIME_MODE_PROMPT = (
    "\n- Call realtime_mode(enabled=True, objective=...) as soon as a real-time game or continuous "
    "interactive viewport is loaded/focused so control switches to high-FPS continuous motor mode."
)


def planner_grammar(*, include_realtime: bool = False) -> str:
    return GRAMMAR + REALTIME_MODE_PROMPT if include_realtime else GRAMMAR

REALTIME_GRAMMAR = """Control the live viewport with short tool calls. Use set_keys for continuous
holds and move_relative, key_burst, click, or press_key as needed. If tools are unavailable,
write one command per line as its tool name followed by a JSON object, e.g. set_keys {"keys": ["up"]}
or exit_realtime_mode {}. Check changed, diff_pct,
stagnant and history to discover controls. Never repeat keys that produced changed: false.
When stagnant >= 2, click the center of the viewport for focus; try enter or space on a
menu or pause screen; or switch schemes, such as arrow keys with ctrl and space versus
w/a/s/d with move_relative. Use exit_realtime_mode to return to the planner, or done when finished."""

REALTIME_TOOL_NAMES = frozenset({
    "set_keys", "move_relative", "key_burst", "click", "press_key", "say", "done",
})

REALTIME_TOOL_TO_VERB = {
    "move_relative": "move_relative",
    "key_burst": "key_burst",
    "set_keys": "set_keys",
    "realtime_mode": "realtime_mode",
    "exit_realtime_mode": "exit_realtime_mode",
}

_REL = {"type": "integer", "minimum": -MAX_REL_MOVE, "maximum": MAX_REL_MOVE}
REALTIME_TOOL_SPECS: tuple[tuple[str, str, dict, list[str]], ...] = (
    ("move_relative", "Move mouse by relative pixel delta (dx, dy) in -4000..4000 for aiming/steering.",
     {"dx": _REL, "dy": _REL}, ["dx", "dy"]),
    ("key_burst", "Hold a key or chord for ms milliseconds (10..2000) then release.",
     {"key": {"type": "string"},
      "ms": {"type": "integer", "minimum": MIN_KEY_BURST_MS, "maximum": MAX_KEY_BURST_MS}},
     ["key", "ms"]),
    ("set_keys", "Set exact set of 0..8 keys held continuously; empty list releases all held keys.",
     {"keys": {"type": "array", "items": {"type": "string"}, "maxItems": MAX_SET_KEYS}}, ["keys"]),
    ("realtime_mode", "Enter or exit continuous high-FPS real-time motor control mode.",
     {"enabled": {"type": "boolean"},
      "objective": {"type": "string", "description": "Optional short real-time goal when enabling."}},
     ["enabled"]),
)


REALTIME_MOTOR_TOOL_SPECS = (("exit_realtime_mode", "Return control to the desktop planner.",
                              {"reason": {"type": "string"}}, []),)


def schema_for_tool(properties: dict, required: list[str], *, strict_props: bool = True) -> dict:
    body: dict = {"type": "object", "properties": properties}
    if required:
        body["required"] = required
    if strict_props:
        body["additionalProperties"] = False
    return body


def format_tools_for_vendor(
    vendor: str, specs: tuple[tuple[str, str, dict, list[str]], ...],
) -> list[dict]:
    if vendor == "openai":
        return [{"type": "function", "name": n, "description": d, "parameters": schema_for_tool(p, r)}
                for n, d, p, r in specs]
    if vendor == "anthropic":
        return [{"name": n, "description": d, "input_schema": schema_for_tool(p, r)}
                for n, d, p, r in specs]
    if vendor == "gemini":
        decls = [
            {"name": n, "description": d,
             **({"parameters": schema_for_tool(p, r, strict_props=False)} if p else {})}
            for n, d, p, r in specs
        ]
        return [{"functionDeclarations": decls}]
    return [{"type": "function", "function": {"name": n, "description": d,
                                              "parameters": schema_for_tool(p, r)}}
            for n, d, p, r in specs]


def _strict_int(raw, msg: str) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValueError(msg)
    return raw


def realtime_dispatch_ready() -> bool:
    """Return True only once protocol Command.verb and drive loop wire realtime mode."""
    from typing import get_args
    from . import desktop_drive_loop
    from .desktop_drive_protocol import Command

    verbs = set(get_args(Command.model_fields["verb"].annotation))
    if not {"move_relative", "key_burst", "set_keys"}.issubset(verbs):
        return False
    return callable(getattr(desktop_drive_loop, "run_realtime_motor", None))


def validate_realtime_tool(
    verb: str, args: dict, *, check_keys, max_text_len: int,
) -> tuple[str, dict] | None:
    if verb == "move_relative":
        check_keys(args, {"dx", "dy"})
        dx = _strict_int(args["dx"], "invalid move_relative")
        dy = _strict_int(args["dy"], "invalid move_relative")
        if abs(dx) > MAX_REL_MOVE or abs(dy) > MAX_REL_MOVE:
            raise ValueError("invalid move_relative")
        return "move_relative", {"dx": dx, "dy": dy}
    if verb == "key_burst":
        check_keys(args, {"key", "ms"})
        key = validate_key("press", args["key"])
        ms = _strict_int(args["ms"], "invalid key_burst")
        if not MIN_KEY_BURST_MS <= ms <= MAX_KEY_BURST_MS:
            raise ValueError("invalid key_burst")
        return "key_burst", {"key": key, "ms": ms}
    if verb == "set_keys":
        check_keys(args, {"keys"})
        raw_keys = args["keys"]
        if not isinstance(raw_keys, list) or len(raw_keys) > MAX_SET_KEYS:
            raise ValueError("invalid set_keys")
        keys = list(dict.fromkeys(validate_key("hold", k) for k in raw_keys))
        return "set_keys", {"keys": keys}
    if verb == "exit_realtime_mode":
        check_keys(args, set(), {"reason"})
        if "reason" in args and (not isinstance(args["reason"], str) or len(args["reason"]) > max_text_len):
            raise ValueError("invalid reason")
        return verb, args
    if verb == "realtime_mode":
        check_keys(args, {"enabled"}, {"objective"})
        enabled = args["enabled"]
        if not isinstance(enabled, bool):
            raise ValueError("invalid realtime_mode")
        out: dict = {"enabled": enabled}
        if (raw_obj := args.get("objective")) is not None:
            if not isinstance(raw_obj, str) or len(raw_obj) > max_text_len:
                raise ValueError("invalid realtime_mode")
            raw_obj.encode()
            if stripped := raw_obj.strip():
                out["objective"] = stripped[:MAX_NOTE_TEXT]
        return "realtime_mode", out
    return None


def realtime_tools_for_vendor(vendor: str) -> list[dict]:
    from .desktop_drive_tools import realtime_tools_for_vendor as _realtime_tools

    return _realtime_tools(vendor)
