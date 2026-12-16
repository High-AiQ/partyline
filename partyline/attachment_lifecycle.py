"""Stopped-roster persistence: fresh identities and irreversible record removal."""

import asyncio
from contextlib import asynccontextmanager
import json
import time
import uuid

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .db import MessageRow, _att_row
from .hierarchy import tree_live_name_conflict
from .message_queries import as_message
from .process_counts import counts
from .resource_budget import format_limit, lease_bytes, reject_if_full, settings


MAX_REFRESH_MESSAGES = 100
MAX_REFRESH_CONTEXT_CHARS = 32_000


class FreshAttachmentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    checkpoint: str = Field(default="", max_length=8000)
    after_message_id: int | None = Field(default=None, ge=1, le=2**63 - 1, strict=True)

    @model_validator(mode="after")
    def boundary_requires_checkpoint(self):
        self.checkpoint = self.checkpoint.strip()
        if self.after_message_id is not None and not self.checkpoint:
            raise ValueError("a replay boundary requires a checkpoint")
        return self


class ReplaceRequest(BaseModel):
    """Why this process is being replaced (2.8): the line reads the reason."""

    reason: str = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def reason_has_content(self):
        self.reason = self.reason.strip()
        if not self.reason:
            raise ValueError("a replacement needs a reason")
        return self


def require_stopped(db, att_id):
    return _require_stopped(db.get_attachment(att_id))


@asynccontextmanager
async def detach_lock(runtime, att_id: str, timeout: float, *, already_held: bool):
    """Rotation owns the lifecycle lock across both detach and startup."""
    if already_held:
        yield
        return
    lock = runtime.resume_locks.setdefault(att_id, asyncio.Lock())
    try:
        await asyncio.wait_for(lock.acquire(), timeout=timeout)
    except TimeoutError as exc:
        raise HTTPException(409, "attachment lifecycle is busy; retry detach") from exc
    try:
        yield
    finally:
        lock.release()


async def expire_unowned_attachment(
    db, att_id: str, runtime_owner: str | None, body: str
) -> MessageRow | None:
    """Fence an unowned live row and persist its failure notice atomically."""
    async with db._runtime_serialized_async():
        with db.lock:
            try:
                attachment = db.conn.execute(
                    "SELECT conv_id FROM attachments WHERE id=?", (att_id,)
                ).fetchone()
                if attachment is None:
                    return None
                changed = db.conn.execute(
                    "UPDATE attachments SET status='exited',runtime_owner=NULL,"
                    "runtime_started_at=NULL WHERE id=? AND status IN ('starting','running') "
                    "AND runtime_owner IS ?",
                    (att_id, runtime_owner),
                )
                if changed.rowcount != 1:
                    db.conn.commit()
                    return None
                created_at = time.time()
                message = db.conn.execute(
                    "INSERT INTO messages(conv_id,sender,sender_type,body,created_at) "
                    "VALUES(?,?,?,?,?)",
                    (attachment["conv_id"], "system", "system", body, created_at),
                )
                db.conn.commit()
            except BaseException:
                db.conn.rollback()
                raise
        if message.lastrowid is None:  # pragma: no cover
            return None
        return as_message(MessageRow(
            id=message.lastrowid,
            conv_id=attachment["conv_id"],
            sender="system",
            sender_type="system",
            body=body,
            created_at=created_at,
        ))


def _require_stopped(att):
    if att is None:
        raise HTTPException(404, "attachment not found")
    if att["status"] not in ("exited", "detached"):
        raise HTTPException(409, "detach the process before starting fresh or removing it")
    return att


