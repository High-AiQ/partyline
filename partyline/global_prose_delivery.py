"""Live delivery and resume-rider helpers for instance-wide global prose."""

from __future__ import annotations

import logging

from .mention_relay import LIVE, post_private
from .preset_traits import is_emitter

logger = logging.getLogger(__name__)


def global_prose_notice(value: str | None) -> str:
    """Format the private system notice pushed to active processes on change."""
    if value:
        return (
            "Global settings updated — treat the following as standing global guidance "
            "(no reply needed unless this affects your active work):\n\n"
            f"{value}"
        )
    return (
        "Global settings were cleared — previous global instructions no longer apply "
        "(no reply needed)."
    )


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
    live = getattr(runtime, "live", None)
    if live is not None and att["id"] in live:
        return True
    reattaching = getattr(runtime, "reattaching", None)
    return bool(reattaching is not None and att["id"] in reattaching)


async def push_global_prose(runtime, previous: str | None, updated: str | None) -> int:
    """Notify every active non-emitter process when ``global_prose`` changes."""
    if updated == previous:
        return 0
    notice = global_prose_notice(updated)
    pushed = 0
    for att in active_non_emitters(runtime.db):
        try:
            _sync_live_adapter(runtime, att, updated)
            await post_private(
                runtime,
                att["conv_id"],
                "system",
                "system",
                notice,
                audience=att["id"],
                route=_should_route(runtime, att),
                private=True,
            )
            pushed += 1
        except Exception:
            logger.exception(
                "failed to push global_prose update to attachment %s on line %s",
                att["id"],
                att["conv_id"],
            )
    return pushed
