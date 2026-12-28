"""Request structured controls from a capable desktop helper."""

import asyncio
import json
from uuid import uuid4

from fastapi import HTTPException

from .desktop_drive_session import SOCKET_ERRORS

UIA_CAPABILITY = "drive_uia"


def uia_supported(session):
    return UIA_CAPABILITY in session.device.get("capabilities", ())


def _check_owner(session, owner):
    if session.stopped or session.owner is not owner:
        raise HTTPException(409, "Desktop session ended or was taken over")


def _clean(value, depth=0):
    if depth > 3:
        return None
    if isinstance(value, dict):
        return {str(k)[:100]: _clean(v, depth + 1) for k, v in list(value.items())[:50]}
    if isinstance(value, list):
        return [_clean(v, depth + 1) for v in value[:250]]
    if isinstance(value, str):
        return value[:2000]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return None


async def request_uia(session, *, max_elements=120, crop=None, timeout=2.5):
    if session.stopped or not uia_supported(session):
        return None
    owner = session.owner
    req_id = uuid4().hex
    pending = session.__dict__.setdefault("_uia_pending", {})
    future = pending[req_id] = asyncio.get_running_loop().create_future()
    wire = {"type": "drive_uia_request", "session_id": session.id, "req_id": req_id,
            "max_elements": max(1, min(250, int(max_elements)))}
    if crop is not None:
        wire["crop"] = crop
    try:
        await session._send_raw(wire)
        message = await asyncio.wait_for(future, timeout)
    except asyncio.CancelledError:
        if asyncio.current_task().cancelling():
            raise
        raise HTTPException(409, "Desktop session ended") from None
    except SOCKET_ERRORS:
        _check_owner(session, owner)
        return {"elements_error": "UI elements timed out"}
    finally:
        pending.pop(req_id, None)
    _check_owner(session, owner)
    if message.get("ok") is False:
        return {"elements_error": str(message.get("error") or "UI elements unavailable")[:200]}
    window = message.get("window")
    elements = message.get("elements")
    elements = elements if isinstance(elements, list) else []
    return {"window": _clean(window) if isinstance(window, dict) else None,
            "elements": [_clean(e) for e in elements[:250] if isinstance(e, dict)],
            "elements_truncated": bool(message.get("elements_truncated") or message.get("truncated"))
            or len(elements) > 250}


def resolve_uia(session, message):
    future = session.__dict__.get("_uia_pending", {}).pop(message.get("req_id"), None)
    if future is not None and not future.done():
        future.set_result(message)


def cancel_uia(session):
    pending = session.__dict__.get("_uia_pending", {})
    for future in pending.values():
        future.cancel()
    pending.clear()


def _clip_executed_value(value, depth=0):
    if isinstance(value, str):
        return (value[:59] + "\u2026", True) if len(value) > 60 else (value, False)
    if value is None or isinstance(value, (bool, int, float)):
        return value, False
    if depth >= 3:
        return _text(str(value), 60), True
    if isinstance(value, list):
        items, cut = [], len(value) > 8
        for item in value[:8]:
            short, item_cut = _clip_executed_value(item, depth + 1)
            items.append(short)
            cut = cut or item_cut
        return items, cut
    if isinstance(value, dict):
        out, cut = {}, len(value) > 8
        for k, v in list(value.items())[:8]:
            key = str(k)
            short, val_cut = _clip_executed_value(v, depth + 1)
            out[key[:40]] = short
            cut = cut or val_cut or len(key) > 40
        return out, cut
    return _text(str(value), 60), True


def _compact_executed(entries):
    compacted, changed = [], False
    for entry in entries:
        short, cut = _clip_executed_value(entry)
        if cut and isinstance(short, dict):
            short["args_truncated"] = True
        compacted.append(short)
        changed = changed or cut
    return compacted, changed


