"""Single-level quote targets, transcript prefixes and compact previews."""

import re
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel

_TAG = re.compile(r"^\[reply:#([0-9]+)\]\s+(?=\S)", re.IGNORECASE)
_VISIBLE = (
    "conv_id=? AND sender_type!='system' AND bridge_id IS NULL AND task_private=0 "
    "AND (audience_attachment_id IS NULL OR audience_attachment_id=?)"
)


class MessageReplyPreview(BaseModel):
    id: int
    sender: str
    sender_type: Literal["human", "agent"] | None
    preview: str
    attachment_label: str | None = None
    unavailable: bool = False


def insert_reply(db, conv_id, sender, kind, body, created_at, target, attachment_id):
    """Validate and insert in one statement, including for uploads and wire sends."""
    if type(target) is not int or not 0 < target < 2**63:
        raise HTTPException(422, "invalid reply target")
    result = db._exec(
        "INSERT INTO messages(conv_id,sender,sender_type,body,created_at,reply_to_message_id) "
        f"SELECT ?,?,?,?,?,id FROM messages WHERE id=? AND {_VISIBLE}",
        (conv_id, sender, kind, body, created_at, target, conv_id, attachment_id),
    )
    if result.rowcount != 1:
        raise HTTPException(404, "reply target unavailable on this line")
    return db.message_by_id(conv_id, result.lastrowid)


def transcript_reply(execute, conv_id, attachment_id, body):
    """Consume a complete prefix, keeping speech even for stale or invalid ids."""
    tag = _TAG.match(body)
    if not tag:
        return body, None
    text = body[tag.end():]
    digits = tag[1].lstrip("0")
    if not digits or len(digits) > 19:
        return text, None
    target = int(digits)
    if target >= 2**63:
        return text, None
    valid = execute(
        f"SELECT 1 FROM messages WHERE id=? AND {_VISIBLE} AND EXISTS ("
        f"SELECT 1 FROM messages WHERE id>? AND {_VISIBLE})",
        (target, conv_id, attachment_id) * 2,
    ).fetchone()
    return text, target if valid else None


def _excerpt(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= 150 else text[:149].rstrip() + "…"


def hydrate_reply(data: dict) -> None:
    target = data.setdefault("reply_to_message_id", None)
    sender = data.pop("quoted_sender", None)
    kind = data.pop("quoted_kind", None)
    body = data.pop("quoted_body", None)
    label = data.pop("quoted_file", None)
    data["reply_to"] = None
    if target is None:
        return
    if label:
        # Uploaded files append durable fetch instructions after the caption.
        body = "\n".join(line for line in body.splitlines()
                         if not (line.startswith(("📷 ", "🎵 ", "🎬 ", "🧊 ", "📎 "))
                                 and "/api/media/" in line))
    data["reply_to"] = MessageReplyPreview(
        id=target, sender=sender or "", sender_type=kind,
        preview=_excerpt((body or "").strip() or label or ""),
        attachment_label=_excerpt(label) if label else None,
        unavailable=sender is None,
    ).model_dump()
