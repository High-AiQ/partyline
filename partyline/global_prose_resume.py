"""Resume-rider, startup-handoff revalidation, and post-publication flush for global prose."""

from __future__ import annotations

import asyncio
import logging

from .global_prose_delivery import (
    DELIVERY_WAIT_SECONDS,
    LIVE,
    drop_superseded_global_prose,
    is_global_prose_notice,
    track_delivery_task,
    waiting_for_startup,
)
from .preset_traits import is_emitter

logger = logging.getLogger(__name__)


def resume_global_prose_hint(att: dict, db=None) -> str:
    """One-time standing global guidance rider for a resumed non-emitter process."""
    if is_emitter(att):
        return ""
    prose = (
        db.get_setting("global_prose")
        if db is not None and hasattr(db, "get_setting")
        else att.get("global_prose")
    )
    if not (prose and prose.strip()):
        return ""
    return f"Standing global guidance:\n{prose}"


def bind_resume_global_prose(att: dict, db=None) -> None:
    """Deliver saved global prose once on the first digest after a resume."""
    if is_emitter(att) or att.get("resume") is False or att.get("global_prose_excluded"):
        return
    original = att["digest_rider"]
    pending = True

    def rider() -> str:
        nonlocal pending
        text = original()
        if pending:
            pending = False
            return "\n".join(part for part in (text, resume_global_prose_hint(att, db)) if part)
        return text

    def reset() -> None:
        nonlocal pending
        pending = True
        if callable(reset_original := getattr(original, "reset_one_shot", None)):
            reset_original()

    rider.reset_one_shot = reset  # type: ignore[attr-defined]
    att["digest_rider"] = rider


def reset_one_shot_riders(att: dict, adapter=None) -> None:
    """Restore undelivered one-shot resume riders after discarding a staged prompt."""
    seen: set[int] = set()
    for target in (getattr(adapter, "att", None), att):
        if not isinstance(target, dict):
            continue
        rider = target.get("digest_rider")
        if rider is None or id(rider) in seen:
            continue
        seen.add(id(rider))
        if callable(reset := getattr(rider, "reset_one_shot", None)):
            reset()


def _discard_staged_prompt(adapter) -> None:
    if hasattr(adapter, "_startup_prompt"):
        adapter._startup_prompt = ""
    if hasattr(adapter, "_silent_until_wake"):
        adapter._silent_until_wake = bool(getattr(adapter, "resume", False))


def _current_prose(db) -> str | None:
    return db.get_setting("global_prose") if hasattr(db, "get_setting") else None


def revalidate_resume_messages(
    runtime, att_id: str, owner: str | None, messages: list[dict] | None
) -> list[dict]:
    """Drop superseded or already-credited global_prose notices from a resume batch."""
    if not messages:
        return []
    filtered = drop_superseded_global_prose(runtime.db, list(messages))
    att = runtime.db.get_attachment(att_id) if hasattr(runtime.db, "get_attachment") else None
    last_seen = int((att or {}).get("last_seen") or 0)
    if last_seen:
        filtered = [
            m for m in filtered
            if not (is_global_prose_notice(m) and m["id"] <= last_seen)
        ]
    kept_ids = {m["id"] for m in filtered}
    dropped = [m["id"] for m in messages if m["id"] not in kept_ids]
    if dropped:
        if hasattr(runtime.db, "clear_queued_delivery_ids"):
            runtime.db.clear_queued_delivery_ids(att_id, dropped)
        uncredited = getattr(runtime, "uncredited", None)
        entry = uncredited.get(att_id) if isinstance(uncredited, dict) else None
        if entry is not None and entry.get("owner") == owner:
            dropped_set = set(dropped)
            entry.get("ids", set()).difference_update(dropped_set)
            entry.get("confirmed", set()).difference_update(dropped_set)
            entry.get("claim_ids", set()).difference_update(dropped_set)
            if not entry.get("ids"):
                uncredited.pop(att_id, None)
                unclaimed = getattr(runtime, "unclaimed_noticed", None)
                if isinstance(unclaimed, set):
                    unclaimed.discard(att_id)
    if isinstance(messages, list):
        messages[:] = filtered
    return filtered


def sync_published_global_prose(runtime, att: dict, adapter) -> None:
    """Align attachment and live adapter ``global_prose`` with the current DB setting."""
    if not hasattr(runtime.db, "get_setting") or att.get("global_prose_excluded"):
        return
    current = runtime.db.get_setting("global_prose")
    att["global_prose"] = current
    adapter_att = getattr(adapter, "att", None)
    if isinstance(adapter_att, dict):
        adapter_att["global_prose"] = current