def budget_snapshot(value):
    """Keep room for the image and JSON-RPC framing, including escaped JSON text."""
    def size():
        return len(json.dumps(json.dumps(value, ensure_ascii=True), ensure_ascii=True))

    executed = value.get("executed")
    if isinstance(executed, list) and size() > 19_000:
        compacted, changed = _compact_executed(executed)
        if changed:
            value["executed"] = compacted
            value["response_truncated"] = True
    elements = value.get("elements")
    if isinstance(elements, list) and size() > 19_000:
        value["elements"] = []
        value["elements_truncated"] = True
        for element in elements:
            value["elements"].append(element)
            if size() > 19_000:
                value["elements"].pop()
                break
    if size() > 19_000 and "window" in value:
        value["window"] = None
        value["elements_truncated"] = True
    for key in ("conversation", "user_clicks", "active_overlay", "executed", "held", "summary"):
        if size() <= 19_000:
            break
        if key in value:
            value.pop(key)
            value["response_truncated"] = True


_DECORATIVE_ROLES = ("Pane", "Group", "Custom")
_TOGGLES = ("on", "off", "indeterminate")
_EXPANDS = ("collapsed", "expanded", "partial")


def _text(value, limit):
    text = " ".join(value.split()) if isinstance(value, str) else ""
    return text if len(text) <= limit else text[:limit - 1] + "\u2026"


def _compact_element(element):
    role = element.get("role") if isinstance(element.get("role"), str) else ""
    role = role or "Element"
    name, value = _text(element.get("name"), 80), _text(element.get("value"), 80)
    password = bool(element.get("password"))
    if role in _DECORATIVE_ROLES and not name and not value and not element.get("focused") and not password:
        return None
    label = name
    automation_id = element.get("automation_id")
    if not label and isinstance(automation_id, str) and not automation_id.startswith("view_"):
        label = _text(automation_id, 40)
    line = f'{role} "{label}"' if label else role
    cx, cy = element.get("cx"), element.get("cy")
    if cx is not None and cy is not None:
        line += f" ({cx},{cy})"
    if value and not password and value != label:
        line += f' ="{value}"'
    flags = [flag for flag, on in (
        ("disabled", element.get("enabled") is False), ("focused", element.get("focused") is True),
        ("selected", element.get("selected") is True), ("password", password)) if on]
    if element.get("toggle") in _TOGGLES:
        flags.append(f"toggle={element['toggle']}")
    if element.get("expand") in _EXPANDS:
        flags.append(element["expand"])
    return f"{line} [{','.join(flags)}]" if flags else line


def compact_elements(elements):
    """Format structured UIA controls as one-line strings for token-lean MCP replies."""
    lines = (_compact_element(e) for e in elements if isinstance(e, dict))
    return [line for line in lines if line]


_NOISE_DEFAULTS = (("held", []), ("user_clicks", []), ("active_overlay", None),
                   ("paused_by_user", False), ("elements_truncated", False))


def compact_snapshot(value):
    """Compact UIA controls and drop echo/empty boilerplate in place (idempotent; MCP only)."""
    elements = value.get("elements")
    if isinstance(elements, list) and any(isinstance(e, dict) for e in elements):
        value["elements"] = compact_elements(elements)
    chat = value.get("conversation")
    if isinstance(chat, list):
        kept = [m for m in chat if not (isinstance(m, dict) and m.get("role") == "assistant")]
        if kept:
            value["conversation"] = kept
        else:
            value.pop("conversation")
    for key, default in _NOISE_DEFAULTS:
        if key in value and value[key] == default and type(value[key]) is type(default):
            value.pop(key)


def compact_context(context, notes=None):
    """Compact a controls reply in place to its size budget, which any notes share."""
    if notes:
        context["notes"] = notes
    compact_snapshot(context)
    budget_snapshot(context)
    return context


def landed_context(session, result):
    """The last planner turn's own reading, compacted for the caller; None once it may be out of date.

    It is built from the helper's raw reply, so coordinates stay in native pixels for every planner.
    """
    seq, acted, raw = result._landing or (None, 0, None)
    if (not result.ok or not raw or raw.get("elements_error") or len(result.actions) != acted
            or session.changed.is_set() or session.latest is None or session.latest[0].seq != seq):
        return None
    return compact_context(dict(raw), result.notes)
