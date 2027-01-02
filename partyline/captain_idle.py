"""Event-driven warning when a captain ends a turn with stranded work."""

import asyncio
import json
import logging

from . import features
from .approval_bubble import pending_approval_rows
from .captain_cleanup import MAX_LISTED, cleanup_items, listing as cleanup_listing
from .cron_scope import without_cron
from .hierarchy import ancestors, descendants, lead_attachment
from .lease_lifecycle import holds_any_lease
from .mention_relay import LIVE, post_private
from .orchestrator_wait import live as wait_live


logger = logging.getLogger(__name__)


CLEANUP_KEY = 'cleanup:'


def _items(runtime, captain, lines):
    db = runtime.db
    items = []
    for line in lines:
        conv = db.get_conversation(line)
        name = (conv or {}).get('name') or line
        row = db._exec('SELECT status,merged FROM task_reviews WHERE conv_id=?', (line,)).fetchone()
        if row and not (row['status'] == 'done' or (row['status'] == 'approved' and row['merged'])):
            items.append((f'task:{line}:{row["status"]}:{row["merged"]}',
                          f'task «{name}» ({row["status"]})'))
        for report in db._exec('SELECT id,revision,child_conv_id FROM line_reports WHERE '
                               'parent_conv_id=? AND notify=1 AND acknowledged_at IS NULL',
                               (line,)).fetchall():
            # A retired line's report is history: nobody can act on it any more.
            if report['child_conv_id'] in lines:
                items.append((f'report:{report["id"]}:{report["revision"]}',
                              f'pending report #{report["id"]} on «{name}»'))
    for approval in pending_approval_rows(db, captain['conv_id'], runtime=runtime):
        # A person's decision is its own wake, and the banner already asks for it.
        if approval['kind'] == 'restart' or approval.get('human_only'):
            continue
        items.append((f'approval:{approval["kind"]}:{approval["request_id"]}:{approval["detail"]}',
                      f'{approval["kind"]} approval on «{approval["line"]}»: {approval["detail"]}'))
    return sorted(items)


def _listing(items):
    labels = [label.replace('@', '＠') for _, label in items]
    more = len(labels) - MAX_LISTED
    return '; '.join(labels[:MAX_LISTED]) + (f'; and {more} more' if more > 0 else '')


def _busy(runtime, presence, captain, lines):
    db = runtime.db
    returns = presence.returns
    if captain['id'] in returns.pending:
        for ident in returns.requesters.get(captain['id'], {}):
            target = db.get_attachment(ident)
            adapter = runtime.live.get(ident)
            if (target and adapter and runtime.activation_matches(adapter, target)
                    and target['id'] != captain['id'] and target.get('is_lead')
                    and target['status'] in LIVE and target['conv_id'] in lines):
                return True
    if holds_any_lease(db, captain['id']):
        return True  # the captain's own granted lease is long work too
    for line in lines:
        if line in presence.goal_stall.pending:
            return True
        for att in db.list_attachments(line):
            if att['id'] == captain['id']:
                continue
            if att['id'] in getattr(runtime, 'reattaching', set()):
                return True
            if att['status'] in LIVE and (presence.is_working(att['id']) or
                                         presence.queue.held_count(att['id']) or
                                         att['id'] in presence.returns.pending or
                                         holds_any_lease(db, att['id'])):
                return True
        row = db._exec('SELECT wait_until FROM task_reviews WHERE conv_id=?', (line,)).fetchone()
        if row and wait_live(dict(row)):
            return True
    if features.enabled('heartbeat'):
        heartbeat = db._exec('SELECT * FROM lead_heartbeat WHERE enabled=1').fetchone()
        if heartbeat and heartbeat['conv_id'] in lines:
            from .heartbeat_scheduler import deliverable_owner
            if deliverable_owner(runtime, heartbeat):
                if heartbeat['pending_message_id'] or not heartbeat['quiet_if_unchanged']:
                    return True
                from . import heartbeat_snapshot
                snapshot = heartbeat_snapshot.build(db, heartbeat['conv_id'], heartbeat['since_id'],
                                                    heartbeat['attachment_id'])
                if heartbeat_snapshot.is_actionable(snapshot):
                    return True
    return False


async def _remind_cleanup(runtime, captain, cleanup):
    """A quiet private reminder: finished processes are housekeeping, not an alarm."""
    parts = []
    if workers := cleanup_listing(cleanup, 'detach:'):
        parts.append(f'finished workers still attached: {workers}. Detach them with '
                     'captain(op="detach_worker", args={conv_id, attachment_id})')
    if lines := cleanup_listing(cleanup, 'retire:'):
        parts.append(f'finished lines still open: {lines}. Retire them with '
                     'captain(op="retire_child", args={conv_id}) after retirement_preview')
    await post_private(runtime, captain['conv_id'], 'system', 'system',
                       f'↩ @{captain["name"]} Cleanup: {"; ".join(parts)}.',
                       audience=captain['id'], private=True)


