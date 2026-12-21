"""One cancellable directive. No capture round-trip before planning."""

import asyncio
import logging
from contextlib import aclosing

import httpx
from pydantic import BaseModel, Field

from . import desktop_drive_stt as _stt, desktop_drive_tools as _tools
from .desktop_drive_commands import (
    CONTINUATION_NUDGE, MAX_ACTIONS, MAX_NOTES, MAX_OVERLAY_TEXT, MAX_TURNS, build_turn_prompt)
from .desktop_drive_decisions import evaluate_addressed, evaluate_step
from .desktop_drive_instant import instant
from .desktop_drive_providers import MissingProviderKeyError, stream_plan
from .desktop_drive_settings import DriveSettings
from .desktop_drive_stt import transcribe

logger = logging.getLogger(__name__)
_UNPARSED = "Planner reply could not be understood as desktop commands."
_STEP_LIMIT = "Reached the step limit before finishing — let me know how you want to continue."
_STAGNANT_ASK = "I tried that action a few times and the screen didn't change — want me to try another way?"
_GENERIC_DONE = frozenset({"done", "finished", "completed", "ok"})
_MAX_IDLE_META_TURNS, _MAX_STAGNANT_REPEATS = 3, 3


def _clip_overlay(text: str) -> str:
    s = text.strip()
    return s if len(s) <= MAX_OVERLAY_TEXT else s[:MAX_OVERLAY_TEXT - 1].rstrip() + "…"


def _keep_said(summary: str, last_said: str | None) -> bool:
    return last_said is not None and (
        summary.strip().lower() in _GENERIC_DONE or _clip_overlay(summary) == _clip_overlay(last_said))


def _same_reply(said: list[str], text: str, nudged: bool) -> bool:
    return bool(said and (said[-1] == text or (nudged and said[-1].strip() == text.strip())))


async def _finish_step(session, summary: str, *, overlay_used=False, last_said=None, record=True):
    if not overlay_used and not _keep_said(summary, last_said) and (clipped := _clip_overlay(summary)):
        await session.set_overlay(text=clipped)
    if record:
        session.record_chat("assistant", summary, "reply")
    await session.hud("idle", summary)
    return summary, False


class _SafeFailure(RuntimeError):
    pass


class Result(BaseModel):
    ok: bool = False
    status: str = "aborted"
    summary: str = "Drive stopped"
    said: list[str] = Field(default_factory=list)
    actions: list[dict] = Field(default_factory=list)
    paused_by_user: bool = False
    needs_input: bool = False
    user_clicks: list[dict] = Field(default_factory=list)


async def _act(session, result, verb, args):
    target = args if "x" in args else None
    if session.status != "driving" or target:
        await session.hud("driving", verb.capitalize(), target)
    await session.command(verb, args)
    result.actions.append({"verb": verb, "args": args})


async def _idle_said(session, result):
    await session.hud("idle", result.said[-1])
    return result.said[-1], False


