"""Structured tool schemas, validation, provider adapters, and ROI cropping."""

from __future__ import annotations

import inspect
import io
from contextlib import suppress
from dataclasses import dataclass

from PIL import Image

from .desktop_drive_commands import (
    DEFAULT_ZOOM_H, DEFAULT_ZOOM_W, MAX_NOTE_TEXT, MIN_ZOOM_H, MIN_ZOOM_W, OVERLAY_SIZES, OVERLAY_THEMES,
    _is_fence, clamp_coord, clamp_zoom_dim, diagnostic_verb, is_plain_text_line, parse_command, validate_key,
    validate_overlay_payload)
from .desktop_drive_coords import is_finite_num as _is_finite_num, scale_command_line, scale_tool_call
from .desktop_drive_problems import ToolCallError, tool_error_reason
from .desktop_drive_realtime_grammar import (
    REALTIME_MOTOR_TOOL_SPECS, REALTIME_TOOL_NAMES, REALTIME_TOOL_SPECS, REALTIME_TOOL_TO_VERB,
    format_tools_for_vendor, realtime_dispatch_ready, validate_realtime_tool)

MIN_ROI_IMAGE_SIDE, MAX_TEXT_LEN = 16, 4096


@dataclass(frozen=True, slots=True)
class ToolCall:
    name: str
    args: dict


TOOL_TO_VERB = {
    "click": "click", "double_click": "double", "move": "move", "drag": "drag", "scroll": "scroll",
    "type_text": "type", "press_key": "press", "hold_key": "hold", "release_key": "release", "wait": "wait",
    "zoom": "zoom", "note": "note", "say": "say", "ask": "ask", "overlay": "overlay",
    "clear_overlay": "clear", "done": "done", **REALTIME_TOOL_TO_VERB,
}
_PX = {"type": "integer", "description": "Full-screen X pixel coordinate (origin top left)."}
_PY = {"type": "integer", "description": "Full-screen Y pixel coordinate (origin top left)."}
_NOTCH = {"type": "integer", "minimum": -100, "maximum": 100}
_S = {"type": "string"}
TOOL_SPECS: tuple[tuple[str, str, dict, list[str]], ...] = (
    ("click", "Click the mouse at full-screen coordinates (x, y).",
     {"x": _PX, "y": _PY, "button": {"type": "string", "enum": ["left", "right", "middle"]}}, ["x", "y"]),
    ("double_click", "Double-click the left button at full-screen (x, y).", {"x": _PX, "y": _PY}, ["x", "y"]),
    ("move", "Move the pointer to full-screen (x, y).", {"x": _PX, "y": _PY}, ["x", "y"]),
    ("drag", "Drag from (x1, y1) to (x2, y2) in full-screen pixels.",
     {"x1": _PX, "y1": _PY, "x2": _PX, "y2": _PY}, ["x1", "y1", "x2", "y2"]),
    ("scroll", "Scroll wheel notches at full-screen (x, y) (-100..100; dy=-5 ~half page, dy=-10 ~full "
               "page; positive dy scrolls up; dx defaults to 0).",
     {"x": _PX, "y": _PY, "dx": _NOTCH, "dy": _NOTCH}, ["x", "y"]),
    ("type_text", "Type literal UTF-8 text into the focused control.", {"text": _S}, ["text"]),
    ("press_key", "Press a key or chord such as enter, tab, escape, ctrl+l, or alt+tab.",
     {"key": _S}, ["key"]),
    ("hold_key", "Hold down a single modifier or key.", {"key": _S}, ["key"]),
    ("release_key", "Release a previously held key.", {"key": _S}, ["key"]),
    ("wait", "Pause execution for ms milliseconds (0 to 5000).",
     {"ms": {"type": "integer", "minimum": 0, "maximum": 5000}}, ["ms"]),
    ("zoom", "Request a sharp high-res cropped view centered at full-screen (x, y) on the next turn.",
     {"x": _PX, "y": _PY, "width": {"type": "integer", "description": "Crop width in pixels (default 480)."},
      "height": {"type": "integer", "description": "Crop height in pixels (default 320)."}}, ["x", "y"]),
    ("note", "Save a concise working-memory note (<=500 chars) for later turns. Not shown on screen.",
     {"text": {"type": "string", "maxLength": MAX_NOTE_TEXT}}, ["text"]),
    ("say", "Show a brief status update or reply in the user's desktop overlay while continuing work.",
     {"text": _S}, ["text"]),
    ("ask", "Ask the user a question when blocked or before high-impact actions; pauses for reply.",
     {"text": _S}, ["text"]),
    ("overlay", "Show or update a styled floating desktop overlay card.",
     {"text": _S, "x": _PX, "y": _PY, "color": _S,
      "size": {"type": "string", "enum": sorted(OVERLAY_SIZES)},
      "theme": {"type": "string", "enum": sorted(OVERLAY_THEMES)}}, []),
    ("clear_overlay", "Dismiss the floating desktop overlay.", {}, []),
    ("done", "Finish the directive once the requested work is complete or a pure question is answered.",
     {"text": _S}, ["text"]),
    *REALTIME_TOOL_SPECS,
)
_CORE_SPECS = tuple(spec for spec in TOOL_SPECS if spec[0] not in REALTIME_TOOL_TO_VERB)
_REALTIME_SPECS = (*[s for s in TOOL_SPECS if s[0] in REALTIME_TOOL_NAMES], *REALTIME_MOTOR_TOOL_SPECS)


