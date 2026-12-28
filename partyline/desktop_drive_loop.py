"""One cancellable directive. No capture round-trip before planning."""

import asyncio
import logging
from contextlib import aclosing

import httpx

from . import (desktop_drive_coords as _coords, desktop_drive_problems as _problems,
               desktop_drive_stt as _stt, desktop_drive_subgoal as _goal, desktop_drive_timeline as _timeline,
               desktop_drive_tools as _tools)
from .desktop_drive_commands import CONTINUATION_NUDGE, MAX_ACTIONS, MAX_TURNS, build_turn_prompt
from .desktop_drive_decisions import evaluate_addressed, evaluate_step
from .desktop_drive_guard import (META_VERBS, RepeatGuard, STEP_LIMIT, STEP_LIMIT_AGENT, act, check_mid_batch,
                                  check_step_done, guard_action, handle_problem, landed_frame, log_turn,
                                  resolve_post_turn, resync_frame)
from .desktop_drive_instant import instant
from .desktop_drive_motor import (SafeFailure as _SafeFailure, clip_overlay as _clip_overlay, crop_zoom,
                                  finish_step as _finish_step, idle_said as _idle_said, pause_for_input,
                                  run_realtime_motor, same_reply as _same_reply, supervisor_lease)
from .desktop_drive_providers import MissingProviderKeyError, stream_plan
from .desktop_drive_settings import DriveSettings
from .desktop_drive_stt import transcribe
from .desktop_drive_subgoal import VOICE, Result as Result  # re-exported

logger = logging.getLogger(__name__)
_UNPARSED = "Planner reply could not be understood as desktop commands."
_STAGNANT_ASK = "I tried that action a few times and the screen didn't change — want me to try another way?"
_MAX_IDLE_META_TURNS = 3


