"""Continuous real-time motor loop plus the shared step, loop-breaker and realtime-verb helpers."""

import asyncio
import inspect
import json
import logging
import time
from contextlib import aclosing, asynccontextmanager, suppress

from . import desktop_drive_tools as _tools
from .desktop_drive_commands import MAX_OVERLAY_TEXT
from .desktop_drive_guard import (
    MAX_REPEAT_ANY, MAX_STAGNANT_REPEATS, RepeatGuard, _NEAR_PX, _POINTER, near_same)
from .desktop_drive_openai_ws import MotorSocket
from .desktop_drive_motor_state import MotorTracker, resolve_motor_settings, _shrink, decode_motor_text
from .desktop_drive_protocol import MAX_CHAT_ENTRY_CHARS
from .desktop_drive_providers import stream_plan
from .op_timing import pushed

try:
    from .desktop_drive_realtime_grammar import REALTIME_GRAMMAR
except ImportError:  # sibling module not merged yet
    REALTIME_GRAMMAR = (
        "You steer a live game or app in a tight loop. Each reply is one short burst of tool calls: "
        "set_keys for held keys, key_burst for taps, move_relative for aiming, say for a brief note, "
        "realtime_mode(enabled=false) to hand back to the planner, done or ask when finished. "
        "Never narrate; act on the newest frame."
    )

logger = logging.getLogger(__name__)
RT_VERBS = frozenset({"set_keys", "key_burst", "move_relative", "game_tick"})
RT_CAPABILITY = "drive_realtime_input"
RT_PROFILE = {"max_long_edge": 640, "jpeg_quality": 55, "min_change": 0.0, "max_fps": 15}
PRECISION_PROFILE = {"max_long_edge": 1280, "jpeg_quality": 75, "min_change": 0.00002, "max_fps": 12}
RESUME_PLANNER = ""  # run_realtime_motor summary when control returns to the normal planner
_UNPARSED = "Planner reply could not be understood as desktop commands."
_GENERIC_DONE = frozenset({"done", "finished", "completed", "ok"})
_HUD_EVERY_S, _MAX_TICK_ACTIONS, _MAX_BAD_TICKS = 1.5, 8, 5
_SCALED = {"x": 0, "x1": 0, "x2": 0, "y": 1, "y1": 1, "y2": 1}
__all__ = ["MAX_REPEAT_ANY", "MAX_STAGNANT_REPEATS", "RepeatGuard", "_NEAR_PX", "near_same"]

class SafeFailure(RuntimeError):
    pass


@asynccontextmanager
async def supervisor_lease(session, settings, *, loading_hud: str | None = None):
    """Acquire and release an idle-managed local model lease when planner_model is openai-compatible."""
    supervisor = getattr(getattr(session, "hub", None), "realtime_supervisor", None)
    lease = None
    if supervisor and settings.planner_model.startswith("openai-compatible:"):
        kw = {}
        if loading_hud:
            async def status(_text):
                await session.hud("driving", loading_hud)
            kw["on_status"] = status
        lease = await supervisor.acquire(settings.planner_model, settings.planner_base_url, **kw)
    try:
        yield lease
    finally:
        if lease is not None:
            with suppress(Exception):
                await supervisor.release(lease)

def clip_overlay(text: str) -> str:
    s = text.strip()
    return s if len(s) <= MAX_OVERLAY_TEXT else s[:MAX_OVERLAY_TEXT - 1].rstrip() + "…"

def same_reply(said: list[str], text: str, nudged: bool) -> bool:
    return bool(said and (said[-1] == text or (nudged and said[-1].strip() == text.strip())))

async def finish_step(session, summary: str, *, overlay_used=False, last_said=None, record=True,
                      show_overlay=True):
    kept = last_said is not None and (
        summary.strip().lower() in _GENERIC_DONE or clip_overlay(summary) == clip_overlay(last_said))
    if show_overlay and not overlay_used and not kept and (clipped := clip_overlay(summary)):
        await session.set_overlay(text=clipped)
    if record:
        session.record_chat("assistant", summary, "reply")
    await session.hud("idle", summary)
    return summary, False

async def idle_said(session, result):
    await session.hud("idle", result.said[-1])
    return result.said[-1], False

async def pause_for_input(session, prompt: str, shown: str | None = None):
    clipped = clip_overlay(prompt)
    if not (shown and clip_overlay(shown) == clipped):
        await session.set_overlay(text=clipped)
    session.awaiting_input = True
    session.record_chat("assistant", prompt, "question")
    await session.hud("needs_input", prompt)
    return prompt, True

def crop_zoom(session, args: dict, frame, jpeg: bytes) -> tuple[bytes, dict]:
    """The planner's requested zoom, cropped from the latest full-resolution frame."""
    src = session.latest[1] if session.latest is not None else jpeg
    try:
        return _tools.crop_roi_jpeg(src, args["x"], args["y"], args["width"], args["height"],
                                    frame.width, frame.height)
    except ValueError as exc:
        raise SafeFailure("Could not zoom into the current screen frame.") from exc

