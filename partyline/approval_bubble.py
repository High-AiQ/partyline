"""Human-gated requests bubble to the root line, where the person looks.

A write-set, memory or restart request filed on a child line used to post
only on that line, and the person — who talks to the root captain and never
reads sublines — found it by luck. `bubble_approval` runs at each filing
path when the line has ancestors: one notice on the root names the line,
the requester and the decision call. Write-set requests address an eligible
captain on its own line; other request types address the root captain. A
request filed on the root itself is already where the person looks, so
nothing bubbles. `pending_approvals` is the same picture as a count: what
is still waiting anywhere in a line's subtree, for the staffing line.
"""

from __future__ import annotations

import json

from fastapi import HTTPException, Request

from .auth_guard import request_principal
from .contracts import ApprovalsChangedEvent
from .machine_scope import is_human
from .hierarchy import ancestors, lead_attachment, subtree_conversation_ids
from .system_notice import post_system_notice

DETAIL_LIMIT = 160


def _clip(text: str, limit: int = DETAIL_LIMIT) -> str:
    """One line, at most ``limit`` characters, with the mention sigil defused.

    The detail is free text a child-line process wrote — a reason, a path —
    and the notice carrying it is force-routed on the root, so a live
    ``@all`` or a root handle inside it would let a child address the root
    line through an approval request. Every ``@`` in the detail becomes the
    fullwidth look-alike: it reads the same and addresses nobody. The
    deliberate ``@<requester>`` and captain ring live outside the detail and
    are untouched.
    """
    cleaned = " ".join(str(text).split()).replace("@", "＠")
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1].rstrip() + "…"


async def bubble_approval(runtime, conv_id: str, *, kind: str, requester: str,
                          detail: str, approve: str, decline: str = "",
                          actor=None, human_only: bool = False,
                          decider_name: str = "", decider_conv_id: str = "") -> None:
    """Post the root approval notice and address any captain on its home line.

    System notices are not routed by default. The root notice is for people;
    an eligible intermediate captain gets a second notice on its own line.
    ``decline`` names the deny endpoint when one exists.
    """
    db = runtime.db
    chain = ancestors(db, conv_id)
    if not chain:
        return
    root_id = chain[-1]
    root = db.get_conversation(root_id)
    if root is None or root.get("archived_at"):
        return
    line = db.get_conversation(conv_id)
    captain = lead_attachment(db, root_id)
    captain_name = decider_name or (captain["name"] if captain else "")
    ring = f" @{captain_name}" if captain_name and not human_only else ""
    decline_part = f"; decline: {decline}" if decline else ""
    action = (f"a person decides (request: {approve})" if human_only else
              f"(approve: {approve}{decline_part})")
    body = (f"⚑ approval pending on «{line['name'] if line else conv_id}»: {kind} "
            f"from @{requester} — {_clip(detail)} "
            f"{action}{ring}")
    msg = await post_system_notice(runtime, root_id, body, actor=actor)
    if captain_name and not human_only and (not decider_conv_id or decider_conv_id == root_id):
        await runtime.route_mentions(root_id, msg, force=True)
    elif captain_name and not human_only:
        # The root digest is for people. System notices do not relay across
        # lines, so wake an intermediate decider with a notice on its own line.
        notice = await post_system_notice(
            runtime, decider_conv_id,
            f"⚑ write-set decision needed for «{line['name'] if line else conv_id}»: "
            f"{_clip(detail)} (approve: {approve}{decline_part}) @{captain_name}",
            actor=actor,
        )
        await runtime.route_mentions(decider_conv_id, notice, force=True)


def _cron_rows(db) -> list[dict]:
    """A captain's proposed cron jobs and changes, each with the diff a person decides on."""
    from .cron_service import describe
    from .cron_store import get_approval
    found = []
    for (ident,) in db._exec("SELECT id FROM cron_approvals").fetchall():
        row = get_approval(db, ident)
        base = f"/api/conversations/{row['parent_conv_id']}/crons/approvals/{ident}"
        found.append({
            "kind": "cron", "conv_id": row["parent_conv_id"], "request_id": ident,
            "requester": row["requester"], "detail": describe(db, row),
            "diff": row["diff_text"] or None, "created_at": row["created_at"], "human_only": True,
            "approve": f"{base}/approve", "decline": base})
    return found


