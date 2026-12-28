"""Semantic actions resolved against live accessibility controls."""
import asyncio
import re
import time

from fastapi import HTTPException
from pydantic import BaseModel, Field

from .desktop_drive_agent_ops import CropBox
from .desktop_drive_problems import truncated_match_error
from .desktop_drive_takeover import in_flight
from .desktop_drive_uia import _text as _clip_text, compact_elements, request_uia, uia_supported


class FindIn(BaseModel):
    query: str = Field(min_length=1, max_length=200, pattern=r"\S")
    role: str | None = Field(default=None, max_length=64)
    exact: bool = False
    crop: CropBox | None = None
    limit: int = Field(default=25, ge=1, le=100)
    compact: bool = False


INTERACTIVE_ROLES = frozenset({
    "button", "link", "hyperlink", "menuitem", "tabitem", "combobox", "checkbox", "radiobutton",
    "edit", "listitem", "treeitem", "splitbutton", "togglebutton", "slider", "spinbutton", "menubar",
})
PASSIVE_ROLES = frozenset({"text", "heading", "static", "document", "pane", "group", "image",
                           "table", "custom"})

_ICON_GLYPHS = re.compile("[\ue000-\uf8ff]+")  # Private Use Area: icon-font glyphs inside a label
# A whole compact `elements` line: Role "Name" (cx,cy) ="value" [flags]
_COMPACT_LINE = re.compile(
    r'\s*([A-Za-z]\w*)\s+"\s*(\S.*?)"(?:\s*\(-?\d+,\s*-?\d+\))?(?:\s*=".*")?(?:\s*\[[^\]]*\])?\s*',
    re.ASCII)


class SemanticActionError(Exception):
    """An actionable failure which does not invalidate the session."""

    def __init__(self, message: str, *, code: str = "error"):
        super().__init__(message)
        self.code = code


def _text(value):
    return value.casefold() if isinstance(value, str) else ""


def _norm_label(value) -> str:
    """Comparable label text: icon glyphs are dropped unless the label has nothing else."""
    if not isinstance(value, str):
        return ""
    return " ".join(_ICON_GLYPHS.sub("", value).split() or value.split()).casefold()


def _fallback_labels(element) -> tuple[str, str]:
    name = element.get("name")
    if isinstance(name, str) and name.strip():
        return "", ""
    auto_id = element.get("automation_id")
    if isinstance(auto_id, str) and auto_id.strip() and not auto_id.startswith("view_"):
        return _norm_label(auto_id), _norm_label(_clip_text(auto_id, 40))
    return "", ""


def _role_tier(element) -> int:
    role = _text(element.get("role"))
    if role in INTERACTIVE_ROLES:
        return 0
    return 2 if role in PASSIVE_ROLES else 1


def _rank_match(needle, label, compact_label, fallback, compact_fallback, others, exact):
    if label == needle or (compact_label and compact_label == needle):
        return 0
    if not exact and label.startswith(needle):
        return 1
    if not exact and needle in label:
        return 2
    if fallback:
        if fallback == needle or (compact_fallback and compact_fallback == needle):
            return 3
        if not exact and fallback.startswith(needle):
            return 4
        if not exact and needle in fallback:
            return 5
    if any(needle == v if exact else needle in v for v in others):
        return 3
    return None


def _match_ranked(elements, *, query=None, name=None, role=None, exact=False, clickable_only=False):
    needle = _norm_label(name if name is not None else query)
    ranked = []
    for element in elements:
        if role is not None and _text(element.get("role")) != _text(role):
            continue
        if clickable_only and (element.get("enabled") is False or any(
                type(element.get(k)) is not int for k in ("cx", "cy"))):
            continue
        raw_name = element.get("name")
        label = _norm_label(raw_name)
        compact_label = _norm_label(_clip_text(raw_name, 80)) if label else ""
        fallback, compact_fallback = _fallback_labels(element) if name is not None and clickable_only else (
            "", "")
        others = [_text(element.get(k)) for k in ("value", "automation_id")] if query is not None else []
        rank = _rank_match(needle, label, compact_label, fallback, compact_fallback, others, exact)
        if rank is not None:
            ranked.append((rank, element))
    return sorted(ranked, key=lambda item: (item[0], _role_tier(item[1])))


