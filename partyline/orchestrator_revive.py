"""Bring a task's dead reviewer back; reused by re-entry, the manual action and exit recovery.

Recovery is event driven: a reviewer that exits while its task is in review is
restarted once, and a second failure reports to the root instead of looping.
There is no polling, timer or watchdog.
"""

import asyncio
import logging
import time
from contextlib import contextmanager

from fastapi import HTTPException

from . import reports
from .orchestrator_actions import verdict_hint
from .review_test_guidance import SCOPED_REVIEW_TESTS
from .orchestrator_notices import compact_wake, handed_to, tell
from .orchestrator_staff import ensure_reviewer, restart
from .reattach_queue import is_queued, queued_detail
from .orchestrator_store import attachment_task, require_root, task

logger = logging.getLogger(__name__)
LIVE_STATUSES = ('starting', 'running')
IMPLEMENTER_STALL_SECONDS = 15 * 60
_pending: set = set()


def task_lock(runtime, conv_id):
    locks = getattr(runtime, 'task_review_locks', None)
    if locks is None:
        runtime.task_review_locks = locks = {}
    return locks.setdefault(conv_id, asyncio.Lock())


def staffed_by_preset(row):
    return bool(row) and row['policy'] not in ('none', 'captain')


@contextmanager
def ordered_detach(runtime, att_id):
    """Suppress undelivered-worker alerts for Partyline's own detach transaction."""
    marks = getattr(runtime, 'ordered_task_detaches', None)
    if marks is None:
        runtime.ordered_task_detaches = marks = set()
    marks.add(att_id)
    try:
        yield
    finally:
        marks.discard(att_id)


def reviewer_is_live(db, row):
    att = db.get_attachment(row['reviewer_id']) if row['reviewer_id'] else None
    return bool(att) and att['status'] in LIVE_STATUSES


async def brief_reviewer(runtime, row, reviewer):
    repos = row.get('repositories') or []
    if len(repos) > 1:
        listing = ''.join(f"\n- {item['repository']}: {item['sha']} in {item['path']}" for item in repos)
        where = (f"Review round {row['round']} covers these repositories at exact SHAs "
                 f"(your working folder is the first checkout):{listing}\n")
    else:
        where = (f"Review round {row['round']} at exact SHA {row['sha']} in "
                 f"{row['review_worktree']}. ")
    note = (f" Your session may be new; round {row['round']} follows changes requested earlier; "
            f"previous round findings: {row['previous_findings']}"
            if row['round'] > 1 and row['previous_findings'] else '')
    commands = ''.join(
        f"\n- {item['path']}/{entry['subpath']}: {entry['command'] or '(no test command set)'}"
        for item in repos for entry in item.get('test_commands', []))
    guidance = (f"\nReview environment test commands:{commands}\n" if commands else '')
    guidance += SCOPED_REVIEW_TESTS
    await tell(runtime, reviewer['id'],
               where + guidance + f"{row['what']} — {row['location']}. "
               'Call review_verdict(approve|changes, findings, sha=SHA); for multiple repositories, '
               'pass repositories with every repository and SHA. '
               + verdict_hint(row['conv_id'], row['sha'], many=len(repos) > 1) +
               'Never push or implement. '
               'Your approval is acceptance; the root captain merges.' + note,
               source=(row['implementer_id'], row['conv_id']))


async def revive_reviewer(runtime, row):
    """Restart the reviewer of an in-review task and resend its round brief."""
    reviewer = await ensure_reviewer(runtime, row)
    await brief_reviewer(runtime, row, reviewer)
    return reviewer


async def restart_reviewer(runtime, actor, conv_id):
    """The person or root-captain action; replaces attaching to a task line."""
    db = runtime.db
    row = task(db, conv_id)
    if row is None:
        raise HTTPException(404, 'task not found')
    require_root(db, actor, row['root_id'])
    async with task_lock(runtime, conv_id):
        row = task(db, conv_id)
        if row['status'] != 'in_review' or not staffed_by_preset(row):
            raise HTTPException(409, 'only a task in review with a reviewer preset has a reviewer to restart')
        if reviewer_is_live(db, row):
            raise HTTPException(409, 'the reviewer is already running')
        if is_queued(runtime, row['reviewer_id']):
            raise HTTPException(409, queued_detail('reviewer'))
        db._exec('UPDATE task_reviews SET reviewer_restarts=0 WHERE conv_id=?', (conv_id,))
        await revive_reviewer(runtime, row)
    return task(db, conv_id)


