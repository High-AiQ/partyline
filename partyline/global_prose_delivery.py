"""Live delivery and resume-rider helpers for instance-wide global prose."""

from __future__ import annotations

import asyncio
import logging

from .preset_traits import is_emitter

logger = logging.getLogger(__name__)

LIVE = ("starting", "running")
DELIVERY_WAIT_SECONDS = 0.05
GLOBAL_PROSE_UPDATE_PREFIX = (
    "Global settings updated — treat the following as standing global guidance "
    "(no reply needed unless this affects your active work):\n\n"
)
GLOBAL_PROSE_CLEARED_NOTICE = (
    "Global settings were cleared — previous global instructions no longer apply "
    "(no reply needed)."
)


def global_prose_notice(value: str | None) -> str:
    """Format the private system notice pushed to active processes on change."""
    if value:
        return GLOBAL_PROSE_UPDATE_PREFIX + value
    return GLOBAL_PROSE_CLEARED_NOTICE


def is_global_prose_notice(message: dict) -> bool:
    """Whether ``message`` is a private system notice carrying a global_prose update or clear."""
    if message.get("sender_type") != "system" or not message.get("audience_attachment_id"):
        return False
    body = str(message.get("body") or "")
    return body == GLOBAL_PROSE_CLEARED_NOTICE or body.startswith(GLOBAL_PROSE_UPDATE_PREFIX)


def global_prose_notice_value(message: dict) -> str | None:
    """The saved global_prose string a notice represents, or ``None`` for a clear notice."""
    body = str(message.get("body") or "")
    if body.startswith(GLOBAL_PROSE_UPDATE_PREFIX):
        return body[len(GLOBAL_PROSE_UPDATE_PREFIX):]
    return None


def drop_superseded_global_prose(db, messages: list[dict]) -> list[dict]:
    """Drop queued global_prose notices superseded by a newer notice or current DB state."""
    if not messages or not hasattr(db, "get_setting"):
        return messages
    prose_ids = [m["id"] for m in messages if is_global_prose_notice(m)]
    if not prose_ids:
        return messages
    newest = max(prose_ids)
    current = db.get_setting("global_prose")
    return [
        m for m in messages
        if not is_global_prose_notice(m)
        or (m["id"] == newest and global_prose_notice_value(m) == current)
    ]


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
    if is_emitter(att) or att.get("resume") is False:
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

    att["digest_rider"] = rider


def active_non_emitters(db) -> list[dict]:
    """Every starting or running non-emitter attachment on non-archived lines."""
    targets: list[dict] = []
    for conv in db.list_conversations():
        for att in db.list_attachments(conv["id"]):
            if att.get("status") in LIVE and not is_emitter(att):
                targets.append(att)
    return targets


def _sync_live_adapter(runtime, att: dict, value: str | None) -> None:
    live = getattr(runtime, "live", None)
    if live is None or not hasattr(live, "get"):
        return
    adapter = live.get(att["id"])
    if adapter is None:
        return
    if hasattr(runtime, "activation_matches") and not runtime.activation_matches(adapter, att):
        return
    adapter_att = getattr(adapter, "att", None)
    if isinstance(adapter_att, dict):
        adapter_att["global_prose"] = value


def _should_route(runtime, att: dict) -> bool:
    if not hasattr(runtime, "route_mentions"):
        return False
    live = getattr(runtime, "live", None)
    if live is not None and att["id"] in live:
        return True
    reattaching = getattr(runtime, "reattaching", None)
    return bool(reattaching is not None and att["id"] in reattaching)


def _waiting_for_startup(runtime, att: dict) -> bool:
    live = getattr(runtime, "live", None)
    if live is None or not hasattr(live, "get"):
        return False
    adapter = live.get(att["id"])
    if adapter is None:
        return False
    event = getattr(adapter, "_startup_prompt_delivery", None)
    return isinstance(event, asyncio.Event) and not event.is_set()


def _next_generation(runtime) -> int:
    generation = getattr(runtime, "_global_prose_generation", 0) + 1
    try:
        runtime._global_prose_generation = generation
    except AttributeError:
        pass
    return generation


def _is_superseded(runtime, generation: int) -> bool:
    return getattr(runtime, "_global_prose_generation", generation) != generation


def _track_task(runtime, coro) -> asyncio.Task:
    tasks = getattr(runtime, "_global_prose_tasks", None)
    if not isinstance(tasks, set):
        tasks = set()
        try:
            runtime._global_prose_tasks = tasks
        except AttributeError:
            pass
    task = asyncio.create_task(coro)
    tasks.add(task)
    task.add_done_callback(tasks.discard)
    return task


async def _route_one(runtime, att: dict, copy: dict, generation: int) -> None:
    try:
        if _is_superseded(runtime, generation):
            return
        await runtime.route_mentions(att["conv_id"], copy, force=True)
    except Exception:
        logger.exception(
            "failed to route global_prose update to attachment %s on line %s",
            att["id"],
            att["conv_id"],
        )


async def push_global_prose(runtime, previous: str | None, updated: str | None) -> int:
    """Notify every active non-emitter process when ``global_prose`` changes.

    Live adapter state and private notice rows are recorded synchronously in
    save order before any delivery yields, then routed independently per
    attachment so a startup dialog on one process cannot stall the request,
    delay other lines, or let an older save overtake a newer one.
    """
    if updated == previous:
        return 0
    from .mention_relay import post_private

    generation = _next_generation(runtime)
    notice = global_prose_notice(updated)
    targets = active_non_emitters(runtime.db)
    for att in targets:
        try:
            _sync_live_adapter(runtime, att, updated)
        except Exception:
            logger.exception(
                "failed to sync global_prose on live adapter %s on line %s",
                att["id"],
                att["conv_id"],
            )
    pushed = 0
    to_route: list[tuple[dict, dict]] = []
    for att in targets:
        if _is_superseded(runtime, generation):
            break
        try:
            copy = await post_private(
                runtime,
                att["conv_id"],
                "system",
                "system",
                notice,
                audience=att["id"],
                route=False,
                private=True,
            )
            pushed += 1
            if copy is not None and _should_route(runtime, att):
                to_route.append((att, copy))
        except Exception:
            logger.exception(
                "failed to push global_prose update to attachment %s on line %s",
                att["id"],
                att["conv_id"],
            )
    ready_tasks: list[asyncio.Task] = []
    for att, copy in to_route:
        task = _track_task(runtime, _route_one(runtime, att, copy, generation))
        if not _waiting_for_startup(runtime, att):
            ready_tasks.append(task)
    if ready_tasks:
        await asyncio.wait(ready_tasks, timeout=DELIVERY_WAIT_SECONDS)
    return pushed
