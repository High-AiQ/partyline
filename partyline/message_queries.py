"""Bounded human-history reads; process delivery keeps its own cursor query."""

from .message_replies import hydrate_reply
from .message_visibility import REACTION_NOTICE_LIKE, hide_reaction_notices_clause


# Every read joins the line a message was said on, so a cross-line copy can
# be attributed ("via «Princess»") without a second query per message.
# Legacy screen audit copies stay stored. Their durable audit links identify
# them for every reader, including process wake digests and queued deliveries.
MESSAGE_SELECT = (
    "SELECT m.*, c.name AS source_conv_name, q.sender AS quoted_sender, "
    "q.sender_type AS quoted_kind, q.body AS quoted_body, "
    "(SELECT COALESCE(filename,title,kind,'Attachment') FROM images "
    " WHERE message_id=q.id AND conv_id=q.conv_id ORDER BY position LIMIT 1) AS quoted_file FROM ("
    "SELECT * FROM messages stored WHERE stored.sender_type!='system' OR NOT EXISTS ("
    "SELECT 1 FROM screen_control_audit a WHERE a.message_id=stored.id)) m"
    " LEFT JOIN conversations c ON c.id = m.source_conv_id"
    # A private target can be referenced by its reader, but never quoted to the room.
    " LEFT JOIN messages q ON q.id=m.reply_to_message_id AND q.conv_id=m.conv_id"
    " AND q.sender_type!='system' AND q.bridge_id IS NULL AND q.task_private=0"
    " AND q.audience_attachment_id IS NULL"
)


def as_message(row) -> dict:
    """Every message dict carries source identity, even when the columns are null."""
    data = dict(row)
    hydrate_reply(data)
    data.pop("task_private", None)  # a filter column, not part of the message
    for key in ("source_attachment_id", "source_conv_id", "source_conv_name",
                "audience_attachment_id", "bridge_id"):
        data.setdefault(key, None)
    return data


def select_message_by_id(
    execute, conv_id: str, message_id: int, *, visible: bool = False
) -> dict | None:
    """One message; ``visible`` hides line-bridge rows from callers a person or process drives."""
    hidden = " AND m.bridge_id IS NULL AND m.task_private=0" if visible else ""
    row = execute(
        MESSAGE_SELECT + " WHERE m.conv_id=? AND m.id=?" + hidden, (conv_id, message_id)
    ).fetchone()
    return as_message(row) if row else None


def select_message_page(execute, conv_id, before_id=None, after_id=None, limit=20):
    if before_id is not None and after_id is not None:
        raise ValueError("choose before_id or after_id, not both")
    if after_id is not None:
        rows = execute(
            MESSAGE_SELECT + " WHERE m.conv_id=? AND m.id>? "
            + hide_reaction_notices_clause() + " ORDER BY m.id LIMIT ?",
            (conv_id, after_id, REACTION_NOTICE_LIKE, limit + 1),
        ).fetchall()
        return [as_message(row) for row in rows[:limit]], len(rows) > limit

    where = "m.conv_id=?" if before_id is None else "m.conv_id=? AND m.id<?"
    if before_id is None:
        args = (conv_id, REACTION_NOTICE_LIKE, limit + 1)
    else:
        args = (conv_id, before_id, REACTION_NOTICE_LIKE, limit + 1)
    rows = execute(
        f"{MESSAGE_SELECT} WHERE {where} "
        + hide_reaction_notices_clause()
        + " ORDER BY m.id DESC LIMIT ?",
        args,
    ).fetchall()
    page = [as_message(row) for row in rows[:limit]]
    page.reverse()
    return page, len(rows) > limit
