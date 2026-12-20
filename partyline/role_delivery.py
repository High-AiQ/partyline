"""Refresh manager knowledge from live permissions without waking a process."""

import os
import time
from typing import NamedTuple

from .goal import goal_rider, task_goal_rider
from .notice_policy import digest_candidates
from .accept_sha import handoff_rider
from .bridge_pack import pack_for
from .captain_cleanup import cleanup_rider
from .captain_docs import reminder_line
from .compaction_events import compaction_count, current_turns
from .digest_suffix import SuffixGate
from .line_depth import depth as line_depth, has_captain, staffed_split_reason
from .role_briefing import WORKER_REMINDER, role_instructions, worker_instructions
from .staffing import staffing_line

RESOURCE_RIDER_INTERVAL = 600


def host_resource_line() -> str:
    """One line of host facts for a captain: cores, free memory, 1-minute load.

    Empty when the host declines to answer (no load average on Windows, no
    meminfo): a rider that guesses is worse than a rider that skips.
    """
    try:
        bits = [f"{os.cpu_count() or 1} cores"]
        free = None
        with open("/proc/meminfo", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    free = int(line.split()[1]) * 1024
                    break
        if free is not None:
            bits.append(f"{free / 2**30:.1f} GB free")
        bits.append(f"load {os.getloadavg()[0]:.2f}")
        return "(host: " + ", ".join(bits) + ")"
    except OSError:
        return ""


class RoleState(NamedTuple):
    role: str
    conv_id: str
    parent_id: str | None
    actions: tuple[str, ...]
    depth: int = 0
    staffed: bool = False
    captained: bool = False


def current_role(db, attachment_id: str) -> RoleState:
    from .auth_guard import Principal
    from .hierarchy_contracts import CapabilityState
    from .machine_scope import capability_state

    att = db.get_attachment(attachment_id)
    if att is None:
        raise ValueError("attachment no longer exists")
    principal = Principal(kind="machine", name=att["name"], conv_id=att["conv_id"],
                          attachment_id=att["id"], is_lead=bool(att.get("is_lead")))
    state = CapabilityState.model_validate(capability_state(db, principal))
    return RoleState(state.role, att["conv_id"], state.parent_id, tuple(state.actions),
                     line_depth(db, att["conv_id"]),
                     staffed_split_reason(db, att["conv_id"]) is not None,
                     has_captain(db, att["conv_id"]))


def _instructions(state: RoleState, db=None) -> str:
    """The pack for a state: the captain's, else the worker's when a captain is live."""
    from .orchestrator_pack import task_pack
    if state.role == "attachment":
        return "You are the captain handover successor. Wait for the offer and accept it when ready."
    if state.role == "emitter":
        return f"Your own line id is {state.conv_id}. You are attached as an auxiliary emitter."
    pack = task_pack(db, state.conv_id, state.role) or role_instructions(
        state.actions, state.conv_id, state.parent_id, state.depth, state.staffed,
        db.get_conversation(state.conv_id) if db is not None else None
    ) or worker_instructions(state.captained)
    if state.role != "lead" and state.role != "attachment":
        pack = f"Your own line id is {state.conv_id}.\n" + pack
    if state.role == "lead" and state.parent_id is None and hasattr(db, "get_setting"):
        from .resource_budget import snapshot
        capacity = snapshot(db)
        reserved = capacity["memory_reserved_bytes"] / 1024**3
        capped = capacity["memory_cap_bytes"] / 1024**3
        budget = capacity["memory_budget_bytes"] / 1024**3
        pack += (f"\n\nInstance capacity: {capacity['live_processes']}/"
                 f"{capacity['max_live_processes']} processes, {reserved:.0f} of {budget:.0f} GB reserved "
                 f"({capped:.0f} GB cap).")
    return pack


def briefing_pointer(conv_id: str) -> str:
    return f"(captain pack: GET /api/conversations/{conv_id}/briefing)"


def _task_goal_delivery(db, att, runtime):
    """Repeat a goal until this activation proves the wake that carries it."""
    from .adapter_capabilities import transcript_claimed

    previous, pending_id, text = None, None, ''

    def render(goal):
        nonlocal previous, pending_id, text
        current = db.get_attachment(att['id'])
        if goal != previous:
            text = goal or ('(task goal cleared)' if previous else '')
            previous = goal
            pending = digest_candidates(db, current['conv_id'], current['last_seen'],
                                        current['name'], current['id'])
            # Snapshot the pending batch, including the assignment/update. A
            # claim or an older receipt must not consume a newly changed goal.
            pending_id = max((item['id'] for item in pending), default=current['last_seen'] + 1)
        adapter = runtime.live.get(att['id']) if runtime is not None else None
        if (adapter is not None and transcript_claimed(adapter)
                and pending_id is not None and current['last_seen'] >= pending_id):
            return ''
        return text

    return render


def bind_role_delivery(db, att: dict, runtime=None) -> None:
    from .captain_handover import state_text
    from .screen_window_notices import line_window_text
    from .orchestrator_store import task
    initial = current_role(db, att["id"])
    att["task_mode"] = (task(db, initial.conv_id) or {}).get("mode", "")
    att["role_briefing"] = "\n\n".join(
        part for part in (_instructions(initial, db), pack_for(db, att["id"]),
                          state_text(db, att["id"], runtime), line_window_text(db, initial.conv_id)) if part)
    original_rider = att["digest_rider"]
    gate = att["suffix_gate"] = SuffixGate()
    att["credited_through"] = lambda: int((db.get_attachment(att["id"]) or {}).get("last_seen") or 0)
    att["compaction_count"] = lambda: compaction_count(db, att["id"])
    task_goal_delivery = _task_goal_delivery(db, att, runtime)
    # The startup briefing already carries the pack for both fresh and resumed
    # attachments.  A resume therefore starts at the current role just like a
    # fresh attachment; a later role change still produces a new pack.
    previous = initial
    last_goal = last_staffing = last_handoff = last_cleanup = None
    last_docs_id = None
    last_resource_at = 0.0
    worker_reminder_sent = False

    def rider() -> str:
        nonlocal previous, last_goal, last_staffing, last_handoff, last_cleanup
        nonlocal worker_reminder_sent
        nonlocal last_docs_id, last_resource_at
        current = current_role(db, att["id"])
        update = ""
        captain_transition = previous is None or (
            (previous.role == "lead") != (current.role == "lead")
        )
        worker_transition = previous is None or previous.captained != current.captained
        non_worker_roles = ("lead", "attachment", "emitter")
        worker_now = current.captained and current.role not in non_worker_roles
        worker_was = previous is not None and previous.captained and previous.role not in non_worker_roles
        if current.role != "lead":
            last_staffing = last_handoff = last_cleanup = None
        if current != previous:
            demoted = previous is not None and previous.role == "lead" and current.role != "lead"
            previous = current
            if captain_transition or (worker_now and worker_transition):
                update = _instructions(current, db)
            if demoted and update:
                update += ("\nYour current role is ordinary participant, not captain. "
                           "Use only your own line's tools.")
            elif not update and (demoted or (worker_was and not worker_now)):
                update = ("Your current role is ordinary participant, not captain. "
                          "Use only your own line's tools.")
        goal = staffing = handoff = cleanup = worker = pointer = resource = ""
        docs, last_docs_id = reminder_line(db, current.conv_id, last_docs_id, current.role)
        if current.role == "lead":
            current_goal = goal_rider(db, current.conv_id)
            current_staffing = staffing_line(db, current.conv_id, runtime=runtime)
            current_handoff = handoff_rider(db, current.conv_id)
            goal = _delta(current_goal, last_goal, "goal")
            staffing = _delta(current_staffing, last_staffing, "staffing")
            handoff = _delta(current_handoff, last_handoff, "hand-offs")
            current_cleanup = cleanup_rider(db, current.conv_id, runtime=runtime,
                                            presence=getattr(runtime, "presence", None))
            cleanup = _delta(current_cleanup, last_cleanup, "cleanup")
            last_goal, last_staffing, last_handoff, last_cleanup = (
                current_goal, current_staffing, current_handoff, current_cleanup)
            if time.time() - last_resource_at >= RESOURCE_RIDER_INTERVAL:
                last_resource_at = time.time()
                from .attachment_tmp import tmp_resource_line

                resource = "\n".join(
                    part for part in (host_resource_line(),
                                      tmp_resource_line(db, current.conv_id))
                    if part)
            if not captain_transition:
                pointer = gate.keep("pointer", briefing_pointer(current.conv_id))
        elif (current.role in ("implementer", "reviewer")
              and is_task_participant(db, att["id"], current.conv_id)):
            current_goal = task_goal_rider(db, current.conv_id)
            goal = task_goal_delivery(current_goal)
        elif worker_now:
            if not worker_reminder_sent or (worker_now and not worker_was):
                worker = WORKER_REMINDER
            worker_reminder_sent = True
            from .line_notes import notes_nudge

            nudge = notes_nudge(db, current.conv_id, att["id"],
                                current_turns(db, att["id"]))
            if nudge:
                worker = f"{worker}\n{nudge}" if worker else nudge
        else:
            worker_reminder_sent = False
        return "\n".join(
            part for part in (original_rider(), state_text(db, att["id"], runtime), goal, staffing, handoff,
                              cleanup, update, worker, pointer, docs, resource)
            if part)

    def reset() -> None:
        nonlocal last_goal, last_staffing, last_handoff, last_cleanup
        nonlocal worker_reminder_sent, last_docs_id, last_resource_at
        last_goal = last_staffing = last_handoff = last_cleanup = None
        last_docs_id = None
        last_resource_at = 0.0
        worker_reminder_sent = False
        if callable(reset_original := getattr(original_rider, "reset_one_shot", None)):
            reset_original()

    rider.reset_one_shot = reset  # type: ignore[attr-defined]
    att["digest_rider"] = rider


def is_task_participant(db, attachment_id: str, conv_id: str) -> bool:
    from .orchestrator_store import task
    row = task(db, conv_id)
    return bool(row and attachment_id in (row['implementer_id'], row['reviewer_id']))


def _delta(value: str, previous: str | None, label: str) -> str:
    if value == previous:
        return ""
    if value:
        return value
    return f"({label} cleared)" if previous else ""


async def announce_restored(runtime, att: dict, *, restart: bool = True) -> None:
    """Tell a resumed bridge ambassador its bridge survived the restart.

    Queued on its cursor, not forced: the reattachment's own continuation wake
    delivers the backlog, this notice and any bridge copy that was waiting.
    """
    from .bridge_store import open_bridge_for_attachment, side, side_view
    from .mention_relay import post_private

    bridge = open_bridge_for_attachment(runtime.db, att["id"])
    if bridge is None:
        return
    peer = side_view(runtime.db, bridge, side(bridge, att["id"])[1])
    after = " after the restart" if restart else ""
    await post_private(
        runtime, att["conv_id"], "system", "system",
        f"⇄ bridge restored{after}: you are still this line's ambassador to "
        f"@{peer['name']} on «{peer['conv_name']}»; the bridge pack is in your briefing; "
        "send to it with the bridge_send tool; use your normal final message for "
        "your own line's people",
        audience=att["id"], source=(None, att["conv_id"]), route=False)
