"""Single, unambiguous directives executed at the current pointer."""

import asyncio
import inspect
import re
from contextlib import suppress

from .desktop_drive_commands import parse_command
from .desktop_drive_tools import gemini_tools, openai_tools, validate_tool_call

SHORTCUTS = {
    "left": "left", "right": "right", "up": "up", "down": "down",
    "enter": "enter", "escape": "escape", "backspace": "backspace", "close window": "alt+f4",
    "page up": "pageup", "page down": "pagedown",
    "next tab": "ctrl+tab", "previous tab": "ctrl+shift+tab",
    "zoom in": "ctrl+=", "zoom out": "ctrl+-", "reload": "ctrl+r", "refresh": "ctrl+r",
    "go back": "alt+left", "go forward": "alt+right", "find": "ctrl+f", "undo": "ctrl+z",
}

STOP_PHRASES = frozenset((
    "stop", "stop it", "stop driving", "pause", "wait", "cancel", "abort", "hold on", "never mind",
    "nevermind", "never mind that"))


def is_stop_command(text: str) -> bool:
    """True when the whole utterance is a bare stop/pause/cancel phrase (no LLM needed)."""
    return " ".join(re.sub(r"[.!?,]", " ", (text or "").lower()).split()) in STOP_PHRASES


def instant(text):
    directive = text.strip()
    if not directive or directive.endswith("?"):
        return None
    phrase = " ".join(directive.lower().rstrip(".!").split())
    if phrase in SHORTCUTS:
        return "press", {"key": SHORTCUTS[phrase]}
    if match := re.fullmatch(r"scroll (up|down)(?: (\d{1,3}|page))?", phrase):
        direction, amount = match.groups()
        if amount == "page":
            return "press", {"key": "page" + direction}
        steps = int(amount or 3)
        if 1 <= steps <= 100:
            return "scroll", {"dx": 0, "dy": steps if direction == "up" else -steps}
    if phrase in ("click", "right click", "double click"):
        if phrase == "double click":
            return "double", {}
        return "click", {"button": "right" if phrase == "right click" else "left"}
    if phrase.startswith(("type ", "press ")):
        try:
            command = 'type ' + directive.split(maxsplit=1)[1] if phrase.startswith("type ") else phrase
            return parse_command(command, 1, 1, strict=True)
        except ValueError:
            pass
    return None


LIVE_EXTRA_TOOLS = (
    ("realtime_mode", "Hand a goal to the planner loop (enabled=true) or pause it (enabled=false).",
     {"enabled": {"type": "boolean"}, "goal": {"type": "string"}}, ["enabled"]),
    ("steer", "Redirect the running action without stopping it, e.g. left, higher, shoot.",
     {"text": {"type": "string"}}, ["text"]),
)


def live_tools(provider: str) -> list[dict]:
    if provider == "openai":
        return [t for t in openai_tools() if t["name"] != "zoom"] + [
            {"type": "function", "name": n, "description": d,
             "parameters": {"type": "object", "properties": p, "required": r}}
            for n, d, p, r in LIVE_EXTRA_TOOLS]
    decls = [d for d in gemini_tools()[0]["functionDeclarations"] if d["name"] != "zoom"]
    return [{"functionDeclarations": decls + [
        {"name": n, "description": d, "parameters": {"type": "object", "properties": p, "required": r}}
        for n, d, p, r in LIVE_EXTRA_TOOLS]}]


async def cancel_task(task: asyncio.Task | None) -> None:
    if task is not None and task is not asyncio.current_task() and not task.done():
        task.cancel()
        with suppress(Exception, asyncio.CancelledError):
            await task


async def wait_shielded(task: asyncio.Task | None, timeout: float | None = None) -> None:
    if task is not None and not task.done():
        with suppress(Exception):
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout)
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise


async def pause_and_settle(session, timeout: float = 4.0) -> None:
    """Pause the running directive and give it a bounded moment to unwind."""
    prev = session.task
    await session.pause()
    await wait_shielded(prev, timeout)


async def stop_driving(session) -> None:
    """Pause, drop queued live tool calls and release any keys a live call left held."""
    session.__dict__["_live_epoch"] = _epoch(session) + 1
    await pause_and_settle(session)
    if callable(release := getattr(session, "release_keys", None)) and not _failed(session):
        with suppress(Exception):
            await release()


