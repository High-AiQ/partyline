"""Action-repeat and oscillation guards shared by the planner and realtime loops."""

from .desktop_drive_commands import STAGNANT_NUDGE
from .desktop_drive_decision_local import frame_divergence

REPLAN_VISUAL_GATE = 0.005
BOUNDED_SETTLE_S = 0.35

_NEAR_PX = 24
MAX_STAGNANT_REPEATS = 3
MAX_REPEAT_ANY = 5
MAX_BOUNDED_REPEAT = 4
_HISTORY_LEN = 6
_POINTER = frozenset({"click", "double", "move"})

REPEAT_TARGET_NUDGE = (
    "You repeated the same action or target twice in a row. Do NOT click that same target again — it may "
    "be a static heading/label or a control that ignores UIA center clicks. Try a different interactive "
    "control, pixel coordinates (x, y), scroll, or call done/ask."
)
OSCILLATION_NUDGE = (
    "Your recent actions are oscillating in a repeating cycle without progress. Do NOT repeat the same "
    "cycle — try a different interactive control, pixel coordinates (x, y), scroll, or call done/ask."
)
LOOP_STOP = (
    "Stopped after repeating the same action without progress; try a different interactive "
    "control, pixel coordinates, or desktop_look/desktop_act."
)
OSCILLATION_STOP = (
    "Stopped after detecting a repeating action cycle without progress; try a different "
    "interactive control, pixel coordinates, or desktop_look/desktop_act."
)
SCROLL_NUDGE = (
    'You scrolled 3 turns in a row. Use press_key("pagedown") or a larger scroll (e.g. dy=-15) '
    "instead of small increments, or call done if the target is not on the page."
)
STEP_LIMIT = "Reached the step limit before finishing — let me know how you want to continue."
STEP_LIMIT_AGENT = (
    "Reached the step limit before calling done; check actions, notes, window and "
    "elements for current state."
)


def bounded_loop_step(guard: "RepeatGuard", trip: str | None, oscillation_warned: bool):
    """Decide whether a bounded sub-goal should warn or stop on a repeat/oscillation trip."""
    if guard.repeats >= MAX_BOUNDED_REPEAT or (trip == "oscillation" and oscillation_warned):
        return oscillation_warned, None, OSCILLATION_STOP if trip == "oscillation" else LOOP_STOP
    if trip == "oscillation":
        return True, OSCILLATION_NUDGE, None
    if guard.scroll_streak >= 3:
        return oscillation_warned, SCROLL_NUDGE, None
    if trip == "stagnant" or guard.repeats >= 2:
        return oscillation_warned, REPEAT_TARGET_NUDGE, None
    return oscillation_warned, None, None


def handle_problem(goal_controls: bool, guard: "RepeatGuard", turn_actions: list, screen_changed,
                   failed: int, problem: str, oscillation_warned: bool, recover, *,
                   count_failure: bool = False):
    """Update repeat guard and failure counter when a turn ends in a step problem.

    Returns (failed, nudge, oscillation_warned, stop_reason).
    """
    if turn_actions:
        trip = guard.update(turn_actions, screen_changed)
    else:
        trip = None
        guard.scroll_streak = 0
    stuck = count_failure or not turn_actions or trip is not None
    if not goal_controls:
        failed, nudge = recover(failed, problem, not stuck)
        return failed, nudge, oscillation_warned, None
    loop_nudge = None
    if turn_actions:
        oscillation_warned, loop_nudge, stop = bounded_loop_step(guard, trip, oscillation_warned)
        if stop:
            return failed, None, oscillation_warned, f"{problem} {stop}"
    failed, nudge = recover(failed, problem, not stuck)
    if loop_nudge:
        nudge = f"{nudge} {loop_nudge}"
    return failed, nudge, oscillation_warned, None


async def resolve_post_turn(session, frame, turn: int, limit: int, controls: bool,
                            guard: "RepeatGuard", actions: list, screen_changed,
                            stagnant_nudged: bool, oscillation_warned: bool):
    """Update repeat guard after an action turn.

    Returns (action, stagnant_nudged, oscillation_warned, nudge, wait_frame, stop_reason)
    where action is "continue" or "ask".
    """
    trip = guard.update(actions, screen_changed)
    if controls:
        oscillation_warned, nudge, stop = bounded_loop_step(guard, trip, oscillation_warned)
        return "continue", stagnant_nudged, oscillation_warned, nudge, True, stop
    if trip is None:
        return "continue", stagnant_nudged, oscillation_warned, None, True, None
    if trip == "stagnant" or not stagnant_nudged:
        fresh = (await session.frame_for_turn(turn + 1))[0].seq > frame.seq
        if trip == "stagnant" and fresh:
            return "continue", stagnant_nudged, oscillation_warned, None, False, None
        if not fresh and not stagnant_nudged and turn + 1 < limit:
            guard.reset()
            return "continue", True, oscillation_warned, STAGNANT_NUDGE, False, None
    return "ask", stagnant_nudged, oscillation_warned, None, False, None