async def restart_implementer(runtime, actor, conv_id):
    """The person or root-captain action: relaunch a detached implementer, resuming its session."""
    db = runtime.db
    row = task(db, conv_id)
    if row is None:
        raise HTTPException(404, 'task not found')
    require_root(db, actor, row['root_id'])
    async with task_lock(runtime, conv_id):
        row = task(db, conv_id)
        if row['status'] not in ('implementing', 'idle', 'blocked'):
            raise HTTPException(
                409, 'only an implementing, idle or blocked task has an implementer to restart')
        from .preset_roles import require_named_role
        require_named_role(db, row['implementer_preset'], 'implementer')
        att = db.get_attachment(row['implementer_id']) if row['implementer_id'] else None
        if att is None:
            return await _recover_reservation(runtime, actor, row)
        if is_queued(runtime, att['id']):
            raise HTTPException(409, queued_detail('implementer'))
        if att['status'] in LIVE_STATUSES:
            live = runtime.live.get(att['id'])
            progress = getattr(live, 'last_transcript_progress', None)
            age = None
            if (att['adapter'] == 'opencode-v2' and progress is not None
                    and live.att.get('runtime_owner') == att.get('runtime_owner')):
                age = max(0, time.monotonic() - progress)
            if age is None or age < IMPLEMENTER_STALL_SECONDS:
                detail = 'the implementer is already running'
                if age is not None:
                    detail += f'; active {age:.0f}s ago; message_task it'
                raise HTTPException(409, detail)
            from .line_process_routes import detach_attachment
            await detach_attachment(runtime, att['id'], survivors=False)
            att = db.get_attachment(att['id'])
        await restart(runtime, att, 'implementer', row['implementer_preset'])
    await tell(runtime, att['id'],
               f"resumed by {actor.name}; continue the task: {row['what']} — {row['location']}",
               source=(actor.attachment_id, actor.conv_id) if actor.attachment_id else None)
    if actor.attachment_id:
        handed_to(runtime, actor.attachment_id, att['id'])
    return task(db, conv_id)


async def _recover_reservation(runtime, actor, row):
    """Finish initial placement or staffing for this exact reservation, even below the depth cap."""
    from .orchestrator_service import finish_creation
    from .orchestrator_suite import suite_goal

    db, conv_id = runtime.db, row['conv_id']
    async with task_lock(runtime, f"create:{row['root_id']}"):
        # A concurrent create_task retry may have finished while we waited.
        row = task(db, conv_id)
        conv = db.get_conversation(conv_id)
        if (not row or not conv or conv['archived_at'] or row['status'] not in ('implementing', 'idle')
                or 'starts' not in row['workspace_plan'] or not row['implementer_id']
                or db.get_attachment(row['implementer_id'])):
            raise HTTPException(409, 'no pending implementer reservation to recover')
        require_root(db, actor, row['root_id'])
        goal = row['goal']
        if row['mode'] == 'suite':
            goal = goal.removesuffix(suite_goal('', row))
        result = await finish_creation(runtime, actor, row, goal, retry=True)
        if result['creation_error']:
            raise HTTPException(409, result['creation_error'])
        if actor.attachment_id:
            handed_to(runtime, actor.attachment_id, row['implementer_id'])
        return result


async def reviewer_exited(runtime, att_id):
    """Exit event: retry once, then report. Never loops."""
    db = runtime.db
    row = attachment_task(db, att_id)
    if (not row or row['reviewer_id'] != att_id or row['status'] != 'in_review'
            or not staffed_by_preset(row)):
        return
    async with task_lock(runtime, row['conv_id']):
        row = task(db, row['conv_id'])
        att = db.get_attachment(att_id)
        if (row['status'] != 'in_review' or att is None or att['status'] != 'exited'
                or row['reviewer_restarts'] >= 2):
            return
        failure = None
        if row['reviewer_restarts'] == 0:
            db._exec('UPDATE task_reviews SET reviewer_restarts=1 WHERE conv_id=?', (row['conv_id'],))
            try:
                await revive_reviewer(runtime, row)
                return
            except (HTTPException, ValueError) as exc:
                failure = getattr(exc, 'detail', str(exc))
        db._exec('UPDATE task_reviews SET reviewer_restarts=2 WHERE conv_id=?', (row['conv_id'],))
        text = (f"Task {row['conv_id']}: the reviewer stopped again during round {row['round']}"
                + (f" ({failure})" if failure else '')
                + '; restart it from the task line header or with captain(op="restart_reviewer").')
        record, _wake = reports.add(db, row['root_id'], row['conv_id'], 'task server', text, notify=True)
        from .mention_relay import live_manager
        captain = live_manager(runtime, row['root_id'])
        if captain is not None:
            await tell(runtime, captain['id'], compact_wake(db, row, record))


def on_status(runtime, att_id, value):
    """Called from the status callback; schedules recovery without blocking the exit path."""
    db = getattr(runtime, 'db', None)
    if value not in ('exited', 'detached') or getattr(runtime, 'stopping', False):
        return  # a shutdown's exits are reattached by the restart plan, not retried here
    if not hasattr(db, '_exec') or not attachment_task(db, att_id):
        return
    ordered = att_id in getattr(runtime, 'ordered_task_detaches', set())
    job = asyncio.get_running_loop().create_task(_guarded(runtime, att_id, value, ordered))
    _pending.add(job)
    job.add_done_callback(_pending.discard)


async def _guarded(runtime, att_id, value, ordered=False):
    try:
        row = attachment_task(runtime.db, att_id)
        retrying_reviewer = bool(row and value == 'exited' and row['reviewer_id'] == att_id)
        if not ordered and not retrying_reviewer:
            from .orchestrator_notices import worker_lost
            await worker_lost(runtime, att_id, value)
        if value == 'exited':
            await reviewer_exited(runtime, att_id)
    except Exception:
        logger.exception('task worker recovery failed for %s', att_id)