class RealtimeMixin:
    """DriveSession's realtime surface: raw sends, capture profile and live steering."""

    async def _send_raw(self, wire):
        async with asyncio.timeout(3):
            await pushed("screen", self.device["socket"].send_json(wire))

    @property
    def realtime_input(self):
        return RT_CAPABILITY in self.device.get("capabilities", ())

    async def set_capture_profile(self, *, max_long_edge: int, jpeg_quality: int, min_change: float,
                                  max_fps: int) -> None:
        if self.realtime_input and not self.stopped:
            await self._send_raw({"type": "drive_capture_config", "session_id": self.id,
                                  "max_long_edge": max_long_edge, "jpeg_quality": jpeg_quality,
                                  "min_change": min_change, "max_fps": max_fps})

    def steer(self, text: str):
        if cleaned := text.strip():
            self.record_chat("user", cleaned)
            self._steer.append(cleaned[:MAX_CHAT_ENTRY_CHARS])

    def drain_steering(self) -> list[str]:
        steering = list(self._steer)
        self._steer.clear()
        return steering

def rt_keys(verb: str, args: dict) -> set | None:
    return set(args["keys"]) if verb in ("set_keys", "game_tick") and "keys" in args else None

def rt_wire(session_id: str, cmd_id: str, verb: str, args: dict) -> dict:
    return {"type": "drive_cmd", "session_id": session_id, "cmd_id": cmd_id, "verb": verb, "args": args}

def fallback_steps(held: set, verb: str, args: dict) -> list[tuple[str, dict]]:
    """Plain hold/release/wait steps for a helper without direct realtime input."""
    keys = rt_keys(verb, args)
    if keys is not None:
        return ([("release", {"key": k}) for k in sorted(held - keys)]
                + [("hold", {"key": k}) for k in sorted(keys - held)])
    if verb != "key_burst":
        return []  # move_relative (and bare game_tick) have no plain equivalent
    raw = args.get("keys") or [args.get("key")]
    fresh = [k for k in dict.fromkeys(raw) if isinstance(k, str) and k not in held]
    ms = args.get("ms", 50)
    ms = max(0, min(5000, round(ms))) if isinstance(ms, (int, float)) else 50
    return ([("hold", {"key": k}) for k in fresh] + [("wait", {"ms": ms})]
            + [("release", {"key": k}) for k in fresh])


def _unscale(verb: str, args: dict, fx: float, fy: float) -> dict:
    if verb not in _POINTER | {"drag", "scroll"} or (fx == 1 and fy == 1):
        return args
    return {k: round(v * (fx, fy)[_SCALED[k]]) if k in _SCALED else v for k, v in args.items()}

def _open(client, settings, prompt, jpeg, on_usage, vendor, ws=None):
    pick = getattr(_tools, "realtime_tools_for_vendor", _tools.tools_for_vendor)
    tools = pick(vendor)
    extra = {"fast": True, "system_prompt": REALTIME_GRAMMAR, "max_output_tokens": 256,
             "tools_override": tools}
    params = inspect.signature(_tools.open_plan_stream).parameters
    if not any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        extra = {k: v for k, v in extra.items() if k in params}

    def https():
        return _tools.open_plan_stream(stream_plan, client, settings, prompt, jpeg, zoom_jpeg=None,
                                       zoom_region=None, on_usage=on_usage, **extra)
    if ws is None:
        return https()
    return ws.stream(settings, prompt, jpeg, https, instructions=REALTIME_GRAMMAR, tools=tools,
                     on_usage=on_usage)

async def _next_frame(session, last_seq: int):
    if session.latest is None:
        return await session.frame_for_turn(0)
    if session.latest[0].seq == last_seq:
        with suppress(TimeoutError):  # bounded yield: never busy-spin on a static screen
            await asyncio.wait_for(session.changed.wait(), 0.025)
    session.changed.clear()
    return session.latest