META_VERBS = frozenset({"done", "ask", "realtime_mode", "overlay", "clear", "note", "zoom", "say"})


async def act(session, result, verb, args, frame=None, cached_uia=None, *, norm=False):
    """Run one step; a failure the planner can recover from is returned."""
    from .desktop_drive_subgoal import SEMANTIC_VERBS, run_semantic  # that module imports this one

    if verb in SEMANTIC_VERBS:
        return await run_semantic(session, result, verb, args, frame, cached_uia, normalized_coords=norm)
    target = args if "x" in args else None
    if session.status != "driving" or target:
        await session.hud("driving", verb.capitalize(), target)
    await session.command(verb, args)
    result.actions.append({"verb": verb, "args": args})


async def landed_frame(session, goal, turn: int):
    """The frame to plan or judge on; a bounded sub-goal gives its last action longer to repaint."""
    if goal.controls and turn:
        return await session.frame_for_turn(turn, timeout=BOUNDED_SETTLE_S)
    return await session.frame_for_turn(turn)


async def check_step_done(evaluate_step, client, settings, session, instruction, actions, frame, jpeg,
                          prev_jpeg, checked_seq, deferred_seq):
    """Judge completion on a frame that the last action may have changed and that was not judged yet.

    Returns (judged, done_summary). Freshness counts from the dispatch, not the ACK: a slow action
    repaints the screen while it still runs.
    """
    if not (frame.seq > max(checked_seq, session.dispatch_seq) or frame.seq >= deferred_seq > checked_seq):
        return False, None
    verdict = await evaluate_step(
        client, settings, instruction=instruction, actions=actions[-12:], remaining=[], jpeg=jpeg,
        prev_jpeg=prev_jpeg, include_replan=False, on_usage=session.record_usage)
    return True, verdict.summary if verdict.step_done else None


async def resync_frame(session, goal, result, frame, jpeg, raw_uia, judge=None):
    """Catch up when the screen moved on while a bounded sub-goal's controls were read.

    Returns (frame, jpeg, raw_uia, done_summary). The controls may be older than the newer frame, so
    neither a click nor the landing report may pair them with it.
    """
    if not goal.controls or session.latest is None or session.latest[0].seq <= frame.seq:
        return frame, jpeg, raw_uia, None
    (frame, jpeg), result._landing = session.latest, None
    session.changed.clear()
    return frame, jpeg, None, (await judge(frame, jpeg))[1] if judge else None


async def check_mid_batch(evaluate_step, client, settings, session, goal, *, instruction, actions, step,
                          jpeg, turn_actions, checked_seq, checked_jpeg=None, deferred_seq=-1):
    """Judge the next queued step once per frame that arrived after the last action was sent.

    Returns (checked_seq, checked_jpeg, deferred_seq, done_summary, replan). Step evaluation judges
    desktop actions only. A goal that skips it only ever replans, but for every queued step: a note
    or "done" written before the screen diverged is as stale as a click, while a judged completion
    never cuts off the planner's own notes.
    """
    ref_jpeg = jpeg if checked_jpeg is None else checked_jpeg
    evaluate = not goal.skip_step_eval
    applies = step[0] not in META_VERBS if evaluate else goal.mid_batch_replan
    if not applies or not turn_actions or session.latest is None:
        return checked_seq, ref_jpeg, deferred_seq, None, False
    latest_frame, latest_jpeg = session.latest
    if latest_frame.seq <= max(checked_seq, deferred_seq, session.dispatch_seq):
        return checked_seq, ref_jpeg, deferred_seq, None, False
    model = settings.decision_model
    cloud_gate = model != "local" and not model.startswith("fake")
    if cloud_gate:
        div = frame_divergence(ref_jpeg, latest_jpeg)
        if div is not None and div < REPLAN_VISUAL_GATE:
            if evaluate:
                return checked_seq, ref_jpeg, max(deferred_seq, latest_frame.seq), None, False
            return latest_frame.seq, ref_jpeg, deferred_seq, None, False
    verb, args = step
    verdict = await evaluate_step(
        client, settings, instruction=instruction, actions=actions[-12:],
        remaining=[{"verb": verb, "args": args}], jpeg=latest_jpeg, prev_jpeg=jpeg,
        include_step_done=evaluate, include_replan=True, on_usage=session.record_usage)
    done = verdict.summary if evaluate and verdict.step_done else None
    next_jpeg = latest_jpeg if cloud_gate and getattr(verdict, "replan_checked", True) else ref_jpeg
    return latest_frame.seq, next_jpeg, -1, done, bool(verdict.replan)


