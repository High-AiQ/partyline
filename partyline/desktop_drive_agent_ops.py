"""Direct agent eyes (`look`) and hands (`act`) for an approved Desktop Drive grant.

Both run against the live session without the planner: `look` is read-only, `act` validates a whole
batch of steps before it sends the first one, then runs the batch as the session's one cancellable task.
"""

import asyncio
import base64

from fastapi import HTTPException
from pydantic import BaseModel, Field

from .desktop_drive_act_guard import ActBatchGuard
from .desktop_drive_loop import Result
from .desktop_drive_motor import clip_overlay
from .desktop_drive_session import SOCKET_ERRORS
from .desktop_drive_takeover import in_flight
from .desktop_drive_uia import budget_snapshot, compact_snapshot, request_uia, uia_supported
from .desktop_drive_tools import crop_roi_jpeg, validate_tool_call
from .media_formats import MediaError
from .screen_frame_store import store_frame

SESSION_MEDIA_BYTES = 128 * 1024 * 1024  # frames one grant may store; a loop of looks cannot fill the disk
# Direct verbs only: planner meta tools (done, ask, zoom, note, realtime_mode...) are refused.
ALLOWED = frozenset({
    "click", "double_click", "move", "drag", "scroll", "type_text", "press_key", "hold_key",
    "release_key", "wait", "click_element", "wait_for", "key_burst", "set_keys", "move_relative",
    "overlay", "clear_overlay", "say"})
ALIASES = {"double": "double_click", "type": "type_text", "press": "press_key", "hold": "hold_key",
           "release": "release_key", "clear": "clear_overlay"}


class CropBox(BaseModel):
    """A region centred on (x, y) in full-screen pixels, as with the planner's zoom."""
    x: int = Field(ge=0, le=16384)
    y: int = Field(ge=0, le=16384)
    width: int = Field(gt=0, le=16384)
    height: int = Field(gt=0, le=16384)


class LookIn(BaseModel):
    crop: CropBox | None = None
    include_image: bool = True
    include_elements: bool = True
    max_elements: int = Field(default=120, ge=1, le=250)
    max_image_bytes: int | None = Field(default=None, gt=0)  # a caller with a small reply budget (MCP)
    compact: bool = False  # MCP: compact UIA lines before the text budget; REST keeps structured dicts


