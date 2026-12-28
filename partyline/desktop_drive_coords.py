"""Normalized 0..1000 coordinate scaling helpers for models that emit relative coordinates."""

from __future__ import annotations

import json
import math

from .desktop_drive_commands import NUM

NORMALIZED_COORD_GUIDANCE = (
    "\nCOORDINATES: Pixel tools (click, double_click, move, scroll, drag, zoom, overlay) and "
    "click_element.crop use 0..1000 normalized coordinates (top-left 0,0 to bottom-right 1000,1000). "
    "Prefer click_element(name=...) when listed. Every (cx, cy) in the elements list is already in this "
    "same 0..1000 space, so it can be passed straight to click(x, y); so is every point in completed_so_far. "
    "Coordinates anywhere else (actions, human_input, active_overlay, zoom_region, error messages) are "
    "native screen pixels: do NOT copy those."
)
_NORM_PIXEL_TOOLS = frozenset({"click", "double_click", "move", "drag", "scroll", "zoom", "overlay"})
_NORM_TOOL_DESC = {
    "click": "Click the mouse at 0..1000 normalized coordinates (x, y).",
    "double_click": "Double-click the left button at 0..1000 normalized (x, y).",
    "move": "Move the pointer to 0..1000 normalized (x, y).",
    "drag": "Drag from (x1, y1) to (x2, y2) in 0..1000 normalized coordinates.",
    "scroll": "Scroll wheel notches at 0..1000 normalized (x, y) (-100..100; dy=-5 ~half page, dy=-10 "
              "~full page; positive dy scrolls up; dx defaults to 0).",
    "zoom": "Request a sharp high-res cropped view centered at 0..1000 normalized (x, y) on the next turn.",
}
_NORM_CROP_DESC = "Search only this region, centred on (x, y) with width/height in 0..1000 normalized coords."

_POINTER_TOOLS = frozenset({"click", "double_click", "move", "scroll"})
_POINT_KEYS, _LABEL_KEYS = ("coordinate", "point"), frozenset({"name", "label", "description"})

_TOOL_AXES: dict[str, tuple[tuple[str, str], ...]] = {
    "click": (("x", "x"), ("y", "y")),
    "double_click": (("x", "x"), ("y", "y")),
    "move": (("x", "x"), ("y", "y")),
    "scroll": (("x", "x"), ("y", "y")),
    "drag": (("x1", "x"), ("y1", "y"), ("x2", "x"), ("y2", "y")),
    "zoom": (("x", "x"), ("y", "y"), ("width", "w"), ("height", "h")),
    "overlay": (("x", "x"), ("y", "y")),
}

_CMD_AXES: dict[str, tuple[tuple[int, ...], tuple[tuple[int, str], ...]]] = {
    "click": ((2, 3), ((0, "x"), (1, "y"))),
    "double": ((2,), ((0, "x"), (1, "y"))),
    "move": ((2,), ((0, "x"), (1, "y"))),
    "drag": ((4,), ((0, "x"), (1, "y"), (2, "x"), (3, "y"))),
    "scroll": ((4,), ((0, "x"), (1, "y"))),
    "zoom": ((2, 4), ((0, "x"), (1, "y"), (2, "w"), (3, "h"))),
}


def uses_normalized_coords(planner_model: str) -> bool:
    """Return True when the model ID after ':' (casefolded) identifies a Qwen3-VL model."""
    if not isinstance(planner_model, str):
        return False
    name = planner_model.split(":", 1)[1] if ":" in planner_model else planner_model
    lowered = name.casefold()
    return "qwen3-vl" in lowered or "qwen3_vl" in lowered


def is_finite_num(raw) -> bool:
    return (not isinstance(raw, bool) and isinstance(raw, (int, float))
            and (not isinstance(raw, float) or math.isfinite(raw)))


