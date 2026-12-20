"""On a line with one live listener, a person's plain message is for that process.

The @mention is how a room with several processes says who acts next; on a
line with exactly one, there is nobody else it could be for, and typing the
handle in front of every message was the tax the person paid for a rule that
protected nothing. So a human message with no mention and no colon-address
on a line whose only live process is X reaches X as if it said @X. Only
humans get this shortcut: an agent's plain speech is a reply for the room,
and turning it into a wake would let two processes ring each other forever.
An unknown @word in human prose does not name a colleague and does not cancel
the shortcut; a known handle or ``@all`` does.
"""

from __future__ import annotations

from .adapters import ADAPTER_METADATA
from .restart_capabilities import adapter_listens
from .mentions import addresses, known_mention_names, line_addressed, mentioned_names

_LIVE = ("starting", "running")


def solo_process(db, conv_id: str, *, include_attachment_id: str | None = None) -> dict | None:
    """The line's one live listener, or None when there are none or several."""
    live = [
        att for att in db.list_attachments(conv_id)
        if (att["status"] in _LIVE or att["id"] == include_attachment_id)
        and adapter_listens(ADAPTER_METADATA.get(att["adapter"], {}))
    ]
    return live[0] if len(live) == 1 else None


def implied_addressee(
    db, message: dict, *, include_attachment_id: str | None = None
) -> str | None:
    """Explicit addresses take priority over replies, then the solo shortcut."""
    if message.get("sender_type") == "system" or message.get("audience_attachment_id"):
        return None
    reply = message.get("reply_to")
    body = str(message.get("body") or "")
    if reply and reply.get("sender_type") == "agent" and not reply.get("unavailable"):
        live = {att["name"].lower() for att in db.list_attachments(message["conv_id"])
                if att["status"] in _LIVE or att["id"] == include_attachment_id}
        target = reply["sender"].lower()
        if target in live:
            if mentioned_names(body) or live.intersection(line_addressed(body)):
                return None
            return target
    # A quote without a live author leaves ordinary human addressing intact.
    if message.get("sender_type") != "human":
        return None
    if known_mention_names(db, message["conv_id"], mentioned_names(body)):
        return None
    alone = solo_process(
        db, message["conv_id"], include_attachment_id=include_attachment_id
    )
    if alone is None:
        return None
    # ``name:`` is how a weak model addresses a colleague when it forgets the
    # sigil, so ``Also, ...`` begins a line with a word and a comma like one.
    # The guess only counts against a handle live on this line — the same
    # filter ``route_message`` applies — or a person's ordinary prose would
    # silently disable the shortcut and reach nobody.
    if alone["name"].lower() in line_addressed(body):
        return None
    return alone["name"].lower()


def addressed(db, att: dict, messages: list[dict]) -> bool:
    """An @mention, a colon-address, or a person's plain word on a solo line."""
    att_id = att.get("id")
    if att_id and any(m.get("audience_attachment_id") == att_id for m in messages):
        return True
    name = str(att.get("name") or "")
    if addresses(name, messages):
        return True
    return db is not None and any(
        implied_addressee(db, message) == name.lower() for message in messages)