async def stage_resume_delivery(
    runtime, att: dict, adapter, startup_messages: list[dict] | None
) -> tuple[list[dict], bool, dict]:
    """Stage startup mail, rebuild on mid-render changes, and validate again at launch."""
    att_id, owner = att["id"], att.get("runtime_owner")
    prose_after = _current_prose(runtime.db)
    gen_after = getattr(runtime, "_global_prose_generation", 0)
    messages: list[dict] = []
    staged = False
    for _ in range(3):
        prose_before = _current_prose(runtime.db)
        gen_before = getattr(runtime, "_global_prose_generation", 0)
        sync_published_global_prose(runtime, att, adapter)
        messages = revalidate_resume_messages(runtime, att_id, owner, startup_messages)
        staged = bool(await asyncio.to_thread(adapter.stage_startup_delivery, messages))
        prose_after = _current_prose(runtime.db)
        gen_after = getattr(runtime, "_global_prose_generation", 0)
        if prose_after == prose_before and gen_after == gen_before:
            break
        sync_published_global_prose(runtime, att, adapter)
        messages = revalidate_resume_messages(runtime, att_id, owner, startup_messages)
        if staged:
            _discard_staged_prompt(adapter)
            reset_one_shot_riders(att, adapter)
            staged = False
        if not messages:
            break

    state = {"prose": prose_after, "gen": gen_after, "messages": messages, "staged": staged}

    def revalidate_at_launch() -> None:
        prose_now = _current_prose(runtime.db)
        gen_now = getattr(runtime, "_global_prose_generation", 0)
        if prose_now == state["prose"] and gen_now == state["gen"]:
            return
        state["prose"], state["gen"] = prose_now, gen_now
        sync_published_global_prose(runtime, att, adapter)
        current_messages = revalidate_resume_messages(runtime, att_id, owner, startup_messages)
        state["messages"] = current_messages
        if state["staged"]:
            _discard_staged_prompt(adapter)
            reset_one_shot_riders(att, adapter)
            state["staged"] = (
                bool(adapter.stage_startup_delivery(current_messages))
                if current_messages
                else False
            )

    def mark_demoted() -> None:
        state["staged"] = False

    try:
        adapter._revalidate_before_launch = revalidate_at_launch
        adapter._on_startup_prompt_demoted = mark_demoted
    except AttributeError:
        pass
    return messages, staged, state


def finish_resume_launch(adapter, state: dict) -> tuple[list[dict], bool]:
    """Clear the pre-launch validator and return the final staged state."""
    for attr in ("_revalidate_before_launch", "_on_startup_prompt_demoted"):
        if hasattr(adapter, attr):
            try:
                setattr(adapter, attr, None)
            except AttributeError:
                pass
    return state["messages"], state["staged"]


async def _deliver_pending_safe(runtime, att_id: str, adapter, *, wait_ready: bool = False) -> None:
    try:
        if wait_ready and hasattr(adapter, "wait_ready"):
            if not await adapter.wait_ready():
                return
        current = runtime.db.get_attachment(att_id)
        if current is None or current.get("status") not in LIVE or is_emitter(current):
            return
        live = getattr(runtime, "live", None)
        if not (live is not None and live.get(att_id) is adapter):
            return
        adapter_att = getattr(adapter, "att", None)
        if not isinstance(adapter_att, dict):
            return
        if hasattr(runtime, "activation_matches") and not runtime.activation_matches(adapter, current):
            return
        await runtime.deliver_pending(current["conv_id"], current, adapter)
    except Exception:
        logger.exception("failed to flush pending global_prose notice to attachment %s", att_id)


async def flush_pending_global_prose(runtime, att_id: str, *, wait_ready: bool = False) -> bool:
    """Deliver any unread current ``global_prose`` notice saved before adapter publication."""
    if not hasattr(runtime, "deliver_pending"):
        return False
    att = runtime.db.get_attachment(att_id)
    if att is None or att.get("status") not in LIVE or is_emitter(att):
        return False
    live = getattr(runtime, "live", None)
    adapter = live.get(att_id) if live is not None and hasattr(live, "get") else None
    if adapter is None:
        return False
    adapter_att = getattr(adapter, "att", None)
    if not isinstance(adapter_att, dict):
        return False
    if hasattr(runtime, "activation_matches") and not runtime.activation_matches(adapter, att):
        return False
    sync_published_global_prose(runtime, att, adapter)
    unread = runtime.db.messages_after(att["conv_id"], att["last_seen"], att["name"], att["id"])
    ours = (
        runtime._live_uncredited(att_id, adapter.att.get("runtime_owner"))
        if hasattr(runtime, "_live_uncredited")
        else None
    )
    unread = [m for m in unread if m["id"] not in (ours or ())]
    unread = drop_superseded_global_prose(runtime.db, unread)
    if not any(is_global_prose_notice(m) for m in unread):
        return False
    task = track_delivery_task(
        runtime, _deliver_pending_safe(runtime, att_id, adapter, wait_ready=wait_ready)
    )
    if not waiting_for_startup(runtime, att):
        await asyncio.wait({task}, timeout=DELIVERY_WAIT_SECONDS)
    return True


async def on_resume_published(
    runtime, att: dict, adapter, *, startup_staged: bool, startup_messages: list[dict]
) -> None:
    """Sync live adapter prose at publication and flush pre-publication saves when idle."""
    sync_published_global_prose(runtime, att, adapter)
    if not startup_staged and not startup_messages:
        await flush_pending_global_prose(runtime, att["id"], wait_ready=True)