def _coerce_num(raw):
    """Coerce numeric strings (with optional 'px') or 1-element lists to floats; leave invalid values."""
    if is_finite_num(raw):
        return raw
    if isinstance(raw, str):
        s = raw.strip()
        if s.lower().endswith("px"):
            s = s[:-2].strip()
        if NUM.fullmatch(s) and math.isfinite(val := float(s)):
            return val
        return raw
    if isinstance(raw, (list, tuple)) and len(raw) == 1:
        inner = _coerce_num(raw[0])
        if is_finite_num(inner):
            return inner
    return raw


def _unpack_pair(pair) -> tuple | None:
    if isinstance(pair, str):
        s = pair.strip()
        if len(s) >= 2 and ((s[0] == "(" and s[-1] == ")") or (s[0] == "[" and s[-1] == "]")):
            s = s[1:-1].strip()
        if "," not in s:
            return None
        pair = [p.strip() for p in s.split(",")]
    if isinstance(pair, (list, tuple)) and len(pair) == 2:
        x, y = _coerce_num(pair[0]), _coerce_num(pair[1])
        if is_finite_num(x) and is_finite_num(y):
            return x, y
    return None


def _scale_axis(raw, bound: int):
    if not is_finite_num(raw) or bound <= 0:
        return raw
    if raw <= 0:
        return 0
    if raw >= 1000:
        return bound - 1
    return max(0, min(round(raw * bound / 1000), bound - 1))


def _scale_dim(raw, bound: int):
    if not is_finite_num(raw) or bound <= 0 or raw <= 0:
        return raw
    if raw >= 1000:
        return bound
    return max(1, min(round(raw * bound / 1000), bound))


def _scale_crop_dim(raw, bound: int):
    if not is_finite_num(raw) or bound <= 0:
        return raw
    if raw <= 0:
        return 1
    if raw >= 1000:
        return bound
    return max(1, min(round(raw * bound / 1000), bound))


def _scale_value(raw, kind: str, width: int, height: int):
    if kind == "x":
        return _scale_axis(raw, width)
    if kind == "y":
        return _scale_axis(raw, height)
    if kind == "w":
        return _scale_dim(raw, width)
    if kind == "cw":
        return _scale_crop_dim(raw, width)
    if kind == "ch":
        return _scale_crop_dim(raw, height)
    return _scale_dim(raw, height)


def _plain_pointer_args(name: str, args: dict) -> dict:
    """Rewrite the ways vision models spell a pointer target to plain x and y; unclear ones are kept."""
    out = dict(args)
    if name in _POINTER_TOOLS and out.get("x") is None and out.get("y") is None:
        for key in _POINT_KEYS:
            if (unpacked := _unpack_pair(out.get(key))) is not None:
                del out[key]
                out["x"], out["y"] = unpacked
                break
    for key, _ in _TOOL_AXES.get(name, ()):
        if key in out and out[key] is not None:
            out[key] = _coerce_num(out[key])
    if (name in _POINTER_TOOLS or name == "zoom") and all(is_finite_num(out.get(k)) for k in ("x", "y")):
        out = {k: v for k, v in out.items()
               if v is not None and not (k in _LABEL_KEYS and isinstance(v, str))}
        if name == "click" and out.get("double") is False:
            del out["double"]
    return out


def scale_tool_args(name: str, args: dict | None, width: int, height: int) -> dict | None:
    """Scale normalized 0..1000 pixel fields in a tool argument dict to native screen pixels."""
    if not isinstance(args, dict) or not (fields := _TOOL_AXES.get(name)):
        return args
    scaled = _plain_pointer_args(name, args)
    for key, kind in fields:
        if key in scaled and scaled[key] is not None:
            scaled[key] = _scale_value(scaled[key], kind, width, height)
    return scaled


def scale_tool_call(name: str, args: dict | None, width: int, height: int) -> tuple[str, dict | None]:
    """`scale_tool_args`, also turning click(double=true) into double_click, which takes no button."""
    scaled = scale_tool_args(name, args, width, height)
    if name != "click" or not isinstance(scaled, dict) or scaled.get("double") is not True:
        return name, scaled
    return "double_click", {k: v for k, v in scaled.items() if k not in ("double", "button")}


