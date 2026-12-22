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


class SemanticActionError(Exception):
    """An actionable failure which does not invalidate the session."""


def _text(value):
    return value.casefold() if isinstance(value, str) else ""


def match_elements(elements, *, query=None, name=None, role=None, exact=False, clickable_only=False):
    needle = _text(name if name is not None else query)
    ranked = []
    for element in elements:
        if role is not None and _text(element.get("role")) != _text(role):
            continue
        if clickable_only and (element.get("enabled") is False or any(
                type(element.get(k)) is not int for k in ("cx", "cy"))):
            continue
        label = _text(element.get("name"))
        others = [_text(element.get(k)) for k in ("value", "automation_id")] if query is not None else []
        if label == needle:
            rank = 0
        elif not exact and label.startswith(needle):
            rank = 1
        elif not exact and needle in label:
            rank = 2
        elif any(needle == v if exact else needle in v for v in others):
            rank = 3
        else:
            continue
        ranked.append((rank, element))
    return [e for _, e in sorted(ranked, key=lambda item: item[0])]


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
        raise SemanticActionError(f"{action} requires a helper with UI Automation support")


def _elements(uia):
    if not uia or uia.get("elements_error"):
        raise SemanticActionError("UI elements unavailable; try again")
    return uia.get("elements", [])


async def execute_click_element(session, args):
    _supported(session, "click_element")
    uia = await request_uia(session, max_elements=250, crop=args.get("crop"))
    elements = _elements(uia)
    if uia.get("elements_truncated") and "index" not in args:
        raise SemanticActionError("UI elements truncated; narrow the crop or specify an index")
    matches = match_elements(elements, name=args["name"], role=args.get("role"),
                             exact=args.get("exact", False), clickable_only=True)
    if not matches:
        raise SemanticActionError(f"No clickable element matching {args['name']!r}")
    index = args.get("index")
    if index is None and len(matches) > 1:
        exact = [e for e in matches if _text(e.get("name")) == _text(args["name"])]
        if not args.get("exact", False) and len(exact) == 1:
            matches = exact
        else:
            candidates = "; ".join(compact_elements(matches[:5]))
            raise SemanticActionError(f"Ambiguous match for {args['name']!r} ({len(matches)} matches): "
                                      f"{candidates}. Specify index or role.")
    index = index if index is not None else 0
    if index >= len(matches):
        raise SemanticActionError(f"Match index {index} out of range (found {len(matches)})")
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
        return SemanticActionError(f"Timed out waiting for {conditions}")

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