def log_turn(logger, turn: int, turn_verbs: list, action_count: int, category: str | None):
    if category:
        logger.info("desktop drive turn=%d tools=%s actions=%d problem=%s",
                    turn, turn_verbs, action_count, category)
    else:
        logger.info("desktop drive turn=%d tools=%s actions=%d", turn, turn_verbs, action_count)


def _norm_target(value) -> str:
    return value.strip().casefold() if isinstance(value, str) else ""


def _resolved_xy(args: dict):
    for kx, ky in (("_x", "_y"), ("x", "y")):
        x, y = args.get(kx), args.get(ky)
        if (isinstance(x, (int, float)) and not isinstance(x, bool)
                and isinstance(y, (int, float)) and not isinstance(y, bool)):
            return x, y
    return None


def guard_action(verb: str, args: dict, recorded: list) -> tuple[str, dict]:
    """Return a guard-comparable action tuple with resolved click_element coordinates."""
    if verb == "click_element" and recorded and "x" in (last := recorded[-1]):
        return verb, {**last["args"], "_x": last["x"], "_y": last["y"]}
    return verb, args


def near_same(a: tuple, b: tuple) -> bool:
    """Equal actions, equivalent click_element targets, or nearby pointer actions."""
    (va, xa), (vb, xb) = a, b
    if {va, vb} == {"click", "click_element"}:
        el, px = (xa, xb) if va == "click_element" else (xb, xa)
        if (el.get("button") or "left") != (px.get("button") or "left"):
            return False
        exy, pxy = _resolved_xy(el), _resolved_xy(px)
        return (exy is not None and pxy is not None
                and abs(exy[0] - pxy[0]) <= _NEAR_PX and abs(exy[1] - pxy[1]) <= _NEAR_PX)
    if va != vb:
        return False
    if xa == xb:
        return True
    if va == "click_element":
        na, nb = _norm_target(xa.get("name")), _norm_target(xb.get("name"))
        return bool(na) and na == nb and (xa.get("button") or "left") == (xb.get("button") or "left")
    return (va in _POINTER and xa.get("button") == xb.get("button")
            and all(abs(xa.get(k, 0) - xb.get(k, 0)) <= _NEAR_PX for k in ("x", "y")))


def _same_batch(a: list, b: list) -> bool:
    return len(a) == len(b) and all(map(near_same, a, b))


class RepeatGuard:
    """Tracks consecutive repeats and short repeating cycles across recent turns."""

    def __init__(self, *, detect_oscillation: bool = True):
        self.detect_oscillation = detect_oscillation
        self.reset()

    def reset(self, *, keep_history: bool = False):
        """Forget consecutive repeats; `keep_history` still sees a cycle that spans a note or zoom turn."""
        self.last, self.stagnant, self.repeats, self.scroll_streak = None, 0, 0, 0
        self.history = self.history if keep_history else []

    def _oscillating(self) -> bool:
        for period in (2, 3):
            if len(self.history) < period * 2:
                continue
            cycle = self.history[-period:]
            prev = self.history[-period * 2:-period]
            if (all(_same_batch(x, y) for x, y in zip(cycle, prev, strict=True))
                    and any(not _same_batch(cycle[0], other) for other in cycle[1:])):
                return True
        return False

    def update(self, actions: list, screen_changed) -> str | None:
        same = self.last is not None and _same_batch(actions, self.last)
        self.last = actions
        self.repeats = self.repeats + 1 if same else 1
        self.stagnant = self.stagnant + 1 if same and screen_changed is False else 1
        self.scroll_streak = (
            self.scroll_streak + 1 if actions and all(verb == "scroll" for verb, _ in actions) else 0
        )
        self.history.append(actions)
        del self.history[:-_HISTORY_LEN]
        if self.repeats >= MAX_REPEAT_ANY:
            return "repeat"  # the hard cap outranks the fresh-frame allowance of a stagnant trip
        if self.stagnant >= MAX_STAGNANT_REPEATS:
            return "stagnant"
        if self.detect_oscillation and not same and self._oscillating():
            return "oscillation"
        return None
