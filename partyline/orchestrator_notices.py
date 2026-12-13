"""Durable task reports, with deduplicated and retryable notification delivery."""

import asyncio
import re
import time

from . import reports
from .mention_relay import LIVE, live_manager, post_private
from .orchestrator_sha_check import WARNING, UNVERIFIED, clip, lead, sides, status, report_text
from .orchestrator_store import attachment_task, task

# One line the root captain reads whole: the report's own head, both ends of its
# text, and the lookups that expand it. Past this a wake costs more than the fetch.
WAKE_LIMIT = 650
_TASK = re.compile(r"^Task \S+[,:]\s*")


def _one_line(text: str) -> str:
    """Worker text flattened: a wake is one line, and the resume filters
    (``resolved_notices``) recognise only a one-line wake."""
    flat = re.sub(r"\s+", " ", re.sub(r"\s*\n\s*", "; ", text or "")).strip("; ")
    return re.sub(r"^(?:—[; ]*)+", "", flat)


def _summary_head(row) -> list[str]:
    """Compact header fields for a wake: state, optional hold, round (>0), exact SHA(s)."""
    state, mode = status(row), row.get("mode")
    items = [f"{mode} {state}" if mode in ("express", "suite") else state]
    if row.get("review_hold_sha") and row["status"] != "blocked" and mode not in ("express", "suite"):
        items.append(f"review held: captain changes after {row['review_hold_sha'][:7]}")
    if row.get("round"):
        items.append(f"round {row['round']}")
    repos = [item for item in (row.get("repositories") or []) if item.get("sha")]
    if len(repos) > 1:
        items.extend(f"{item['repository']} {item['sha']}" for item in repos)
    elif row.get("sha"):
        items.append(f"SHA {row['sha']}")
    return items


def compact_wake(db, row, record) -> str:
    """The line that wakes the root captain for ``record``: the report, squeezed, then its lookups.

    A bare pointer cost the captain a turn and a tool call before it could read
    a status, a SHA or a blocker. Nothing here is inferred from prose: a
    report's own head is recognised only by exact match with what
    ``report_text`` writes for the row, and whatever does not match is shown as
    stored. The ``needs attention: report <id>`` opening stays, because the
    resume filters key an acknowledged wake on it.
    """
    body = str(record.get("body") or "")
    name = _one_line((db.get_conversation(row["conv_id"]) or {}).get("name") or row["conv_id"])
    tag = f" {row['tag']}" if row.get("tag") else ""
    ident = f"«{clip(name, max(20, 76 - len(tag)))}»{tag}"
    opening = f"Task {row['conv_id']}: " + "; ".join(lead(row))
    shown = _summary_head(row)
    if body.startswith(opening):
        detail = body[len(opening):]
    else:
        detail = _TASK.sub("", body, count=1)
        if row.get("round"):
            detail = re.sub(rf"^round {row['round']}:\s*", "", detail, count=1)
    warned = WARNING.search(detail)
    if warned:
        shown.append("⚠ unverified SHAs: " + warned.group(0)[len(UNVERIFIED):])
        detail = detail.replace(warned.group(0), "", 1)
    head = f"needs attention: report {record['id']} — {ident}: " + "; ".join(shown)
    tail = f"; full report: {reports.report_lookup(record['id'], row['root_id'])}"
    room = WAKE_LIMIT - len(head) - len(tail) - 2
    if room < 24:  # the head alone overflowed (a long name, many repositories): it gives way too
        return clip(head, max(0, WAKE_LIMIT - len(tail))) + tail
    detail = _one_line(detail)
    return head + (f"; {sides(detail, room)}" if detail else "") + tail


async def tell(runtime, ident, text, source=None):
    att = runtime.db.get_attachment(ident)
    if att:
        return await post_private(
            runtime, att['conv_id'], 'system', 'system', f"@{att['name']} {text}",
            audience=ident, source=source)