async def stop_on_phrase(session, text: str) -> None:
    """A spoken stop halts any running or held action at once, without a model round-trip."""
    if text and is_stop_command(text) and (session.busy or getattr(session, "held", None)):
        await stop_driving(session)


async def hand_off(session, text: str) -> None:
    """Replace the running directive (if any) with a fresh planner turn."""
    if session.busy or getattr(session, "held", None):
        await stop_driving(session)
    if not _failed(session):  # Cleanup may have latched shutdown: never start a turn after it.
        await session.submit_hud(text=text, hands_free=False)


def _failed(session) -> bool:  # A live key release failed: the session is shutting down, nothing may act.
    return bool(session.__dict__.get("_live_failed"))


def live_steer(session):
    """An awaitable steer(text) when a live realtime run is active, else None."""
    steer = getattr(session, "steer", None)
    if not (session.busy and getattr(session, "realtime_active", False) and callable(steer)):
        return None

    async def call(text: str) -> None:
        if inspect.isawaitable(result := steer(text)):
            await result
    return call


CORRECTION_WORDS = frozenset((
    "no nope not that this one wrong other left right up down higher lower shoot fire stop wait back "
    "forward jump faster slower more less again go turn move").split())


def is_correction(text: str) -> bool:
    """A short steering utterance made only of correction words ("no, left", "not that")."""
    words = re.sub(r"[.!?,]", " ", (text or "").lower()).split()
    return 0 < len(words) <= 6 and all(w in CORRECTION_WORDS for w in words)


def _epoch(session) -> int:
    return session.__dict__.get("_live_epoch", 0)


def _motor_lock(session) -> asyncio.Lock:
    return session.__dict__.setdefault("_live_lock", asyncio.Lock())


def _planner_busy(session) -> bool:  # A planner directive, not a live motor command, owns the session.
    return bool(session.busy and session.task is not session.__dict__.get("_live_current"))


def open_live(session) -> dict:
    """Register a new live stream and return its private cleanup state."""
    owner, live = {}, session.__dict__.setdefault("_live_open", {})
    for old in live.values():  # One live stream at a time: earlier ones are dead and their keys are stale.
        old["closed"] = True
    live.clear()
    live[id(owner)] = owner  # Held by reference: ids stay unique.
    return owner


def _owner(session, owner):  # Direct callers share one lazily registered stream.
    if owner is None and "_live_default" not in session.__dict__:
        session.__dict__["_live_default"] = open_live(session)
    return session.__dict__["_live_default"] if owner is None else owner


def _due(session, owner, mine: bool) -> list:  # Keys of gone streams, plus this one's own when closing.
    live, held = session.__dict__.get("_live_open", {}), getattr(session, "held", ())
    return [k for k, who in session.__dict__.get("_live_keys", {}).items()
            if k in held and (who not in live or (mine and who == id(owner)))]


async def _reconcile(session, owner, mine: bool = False) -> bool:
    """Release due live-held keys; False (session dropped) if one sticks, so callers must not dispatch."""
    for key in _due(session, owner, mine):
        if _failed(session):
            return False
        if key in session.held:
            with suppress(Exception):  # A cancellation propagates: the caller must not dispatch either.
                await _primitive(session, "release", {"key": key}, owner)
        if key in session.held:  # Rejected or lost: latch shutdown so no later dispatch can slip past it.
            session.__dict__["_live_failed"] = True
            session.hub.drop(session)
            return False
    return True


async def _abort(session, task, owner) -> None:
    """Cancel a live motor command and tell the helper to stop acting on it, even if cancelled again."""
    if task is not None and not task.done():
        task.cancel()
        with suppress(Exception, asyncio.CancelledError):
            await task
    if task is None or not task.cancelled():
        return
    live = session.__dict__.get("_live_current")
    if owner.get("stopped") is not task and (live is task or live is None or live.done()):
        # Leaving "driving" halts the helper: once per command, never over a newer stream's command,
        # and shielded so a second cancel cannot skip it.
        owner["stopped"] = task
        owner["stop"] = asyncio.ensure_future(session.hud("idle", "Stopped", caption=""))
    if (stop := owner.get("stop")) is not None:
        await asyncio.shield(stop)


