"""One cancellable directive. No capture round-trip before planning."""

import asyncio
import json
from contextlib import aclosing

import httpx
from pydantic import BaseModel, Field

from .desktop_drive_commands import MAX_ACTIONS, MAX_TURNS, command_lines, parse_command
from .desktop_drive_decisions import evaluate_step
from .desktop_drive_instant import instant
from .desktop_drive_providers import stream_plan
from .desktop_drive_settings import DriveSettings
from .desktop_drive_stt import transcribe


class Result(BaseModel):
    ok: bool = False
    status: str = "aborted"
    summary: str = "Drive stopped"
    said: list[str] = Field(default_factory=list)
    actions: list[dict] = Field(default_factory=list)
    paused_by_user: bool = False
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
        frame, jpeg = await session.frame_for_turn(turn)
        if turn > 0 and frame.seq > max(checked_seq, session.ack_seq):
            checked_seq = frame.seq
            verdict = await evaluate_step(
                client, settings, instruction=instruction, actions=result.actions[-12:],
                remaining=[], jpeg=jpeg, prev_jpeg=prev_jpeg, include_replan=False,
            )
            if verdict.step_done:
                await session.hud("idle", verdict.summary)
                return verdict.summary
        if turn > 0:
            await session.hud("thinking", "Thinking")
        checked_seq = max(checked_seq, frame.seq)
        prev_jpeg = jpeg
        prompt = json.dumps({"instruction": instruction, "width": frame.width, "height": frame.height,
                             "human_input": session.breadcrumbs(), "actions": result.actions[-12:]})
        actions = 0
        done_summary = None
        async with aclosing(stream_plan(client, settings, prompt, jpeg)) as stream:
            async for line in command_lines(stream):
                if done_summary is not None:
                    continue
                verb, args = parse_command(line, frame.width, frame.height)
                if verb == "done":
                    done_summary = args["text"]
                    continue
                if verb == "say":
                    if len(result.said) >= 24:
                        raise ValueError("too many replies")
                    result.said.append(args["text"])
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
                            await session.hud("idle", verdict.summary)
                            return verdict.summary
                        if verdict.replan:
                            break
                await _act(session, result, verb, args)
                actions += 1
        if done_summary is not None:
            await session.hud("idle", done_summary)
            return done_summary
        if not actions:
            raise ValueError("planner returned no actions")
    raise ValueError("turn limit reached")


async def execute(session, text, audio, timeout, result, mime):
    failure = "Desktop command failed"
    try:
        async with asyncio.timeout(timeout):
            settings = DriveSettings.load(session.db, session.device["owner_id"])
            if audio is not None:
                failure = "Could not transcribe audio"
                await session.hud("listening", "Transcribing")
                text = await transcribe(session.db, audio, mime=mime)
                if not text.strip() or len(text) > 4096:
                    raise ValueError("invalid speech")
            if shortcut := instant(text):
                failure = "Desktop command failed"
                await _act(session, result, *shortcut)
                summary = "Done"
                await session.hud("idle", summary)
            else:
                failure = "Could not complete the directive. Check the screen and planner settings."
                async with httpx.AsyncClient(timeout=30) as client:
                    summary = await _plan(client, session, settings, text, result)
            result.ok, result.status, result.summary = True, "done", summary
    except TimeoutError:
        result.status, result.summary = "timeout", "Desktop drive timed out"
    except Exception:
        # Never relay provider exceptions (credentials, audio, screen contents).
        result.status, result.summary = "error", failure
    finally:
        result.user_clicks = session.breadcrumbs()
        await session.release_keys()
    if not result.ok and not session.stopped and not result.paused_by_user:
        await session.hud("idle", result.summary)
