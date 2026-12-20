"""Resume one attachment, including its server-owned delivery history.

A resumable adapter receives the ordered bodies this attachment actually
delivered, not an inferred position in a file owned by its CLI.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
import re
import uuid

from fastapi import HTTPException

from .attachment_wiring import wire_attachment
from .captain_handover_completion import ensure_handover_detached
from .adapter_capabilities import adapter_completion
from .activation_diagnostics import activation_context, line_name
from .fence import FenceUnavailable
from .global_prose_resume import finish_resume_launch, on_resume_published, stage_resume_delivery
from .hierarchy import tree_live_name_conflict
from .reattach import ResumedAttachment
from .resume_folder import ensure_resume_folder
from .stale_live import clear_stale_live, row_still_live
from .restart_capabilities import adapter_can_restart, adapter_can_resume, resume_needs_session
from .transcript_delivery import TranscriptDeliveryRecord
from .resource_budget import cap_bytes, claim_resume, format_limit, settings

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DeliveryHistory:
    """Normal speech order plus resume records delivered out of that order."""

    bodies: list[str]
    transcript_records: list[TranscriptDeliveryRecord]
    legacy_relayed_bodies: list[str]


def delivered_history(db, attachment: dict) -> DeliveryHistory:
    """Delivery evidence for one attachment lifetime.

    Resume backlog is deliberately excluded from ``bodies``: it reaches chat
    later than its position in the transcript, so mixing it into that ordered
    sequence makes the next alignment replay the same record. New deliveries
    carry an exact fingerprint. The notice parser recovers markers written by
    older Partyline versions so an already-looping attachment heals on upgrade.
    """
    with db.lock:
        rows = db.conn.execute(
            "SELECT m.sender,m.sender_type,m.body,t.fingerprint "
            "FROM messages m LEFT JOIN transcript_delivery_records t "
            "ON t.attachment_id=? AND t.message_id=m.id "
            "WHERE m.conv_id=? AND m.created_at>=? ORDER BY m.id",
            (attachment["id"], attachment["conv_id"], attachment["created_at"]),
        ).fetchall()
    bodies: list[str] = []
    transcript_records: list[TranscriptDeliveryRecord] = []
    legacy: list[str] = []
    remaining = 0
    notice = re.compile(
        rf"^@?{re.escape(attachment['name'])}: relaying (\d+) message\(s\) that never "
    )
    resume_notice = f"@{attachment['name']} resumed with full context"
    for row in rows:
        if row["sender_type"] == "system":
            if row["body"].startswith(resume_notice):
                remaining = 0  # an interrupted flush cannot claim later speech
            elif match := notice.match(row["body"]):
                remaining = int(match.group(1))
            continue
        if row["sender_type"] != "agent" or row["sender"] != attachment["name"]:
            continue
        if remaining:
            remaining -= 1
            if row["fingerprint"] is None:
                legacy.append(row["body"])
            else:
                transcript_records.append(TranscriptDeliveryRecord(
                    bytes(row["fingerprint"]), row["body"]
                ))
        elif row["fingerprint"] is None:
            bodies.append(row["body"])
        else:
            transcript_records.append(TranscriptDeliveryRecord(
                bytes(row["fingerprint"]), row["body"]
            ))
    return DeliveryHistory(bodies, transcript_records, legacy)


def delivered_bodies(db, attachment: dict) -> list[str]:
    """Backward-compatible view of normally ordered agent speech."""
    return delivered_history(db, attachment).bodies


def mark_transcript_delivery(
    db, attachment: dict, runtime_owner: str, fingerprint: bytes, body: str
) -> bool:
    """Bind the latest owned chat post to the transcript record it relayed."""
    with db.lock:
        inserted = db.conn.execute(
            "INSERT OR IGNORE INTO transcript_delivery_records "
            "(attachment_id,message_id,fingerprint) "
            "SELECT ?,m.id,? FROM messages m JOIN attachments a ON a.id=? "
            "WHERE a.runtime_owner IS ? AND m.conv_id=a.conv_id "
            "AND m.sender=a.name AND m.sender_type='agent' AND m.body=? "
            "AND m.created_at>=a.created_at ORDER BY m.id DESC LIMIT 1",
            (
                attachment["id"], fingerprint, attachment["id"],
                runtime_owner, body,
            ),
        )
        db.conn.commit()
    return inserted.rowcount == 1


def already_live_detail(runtime, attachment: dict) -> str:
    return (
        f"attachment '{attachment['id']}' (@{attachment['name']}) on line "
        f"'{line_name(runtime.db, attachment['conv_id'])}' is already live; "
        f"nothing to resume{activation_context(runtime, attachment)}"
    )


def different_attachment_detail(runtime, attachment: dict, conflict: dict) -> str:
    return (
        f"cannot resume attachment '{attachment['id']}' (@{attachment['name']}) on line "
        f"'{line_name(runtime.db, attachment['conv_id'])}': handle is already live as "
        f"attachment '{conflict['id']}' (@{conflict['name']}) on line "
        f"'{line_name(runtime.db, conflict['conv_id'])}'"
        f"{activation_context(runtime, conflict)}"
    )


def claim_refusal_detail(runtime, attachment: dict) -> str:
    current = runtime.db.get_attachment(attachment["id"])
    if current is None:
        return f"attachment '{attachment['id']}' disappeared before it could be resumed"
    if current["status"] in ("starting", "running") or current["id"] in runtime.live:
        return already_live_detail(runtime, current)
    conflict = tree_live_name_conflict(runtime.db, current["conv_id"], current["name"])
    if conflict is not None and conflict["id"] != current["id"]:
        return different_attachment_detail(runtime, current, conflict)
    return (
        f"attachment '{current['id']}' (@{current['name']}) on line "
        f"'{line_name(runtime.db, current['conv_id'])}' could not be claimed; "
        f"runtime state changed{activation_context(runtime, current)}"
    )

async def resume_adapter(
    att_id: str,
    startup_messages: list[dict] | None,
    *,
    runtime,
    adapter_metadata,
    make_adapter,
    presence,
    hook_url,
) -> ResumedAttachment:
    lock = runtime.resume_locks.setdefault(att_id, asyncio.Lock())
    async with lock:
        return await _resume_adapter_locked(
            att_id,
            startup_messages,
            runtime=runtime,
            adapter_metadata=adapter_metadata,
            make_adapter=make_adapter,
            presence=presence,
            hook_url=hook_url,
        )

async def _resume_adapter_locked(
    att_id: str,
    startup_messages: list[dict] | None,
    *,
    runtime,
    adapter_metadata,
    make_adapter,
    presence,
    hook_url,
) -> ResumedAttachment:
    att = runtime.db.get_attachment(att_id)
    if not att:
        raise HTTPException(404)
    ensure_handover_detached(runtime.db, att_id)
    conv = runtime.db.get_conversation(att["conv_id"])
    if att["status"] not in ("starting", "running") and att_id in runtime.live:
        await clear_stale_live(runtime, att, "attachment.resume")  # a leftover of an exited row
    if att["status"] in ("starting", "running") or att_id in runtime.live:
        raise HTTPException(409, already_live_detail(runtime, att))
    capabilities = adapter_metadata.get(att["adapter"], {})
    if not adapter_can_restart(capabilities):
        raise HTTPException(400, f"the {att['adapter']} adapter has no session to resume")
    conflict = tree_live_name_conflict(runtime.db, att["conv_id"], att["name"])
    if conflict is not None:
        raise HTTPException(409, different_attachment_detail(runtime, att, conflict))

    if conv["archived_at"]:
        raise HTTPException(409, "restore the line before resuming its processes")
    await asyncio.to_thread(ensure_resume_folder, runtime.db, att)
    att["conv_name"] = conv["name"]
    att["resume"] = adapter_can_resume(capabilities)
    if not att["resume"]:
        att["cli_session"] = None
        startup_messages = []
    runtime_owner = str(uuid.uuid4())
    att["runtime_owner"] = runtime_owner
    att["memory_limit"] = att.get("memory_limit") or format_limit(
        settings(runtime.db)["default_process_memory_bytes"]
    )
    lease = cap_bytes(att, settings(runtime.db))
    # ReattachCoordinator fills this set from the stored plan before calling
    # the resume path; API callers cannot supply a grandfathering flag.
    grandfathered = att_id in runtime.reattaching
    if att["resume"] and resume_needs_session(capabilities) and not str(att.get("cli_session") or "").strip():
        raise HTTPException(409, f"@{att['name']} never claimed a CLI session (it exited during "
                            "startup) — replace it with a fresh process instead of resuming")
    if not await claim_resume(
        runtime.db, att_id, runtime_owner, lease, grandfathered=grandfathered
    ):
        raise HTTPException(409, claim_refusal_detail(runtime, att))
    if not att["resume"]:
        from .context_epoch import start_fresh_context
        start_fresh_context(runtime.db, att)
    try:
        await asyncio.to_thread(wire_attachment, att, runtime, hook_url, resume=True)
        from .screen_workflow_skills import prepare_attachment as prepare_skills
        await prepare_skills(runtime, att)
        history = await asyncio.to_thread(delivered_history, runtime.db, att)
        att["delivered_bodies"] = history.bodies
        att["delivered_transcript_records"] = history.transcript_records
        att["legacy_relayed_bodies"] = history.legacy_relayed_bodies
        att["mark_transcript_delivery"] = lambda fingerprint, body: mark_transcript_delivery(
            runtime.db, att, runtime_owner, fingerprint, body
        )
        att["post_resume_record"] = presence.posting(
            conv["id"], att_id,
            runtime.post_callback(att_id, conv["id"], runtime_owner, route=False),
        )
        adapter = make_adapter(
            att["adapter"],
            att,
            presence.posting(
                conv["id"],
                att_id,
                runtime.post_callback(att_id, conv["id"], runtime_owner),
            ),
            presence.statusing(
                conv["id"],
                att_id,
                runtime.status_callback(att_id, conv["id"], runtime_owner),
                name=att.get("name", ""),
            ),
            on_cli_session=lambda session: runtime.db.set_cli_session(
                att_id, session, runtime_owner
            ),
        )
        startup_messages, startup_staged, launch_state = await stage_resume_delivery(
            runtime, att, adapter, startup_messages
        )
        if startup_messages:
            runtime._live_uncredited(att_id, runtime_owner)
            runtime._record_unproved(att, adapter, startup_messages)
        await adapter.start()
        startup_messages, startup_staged = finish_resume_launch(adapter, launch_state)
    except FenceUnavailable as exc:
        await runtime.db.set_attachment_status_async(att_id, "exited", runtime_owner)
        raise HTTPException(409, f"write fence unavailable: {exc}") from exc
    except Exception as exc:
        logger.exception("resume of %s failed", att_id)
        await runtime.db.set_attachment_status_async(att_id, "exited", runtime_owner)
        raise HTTPException(500, f"failed to resume: {exc}") from exc
    if not row_still_live(runtime, att_id, runtime_owner):
        return ResumedAttachment(adapter, startup_staged)  # it already exited; never re-register it
    runtime.live[att_id] = presence.watch(
        adapter, att["conv_id"], att_id, adapter_completion(att["adapter"]),
        *runtime.held_wake_hooks(att["conv_id"], att_id, att["name"]),
    )
    await on_resume_published(
        runtime, att, adapter, startup_staged=startup_staged, startup_messages=startup_messages,
    )
    from .memory_events import lifecycle_changed
    lifecycle_changed(runtime)
    from .compaction_events import compaction_count
    from .compaction_limit import limit_for
    from .compaction_rotation import arm
    limit = limit_for(runtime.db, att)
    count = compaction_count(runtime.db, att_id)
    if limit and count >= limit:
        arm(runtime, att, f"{count} compactions, limit {limit}", count, limit)
    await runtime.post_message(
        att["conv_id"],
        "system", "system",
        f"@{att['name']} {'resumed with full context' if att['resume'] else 'restarted fresh'} · "
        f"session {att.get('cli_session') or att_id}",
    )
    return ResumedAttachment(adapter, startup_staged)