async def _plan(client, session, settings, instruction, result, goal=VOICE):
    checked_seq, deferred_seq, prev_seq, prev_jpeg, pending_zoom = -1, -1, -1, None, None
    notes, timeline = (result.notes if goal.include_final_elements else []), []
    limit, failed, evaluate = goal.max_turns or MAX_TURNS, 0, not goal.skip_step_eval
    norm = _coords.uses_normalized_coords(settings.planner_model)
    record = _timeline.recorder(timeline, norm)
    planner = _goal.stream_options(settings, goal, goal.controls and _goal.uia_available(session))
    decode = _goal.decode_plan_item if goal.controls else _tools.decode_plan_item
    idle_turns, say_nudged, stagnant_nudged, wait_frame, nudge = 0, False, False, False, None
    guard, on_usage = RepeatGuard(detect_oscillation=goal.controls), _tools.usage_hook(session, settings)
    prev_had_actions, handoff, oscillation_warned, recent_errors = False, None, False, []
    step_limit = STEP_LIMIT_AGENT if goal.controls else STEP_LIMIT
    async def step_done(frame, jpeg):
        return await check_step_done(evaluate_step, client, settings, session, instruction, result.actions,
                                     frame, jpeg, prev_jpeg, checked_seq, deferred_seq)

    for turn in range(limit):
        result._turns = turn + 1
        if turn == 0:
            await session.hud("thinking", "Thinking")
        try:
            frame, jpeg = await landed_frame(session, goal, turn if wait_frame else 0)
        except TimeoutError as exc:
            raise _SafeFailure("No screen frame received from the helper yet.") from exc
        active_zoom, pending_zoom = pending_zoom, None
        judge = step_done if evaluate and prev_had_actions and active_zoom is None else None
        judged, finished = await judge(frame, jpeg) if judge else (False, None)
        if finished is not None:
            return await _finish_step(session, finished, show_overlay=not goal.controls)
        if turn > 0:
            await session.hud("thinking", "Thinking")
        extra = await _goal.turn_extra(session, goal, limit - turn, result, frame, recent_errors,
                                       raw_uia := {}, norm, timeline)
        frame, jpeg, raw_uia, finished = await resync_frame(
            session, goal, result, frame, jpeg, raw_uia, None if judged else judge)
        if finished is not None:
            return await _finish_step(session, finished, show_overlay=not goal.controls)
        screen_changed, deferred_seq = (None if turn == 0 else frame.seq > prev_seq), -1
        checked_seq, checked_jpeg, prev_seq, prev_jpeg = max(checked_seq, frame.seq), jpeg, frame.seq, jpeg
        shown_actions = _timeline.prompt_actions(goal, norm, timeline, result.actions)
        prompt = build_turn_prompt(session, frame, instruction, shown_actions, notes, active_zoom,
                                   _timeline.final_turn_nudge(goal, turn, limit - turn, nudge),
                                   screen_changed, extra=extra)
        plan_jpeg = _goal.planner_jpeg(goal, extra, active_zoom, nudge, jpeg, normalized=norm)
        done_summary = ask_prompt = last_overlay_text = last_said = nudge = problem = None
        meta_steps, overlay_used, overlay_cmd, used_tools, stream_err = 0, False, False, False, False
        said_before, plain_lines, turn_verbs, turn_actions = len(result.said), [], [], []
        try:
            async with aclosing(_tools.open_plan_stream(
                stream_plan, client, settings, prompt, plan_jpeg, on_usage=on_usage,
                zoom_jpeg=active_zoom[0] if active_zoom else None,
                zoom_region=active_zoom[1] if active_zoom else None, **planner)) as stream:
                async for kind, item in _tools.iter_plan_items(stream):
                    if done_summary is not None or ask_prompt is not None or handoff:
                        continue
                    used_tools = used_tools or kind == "tool"
                    has_out = bool(turn_actions or overlay_used or last_said is not None)
                    try:
                        parsed = decode(kind, item, frame.width, frame.height, session.active_overlay,
                                        used_tools=used_tools, has_output=has_out, plain_lines=plain_lines,
                                        logger=logger, normalized_coords=norm)
                    except ValueError as exc:
                        raise _SafeFailure(_UNPARSED) from exc
                    if parsed is None:
                        continue
                    if isinstance(parsed, _goal.StepProblem):
                        problem = parsed
                        break
                    verb, args = parsed
                    if verb not in META_VERBS and (len(turn_actions) >= MAX_ACTIONS
                                                   or (problem := _goal.refusal(goal, verb, args))):
                        break
                    checked_seq, checked_jpeg, deferred_seq, finished, replan = await check_mid_batch(
                        evaluate_step, client, settings, session, goal, instruction=instruction,
                        actions=result.actions, step=(verb, args), jpeg=jpeg, turn_actions=turn_actions,
                        checked_seq=checked_seq, checked_jpeg=checked_jpeg, deferred_seq=deferred_seq)
                    if finished is not None:
                        return await _finish_step(
                            session, finished, overlay_used=overlay_used, last_said=last_said,
                            show_overlay=not goal.controls or last_overlay_text is not None)
                    if replan:
                        break
                    if verb in ("done", "ask", "overlay", "clear", "note", "zoom"):
                        turn_verbs.append(verb)
                    if verb == "done":
                        done_summary = args["text"]
                    elif verb == "ask":
                        ask_prompt = args["text"]
                    elif verb == "realtime_mode":
                        if args.get("enabled") and (problem := _goal.refusal(goal, verb, args)):
                            break
                        turn_verbs.append(verb)
                        handoff_obj, handoff = args.get("objective") or instruction, bool(args.get("enabled"))
                        meta_steps += 1
                        if handoff:
                            break  # close the stream: do not wait on its tail before the motor starts
                    elif verb == "overlay":
                        overlay_used, overlay_cmd, last_overlay_text = True, True, args["text"]
                        await session.set_overlay(**args)
                    elif verb == "clear":
                        overlay_used, overlay_cmd, last_overlay_text = True, True, None
                        await session.clear_overlay()
                    elif verb == "note":
                        _timeline.record_note(notes, timeline, args["text"])
                        meta_steps += 1
                    elif verb == "zoom":
                        pending_zoom = crop_zoom(session, args, frame, jpeg)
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
                        turn_verbs.append(verb)
                        cached_uia = None if turn_actions else raw_uia
                        if problem := await act(session, result, verb, args, frame, cached_uia, norm=norm):
                            break
                        record(verb, args, frame)
                        turn_actions.append(guard_action(verb, args, result.actions))
        except Exception as exc:
            if goal.controls and (reason := _problems.stream_error_reason(exc)):
                logger.warning("desktop drive stream error reason=%s", reason)
                if problem is None:
                    problem, stream_err = _problems.stream_error_problem(reason), True
            else:
                problem = _goal.exc_problem(exc) if problem is None else problem
                raise
        finally:
            log_turn(logger, turn, turn_verbs, len(turn_actions), _goal.problem_code(problem))
        prev_had_actions = bool(turn_actions)
        if problem:
            recent_errors = [*recent_errors[-3:], str(problem)[:200]] if goal.controls else recent_errors
            failed, nudge, oscillation_warned, stop = handle_problem(
                goal.controls, guard, turn_actions, screen_changed, failed, problem, oscillation_warned,
                _goal.recover, count_failure=stream_err)
            if stop:
                raise _SafeFailure(stop)
            idle_turns, say_nudged, wait_frame = 0, False, prev_had_actions
            continue
        failed = 0 if turn_actions else failed
        if handoff and done_summary is None and ask_prompt is None:
            record("realtime_mode", {"enabled": True}, frame)
            summary, needs_input = await run_realtime_motor(
                client, session, settings, handoff_obj, result, on_usage=on_usage,
                show_overlay=not goal.controls, on_action=record)
            if summary or needs_input:
                return summary, needs_input
            guard.reset()
            idle_turns, say_nudged, wait_frame, handoff, prev_had_actions = 0, False, False, None, False
            continue
        if ask_prompt is None and done_summary is None and turn_actions:
            outcome, stagnant_nudged, oscillation_warned, nudge, wait_frame, stop = await resolve_post_turn(
                session, frame, turn, limit, goal.controls, guard, turn_actions, screen_changed,
                stagnant_nudged, oscillation_warned)
            if stop:
                raise _SafeFailure(stop)
            if outcome == "continue":
                idle_turns, say_nudged = 0, False
                continue
            ask_prompt, overlay_used = _STAGNANT_ASK, False
        if ask_prompt is not None:
            return await pause_for_input(session, ask_prompt, last_overlay_text if overlay_used else None)
        if done_summary is not None:
            return await _finish_step(session, done_summary, overlay_used=overlay_used, last_said=last_said,
                                      record=not _same_reply(result.said, done_summary, say_nudged),
                                      show_overlay=not goal.controls or last_overlay_text is not None)
        meta_only = bool(meta_steps) and not say_nudged and not overlay_cmd
        guard.reset(keep_history=goal.controls and meta_only)
        wait_frame, idle_turns = False, idle_turns + 1
        if meta_only:
            if idle_turns < _MAX_IDLE_META_TURNS:
                nudge = _timeline.meta_turn_nudge(goal, _MAX_IDLE_META_TURNS - idle_turns)
                continue
            if len(result.said) > said_before:
                return await _idle_said(session, result)
            raise _SafeFailure(step_limit)
        if len(result.said) > said_before and not overlay_cmd:
            if not say_nudged and idle_turns < _MAX_IDLE_META_TURNS and turn + 1 < limit:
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
            return await _finish_step(session, summary, record=not dup, show_overlay=not goal.controls)
        if say_nudged and result.said:
            return await _idle_said(session, result)
        raise _SafeFailure(_UNPARSED)
    if evaluate and prev_had_actions and active_zoom is None:  # the last turn's actions were not judged yet
        _, finished = await step_done(*await landed_frame(session, goal, 1))
        if finished is not None:
            return await _finish_step(session, finished, show_overlay=not goal.controls)
    raise _SafeFailure(step_limit)


