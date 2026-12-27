"""Semantic actions resolved against live accessibility controls."""
import asyncio
import time

from fastapi import HTTPException
from pydantic import BaseModel, Field

from .desktop_drive_agent_ops import CropBox
from .desktop_drive_takeover import in_flight
from .desktop_drive_uia import compact_elements, request_uia, uia_supported


class FindIn(BaseModel):
    query: str = Field(min_length=1, max_length=200, pattern=r"\S")
    role: str | None = Field(default=None, max_length=64)
    exact: bool = False
    crop: CropBox | None = None
    limit: int = Field(default=25, ge=1, le=100)
    compact: bool = False


INTERACTIVE_ROLES = frozenset({
    "button", "link", "hyperlink", "menuitem", "tabitem", "combobox", "checkbox",
    "radiobutton", "edit", "listitem", "treeitem", "splitbutton", "togglebutton",
    "slider", "spinbutton", "menubar",
})
PASSIVE_ROLES = frozenset({
    "text", "heading", "static", "document", "pane", "group", "image", "table", "custom",
})


class SemanticActionError(Exception):
    """An actionable failure which does not invalidate the session."""

    def __init__(self, message: str, *, code: str = "error"):
        super().__init__(message)
        self.code = code


def _text(value):
    return value.casefold() if isinstance(value, str) else ""


def _norm_label(value) -> str:
    return " ".join(value.split()).casefold() if isinstance(value, str) else ""


def _fallback_label(element) -> str:
    name = element.get("name")
    if isinstance(name, str) and name.strip():
        return ""
    auto_id = element.get("automation_id")
    if isinstance(auto_id, str) and auto_id.strip() and not auto_id.startswith("view_"):
        return _norm_label(auto_id)
    return ""


def _role_tier(element) -> int:
    role = _text(element.get("role"))
    if role in INTERACTIVE_ROLES:
        return 0
    return 2 if role in PASSIVE_ROLES else 1


def _rank_match(needle, label, fallback, others, exact):
    if label == needle:
        return 0
    if not exact and label.startswith(needle):
        return 1
    if not exact and needle in label:
        return 2
    if fallback:
        if fallback == needle:
            return 3
        if not exact and fallback.startswith(needle):
            return 4
        if not exact and needle in fallback:
            return 5
    if any(needle == v if exact else needle in v for v in others):
        return 3
    return None


def _unclip_name(name: str):
    clipped = name.endswith("\u2026")
    stripped = name.rstrip("\u2026") if clipped else name
    if clipped and not stripped:
        return name, False
    return stripped, clipped


def _match_ranked(elements, *, query=None, name=None, role=None, exact=False, clickable_only=False):
    raw_needle = name if name is not None else query
    stripped, clipped = _unclip_name(raw_needle) if name is not None and isinstance(raw_needle, str) else (
        raw_needle, False)
    needle = _norm_label(stripped)
    match_exact = exact and not clipped
    ranked = []
    for element in elements:
        if role is not None and _text(element.get("role")) != _text(role):
            continue
        if clickable_only and (element.get("enabled") is False or any(
                type(element.get(k)) is not int for k in ("cx", "cy"))):
            continue
        label = _norm_label(element.get("name"))
        fallback = _fallback_label(element) if name is not None and clickable_only else ""
        others = [_text(element.get(k)) for k in ("value", "automation_id")] if query is not None else []
        rank = _rank_match(needle, label, fallback, others, match_exact)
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


async def execute_click_element(session, args):
    _supported(session, "click_element")
    uia = await request_uia(session, max_elements=250, crop=args.get("crop"))
    elements = _elements(uia)
    if uia.get("elements_truncated") and "index" not in args:
        raise SemanticActionError("UI elements truncated; narrow the crop or specify an index",
                                  code="truncated")
    ranked = _match_ranked(elements, name=args["name"], role=args.get("role"),
                           exact=args.get("exact", False), clickable_only=True)
    matches = [e for _, e in ranked]
    if not matches:
        raise SemanticActionError(f"No clickable element matching {args['name']!r}", code="no_match")
    index = args.get("index")
    if index is None and len(matches) > 1:
        stripped, clipped = _unclip_name(args["name"])
        needle = _norm_label(stripped)
        exact = [e for e in matches if _norm_label(e.get("name")) == needle]
        top_rank = ranked[0][0]
        top = [e for r, e in ranked if r == top_rank]
        if not args.get("exact", False) and not clipped and len(exact) == 1:
            matches = exact
        elif args.get("role") is None and len(top) > 1:
            interactive = [e for e in top if _text(e.get("role")) in INTERACTIVE_ROLES]
            others = [e for e in top if _text(e.get("role")) not in INTERACTIVE_ROLES]
            if (len(interactive) == 1 and others
                    and all(_text(e.get("role")) in PASSIVE_ROLES for e in others)):
                matches = interactive
        if len(matches) > 1:
            candidates = "; ".join(compact_elements(matches[:5]))
            raise SemanticActionError(f"Ambiguous match for {args['name']!r} ({len(matches)} matches): "
                                      f"{candidates}. Specify index or role.", code="ambiguous")
    index = index if index is not None else 0
    if index >= len(matches):
        raise SemanticActionError(f"Match index {index} out of range (found {len(matches)})",
                                  code="out_of_range")
    target = matches[index]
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