def match_elements(elements, *, query=None, name=None, role=None, exact=False, clickable_only=False):
    return [e for _, e in _match_ranked(
        elements, query=query, name=name, role=role, exact=exact, clickable_only=clickable_only)]


def validate_semantic_step(name, args, width, height):
    allowed = ({"name", "role", "index", "exact", "button", "double", "crop"} if name == "click_element"
               else {"text", "gone", "url_contains", "role", "timeout_ms"})
    if set(args) - allowed:
        raise ValueError("Unexpected semantic action arguments")
    if "role" in args and not isinstance(args["role"], str):
        raise ValueError("role must be a string")
    keys = ("name",) if name == "click_element" else ("text", "gone", "url_contains")
    if not any(k in args for k in keys):
        raise ValueError("A target or condition is required")
    for key in keys:
        if key in args and (not isinstance(args[key], str) or not args[key].strip() or len(args[key]) > 200):
            raise ValueError(f"{key} must be a non-empty string of at most 200 characters")
    if name == "click_element":
        if "index" in args and (type(args["index"]) is not int or args["index"] < 0):
            raise ValueError("index must be a non-negative integer")
        for key in ("exact", "double"):
            if key in args and type(args[key]) is not bool:
                raise ValueError(f"{key} must be a boolean")
        if args.get("button", "left") not in ("left", "right", "middle"):
            raise ValueError("Invalid button")
        if "crop" in args:
            crop = args["crop"]
            if (not isinstance(crop, dict) or set(crop) != {"x", "y", "width", "height"}
                    or any(type(v) is not int for v in crop.values())
                    or not 0 <= crop["x"] < width or not 0 <= crop["y"] < height
                    or not 0 < crop["width"] <= width or not 0 < crop["height"] <= height):
                raise ValueError("Invalid crop")
    else:
        timeout = args.get("timeout_ms", 8000)
        if type(timeout) not in (int, float) or not 250 <= timeout <= 15000:
            raise ValueError("timeout_ms must be between 250 and 15000")
    return name, args


def _supported(session, action):
    if not uia_supported(session):
        raise SemanticActionError(f"{action} requires a helper with UI Automation support",
                                  code="uia_unavailable")


def _elements(uia):
    if not uia or uia.get("elements_error"):
        raise SemanticActionError("UI elements unavailable; try again", code="uia_unavailable")
    return uia.get("elements", [])


def _match_target(elements, args):
    """Ranked matches and the role they were filtered by; a pasted `elements` line is unwrapped."""
    role, exact = args.get("role"), args.get("exact", False)
    ranked = _match_ranked(elements, name=args["name"], role=role, exact=exact, clickable_only=True)
    if not ranked and (line := _COMPACT_LINE.fullmatch(args["name"])) and _norm_label(line[2]):
        if role is None and line[1] != "Element":  # the placeholder for a control without a role
            role = line[1]
        ranked = _match_ranked(elements, name=line[2], role=role, exact=exact, clickable_only=True)
    return ranked, role


def _sole_control(matches, role):
    """The only match, or the only interactive one when all the rest are passive text; else None."""
    if len(matches) > 1 and role is None and all(_role_tier(e) != 1 for e in matches):
        matches = [e for e in matches if _role_tier(e) == 0]
    return matches[0] if len(matches) == 1 else None


def _unique_exact_target(elements, args):
    """The one control whose name matches exactly, or None; safe to click even on a truncated list."""
    ranked, role = _match_target(elements, args)
    return _sole_control([e for rank, e in ranked if rank == 0], role)


def _pick_target(elements, args):
    """The one control to click, or a SemanticActionError saying why there is none."""
    ranked, role = _match_target(elements, args)
    matches = [e for _, e in ranked]
    if not matches:
        raise SemanticActionError(f"No clickable element matching {args['name']!r}", code="no_match")
    if "index" not in args and len(matches) > 1:
        top = [e for rank, e in ranked if rank == ranked[0][0]]
        # A lone partial match among weaker ones stays ambiguous; a lone exact one does not.
        if (len(top) > 1 or ranked[0][0] == 0) and (sole := _sole_control(top, role)):
            return sole
        candidates = "; ".join(compact_elements(matches[:5]))
        raise SemanticActionError(f"Ambiguous match for {args['name']!r} ({len(matches)} matches): "
                                  f"{candidates}. Specify index or role.", code="ambiguous")
    if (index := args.get("index", 0)) >= len(matches):
        raise SemanticActionError(f"Match index {index} out of range (found {len(matches)})",
                                  code="out_of_range")
    return matches[index]


