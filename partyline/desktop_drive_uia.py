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


def budget_snapshot(value):
    """Keep room for the image and JSON-RPC framing, including escaped JSON text."""
    def size():
        return len(json.dumps(json.dumps(value, ensure_ascii=True), ensure_ascii=True))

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