async def release_live(session, owner=None) -> None:
    """One live stream closed: abort its own in-flight command and keys, never a planner or newer stream."""
    owner = _owner(session, owner)
    owner["closed"] = True  # Its queued calls must not run after the close.
    with suppress(Exception, asyncio.CancelledError):
        await _abort(session, owner.pop("task", None), owner)
    if (stop := owner.get("stop")) is not None and not stop.done():
        with suppress(Exception, asyncio.CancelledError):  # A stuck helper must not hang close.
            await asyncio.wait_for(asyncio.shield(stop), 5.0)
    session.__dict__.get("_live_open", {}).pop(id(owner), None)  # Its keys are stale for every stream now.
    if _due(session, owner, True) and not _planner_busy(session):
        async with _motor_lock(session):  # FIFO: ahead of any replacement command, which also reconciles.
            await _reconcile(session, owner, mine=True)


async def _primitive(session, verb: str, args: dict, owner: dict) -> dict:
    """Run one motor command as a tracked mini-directive so pause, stop and user input can interrupt it."""
    if _failed(session):
        return {"ok": False, "error": "session is shutting down"}
    if _planner_busy(session) and verb in ("hold", "release"):  # Never touch the planner's key state.
        return {"ok": False, "error": "a planner run owns the keyboard; use press instead"}
    if session.status != "driving":  # The helper only accepts commands while the HUD says driving.
        await session.hud("driving", verb.capitalize(), args if "x" in args else None)
    task = asyncio.create_task(session.command(verb, args))
    owner["task"] = session.__dict__["_live_current"] = task
    if verb == "hold":  # DriveSession records a hold before its ACK, so ownership starts at dispatch.
        session.__dict__.setdefault("_live_keys", {})[args["key"]] = id(owner)
    result = None  # With a planner run active, act inside it (still abortable) instead of owning the task.
    if not _planner_busy(session):
        from .desktop_drive_loop import Result  # Deferred: the loop imports this module.
        session.result = result = Result()
        session.task = task
    try:
        await asyncio.wait({task})
    except asyncio.CancelledError:
        await _abort(session, task, owner)  # A cancelled tool call must not leave its command running.
        raise
    if task.cancelled():
        return {"ok": False, "error": "paused by user"}
    task.result()
    if verb == "release":
        session.__dict__.setdefault("_live_keys", {}).pop(args["key"], None)
    if result is not None:
        result.ok, result.status = True, "done"
    return {"ok": True}


async def execute_live_tool(session, name: str, args: dict, owner: dict | None = None) -> dict:
    """Run one model tool call against the Drive session with no planner or is_for_me round-trip."""
    args, owner = args if isinstance(args, dict) else {}, _owner(session, owner)
    down = {"ok": False, "error": "session is shutting down"}
    if _failed(session):
        return down
    if name == "realtime_mode":
        await (hand_off(session, str(args.get("goal") or "Continue").strip()) if args.get("enabled", True)
               else stop_driving(session))
        return down if _failed(session) else {"ok": True}
    if name == "steer":
        text = str(args.get("text", ""))
        await (steer(text) if (steer := live_steer(session)) else hand_off(session, text))
        return down if _failed(session) else {"ok": True}
    meta = session.latest[0] if session.latest is not None else None
    width, height = (meta.width, meta.height) if meta else (1920, 1080)
    verb, checked = validate_tool_call(name, args, width, height, active_overlay=session.active_overlay)
    if verb in ("say", "ask", "done"):
        session.awaiting_input = verb == "ask" or session.awaiting_input
        await session.set_overlay(text=checked["text"])
    elif verb == "overlay":
        await session.set_overlay(**checked)
    elif verb == "clear":
        await session.clear_overlay()
    elif verb != "note":
        epoch = _epoch(session)
        async with _motor_lock(session):  # Strictly in order; a stop drops the queued calls.
            if _epoch(session) != epoch or owner.get("closed"):
                return {"ok": False, "error": "stopped by user"}
            if not _planner_busy(session):  # A dropped stream's keys go up before any new command.
                if not await _reconcile(session, owner):
                    return {"ok": False, "error": "could not release held keys"}
                if _epoch(session) != epoch or owner.get("closed"):
                    return {"ok": False, "error": "stopped by user"}
            return await _primitive(session, verb, checked, owner)
    return {"ok": True}
