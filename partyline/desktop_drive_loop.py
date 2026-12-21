"""One cancellable directive. No capture round-trip before planning."""

import asyncio
import json
import logging
from contextlib import aclosing

import httpx
from pydantic import BaseModel, Field

from .desktop_drive_commands import (
    MAX_ACTIONS, MAX_OVERLAY_TEXT, MAX_TURNS,
    command_lines, diagnostic_verb, is_plain_text_line, parse_command,
)
from .desktop_drive_decisions import evaluate_addressed, evaluate_step
from .desktop_drive_instant import instant
from .desktop_drive_providers import MissingProviderKeyError, stream_plan
from .desktop_drive_settings import DriveSettings
from .desktop_drive_stt import (
    SAFE_VOICE_REASONS, VOICE_REASON_UNAVAILABLE, VoicePresetUnavailableError, transcribe,
)

logger = logging.getLogger(__name__)
_UNPARSED = "Planner reply could not be understood as desktop commands."
_GENERIC_DONE = frozenset({"done", "finished", "completed", "ok"})


def _clip_overlay(text: str) -> str:
    cleaned = text.strip()
    return cleaned if len(cleaned) <= MAX_OVERLAY_TEXT else cleaned[:MAX_OVERLAY_TEXT - 1].rstrip() + "…"


def _keep_said(summary: str, last_said: str | None) -> bool:
    if last_said is None:
        return False
    return summary.strip().lower() in _GENERIC_DONE or _clip_overlay(summary) == _clip_overlay(last_said)


async def _finish_step(session, summary: str, *, overlay_used=False, last_said=None, record=True):
    if not overlay_used and not _keep_said(summary, last_said) and (clipped := _clip_overlay(summary)):
        await session.set_overlay(text=clipped)
    if record:
        session.record_chat("assistant", summary, "reply")
    await session.hud("idle", summary)
    return summary, False


class _SafeFailure(RuntimeError):
    """Error carrying a credential-safe user-facing explanation."""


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


async def _plan(client, session, settings, instruction, result):
    checked_seq = -1
    prev_jpeg = None
    for turn in range(MAX_TURNS):
        if turn == 0:
            await session.hud("thinking", "Thinking")
        try:
            frame, jpeg = await session.frame_for_turn(turn)
        except TimeoutError as exc:
            raise _SafeFailure("No screen frame received from the helper yet.") from exc
        if turn > 0 and frame.seq > max(checked_seq, session.ack_seq):
            checked_seq = frame.seq
            verdict = await evaluate_step(
                client, settings, instruction=instruction, actions=result.actions[-12:],
                remaining=[], jpeg=jpeg, prev_jpeg=prev_jpeg, include_replan=False,
            )
            if verdict.step_done:
                return await _finish_step(session, verdict.summary)
        if turn > 0:
            await session.hud("thinking", "Thinking")
        checked_seq = max(checked_seq, frame.seq)
        prev_jpeg = jpeg
        prompt = json.dumps({
            "instruction": instruction, "width": frame.width, "height": frame.height,
            "conversation": session.conversation_history(), "active_overlay": session.active_overlay,
            "human_input": session.breadcrumbs(), "actions": result.actions[-12:],
        })
        actions, done_summary, ask_prompt = 0, None, None
        overlay_used, last_overlay_text, last_said = False, None, None
        said_before, plain_lines = len(result.said), []
        async with aclosing(stream_plan(client, settings, prompt, jpeg)) as stream:
            async for line in command_lines(stream):
                if done_summary is not None or ask_prompt is not None:
                    continue
                try:
                    verb, args = parse_command(
                        line, frame.width, frame.height, active_overlay=session.active_overlay,
                    )
                except ValueError as exc:
                    logger.warning("desktop drive unparsed planner line verb=%r", diagnostic_verb(line))
                    if actions or overlay_used or last_said is not None or not is_plain_text_line(line):
                        raise _SafeFailure(_UNPARSED) from exc
                    plain_lines.append(line)
                    continue
                if plain_lines:
                    raise _SafeFailure(_UNPARSED)
                if verb == "done":
                    done_summary = args["text"]
                    continue
                if verb == "ask":
                    ask_prompt = args["text"]
                    continue
                if verb == "overlay":
                    overlay_used = True
                    last_overlay_text = args["text"]
                    await session.set_overlay(**args)
                    continue
                if verb == "clear":
                    overlay_used = True
                    last_overlay_text = None
                    await session.clear_overlay()
                    continue
                if verb == "say":
                    if len(result.said) >= 24:
                        raise _SafeFailure("Planner sent too many replies in one turn.")
                    last_said = args["text"]
                    overlay_used = False
                    result.said.append(last_said)
                    session.record_chat("assistant", last_said, "reply")
                    await session.set_overlay(text=_clip_overlay(last_said))
                    await session.hud("driving", last_said)
                    continue
                if actions >= MAX_ACTIONS:
                    break
                if actions and session.changed.is_set() and session.latest is not None:
                    latest_frame, latest_jpeg = session.latest
                    if latest_frame.seq > max(checked_seq, session.ack_seq):
                        checked_seq = latest_frame.seq
                        verdict = await evaluate_step(
                            client, settings, instruction=instruction,
                            actions=result.actions[-12:],
                            remaining=[{"verb": verb, "args": args}],
                            jpeg=latest_jpeg, prev_jpeg=jpeg, include_replan=True,
                        )
                        if verdict.step_done:
                            return await _finish_step(
                                session, verdict.summary,
                                overlay_used=overlay_used, last_said=last_said,
                            )
                        if verdict.replan:
                            break
                await _act(session, result, verb, args)
                actions += 1
        if ask_prompt is not None:
            if not overlay_used:
                await session.set_overlay(text=_clip_overlay(ask_prompt))
            session.awaiting_input = True
            session.record_chat("assistant", ask_prompt, "question")
            await session.hud("needs_input", ask_prompt)
            return ask_prompt, True
        if done_summary is not None:
            return await _finish_step(
                session, done_summary, overlay_used=overlay_used, last_said=last_said,
                record=not (result.said and result.said[-1] == done_summary),
            )
        if not actions:
            if len(result.said) > said_before:
                summary = result.said[-1]
                await session.hud("idle", summary)
                return summary, False
            if overlay_used:
                return await _finish_step(
                    session, last_overlay_text or "Cleared overlay", overlay_used=True,
                )
            if plain_lines:
                summary = "\n".join(plain_lines).strip()
                if summary and len(summary) <= 4096:
                    result.said.append(summary)
                    return await _finish_step(session, summary)
            raise _SafeFailure(_UNPARSED)
    raise _SafeFailure("Reached the step limit before finishing — let me know how you want to continue.")