async def _plan(client, session, settings, instruction, result):
    checked_seq, prev_seq, prev_jpeg, notes, pending_zoom = -1, -1, None, [], None
    idle_turns, say_nudged, wait_frame, nudge = 0, False, False, None
    last_turn_actions, stagnant_repeats, on_usage = None, 0, _tools.usage_hook(session, settings)
    for turn in range(MAX_TURNS):
        if turn == 0:
            await session.hud("thinking", "Thinking")
        try:
            frame, jpeg = await session.frame_for_turn(turn if wait_frame else 0)
        except TimeoutError as exc:
            raise _SafeFailure("No screen frame received from the helper yet.") from exc
        active_zoom, pending_zoom = pending_zoom, None
        if turn > 0 and active_zoom is None and frame.seq > max(checked_seq, session.ack_seq):
            verdict = await evaluate_step(
                client, settings, instruction=instruction, actions=result.actions[-12:], remaining=[],
                jpeg=jpeg, prev_jpeg=prev_jpeg, include_replan=False, on_usage=session.record_usage)
            if verdict.step_done:
                return await _finish_step(session, verdict.summary)
        if turn > 0:
            await session.hud("thinking", "Thinking")
        screen_changed = None if turn == 0 else frame.seq > prev_seq
        checked_seq, prev_seq, prev_jpeg = max(checked_seq, frame.seq), frame.seq, jpeg
        prompt = build_turn_prompt(
            session, frame, instruction, result.actions, notes, active_zoom, nudge, screen_changed)
        done_summary = ask_prompt = last_overlay_text = last_said = nudge = None
        meta_steps, overlay_used, overlay_cmd, used_tools = 0, False, False, False
        said_before, plain_lines, turn_verbs, turn_actions = len(result.said), [], [], []
        try:
            async with aclosing(_tools.open_plan_stream(
                stream_plan, client, settings, prompt, jpeg, on_usage=on_usage,
                zoom_jpeg=active_zoom[0] if active_zoom else None,
                zoom_region=active_zoom[1] if active_zoom else None)) as stream:
                async for kind, item in _tools.iter_plan_items(stream):
                    if done_summary is not None or ask_prompt is not None:
                        continue
                    used_tools = used_tools or kind == "tool"
                    has_out = bool(turn_actions or overlay_used or last_said is not None)
                    try:
                        parsed = _tools.decode_plan_item(
                            kind, item, frame.width, frame.height, session.active_overlay,
                            used_tools=used_tools, has_output=has_out, plain_lines=plain_lines, logger=logger)
                    except ValueError as exc:
                        raise _SafeFailure(_UNPARSED) from exc
                    if parsed is None:
                        continue
                    verb, args = parsed
                    if verb in ("done", "ask", "overlay", "clear", "note", "zoom"):
                        turn_verbs.append(verb)
                    if verb == "done":
                        done_summary = args["text"]
                    elif verb == "ask":
                        ask_prompt = args["text"]
                    elif verb == "overlay":
                        overlay_used, overlay_cmd, last_overlay_text = True, True, args["text"]
                        await session.set_overlay(**args)
                    elif verb == "clear":
                        overlay_used, overlay_cmd, last_overlay_text = True, True, None
                        await session.clear_overlay()
                    elif verb == "note":
                        notes.append(args["text"].strip())
                        del notes[:-MAX_NOTES]
                        meta_steps += 1
                    elif verb == "zoom":
                        src = session.latest[1] if session.latest is not None else jpeg
                        try:
                            pending_zoom = _tools.crop_roi_jpeg(src, args["x"], args["y"], args["width"],
                                                                args["height"], frame.width, frame.height)
                        except ValueError as exc:
                            raise _SafeFailure("Could not zoom into the current screen frame.") from exc
                        meta_steps += 1
                        await session.hud("thinking", "Zooming")
                    elif verb == "say":
                        if len(result.said) >= 24:
                            raise _SafeFailure("Planner sent too many replies in one turn.")
                        turn_verbs.append(verb)
                        last_said, overlay_used = args["text"], False
                        if not _same_reply(result.said, last_said, say_nudged):
                            session.record_chat("assistant", last_said, "reply")
                        result.said.append(last_said)
                        await session.set_overlay(text=_clip_overlay(last_said))
                        await session.hud("driving", last_said)
                    else:
                        if len(turn_actions) >= MAX_ACTIONS:
                            break
                        if turn_actions and session.changed.is_set() and session.latest is not None:
                            latest_frame, latest_jpeg = session.latest
                            if latest_frame.seq > max(checked_seq, session.ack_seq):
                                checked_seq = latest_frame.seq
                                verdict = await evaluate_step(
                                    client, settings, instruction=instruction, actions=result.actions[-12:],
                                    remaining=[{"verb": verb, "args": args}], jpeg=latest_jpeg,
                                    prev_jpeg=jpeg, include_replan=True, on_usage=session.record_usage)
                                if verdict.step_done:
                                    return await _finish_step(session, verdict.summary,
                                                              overlay_used=overlay_used, last_said=last_said)
                                if verdict.replan:
                                    break
                        turn_verbs.append(verb)
                        await _act(session, result, verb, args)
                        turn_actions.append((verb, args))
        finally:
            logger.info("desktop drive turn=%d tools=%s actions=%d", turn, turn_verbs, len(turn_actions))
        if ask_prompt is None and done_summary is None and turn_actions:
            same = screen_changed is False and turn_actions == last_turn_actions
            last_turn_actions, stagnant_repeats = turn_actions, (stagnant_repeats + 1 if same else 1)
            if stagnant_repeats < _MAX_STAGNANT_REPEATS:
                idle_turns, say_nudged, wait_frame = 0, False, True
                continue
            if (await session.frame_for_turn(turn + 1))[0].seq > frame.seq:
                idle_turns, say_nudged, wait_frame = 0, False, False
                continue
            ask_prompt, overlay_used = _STAGNANT_ASK, False
        if ask_prompt is not None:
            clipped = _clip_overlay(ask_prompt)
            if not (overlay_used and last_overlay_text and _clip_overlay(last_overlay_text) == clipped):
                await session.set_overlay(text=clipped)
            session.awaiting_input = True
            session.record_chat("assistant", ask_prompt, "question")
            await session.hud("needs_input", ask_prompt)
            return ask_prompt, True
        if done_summary is not None:
            return await _finish_step(session, done_summary, overlay_used=overlay_used, last_said=last_said,
                                      record=not _same_reply(result.said, done_summary, say_nudged))
        last_turn_actions, stagnant_repeats, wait_frame, idle_turns = None, 0, False, idle_turns + 1
        if not say_nudged and not overlay_cmd and meta_steps:
            if idle_turns < _MAX_IDLE_META_TURNS:
                continue
            if len(result.said) > said_before:
                return await _idle_said(session, result)
            raise _SafeFailure(_STEP_LIMIT)
        if len(result.said) > said_before and not overlay_cmd:
            if not say_nudged and idle_turns < _MAX_IDLE_META_TURNS and turn + 1 < MAX_TURNS:
                say_nudged, nudge = True, CONTINUATION_NUDGE
                continue
            return await _idle_said(session, result)
        if overlay_used:
            return await _finish_step(session, last_overlay_text or "Cleared overlay", overlay_used=True)
        if overlay_cmd and len(result.said) > said_before:
            return await _idle_said(session, result)
        if plain_lines and (summary := "\n".join(plain_lines).strip()) and len(summary) <= 4096:
            dup = _same_reply(result.said, summary, True)
            result.said.append(summary)
            return await _finish_step(session, summary, record=not dup)
        if say_nudged and result.said:
            return await _idle_said(session, result)
        raise _SafeFailure(_UNPARSED)
    raise _SafeFailure(_STEP_LIMIT)