def pending_approval_rows(db, conv_id: str, runtime=None) -> list[dict]:
    """Rich rows for every approval still pending in conv_id's subtree.

    Oldest first. Same sources as ``pending_approvals``, plus the fields a
    person needs to decide without opening the subline: kind, line id and
    name, requester, a human detail line, created-at, and the approve and
    decline endpoints. Restart requests are host-wide and live in memory.
    """
    items: list[dict] = []
    for row in db._exec(
            "SELECT conv_id, id, requester, path, paths, human_only, decider_name, created_at "
            "FROM conversation_write_grant_requests").fetchall():
        paths = json.loads(row["paths"] or "[]") or [row["path"]]
        items.append({
            "kind": "write-set", "conv_id": row["conv_id"], "request_id": row["id"],
            "requester": row["requester"],
            "detail": f"write-set scope for `{', '.join(paths)}`",
            "created_at": row["created_at"],
            "human_only": bool(row["human_only"]),
            "decider": row["decider_name"] or None,
            "approve": f"/api/conversations/{row['conv_id']}"
                       f"/write-set/request/{row['id']}/approve",
            "decline": f"/api/conversations/{row['conv_id']}"
                       f"/write-set/request/{row['id']}",
            "deny": f"/api/conversations/{row['conv_id']}"
                    f"/write-set/request/{row['id']}/deny",
        })
    for row in db._exec(
            "SELECT conv_id, id, attachment_id, requester, requested_limit, reason, "
            "created_at FROM memory_limit_requests WHERE expired_at IS NULL").fetchall():
        att = db.get_attachment(row["attachment_id"]) if row["attachment_id"] else None
        target = f"@{att['name']}" if att else row["attachment_id"]
        items.append({
            "kind": "memory", "conv_id": row["conv_id"], "request_id": row["id"],
            "requester": row["requester"],
            "detail": f"{row['requested_limit']} memory cap for {target}: {row['reason']}",
            "created_at": row["created_at"],
            "approve": f"/api/memory-requests/{row['id']}/approve",
            "decline": f"/api/memory-requests/{row['id']}",
        })
    items += _cron_rows(db)
    request = getattr(runtime, "restart_request", None) if runtime is not None else None
    if request is not None:
        items.append({
            "kind": "restart", "conv_id": request.conversation_id,
            "request_id": request.id, "requester": request.requester,
            "detail": f"restart partyline: {request.reason}",
            "created_at": request.created_at,
            "approve": f"/api/restart-request/{request.id}/approve",
            "decline": f"/api/restart-request/{request.id}",
        })
    subtree = set(subtree_conversation_ids(db, conv_id))
    found = []
    for item in sorted(items, key=lambda entry: entry["created_at"]):
        if item["conv_id"] not in subtree:
            continue
        conv = db.get_conversation(item["conv_id"])
        item["line"] = conv["name"] if conv else item["conv_id"]
        found.append(item)
    return found


async def broadcast_approval_change(runtime, conv_id: str) -> None:
    """Invalidate the pending-approval list on the origin and every ancestor."""
    for line_id in (conv_id, *ancestors(runtime.db, conv_id)):
        await runtime.broadcast(line_id, ApprovalsChangedEvent())


def register_approval_routes(app, runtime) -> None:
    @app.get("/api/conversations/{conv_id}/approvals")
    async def approvals(request: Request, conv_id: str):
        # Deciding is a person's act; a process reads its own line's banner
        # through the existing per-kind routes instead.
        if not is_human(request_principal(request)):
            raise HTTPException(403, "approvals are decided by people")
        rows = pending_approval_rows(runtime.db, conv_id, runtime=runtime)
        return {"approvals": rows}


def pending_approvals(db, conv_id: str, *, runtime=None) -> list[tuple[str, str]]:
    """(line name, kind) for every approval still pending in conv_id's subtree.

    Oldest first. Write-set and memory requests are rows; the restart request
    is a host-wide runtime singleton, counted when the caller can see one and
    its line lies in the subtree. A decided request's row is gone, so the
    count falls as approvals and denials land. A minimal db without these
    queries counts nothing, as ``handoff_rider`` does.
    """
    try:
        rows: list[tuple[float, str, str]] = []
        for row in db._exec(
                "SELECT conv_id, created_at FROM conversation_write_grant_requests").fetchall():
            rows.append((row["created_at"], row["conv_id"], "write-set"))
        for row in db._exec(
                "SELECT conv_id, created_at FROM memory_limit_requests "
                "WHERE expired_at IS NULL").fetchall():
            rows.append((row["created_at"], row["conv_id"], "memory"))
        for row in db._exec("SELECT parent_conv_id, created_at FROM cron_approvals").fetchall():
            rows.append((row["created_at"], row["parent_conv_id"], "cron"))
        request = getattr(runtime, "restart_request", None) if runtime is not None else None
        if request is not None:
            rows.append((request.created_at, request.conversation_id, "restart"))
        subtree = set(subtree_conversation_ids(db, conv_id))
        found: list[tuple[str, str]] = []
        for _created, line_id, kind in sorted(rows):
            if line_id not in subtree:
                continue
            conv = db.get_conversation(line_id)
            found.append((conv["name"] if conv else line_id, kind))
        return found
    except AttributeError:
        return []