async def _ignore_hands_free(session, result, prev_status, prev_text, answering):
    result.ok = True
    result.status = "ignored"
    result.summary = ""
    result.needs_input = answering
    session.awaiting_input = answering
    if session.caption or session.status == "listening":
        restore_status = "needs_input" if answering else "idle"
        restore_text = prev_text if prev_text not in ("Listening", "Transcribing") else "Connected"
        await session.hud(restore_status, restore_text, caption="")


async def execute(session, text, audio, timeout, result, mime, hands_free=False):
    failure = "Desktop command failed"
    planner_vendor = None
    answering = session.awaiting_input
    prev_status, prev_text = session.status, session.text
    try:
        async with asyncio.timeout(timeout):
            settings = DriveSettings.load(session.db, session.device["owner_id"])
            if audio is not None:
                failure = "Voice transcription failed: check Settings → Voice."
                await session.hud("listening", "Transcribing")
                try:
                    text = await transcribe(session.db, audio, mime=mime)
                except VoicePresetUnavailableError as exc:
                    reason = exc.reason if exc.reason in SAFE_VOICE_REASONS else VOICE_REASON_UNAVAILABLE
                    raise _SafeFailure(f"Voice transcription failed: {reason}") from exc
                except httpx.HTTPStatusError as exc:
                    raise _SafeFailure(
                        f"Voice transcription failed: service returned HTTP {exc.response.status_code}."
                    ) from exc
                if not text.strip():
                    if hands_free:
                        await _ignore_hands_free(session, result, prev_status, prev_text, answering)
                        return
                    raise _SafeFailure("Didn't catch any speech — try speaking a bit louder.")
                if len(text) > 4096:
                    raise _SafeFailure("Voice instruction was too long — please keep it shorter.")
            if hands_free:
                jpeg = session.latest[1] if session.latest is not None else b""
                async with httpx.AsyncClient(timeout=15) as gate_client:
                    addressed = await evaluate_addressed(
                        gate_client, settings, transcript=text,
                        instruction_context=session.conversation_history(),
                        awaiting_input=answering, jpeg=jpeg,
                    )
                if not addressed:
                    await _ignore_hands_free(session, result, prev_status, prev_text, answering)
                    return
            if session.caption:
                session.caption = ""
            session.record_chat("user", text, "message")
            if shortcut := (None if answering else instant(text)):
                failure = "Desktop command failed"
                await _act(session, result, *shortcut)
                summary = "Done"
                session.record_chat("assistant", summary, "reply")
                await session.hud("idle", summary)
                needs_input = False
            else:
                planner_vendor = settings.planner_model.split(":", 1)[0]
                failure = "Could not complete the directive. Check the screen and planner settings."
                async with httpx.AsyncClient(timeout=30) as client:
                    summary, needs_input = await _plan(client, session, settings, text, result)
            session.awaiting_input = needs_input
            result.ok = True
            result.needs_input = needs_input
            result.status = "needs_input" if needs_input else "done"
            result.summary = summary
    except TimeoutError:
        result.status, result.summary = "timeout", "Desktop drive timed out"
    except _SafeFailure as exc:
        result.status, result.summary = "error", str(exc)
    except MissingProviderKeyError as exc:
        result.status = "error"
        result.summary = (
            f"Missing API key for {exc.vendor} on the server. Check Settings → Desktop Drive."
        )
    except httpx.HTTPStatusError as exc:
        result.status = "error"
        if planner_vendor:
            result.summary = (
                f"Planner {planner_vendor} returned HTTP {exc.response.status_code}. "
                "Check the model ID and provider account."
            )
        else:
            result.summary = failure
    except Exception:
        # Never relay provider exceptions (credentials, audio, screen contents).
        result.status, result.summary = "error", failure
    finally:
        result.user_clicks = session.breadcrumbs()
        await session.release_keys()
    if not result.ok and not session.stopped and not result.paused_by_user:
        session.record_chat("assistant", result.summary, "error")
        if clipped := _clip_overlay(result.summary):
            await session.set_overlay(text=clipped, color="amber")
        await session.hud("idle", result.summary)