async def _ignore_hands_free(session, result, prev_text, answering):
    result.ok, result.status, result.summary, result.needs_input = True, "ignored", "", answering
    session.awaiting_input = answering
    if session.caption or session.status == "listening":
        restore_text = prev_text if prev_text not in ("Listening", "Transcribing") else "Connected"
        await session.hud("needs_input" if answering else "idle", restore_text, caption="")


async def execute(session, text, audio, timeout, result, mime, hands_free=False):
    failure, planner_vendor = "Desktop command failed", None
    answering, prev_text = session.awaiting_input, session.text
    try:
        async with asyncio.timeout(timeout):
            settings = DriveSettings.load(session.db, session.device["owner_id"])
            if audio is not None:
                failure = "Voice transcription failed: check Settings → Voice."
                await session.hud("listening", "Transcribing")
                try:
                    text = await transcribe(session.db, audio, mime=mime, on_usage=session.record_usage)
                except _stt.VoicePresetUnavailableError as exc:
                    r = exc.reason if exc.reason in _stt.SAFE_VOICE_REASONS else _stt.VOICE_REASON_UNAVAILABLE
                    raise _SafeFailure(f"Voice transcription failed: {r}") from exc
                except httpx.HTTPStatusError as exc:
                    msg = f"Voice transcription failed: service returned HTTP {exc.response.status_code}."
                    raise _SafeFailure(msg) from exc
                if not text.strip():
                    if hands_free:
                        return await _ignore_hands_free(session, result, prev_text, answering)
                    raise _SafeFailure("Didn't catch any speech — try speaking a bit louder.")
                if len(text) > 4096:
                    raise _SafeFailure("Voice instruction was too long — please keep it shorter.")
            if hands_free:
                jpeg = session.latest[1] if session.latest is not None else b""
                async with httpx.AsyncClient(timeout=15) as gate_client:
                    addressed = await evaluate_addressed(
                        gate_client, settings, transcript=text, awaiting_input=answering, jpeg=jpeg,
                        instruction_context=session.conversation_history(), on_usage=session.record_usage)
                if not addressed:
                    return await _ignore_hands_free(session, result, prev_text, answering)
            session.caption = ""
            session.record_chat("user", text, "message")
            if shortcut := (None if answering else instant(text)):
                failure = "Desktop command failed"
                await _act(session, result, *shortcut)
                summary, needs_input = await _finish_step(session, "Done")
            else:
                planner_vendor = settings.planner_model.split(":", 1)[0]
                failure = "Could not complete the directive. Check the screen and planner settings."
                async with httpx.AsyncClient(timeout=30) as client:
                    summary, needs_input = await _plan(client, session, settings, text, result)
            session.awaiting_input = result.needs_input = needs_input
            result.ok, result.summary = True, summary
            result.status = "needs_input" if needs_input else "done"
    except TimeoutError:
        result.status, result.summary = "timeout", "Desktop drive timed out"
    except _SafeFailure as exc:
        result.status, result.summary = "error", str(exc)
    except MissingProviderKeyError as exc:
        result.status = "error"
        result.summary = f"Missing API key for {exc.vendor} on the server. Check Settings → Desktop Drive."
    except httpx.HTTPStatusError as exc:
        result.status = "error"
        result.summary = (f"Planner {planner_vendor} returned HTTP {exc.response.status_code}. "
                          "Check the model ID and provider account." if planner_vendor else failure)
    except Exception:
        result.status, result.summary = "error", failure
    finally:
        result.user_clicks = session.breadcrumbs()
        await session.release_keys()
    if not result.ok and not session.stopped and not result.paused_by_user:
        session.record_chat("assistant", result.summary, "error")
        if clipped := _clip_overlay(result.summary):
            await session.set_overlay(text=clipped, color="amber")
        await session.hud("idle", result.summary)