async def execute(session, text, audio, timeout, result, mime, hands_free=False, goal=VOICE):
    failure, planner_vendor = "Desktop command failed", None
    answering, prev_text = session.awaiting_input, session.text
    try:
        async with asyncio.timeout(timeout) as budget:
            result._deadline = budget.when()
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
                        return await _goal.ignore_hands_free(session, result, prev_text, answering)
                    raise _SafeFailure("Didn't catch any speech — try speaking a bit louder.")
                if len(text) > 4096:
                    raise _SafeFailure("Voice instruction was too long — please keep it shorter.")
            if hands_free:
                async with httpx.AsyncClient(timeout=15) as gate_client:
                    if not await evaluate_addressed(
                        gate_client, settings, transcript=text, awaiting_input=answering,
                        jpeg=session.latest[1] if session.latest is not None else b"",
                        instruction_context=session.conversation_history(), on_usage=session.record_usage):
                        return await _goal.ignore_hands_free(session, result, prev_text, answering)
            session.caption = ""
            session.record_chat("user", text, "message")
            if shortcut := (None if answering else instant(text)):
                failure = "Desktop command failed"
                if refused := _goal.refusal(goal, *shortcut):
                    raise _SafeFailure(refused)
                await act(session, result, *shortcut)
                summary, needs_input = await _finish_step(session, "Done")
            else:
                planner_vendor = settings.planner_model.split(":", 1)[0]
                failure = "Could not complete the directive. Check the screen and planner settings."
                async with supervisor_lease(session, settings), httpx.AsyncClient(
                    timeout=30, limits=httpx.Limits(max_keepalive_connections=6, max_connections=12)
                ) as client:
                    summary, needs_input = await _plan(client, session, settings, text, result, goal)
            session.awaiting_input = result.needs_input = needs_input
            result.ok, result.summary, result.status = True, summary, "needs_input" if needs_input else "done"
    except TimeoutError:
        result.status, result.summary = "timeout", "Desktop drive timed out"
    except _SafeFailure as exc:
        result.status, result.summary = "error", str(exc)
    except MissingProviderKeyError as exc:
        result.status, result.summary = (
            "error", f"Missing API key for {exc.vendor} on the server. Check Settings → Desktop Drive.")
    except Exception as exc:
        result.status, result.summary = "error", _problems.execute_error(exc, planner_vendor, failure, logger)
    finally:
        result.user_clicks = session.breadcrumbs()
        await session.release_keys()
        logger.info("desktop drive finished status=%s turns=%d actions=%d",
                    result.status, result._turns, len(result.actions))
    await _goal.settle_failure(session, result, goal)