async def report(runtime, row):
    db = runtime.db
    row = await asyncio.to_thread(task, db, row['conv_id'])
    if row['status'] == 'in_review' and row['reviewer_stall_report_id'] is not None:
        await retry_notify(runtime, row, row['reviewer_stall_report_id'])
    if row['status'] not in ('done', 'approved', 'blocked') and not (
            row['status'] == 'in_review' and row['policy'] == 'captain') and row['stall_stage'] != 3:
        return
    freed = []
    if row['status'] in ('done', 'approved'):
        from .lease_lifecycle import release_for_task
        freed = await release_for_task(runtime, row)  # settled work holds no lease
        if freed:
            await runtime.post_message(
                row['conv_id'], 'system', 'system',
                f"{row['status']}: released the leases held by this task's processes: "
                f"{', '.join(freed)}.")
    if row['report_id'] is None:
        text = await asyncio.to_thread(report_text, db, row)
        if freed:
            note = f"\nReleased leases held by the task's processes: {', '.join(freed)}."
            text = clip(text, reports.MAX_BODY - len(note)) + note
        # Another caller may have reported while the Git checks ran.
        current = task(db, row['conv_id'])
        if current is None:
            return
        if current != row:
            return await report(runtime, current)
        record, wake = reports.add(db, row['root_id'], row['conv_id'], 'task server', text, notify=True)
        db._exec('UPDATE task_reviews SET report_id=? WHERE conv_id=?', (record['id'], row['conv_id']))
    else:
        return await retry_notify(runtime, row, row['report_id'])
    await wake_root(runtime, row, record, wake)


async def retry_notify(runtime, row, report_id):
    """Retry delivery of an existing report, without updating it or waking twice."""
    db = runtime.db
    record = reports.get(db, report_id)
    if record['notified_at'] is not None or record['acknowledged_at'] is not None:
        return
    with db.lock:
        wake = reports._claim_wake(db.conn, record['id'], time.time())
        db.conn.commit()
    record = reports.get(db, record['id'])
    await wake_root(runtime, row, record, wake)


async def wake_root(runtime, row, record, wake):
    db = runtime.db
    if not wake:
        return
    claim = record['notifying_at']
    captain = live_manager(runtime, row['root_id'])
    try:
        if captain is None:
            reports.release_wake_claim(db, record['id'], claim)
            return
        await tell(runtime, captain['id'], compact_wake(db, row, record))
    except Exception:
        reports.release_wake_claim(db, record['id'], claim)
        raise
    reports.mark_notified(db, record['id'], claim)


async def notify_root(runtime, row, text):
    """One notified report that is not the task's terminal one, so it holds no report_id."""
    row = task(runtime.db, row['conv_id']) or row
    body = clip(f"Task {row['conv_id']}: {text}", reports.MAX_BODY)
    record, wake = reports.add(runtime.db, row['root_id'], row['conv_id'], 'task server',
                               body, notify=True)
    await wake_root(runtime, row, record, wake)


async def worker_lost(runtime, att_id, value):
    """Tell the parent captain when an undelivered task worker disappears."""
    db = runtime.db
    row = attachment_task(db, att_id)
    att = db.get_attachment(att_id)
    if not row or not att or att['status'] != value:
        return  # a stale activation cannot report over its live replacement
    implementer = row['implementer_id'] == att_id
    reviewer = row['reviewer_id'] == att_id and row['policy'] not in ('none', 'captain')
    if implementer and row['status'] not in ('implementing', 'idle'):
        return  # request_review, blocked or a terminal result was already delivered
    if not implementer and not (reviewer and row['status'] == 'in_review'):
        return
    role = 'implementer' if implementer else 'reviewer'
    line = db.get_conversation(row['conv_id']) or {}
    text = (f"task «{line.get('name') or row['conv_id']}» ({row['conv_id']}): {role} "
            f"@{att['name']} {value} before delivering; restart_{role} to resume.")
    captain = live_manager(runtime, row['root_id'])
    if captain:
        await tell(runtime, captain['id'], text)
    else:
        await runtime.post_message(row['root_id'], 'system', 'system', text)


async def spawn_refused(runtime, row, detail, *, implementer=False):
    role = 'implementer' if implementer else 'reviewer'
    retry = 'create_task with the same assignment' if implementer else 'request_review'
    text = f"{role} admission/spawn refused: {detail}. Retry {retry} after capacity is available."
    await tell(runtime, row['implementer_id'], text)
    from .hierarchy import lead_attachment
    captain = lead_attachment(runtime.db, row['root_id'])
    if captain:
        await tell(runtime, captain['id'], f"task {row['conv_id']}: {text}")
    else:
        await runtime.post_message(row['root_id'], 'system', 'system', text)


def peer(db, finisher):
    row = task(db, finisher['conv_id'])
    if not row or row['status'] in ('approved', 'done') or row['policy'] in ('none', 'captain'):
        return None
    ident = row['reviewer_id'] if finisher['id'] == row['implementer_id'] else row['implementer_id']
    other = db.get_attachment(ident) if ident else None
    return other if other and other['status'] in LIVE else None


def handed_to(runtime, source, target):
    returns = getattr(runtime, 'returns', None)
    if returns is not None:
        returns.handed_to(source, target)