async def check(runtime, presence, captain):
    """Check once at the receipt, without scheduling another check."""
    if not captain or not captain.get('is_lead') or presence is None:
        return
    if getattr(runtime, 'stopping', False):
        return  # a shutdown stops every worker first; that is not stranded work
    db = runtime.db
    if not hasattr(db, '_exec'):
        return
    lead = lead_attachment(db, captain['conv_id'])
    if not lead or lead['id'] != captain['id']:
        return
    # Retired lines hold no open work and no live process; a long-lived root has hundreds.
    lines = [captain['conv_id'], *without_cron(db, descendants(
        db, captain['conv_id'], include_archived=False))]
    items = _items(runtime, captain, lines)
    row = db._exec('SELECT items FROM captain_idle_verdicts WHERE attachment_id=?',
                   (captain['id'],)).fetchone()
    previous = row['items'] if row else None
    # The captain's own turn is the answer to the alert, not progress: it suppresses without
    # resetting the verdict, or every answer would make the same alert fire again.
    own = bool(presence.is_working(captain['id']) or presence.queue.held_count(captain['id']))
    others = _busy(runtime, presence, captain, lines)
    # With no open work and nothing running, finished processes and lines are the only thing
    # left to say; the verdict key is distinct, so the two never suppress each other.
    cleanup = [] if items or others else cleanup_items(db, captain['conv_id'], runtime=runtime,
                                                       presence=presence)
    if items:
        key = json.dumps([key for key, _ in items], ensure_ascii=False)
    else:
        key = CLEANUP_KEY + json.dumps([key for key, _ in cleanup], ensure_ascii=False)
    if previous != key or others:
        db._exec('DELETE FROM captain_idle_verdicts WHERE attachment_id=?', (captain['id'],))
    if not (items or cleanup) or own or others or previous == key:
        return
    db._exec('INSERT OR REPLACE INTO captain_idle_verdicts(attachment_id,items) VALUES(?,?)',
             (captain['id'], key))
    if not items:
        try:
            await _remind_cleanup(runtime, captain, cleanup)
        except Exception:
            db._exec('DELETE FROM captain_idle_verdicts WHERE attachment_id=?', (captain['id'],))
            raise
        return
    summary = f'Open work: {_listing(items)}. Nothing is running or scheduled to wake anyone.'
    try:
        await runtime.post_message(captain['conv_id'], 'system', 'system', f'⚠ {summary}')
        await post_private(runtime, captain['conv_id'], 'system', 'system',
                           f'↩ @{captain["name"]} {summary} Use captain(op="restart_implementer", '
                           'args={conv_id}), reopen_task or resume_work; or tell the person what you are '
                           'blocked on.',
                           audience=captain['id'], private=True)
    except Exception:
        db._exec('DELETE FROM captain_idle_verdicts WHERE attachment_id=?', (captain['id'],))
        raise


def activity(runtime, conv_id, actor_id):
    """A worker starting again makes a later identical idle verdict new."""
    db = getattr(runtime, 'db', None)
    if db is None or not hasattr(db, '_exec') or not actor_id:
        return
    try:
        rows = db._exec('SELECT attachment_id FROM captain_idle_verdicts').fetchall()
        if not rows:
            return
        lines = {conv_id, *ancestors(db, conv_id)}
        for row in rows:
            ident = row['attachment_id']
            captain = db.get_attachment(ident)
            if ident != actor_id and captain and captain['conv_id'] in lines:
                db._exec('DELETE FROM captain_idle_verdicts WHERE attachment_id=?', (ident,))
    except Exception:
        logger.exception('Could not reset captain idle verdict on activity')


async def safe_check(runtime, presence, captain):
    """An alert failure must not interrupt turn returns or queued delivery."""
    try:
        await check(runtime, presence, captain)
    except Exception:
        logger.exception('Could not check captain idle state')


class Deferred:
    """One check per turn receipt, queued behind the turn's closing message.

    The receipt beats the transcript tail, so a check run at the receipt posted its
    alert above the message that ended the turn. It waits out the return path's grace
    instead; a delivery to the captain, or its next receipt, replaces it.
    """

    def __init__(self, returns):
        self.returns, self.tasks, self.workers = returns, {}, {}

    def schedule(self, captain):
        if not captain or not captain.get('is_lead'):
            return
        self.cancel(captain['id'])
        self.tasks[captain['id']] = asyncio.create_task(self._check(captain['id']))

    def schedule_ancestors(self, finisher):
        if not finisher or finisher.get('is_lead'):
            return
        ident = finisher['id']
        if task := self.workers.pop(ident, None):
            task.cancel()
        self.workers[ident] = asyncio.create_task(self._ancestors(ident))

    async def _ancestors(self, ident):
        from .goal_stall import wait_until_quiet

        returns = self.returns
        await returns.sleep(returns.grace)
        ended = returns.ended_at.get(ident, returns.clock())
        quiet = await wait_until_quiet(returns.runtime, returns.presence, ident, ended,
                                       returns.clock, returns.sleep)
        self.workers.pop(ident, None)
        finisher = returns._row(ident)
        if quiet and finisher:
            db = returns.runtime.db
            for line in ancestors(db, finisher['conv_id']):
                captain = lead_attachment(db, line)
                if captain and captain['status'] in LIVE:
                    await safe_check(returns.runtime, returns.presence, captain)

    def cancel(self, att_id):
        if task := self.workers.pop(att_id, None):
            task.cancel()
        if task := self.tasks.pop(att_id, None):
            task.cancel()

    async def _check(self, att_id):
        returns = self.returns
        # no-poll (b): one deadline per receipt; nothing re-checks after it
        await returns.sleep(returns.grace)
        if self.tasks.get(att_id) is asyncio.current_task():
            self.tasks.pop(att_id)
        await safe_check(returns.runtime, returns.presence, returns._row(att_id))

    async def drain(self):
        """Wait out every queued check — for tests and shutdown."""
        for task in [*self.tasks.values(), *self.workers.values()]:
            await asyncio.gather(task, return_exceptions=True)