def openai_tools(*, include_realtime: bool = True) -> list[dict]:
    return tools_for_vendor("openai", include_realtime=include_realtime)


def anthropic_tools(*, include_realtime: bool = True) -> list[dict]:
    return tools_for_vendor("anthropic", include_realtime=include_realtime)


def gemini_tools(*, include_realtime: bool = True) -> list[dict]:
    return tools_for_vendor("gemini", include_realtime=include_realtime)


def chat_completions_tools(*, include_realtime: bool = True) -> list[dict]:
    return tools_for_vendor("chat", include_realtime=include_realtime)


def tools_for_vendor(vendor: str, *, include_realtime: bool | None = None, adjust=None) -> list[dict]:
    enabled = realtime_dispatch_ready() if include_realtime is None else include_realtime
    specs = TOOL_SPECS if enabled else _CORE_SPECS
    return format_tools_for_vendor(vendor, adjust(specs) if adjust else specs)


def realtime_tools_for_vendor(vendor: str) -> list[dict]:
    return format_tools_for_vendor(vendor, _REALTIME_SPECS)


def _check_keys(args: dict, required: set[str], optional: set[str] = frozenset(),
                msg: str = "invalid tool arguments") -> None:
    if not required.issubset(args) or not set(args).issubset(required | optional):
        raise ValueError(msg)


def _finite_number(raw) -> float:
    if not _is_finite_num(raw):
        raise ValueError("invalid numeric argument")
    return float(raw)


def _valid_text(raw, *, allow_blank: bool = False, clip_len: int | None = None) -> str:
    if not isinstance(raw, str) or len(raw) > MAX_TEXT_LEN or (not allow_blank and not raw.strip()):
        raise ValueError("invalid text argument")
    raw.encode()
    return raw.lstrip()[:clip_len] if clip_len and len(raw) > clip_len else raw


def _scroll_delta(raw) -> int:
    if raw is None:
        return 0
    if not _is_finite_num(raw) or abs(raw) > 10000:
        raise ValueError("invalid scroll")
    return round(raw) if abs(raw) <= 100 else (
        max(1, min(100, round(abs(raw) / 60))) * (1 if raw > 0 else -1))