def _cached_target(uia, args):
    """The control resolved from the turn's own snapshot, or None to ask the helper again.

    A truncated snapshot may omit other matches, so it settles only a unique exact name or a click whose
    caller chose an index; every failure is judged on a fresh, larger one.
    """
    if not uia or uia.get("elements_error") or args.get("crop") is not None:
        return None
    if uia.get("elements_truncated") and "index" not in args:
        return _unique_exact_target(uia.get("elements", []), args)
    try:
        return _pick_target(uia.get("elements", []), args)
    except SemanticActionError:
        return None


async def execute_click_element(session, args, *, cached_uia=None):
    """Click a control by name. The caller vouches that `cached_uia` still describes the screen."""
    _supported(session, "click_element")
    target = _cached_target(cached_uia, args)
    if target is None:
        uia = await request_uia(session, max_elements=250, crop=args.get("crop"))
        elements = _elements(uia)
        if not uia.get("elements_truncated") or "index" in args:
            target = _pick_target(elements, args)
        elif (target := _unique_exact_target(elements, args)) is None:
            matches = [e for _, e in _match_target(elements, args)[0]]
            msg, code = truncated_match_error(args["name"], matches, compact_elements)
            raise SemanticActionError(msg, code=code)
    point = {"x": target["cx"], "y": target["cy"]}
    await session.hud("driving", "Click", point)
    await session.command("double" if args.get("double") else "click",
                          {**point, "button": args.get("button", "left")})
    return {**point, "role": target.get("role"), "name": target.get("name")}


async def execute_wait_for(session, args, *, poll_interval=0.35):
    _supported(session, "wait_for")
    start = time.monotonic()
    deadline = start + args.get("timeout_ms", 8000) / 1000
    owner = session.owner
    conditions = ", ".join(f"{k}={args[k]!r}" for k in ("text", "gone", "url_contains") if k in args)

    def timed_out():
        return SemanticActionError(f"Timed out waiting for {conditions}", code="timeout")

    while True:
        if session.stopped or session.owner is not owner:
            raise HTTPException(409, "Desktop session ended or was taken over")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise timed_out()
        try:
            async with asyncio.timeout(remaining):
                uia = await request_uia(session, max_elements=250)
        except TimeoutError:
            raise timed_out() from None
        if time.monotonic() >= deadline:
            raise timed_out()
        elements = _elements(uia)
        selected = [e for e in elements
                    if not args.get("role") or _text(e.get("role")) == _text(args["role"])]
        texts = [_text((uia.get("window") or {}).get("title"))]
        texts += [_text(e.get(k)) for e in selected for k in ("name", "value")]
        urls = [_text(e.get("value")) for e in elements if _text(e.get("role")) in ("document", "edit")]
        def present(term, values):
            return any(_text(term) in value for value in values)
        if (("text" not in args or present(args["text"], texts))
                and ("gone" not in args or (not uia.get("elements_truncated")
                                            and not present(args["gone"], texts)))
                and ("url_contains" not in args or present(args["url_contains"], urls))):
            return {"matched": True, "elapsed_ms": round((time.monotonic() - start) * 1000)}
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise timed_out()
        # no-poll (e): bounded retries of an explicitly requested desktop condition probe.
        await asyncio.sleep(min(poll_interval, remaining))


async def find_controls(session, body):
    with in_flight(session):
        if not uia_supported(session):
            raise HTTPException(501, "UI Automation is not supported")
        uia = await request_uia(session, max_elements=250, crop=body.crop.model_dump() if body.crop else None)
        if not uia or uia.get("elements_error"):
            raise HTTPException(503, "UI elements unavailable; try again")
        matches = match_elements(uia.get("elements", []), query=body.query, role=body.role, exact=body.exact)
        selected = matches[:body.limit]
        return {"window": uia.get("window"),
                "matches": compact_elements(selected) if body.compact else selected,
                "total_matches": len(matches), "elements_truncated": bool(uia.get("elements_truncated"))}