def normalize_axis(raw, bound: int):
    """A native pixel coordinate in 0..1000 of the frame; a value that is not a number is kept."""
    return max(0, min(round(raw * 1000 / bound), 1000)) if is_finite_num(raw) and bound > 0 else raw


def normalize_elements(elements: list, width: int, height: int) -> list:
    """Copy UIA controls with (cx, cy) in 0..1000 of the frame; the originals stay in native pixels."""
    return [{**e, "cx": normalize_axis(e.get("cx"), width), "cy": normalize_axis(e.get("cy"), height)}
            if isinstance(e, dict) else e for e in elements]


def scale_semantic_args(name: str, args: dict, width: int, height: int) -> dict:
    """Scale normalized 0..1000 optional crop bounds on click_element before validation."""
    if name != "click_element" or not isinstance(args, dict) or not isinstance(args.get("crop"), dict):
        return args
    crop = dict(args["crop"])
    for key, kind in (("x", "x"), ("y", "y"), ("width", "cw"), ("height", "ch")):
        if key in crop:
            crop[key] = _scale_value(_coerce_num(crop[key]), kind, width, height)
    return {**args, "crop": crop}


def normalize_guidance(prompt: str) -> str:
    """Rewrite native-pixel hints in a planner system prompt to 0..1000 normalized guidance."""
    updated = prompt.replace(
        "always click full-screen pixel coords;",
        "always click full-screen 0..1000 normalized coords;",
    ).replace(
        "or use the listed (cx, cy) pixel coordinates\n  directly.",
        "or pass the listed (cx, cy), already\n  0..1000 normalized, to click(x, y).",
    )
    return updated + NORMALIZED_COORD_GUIDANCE


def adjust_tool_specs_for_normalized(specs):
    """Return tool specs with pixel, zoom, and crop descriptions rewritten to 0..1000 normalized coords."""
    adjusted = []
    for name, desc, props, req in specs:
        if name in _NORM_PIXEL_TOOLS:
            new_props = dict(props)
            for key in ("x", "x1", "x2", "y", "y1", "y2"):
                if key in new_props:
                    axis = "X" if key.startswith("x") else "Y"
                    new_props[key] = {**new_props[key],
                                      "description": f"Normalized {axis} coordinate (0..1000, top left)."}
            if name == "zoom":
                new_props["width"] = {**new_props["width"],
                                      "description": "Crop width in 0..1000 normalized units."}
                new_props["height"] = {**new_props["height"],
                                       "description": "Crop height in 0..1000 normalized units."}
            adjusted.append((name, _NORM_TOOL_DESC.get(name, desc), new_props, req))
        elif name == "click_element" and "crop" in props:
            new_props = {**props, "crop": {**props["crop"], "description": _NORM_CROP_DESC}}
            adjusted.append((name, desc, new_props, req))
        else:
            adjusted.append((name, desc, props, req))
    return tuple(adjusted)


def scale_command_line(line: str, width: int, height: int) -> str:
    """Scale normalized 0..1000 pixel fields in a text command line before parse_command clamps."""
    tokens = line.strip().split(None, 1)
    if len(tokens) < 2:
        return line
    verb, rest = tokens[0].lower(), tokens[1].strip()
    if verb == "overlay":
        try:
            payload = json.loads(rest)
        except (ValueError, TypeError):
            return line
        if not isinstance(payload, dict):
            return line
        scaled = scale_tool_args("overlay", payload, width, height)
        return f"{tokens[0]} {json.dumps(scaled)}"
    spec = _CMD_AXES.get(verb)
    if spec is None:
        return line
    allowed_lens, axes = spec
    parts = rest.split()
    if len(parts) not in allowed_lens:
        return line
    out = list(parts)
    for idx, kind in axes:
        if idx >= len(parts):
            break
        if not NUM.fullmatch(parts[idx]):
            return line
        out[idx] = str(_scale_value(float(parts[idx]), kind, width, height))
    return f"{tokens[0]} {' '.join(out)}"