def validate_tool_call(name: str, args: dict | None, width: int, height: int, *, active_overlay=None):
    """Map a tool name and argument dict to a validated (verb, args) pair."""
    if not isinstance(name, str) or name not in TOOL_TO_VERB:
        raise ValueError("unknown tool")
    args = {} if args is None and name == "clear_overlay" else args
    if not isinstance(args, dict):
        raise ValueError("invalid tool arguments")
    verb = TOOL_TO_VERB[name]
    if verb == "clear":
        _check_keys(args, set())
        return "clear", {}
    if verb == "overlay":
        return "overlay", validate_overlay_payload(args, width, height, active_overlay)
    if verb in ("type", "say", "ask", "done", "note"):
        _check_keys(args, {"text"})
        clip = MAX_NOTE_TEXT if verb == "note" else None
        return verb, {"text": _valid_text(args["text"], allow_blank=(verb == "type"), clip_len=clip)}
    if verb in ("press", "hold", "release"):
        _check_keys(args, {"key"})
        return verb, {"key": validate_key(verb, args["key"])}
    if verb == "wait":
        _check_keys(args, {"ms"})
        if not 0 <= (ms := _finite_number(args["ms"])) <= 5000:
            raise ValueError("invalid wait")
        return "wait", {"ms": round(ms)}
    if verb == "click":
        _check_keys(args, {"x", "y"}, {"button"})
        btn = "left" if args.get("button") is None else args["button"]
        if not isinstance(btn, str) or (btn := btn.strip().lower()) not in ("left", "right", "middle"):
            raise ValueError("invalid button")
        return "click", {"x": clamp_coord(args["x"], width), "y": clamp_coord(args["y"], height),
                         "button": btn}
    if verb in ("double", "move"):
        _check_keys(args, {"x", "y"})
        return verb, {"x": clamp_coord(args["x"], width), "y": clamp_coord(args["y"], height)}
    if verb == "drag":
        _check_keys(args, {"x1", "y1", "x2", "y2"})
        return "drag", {"x1": clamp_coord(args["x1"], width), "y1": clamp_coord(args["y1"], height),
                        "x2": clamp_coord(args["x2"], width), "y2": clamp_coord(args["y2"], height)}
    if verb == "scroll":
        _check_keys(args, {"x", "y"}, {"dx", "dy"}, "invalid scroll")
        return "scroll", {"x": clamp_coord(args["x"], width), "y": clamp_coord(args["y"], height),
                          "dx": _scroll_delta(args.get("dx")), "dy": _scroll_delta(args.get("dy"))}
    if verb == "zoom":
        _check_keys(args, {"x", "y"}, {"width", "height"})
        raw_w = DEFAULT_ZOOM_W if args.get("width") is None else args["width"]
        raw_h = DEFAULT_ZOOM_H if args.get("height") is None else args["height"]
        return "zoom", {"x": clamp_coord(args["x"], width), "y": clamp_coord(args["y"], height),
                        "width": clamp_zoom_dim(raw_w, MIN_ZOOM_W, width),
                        "height": clamp_zoom_dim(raw_h, MIN_ZOOM_H, height)}
    if (rt := validate_realtime_tool(verb, args, check_keys=_check_keys, max_text_len=MAX_TEXT_LEN)):
        return rt
    raise ValueError("unknown tool")