async def _tick(client, session, settings, objective, result, frame, jpeg, steer, last, on_usage,
                ws=None, feedback=None):
    """One plan call. Returns (outcome, actions): outcome is None, ('done'|'ask', text) or 'planner'."""
    jpeg, sw, sh = await asyncio.to_thread(_shrink, jpeg, frame.width, frame.height)
    prompt = json.dumps({"objective": objective, "steer": steer, "held": sorted(session.held),
                         "last": last, "w": sw, "h": sh, **(feedback or {})})
    vendor, actions, plain, used_tools, outcome = settings.planner_model.split(":", 1)[0], [], [], False, None
    async with aclosing(_open(client, settings, prompt, jpeg, on_usage, vendor, ws)) as stream, \
            aclosing(_tools.iter_plan_items(stream)) as items:
        async for kind, item in items:
            used_tools = used_tools or kind == "tool"
            try:
                parsed = (decode_motor_text(item, sw, sh, session.active_overlay)
                          if kind == "line" and not used_tools and not plain else None)
                if parsed is None:
                    parsed = _tools.decode_plan_item(
                        kind, item, sw, sh, session.active_overlay, used_tools=used_tools,
                        has_output=bool(actions), plain_lines=plain, logger=logger)
            except ValueError as exc:
                if actions:
                    break  # keep what already ran; the next tick sees it in "last"
                raise SafeFailure(_UNPARSED) from exc
            if parsed is None:
                continue
            verb, args = parsed
            if verb in ("done", "ask", "exit_realtime_mode") or (
                    verb == "realtime_mode" and not args.get("enabled")):
                outcome = (verb, args["text"]) if verb in ("done", "ask") else "planner"
                break  # closing the stream drops the provider tail instead of waiting on it
            if verb == "say":
                session.record_chat("assistant", args["text"], "reply")
                result.said.append(args["text"])
                await session.set_overlay(text=clip_overlay(args["text"]))
                await session.hud("driving", args["text"])
            elif verb == "overlay":
                await session.set_overlay(**args)
            elif verb == "clear":
                await session.clear_overlay()
            elif verb not in ("note", "zoom", "realtime_mode") and len(actions) < _MAX_TICK_ACTIONS:
                args = _unscale(verb, args, frame.width / sw, frame.height / sh)
                await session.command(verb, args)
                actions.append({"verb": verb, "args": args})
    if plain and not actions and outcome is None:
        raise SafeFailure(_UNPARSED)  # prose-only replies must not spin the loop
    return outcome, actions

async def run_realtime_motor(client, session, settings, objective, result, *,
                             on_usage=None, max_ticks=0, show_overlay=True,
                             on_action=None) -> tuple[str, bool]:
    """Plan and act every tick with no evaluation round-trip; held keys persist between ticks.

    `on_action(verb, args, frame)` hears each executed action, in order, with the frame it was planned on.
    """
    session.realtime_active, result._landing = True, None  # the planner's reading is stale
    ticks, last_seq, last, spent, bad = 0, -1, [], 0.0, 0
    started = hud_at = time.monotonic()
    settings = resolve_motor_settings(settings)
    if getattr(session, "record_usage", None) and getattr(settings, "motor_model", "same") != "same":
        on_usage = _tools.usage_hook(session, settings)
    tracker = MotorTracker()
    ws = MotorSocket.for_run(settings, stream_plan)  # One persistent socket per OpenAI run.
    logger.info("desktop drive motor start model=%s transport=%s",
                settings.planner_model, "ws" if ws else "https")
    try:
        async with supervisor_lease(session, settings, loading_hud="Loading vision model…"):
            await session.set_capture_profile(**RT_PROFILE)
            await session.hud("driving", objective)
            while not max_ticks or ticks < max_ticks:
                frame, jpeg = await _next_frame(session, last_seq)
                last_seq, began = frame.seq, time.monotonic()
                feedback = await asyncio.to_thread(tracker.observe, jpeg, frame.seq, last)
                try:
                    outcome, actions = await _tick(client, session, settings, objective, result, frame, jpeg,
                                                   session.drain_steering(), last, on_usage, ws, feedback)
                except SafeFailure:
                    last = []  # the previous actions were already accounted for by observe
                    bad += 1
                    if bad >= _MAX_BAD_TICKS:
                        raise
                    continue
                bad, last = 0, [[a["verb"], a["args"]] for a in actions]
                result.actions.extend(actions)
                for action in actions if on_action else ():
                    on_action(action["verb"], action["args"], frame)
                del result.actions[:-200]
                ticks, now = ticks + 1, time.monotonic()
                spent += now - began
                if ticks == 1 or ticks % 5 == 0 or tracker.stagnant >= 2 or outcome is not None:
                    logger.info("desktop drive motor tick=%d ms=%d hz=%.1f frame_age_ms=%d "
                                "changed=%s diff=%.2f actions=%s",
                                ticks, (now - began) * 1000, ticks / max(now - started, 1e-6),
                                max(0, (time.time() - getattr(frame, "ts", time.time())) * 1000),
                                feedback["changed"], feedback["diff_pct"] or 0, last)
                if outcome == "planner":
                    return RESUME_PLANNER, False
                if outcome is not None:
                    text = outcome[1]
                    if outcome[0] == "ask":
                        return await pause_for_input(session, text)
                    return await finish_step(session, text, record=not same_reply(result.said, text, True),
                                             show_overlay=show_overlay)
                if now - hud_at >= _HUD_EVERY_S:
                    hud_at = now
                    await session.hud("driving", objective)
            return RESUME_PLANNER, False
    finally:
        logger.info("desktop drive motor summary ticks=%d elapsed_ms=%d",
                    ticks, (time.monotonic() - started) * 1000)
        session.realtime_active = False
        if ws is not None:
            await ws.close()
        with suppress(Exception):
            await session.set_capture_profile(**PRECISION_PROFILE)
        await session.release_keys()
