"""One cancellable directive. No capture round-trip before planning."""

import asyncio
import json
from contextlib import aclosing

import httpx
from pydantic import BaseModel, Field

from .desktop_drive_commands import MAX_ACTIONS, MAX_TURNS, command_lines, parse_command
from .desktop_drive_decisions import evaluate_step
from .desktop_drive_instant import instant
from .desktop_drive_providers import MissingProviderKeyError, stream_plan
from .desktop_drive_settings import DriveSettings
from .desktop_drive_stt import (
    SAFE_VOICE_REASONS,
    VOICE_REASON_UNAVAILABLE,
    VoicePresetUnavailableError,
    transcribe,
)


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
                session.record_chat("assistant", verdict.summary, "reply")
                await session.hud("idle", verdict.summary)
                return verdict.summary, False
        if turn > 0:
            await session.hud("thinking", "Thinking")
        checked_seq = max(checked_seq, frame.seq)
        prev_jpeg = jpeg
        prompt = json.dumps({
            "instruction": instruction,
            "width": frame.width,
            "height": frame.height,
            "conversation": session.conversation_history(),
            "human_input": session.breadcrumbs(),
            "actions": result.actions[-12:],
        })
        actions = 0
        done_summary = None
        ask_prompt = None
        said_before = len(result.said)
        async with aclosing(stream_plan(client, settings, prompt, jpeg)) as stream:
            async for line in command_lines(stream):
                if done_summary is not None or ask_prompt is not None:
                    continue
                try:
                    verb, args = parse_command(line, frame.width, frame.height)
                except ValueError as exc:
                    raise _SafeFailure("Planner reply could not be understood as desktop commands.") from exc
                if verb == "done":
                    done_summary = args["text"]
                    continue
                if verb == "ask":
                    ask_prompt = args["text"]
                    continue
                if verb == "say":
                    if len(result.said) >= 24:
                        raise _SafeFailure("Planner sent too many replies in one turn.")
                    result.said.append(args["text"])
                    session.record_chat("assistant", args["text"], "reply")
                    await session.hud("driving", args["text"])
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
                            session.record_chat("assistant", verdict.summary, "reply")
                            await session.hud("idle", verdict.summary)
                            return verdict.summary, False
                        if verdict.replan:
                            break
                await _act(session, result, verb, args)
                actions += 1
        if ask_prompt is not None:
            session.awaiting_input = True
            session.record_chat("assistant", ask_prompt, "question")
            await session.hud("needs_input", ask_prompt)
            return ask_prompt, True
        if done_summary is not None:
            if not (result.said and result.said[-1] == done_summary):
                session.record_chat("assistant", done_summary, "reply")
            await session.hud("idle", done_summary)
            return done_summary, False
        if not actions:
            if len(result.said) > said_before:
                summary = result.said[-1]
                await session.hud("idle", summary)
                return summary, False
            raise _SafeFailure("Planner reply could not be understood as desktop commands.")
    raise _SafeFailure("Reached the step limit before finishing — let me know how you want to continue.")


async def execute(session, text, audio, timeout, result, mime):
    failure = "Desktop command failed"
    planner_vendor = None
    answering = session.awaiting_input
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
                    raise _SafeFailure("Didn't catch any speech — try speaking a bit louder.")
                if len(text) > 4096:
                    raise _SafeFailure("Voice instruction was too long — please keep it shorter.")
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
        await session.hud("idle", result.summary)