class ActionStep(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    args: dict = Field(default_factory=dict)


class ActIn(BaseModel):
    crop: CropBox | None = None
    actions: list[ActionStep] = Field(min_length=1, max_length=12)
    look_after: bool = True
    include_image: bool = True
    include_elements: bool = True
    max_elements: int = Field(default=120, ge=1, le=250)
    max_image_bytes: int | None = Field(default=None, gt=0)
    compact: bool = False
    timeout_s: float = Field(default=60, gt=0, le=300)
    guard_divergence: bool = True  # stop between steps when an unexpected screen appears


async def current_frame(session, turn=0):
    owner = session.owner
    try:
        frame = await session.frame_for_turn(turn)
    except TimeoutError as exc:
        raise HTTPException(504, "The helper has not sent a screen frame yet; try again shortly") from exc
    if session.stopped:
        raise HTTPException(409, "Desktop session ended")
    if session.owner is not owner:  # a person took over while we waited
        raise HTTPException(409, f"Desktop taken over by {session.owner.owner_label}")
    return frame


async def _persist(session, store, jpeg):
    if store is None or not session.owner.conv_id:
        return None
    used = session.__dict__.get("agent_media_bytes", 0)
    if used + len(jpeg) > SESSION_MEDIA_BYTES:
        raise HTTPException(409, f"Session media cap: at most {SESSION_MEDIA_BYTES // 1048576} MiB of "
                                 "desktop frames per grant; release and request a new one")
    session.__dict__["agent_media_bytes"] = used + len(jpeg)  # reserved before the await: calls overlap
    try:
        ref = await store_frame(store, session.owner.conv_id, jpeg, "image/jpeg",
                                name="desktop-frame", title="Desktop frame")
    except MediaError as exc:
        session.__dict__["agent_media_bytes"] -= len(jpeg)
        raise HTTPException(422, f"The frame was rejected: {exc.detail}") from exc
    except BaseException:
        session.__dict__["agent_media_bytes"] -= len(jpeg)
        raise
    return ref.model_dump(mode="json")


async def snapshot(session, store, frame, jpeg, *, crop=None, include_image=True, max_image=None,
                   screen_changed=None, include_elements=False, max_elements=120, compact=False):
    """What the agent sees: state, an optional crop, a stored `file` reference and the inline JPEG."""
    meta, region = frame, None
    if crop is not None:
        try:
            jpeg, region = crop_roi_jpeg(jpeg, crop.x, crop.y, crop.width, crop.height,
                                         meta.width, meta.height)
        except ValueError as exc:
            raise HTTPException(422, f"Invalid crop: {exc}") from exc
    out = {"session_id": session.id, "width": meta.width, "height": meta.height, "seq": meta.seq,
           "ts": meta.ts, "status": session.status, "active_overlay": session.active_overlay,
           "held": sorted(session.held), "user_clicks": session.breadcrumbs(),
           "conversation": session.conversation_history()}
    if screen_changed is not None:
        out["screen_changed"] = screen_changed
    if region is not None:
        out["crop_region"] = region
    if include_elements and uia_supported(session):
        uia = await request_uia(session, max_elements=max_elements,
                                crop=crop.model_dump() if crop is not None else None)
        if uia:
            out.update(uia)
    if (file := await _persist(session, store, jpeg)) is not None:
        out["file"] = file
    if compact:
        compact_snapshot(out)
    if max_image is not None:
        budget_snapshot(out)
    if include_image:
        if max_image is None or len(jpeg) <= max_image:
            out["image_b64"] = base64.b64encode(jpeg).decode("ascii")
        else:
            out["image_omitted"] = "frame too large to inline; crop or fetch `file`"
    return out


async def look(session, store, body):
    with in_flight(session):
        frame, jpeg = await current_frame(session)
        return await snapshot(session, store, frame, jpeg, crop=body.crop, include_image=body.include_image,
                              max_image=body.max_image_bytes, include_elements=body.include_elements,
                              max_elements=body.max_elements, compact=body.compact)


def validate_batch(session, frame, steps):
    """Every step must validate before any is sent; returns [(verb, args)]."""
    checked, overlay = [], session.active_overlay
    for index, step in enumerate(steps):
        name = ALIASES.get(step.name, step.name)
        if name not in ALLOWED:
            raise HTTPException(422, f"actions[{index}]: {step.name!r} is not a direct desktop action")
        try:
            if name in ("click_element", "wait_for"):
                from .desktop_drive_semantic import validate_semantic_step
                verb, args = validate_semantic_step(name, step.args, frame.width, frame.height)
            else:
                verb, args = validate_tool_call(name, step.args, frame.width, frame.height,
                                                active_overlay=overlay)
        except (ValueError, TypeError, KeyError, OverflowError) as exc:
            raise HTTPException(422, f"actions[{index}] {step.name}: {exc}") from exc
        if verb == "overlay":
            overlay = args
        elif verb == "clear":
            overlay = None
        elif verb == "say":  # _step shows it as a default-styled overlay
            overlay = {"text": clip_overlay(args["text"]), "x": None, "y": None,
                       "color": "white", "size": "md", "theme": "dark"}
        checked.append((verb, args))
    return checked


async def _step(session, result, verb, args):
    if verb in ("click_element", "wait_for"):
        from .desktop_drive_semantic import execute_click_element, execute_wait_for
        details = await (execute_click_element(session, args) if verb == "click_element"
                         else execute_wait_for(session, args))
        result.actions.append({"verb": verb, "args": args, **details})
        return
    if verb == "overlay":
        await session.set_overlay(**args)
    elif verb == "clear":
        await session.clear_overlay()
    elif verb == "say":
        session.record_chat("assistant", args["text"], "reply")
        await session.set_overlay(text=clip_overlay(args["text"]))
        await session.hud("driving", args["text"])
    else:
        target = args if "x" in args else None
        if session.status != "driving" or target:
            await session.hud("driving", verb.capitalize(), target)
        await session.command(verb, args)
    result.actions.append({"verb": verb, "args": args})


async def _run(session, steps, result, timeout, guard_divergence, before, before_jpeg):
    from .desktop_drive_semantic import SemanticActionError

    failure = "Desktop action failed"
    had_overlay_op = any(verb in ("overlay", "say", "clear") for verb, _ in steps)
    try:
        async with asyncio.timeout(timeout), ActBatchGuard(
                session, steps, result, enabled=guard_divergence, seq=before, jpeg=before_jpeg) as guard:
            for index, (verb, args) in enumerate(steps):
                await _step(session, result, verb, args)
                if await guard.diverged(index):
                    break
        if result.status != "diverged":
            if (not had_overlay_op and isinstance(session.active_overlay, dict)
                    and session.active_overlay.get("color") == "amber"):
                await session.clear_overlay()
            await session.hud("idle", (session.active_overlay or {}).get("text") or "Ready")
            result.ok, result.status = True, "done"
            result.summary = f"Executed {len(steps)} action{'s' if len(steps) != 1 else ''}"
    except SemanticActionError as exc:
        result.status, result.summary = "error", str(exc)
    except TimeoutError:
        result.status, result.summary = "timeout", "Desktop actions timed out"
    except Exception:
        result.status, result.summary = "error", failure
    finally:
        result.user_clicks = session.breadcrumbs()
        # _finished drops a session that still holds keys, so a batch never leaves any held.
        await session.release_keys()
    if not result.ok and not session.stopped and not result.paused_by_user:
        await session.hud("idle", result.summary)


def refuse_if_busy(session):
    if session.stopped or session.busy or session.audio_meta is not None:
        raise HTTPException(409, f"Desktop busy with {session.owner.owner_label}")


async def act(session, store, body, receive=None):
    with in_flight(session):  # a click or key during this call takes the desktop from the agent
        return await _act(session, store, body, receive)


async def _act(session, store, body, receive):
    refuse_if_busy(session)
    owner = session.owner
    frame, before_jpeg = await current_frame(session)
    steps, before = validate_batch(session, frame, body.actions), frame.seq
    refuse_if_busy(session)  # the frame wait yielded: a person may have taken over
    session.queued = None
    session.result = result = Result()
    session.task = task = asyncio.create_task(
        _run(session, steps, result, body.timeout_s, body.guard_divergence, before, before_jpeg))
    task.add_done_callback(session._finished)
    watcher = asyncio.create_task(session._watch_disconnect(task, receive)) if receive else None
    try:
        await asyncio.shield(task)
    except SOCKET_ERRORS:
        result.ok, result.status, result.summary = False, "error", "Lost desktop connection"
    except asyncio.CancelledError:
        if asyncio.current_task().cancelling():
            if session.task is task:
                session.interrupt("aborted", "Request cancelled")
            raise
    finally:
        if watcher:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
    if (watcher and not watcher.cancelled() and watcher.result() and session.task is task
            and not result.paused_by_user and not session.held and session.audio_meta is None):
        await session.hud("idle", "Request cancelled")
    if any(verb in ("click_element", "wait_for") for verb, _ in steps):
        if session.stopped or session.owner is not owner:
            raise HTTPException(409, "Desktop session ended or was taken over")
    out = {"ok": result.ok, "status": result.status, "summary": result.summary,
           "paused_by_user": result.paused_by_user, "executed": result.actions,
           "user_clicks": result.user_clicks, "held": sorted(session.held)}
    if diverged := result.status == "diverged":
        out["aborted_mid_batch"] = True
    if body.look_after and (result.ok or diverged) and not session.stopped and session.owner is owner:
        try:
            after, jpeg = await current_frame(session, 1)
            seen = await snapshot(session, store, after, jpeg, crop=body.crop,
                                  include_image=body.include_image,
                                  max_image=body.max_image_bytes, screen_changed=after.seq > before,
                                  include_elements=body.include_elements, max_elements=body.max_elements,
                                  compact=body.compact)
            out = {**seen, **out}  # the batch outcome wins over the session's own status
        except HTTPException as exc:  # the actions already ran: report them, not a bare error
            out["look_error"] = exc.detail
    if body.max_image_bytes is not None:
        image = out.pop("image_b64", None)
        if body.compact:
            compact_snapshot(out)
        budget_snapshot(out)
        if image is not None:
            out["image_b64"] = image
    return out