def crop_roi_jpeg(jpeg: bytes, x: int, y: int, box_w: int, box_h: int,
                  width: int, height: int) -> tuple[bytes, dict]:
    """Decode jpeg, crop a clamped ROI centered on (x, y), and encode a sharp JPEG."""
    if not isinstance(jpeg, (bytes, bytearray)) or not jpeg or width <= 0 or height <= 0:
        raise ValueError("invalid frame")
    try:
        with Image.open(io.BytesIO(jpeg)) as opened:
            img = opened.convert("RGB")
    except Exception as exc:
        raise ValueError("invalid image") from exc
    img_w, img_h = img.size
    if img_w < MIN_ROI_IMAGE_SIDE or img_h < MIN_ROI_IMAGE_SIDE:
        raise ValueError("image too small")
    sx, sy = img_w / width, img_h / height
    cx, cy = round(clamp_coord(x, width) * sx), round(clamp_coord(y, height) * sy)
    cw = clamp_zoom_dim(round(box_w * sx) if img_w != width else box_w, MIN_ZOOM_W, img_w)
    ch = clamp_zoom_dim(round(box_h * sy) if img_h != height else box_h, MIN_ZOOM_H, img_h)
    left, top = max(0, min(cx - cw // 2, img_w - cw)), max(0, min(cy - ch // 2, img_h - ch))
    out = io.BytesIO()
    img.crop((left, top, left + cw, top + ch)).save(out, format="JPEG", quality=92, subsampling=0)
    reg = ((left, top, cw, ch) if img_w == width and img_h == height else
           (round(left / sx), round(top / sy), max(1, round(cw / sx)), max(1, round(ch / sy))))
    return out.getvalue(), {**dict(zip(("x", "y", "width", "height"), reg, strict=True)),
                            "image_width": img_w, "image_height": img_h}


def shrink_planner_jpeg(jpeg: bytes, *, max_long_edge: int = 1024, quality: int = 72) -> bytes:
    """Downscale jpeg only when its longest edge exceeds max_long_edge; return unchanged on error."""
    if not isinstance(jpeg, (bytes, bytearray)) or not jpeg or max_long_edge <= 0:
        return jpeg
    try:
        with Image.open(io.BytesIO(jpeg)) as opened:
            if max(opened.size) <= max_long_edge:
                return jpeg
            img = opened.convert("RGB")
        img.thumbnail((max_long_edge, max_long_edge))
        img.save(out := io.BytesIO(), format="JPEG", quality=quality)
        return out.getvalue()
    except Exception:
        return jpeg


def open_plan_stream(fn, client, settings, prompt, jpeg, *, zoom_jpeg, zoom_region, on_usage, **kwargs):
    params = inspect.signature(fn).parameters
    varkw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
    items = (("zoom_jpeg", zoom_jpeg), ("zoom_region", zoom_region), ("on_usage", on_usage), *kwargs.items())
    return fn(client, settings, prompt, jpeg, **{k: v for k, v in items if varkw or k in params})


def usage_hook(session, settings):
    if not callable(recorder := getattr(session, "record_usage", None)):
        return None
    vendor, model = settings.planner_model.split(":", 1)

    def record(usage: dict):
        with suppress(Exception):
            recorder(role="planner", vendor=vendor, model=model, **usage)

    return record


def decode_plan_item(kind, item, width, height, active_overlay, *,
                     used_tools, has_output, plain_lines, logger, normalized_coords=False):
    if kind == "tool":
        plain_lines.clear()
        name, args = item.name, item.args
        try:
            if normalized_coords:
                name, args = scale_tool_call(name, args, width, height)
            return validate_tool_call(name, args, width, height, active_overlay=active_overlay)
        except ValueError as exc:
            safe = item.name if isinstance(item.name, str) and item.name in TOOL_TO_VERB else "<unknown>"
            logger.warning("desktop drive invalid tool call name=%s reason=%s", safe,
                           reason := tool_error_reason(exc, args))
            raise ToolCallError(str(exc), reason=reason) from exc
    if used_tools:
        return None
    try:
        line = scale_command_line(item, width, height) if normalized_coords else item
        parsed = parse_command(line, width, height, active_overlay=active_overlay)
    except ValueError:
        logger.warning("desktop drive unparsed planner line verb=%r", diagnostic_verb(item))
        if has_output or not is_plain_text_line(item):
            raise
        plain_lines.append(item)
        return None
    if plain_lines:
        raise ValueError("mixed prose and commands")
    return parsed


async def iter_plan_items(stream):
    """Yield ('tool', ToolCall) or ('line', str) from a mixed text/tool stream."""
    buf, size = "", 0
    async for item in stream:
        if isinstance(item, ToolCall):
            if (stripped := buf.strip()) and not _is_fence(stripped):
                yield "line", stripped
            buf = ""
            yield "tool", item
            continue
        if (size := size + len(item)) > 32768:
            raise ValueError("planner turn too large")
        *lines, buf = (buf + item).split("\n")
        for line in lines:
            if (stripped := line.strip()) and not _is_fence(stripped):
                yield "line", stripped
    if (tail := buf.strip()) and not _is_fence(tail):
        yield "line", tail