async def create_fresh_record(db, expected, body):
    """Reserve the handle before awaiting spawn; leave the old session on failure."""
    from .orchestrator_store import attachment_task
    if attachment_task(db, expected["id"]):
        raise HTTPException(409, "task attachments retain their identity; resume the stopped process")
    existing = db.get_attachment(expected["id"])
    if existing is not None:
        # Ahead of the locked block: the tree walk takes db.lock per query,
        # and the locked block must not re-enter it.
        conflict = tree_live_name_conflict(db, existing["conv_id"], existing["name"])
        if conflict is not None:
            other = db.get_conversation(conflict["conv_id"])
            raise HTTPException(
                409, f"'{existing['name']}' is already live on '{other['name']}'"
            )
    async with db._runtime_serialized_async():
        config = settings(db)
        if counts(expected):
            reject_if_full(db, lease_bytes(expected, config))
        with db.lock, db.conn:
            row = db.conn.execute("SELECT * FROM attachments WHERE id=?", (expected["id"],)).fetchone()
            att = _require_stopped(_att_row(row) if row else None)
            if any(att[key] != expected[key] for key in ("command", "adapter", "cwd")):
                raise HTTPException(409, "attachment settings changed; refresh and try again")
            conv = db.conn.execute("SELECT * FROM conversations WHERE id=?", (att["conv_id"],)).fetchone()
            if conv["archived_at"] is not None:
                raise HTTPException(409, "restore the line before starting fresh")
            if db.conn.execute(
                "SELECT 1 FROM attachments WHERE conv_id=? AND lower(name)=lower(?) "
                "AND status IN ('starting','running')", (att["conv_id"], att["name"])
            ).fetchone():
                raise HTTPException(409, "this handle already has a live process")
            latest = db.conn.execute(
                "SELECT COALESCE(MAX(id),0) FROM messages WHERE conv_id=?",
                (att["conv_id"],),
            ).fetchone()[0]
            cursor = latest if body.after_message_id is None else body.after_message_id
            if cursor and not db.conn.execute(
                "SELECT 1 FROM messages WHERE conv_id=? AND id=?", (att["conv_id"], cursor)
            ).fetchone():
                raise HTTPException(400, "checkpoint message must belong to this line")
            if body.after_message_id is not None:
                count, characters = db.conn.execute(
                    "SELECT COUNT(*),COALESCE(SUM(LENGTH(body)),0) FROM messages "
                    "WHERE conv_id=? AND id>? AND sender!=?",
                    (att["conv_id"], cursor, att["name"]),
                ).fetchone()
                require_bounded_replay(count, characters)
            ident, owner = str(uuid.uuid4()), str(uuid.uuid4())
            started_at = time.time()
            memory_limit = att.get("memory_limit") or format_limit(
                config["default_process_memory_bytes"]
            )
            db.conn.execute(
                "INSERT INTO attachments(id,conv_id,name,adapter,command,cwd,status,"
                "runtime_owner,last_seen,created_at,runtime_started_at,memory_limit,counts_toward_total,"
                "preset,is_successor,model_override,effort_override,process_traits) "
                "VALUES(?,?,?,?,?,?,'starting',?,?,?,?,?,?,?,?,?,?,?)",
                (ident, att["conv_id"], att["name"], att["adapter"], json.dumps(att["command"]),
                 att["cwd"], owner, cursor, started_at, started_at, memory_limit,
                 att["counts_toward_total"], att.get("preset"), att.get("is_successor", 0),
                 att.get("model_override"), att.get("effort_override"), att.get("process_traits")),
            )
        return db.get_attachment(ident)


async def remove_stopped_record(db, att_id, *, missing_ok=False):
    """Forget credentials/delivery state while preserving conversation messages."""
    async with db._runtime_serialized_async():
        with db.lock, db.conn:
            row = db.conn.execute("SELECT * FROM attachments WHERE id=?", (att_id,)).fetchone()
            if row is None and missing_ok:
                return None
            att = _require_stopped(_att_row(row) if row else None)
            for table in ("queued_delivery_messages", "transcript_delivery_records"):
                db.conn.execute(f"DELETE FROM {table} WHERE attachment_id=?", (att_id,))
            db.conn.execute("DELETE FROM attachments WHERE id=?", (att_id,))
            plan = db.conn.execute("SELECT attachment_ids FROM restart_plan WHERE singleton=1").fetchone()
            if plan:
                remaining = [ident for ident in json.loads(plan[0]) if ident != att_id]
                if remaining:
                    db.conn.execute("UPDATE restart_plan SET attachment_ids=? WHERE singleton=1",
                                    (json.dumps(remaining),))
                else:
                    db.conn.execute("DELETE FROM restart_plan WHERE singleton=1")
        return att


def require_bounded_replay(message_count: int, character_count: int) -> None:
    """Refuse stale checkpoints instead of silently omitting instructions."""
    if message_count > MAX_REFRESH_MESSAGES or character_count > MAX_REFRESH_CONTEXT_CHARS:
        raise HTTPException(
            400, f"checkpoint would replay {message_count} messages ({character_count} characters); "
            f"limit is {MAX_REFRESH_MESSAGES} messages and {MAX_REFRESH_CONTEXT_CHARS} characters. "
            "Use a newer checkpoint, or leave both fields blank for a clean start.",
        )
