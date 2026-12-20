"""Structured task lifecycle; task policy is chosen only by the root captain."""

import asyncio
import json
import logging
import time
import uuid

from fastapi import HTTPException

from .child_create import create_child
from .contracts import ConversationsChangedEvent
from .hierarchy_contracts import TaskChildIn
from .task_workspaces import WorkspaceUnavailable, anchor
from . import task_write_set
from .review_worktrees import ReviewError
from .review_install_sandbox import DependencyError
from .task_review_checkout import move_task_review_worktrees
from .orchestrator_notices import handed_to, report, spawn_refused, tell
from .orchestrator_sha_check import flag
from .orchestrator_revive import (
    brief_reviewer, ordered_detach, reviewer_is_live, revive_reviewer, staffed_by_preset, task_lock)
from .orchestrator_repin import pairs, repin, review_entries, verdict_matches
from .orchestrator_handles import pick_tag
from .orchestrator_suite import resolve_repositories, save_repositories, suite_brief, suite_goal
from .suite_workspaces import ready
from .memory_live_raise import check_task_memory
from .orchestrator_staff import ensure_reviewer, restart, spawn
from .orchestrator_store import (
    EXPRESS_BRIEF, EXPRESS_NO_REVIEW, VERIFICATION_ORDER, enforce_review_floor,
    require_override, require_root, require_task, task, validate_policy)

logger = logging.getLogger(__name__)

async def create_task(runtime, actor, root_id, body):
    # Serialize retries through placement, staffing and the response snapshot.
    async with task_lock(runtime, f'create:{root_id}'):
        return await _create_task(runtime, actor, root_id, body)

async def _create_task(runtime, actor, root_id, body):
    db = runtime.db
    root = require_root(db, actor, root_id, creating=True)
    from .preset_roles import require_named_role
    from .preset_overrides import rewrite, record_task_overrides
    selected = require_named_role(db, body.implementer, 'implementer')
    rewrite(selected['adapter'], selected['command'], body.model, body.effort)
    check_task_memory(db, actor, body.memory_limit)
    suite = resolve_repositories(db, root_id, body) if body.mode == 'suite' else None
    if body.mode in ('express', 'suite'):
        if body.review not in (None, 'none'):
            raise HTTPException(422, f"a {body.mode} task has no review: omit review or pass 'none'")
        policy = 'none'
    else:
        policy = validate_policy(db, body.review or root['default_review_policy'])
    scope = body.verification_scope or root['default_verification_scope']
    new_tests = root['require_new_tests'] if body.require_new_tests is None else body.require_new_tests
    if body.mode == 'full' and VERIFICATION_ORDER[scope] < VERIFICATION_ORDER[root['min_verification_scope']]:
        raise HTTPException(403, 'verification scope is below the person-set minimum')
    if body.mode == 'full':
        enforce_review_floor(policy, root['min_review_policy'])
    if body.review_model is not None or body.review_effort is not None:
        if policy in ('none', 'captain'):
            raise HTTPException(422, 'review overrides require a reviewer preset')
        reviewer = require_named_role(db, policy, 'reviewer')
        rewrite(reviewer['adapter'], reviewer['command'], body.review_model, body.review_effort)
    granted = task_write_set.check(db, actor, root_id, body.write_set) if body.write_set else []
    existing_line = db._exec(
        'SELECT id FROM conversations WHERE parent_id=? AND name=? AND archived_at IS NULL',
        (root_id, body.name.strip())).fetchone()
    pending = task(db, existing_line['id']) if existing_line else None
    if existing_line:
        expected_goal = suite_goal(body.goal, pending) if suite and pending else body.goal.strip()
        if (not pending or pending['goal'] not in (body.goal.strip(), expected_goal)
                or pending['implementer_preset'] != body.implementer or pending['policy'] != policy
                or pending['mode'] != body.mode
                or pending['workspace_plan'].get('base', 'head') != body.base
                or pending['workspace_plan'].get('bases', {}) != (body.bases or {})
                or pending.get('verification_scope') != scope
                or bool(pending.get('require_new_tests')) != bool(new_tests)
                or any(pending.get(k) != getattr(body, k) for k in
                       ('model', 'effort', 'review_model', 'review_effort'))
                or (suite and [{key: item[key] for key in ('repository', 'batch')}
                               for item in pending['suite_repositories']] != suite)):
            raise HTTPException(409, f"line {existing_line['id']} already uses this task name; "
                                'inspect it or choose a different name for new work')
        att = db.get_attachment(pending['implementer_id'])
        if (pending['status'] not in ('implementing', 'idle') or
                (att and (att['status'] != 'exited' or att['cli_session']))) and (
                    not suite or ready(pending)):
            return task(db, pending['conv_id'], visibility=True)
    creation_error = None
    if not pending:
        base = 'checkout' if body.base == 'head' else body.base
        conv_id, ident = None, str(uuid.uuid4())
        def reserve(conv, plan):
            nonlocal conv_id
            conv_id = conv['id']
            db._exec(
                'INSERT INTO task_reviews(conv_id,root_id,implementer_id,implementer_preset,policy,tag,'
                'created_at,mode,model,effort,review_model,review_effort,verification_scope,'
                'require_new_tests,workspace_plan) '
                'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (conv_id, root_id, ident, body.implementer, policy, pick_tag(db, conv_id), time.time(),
                 body.mode, body.model, body.effort, body.review_model, body.review_effort, scope, new_tests,
                 json.dumps(dict(base=body.base, bases=body.bases or {}, starts=plan.starts,
                                 stale=plan.stale, notices=plan.notices, plain=plan.plain))))
            record_task_overrides(db, conv_id, actor, body, policy)
            if suite:
                save_repositories(db, conv_id, suite)
        try:
            await create_child(runtime, actor, root_id,
                               TaskChildIn(name=body.name, goal=body.goal, base=base, bases=body.bases),
                               workspace=True, reserve=reserve)
        except (HTTPException, ValueError, OSError) as exc:
            if conv_id is None:
                raise  # placement never completed; no task was reserved
            creation_error = str(getattr(exc, 'detail', exc))
            logger.exception('task creation announcement failed for %s', conv_id)
            if isinstance(exc, WorkspaceUnavailable):
                return dict(task(db, conv_id, visibility=True), creation_error=creation_error)
        pending = task(db, conv_id)
    return await finish_creation(
        runtime, actor, pending, body.goal, retry=bool(existing_line), granted=granted,
        memory_limit=body.memory_limit, creation_error=creation_error)

async def finish_creation(runtime, actor, row, goal, *, retry, granted=(), memory_limit=None,
                          creation_error=None):
    """Finish placement and staffing under the creation lock without allocating a line."""
    db, conv_id, ident = runtime.db, row['conv_id'], row['implementer_id']
    suite = row['suite_repositories']
    repaired = False
    if retry or suite:
        from .task_placement import ensure_creation, replay_notices, run_placement
        try:
            repaired = await run_placement(ensure_creation, db, row, suite)
            if retry and not db.get_attachment(ident):
                await replay_notices(runtime, actor, row, goal.strip())
        except WorkspaceUnavailable as exc:
            return dict(task(db, conv_id, visibility=True), creation_error=str(exc))
        if suite:
            from .goal import set_goal
            set_goal(db, conv_id, suite_goal(goal, task(db, conv_id)))
    if granted:
        await task_write_set.grant(runtime, actor, conv_id, granted)
    try:
        existing = db.get_attachment(ident)
        if existing:
            if repaired and existing['status'] in ('starting', 'running'):
                from .line_process_routes import detach_attachment
                with ordered_detach(runtime, ident):
                    await detach_attachment(runtime, ident, survivors=False)
                existing = db.get_attachment(ident)
            if memory_limit and existing['status'] == 'exited':
                db._exec('UPDATE attachments SET memory_limit=? WHERE id=?', (memory_limit, ident))
                existing = db.get_attachment(ident)
            await restart(runtime, existing, 'implementer', row['implementer_preset'])
        else:
            tag = row['tag']
            await spawn(runtime, conv_id, row['implementer_preset'], ident,
                        handle=f'impl-{tag}' if tag else None, memory_limit=memory_limit,
                        model=row['model'], effort=row['effort'])
    except (HTTPException, ValueError, OSError) as exc:
        creation_error = str(getattr(exc, 'detail', exc))
        # Keep the reservation available for another attempt.
        try:
            await spawn_refused(runtime, task(db, conv_id), creation_error, implementer=True)
        except (HTTPException, ValueError, OSError):
            logger.exception('task creation refusal notice failed for %s', conv_id)
    else:
        try:
            await tell(runtime, ident, f'Implement this task: {goal}. ' + (
                suite_brief(task(db, conv_id)) if row['mode'] == 'suite' else
                EXPRESS_BRIEF if row['mode'] == 'express' else
                "Commit on this line's branch (in each repository folder you change); never push. "
                'Call request_review(sha, what, where) when ready. The server owns review staffing.'))
            await runtime.broadcast_all(ConversationsChangedEvent())
        except (HTTPException, ValueError, OSError) as exc:
            creation_error = str(getattr(exc, 'detail', exc))
            logger.exception('task creation delivery failed for %s', conv_id)
    return dict(task(db, conv_id, visibility=True), creation_error=creation_error)


async def request_review(runtime, actor, conv_id, body):
    db = runtime.db
    row = require_task(db, actor, conv_id)
    if row['mode'] in ('express', 'suite'):
        raise HTTPException(409, EXPRESS_NO_REVIEW if row['mode'] == 'express' else
                            'suite run: no review — report results with deliver(what, where)')
    # A task lock spans worktree creation, admission and notification: duplicate
    # calls cannot spawn two reviewers or produce two terminal reports.
    async with task_lock(runtime, conv_id):
        row = require_task(db, actor, conv_id)
        if row['status'] not in ('approved', 'done'):
            validate_policy(db, row['policy'])
        if row['status'] in ('approved', 'done'):
            await report(runtime, row)
            return task(db, conv_id, visibility=True)
        if row['status'] == 'in_review':
            entries = await asyncio.to_thread(review_entries, db, conv_id, row, body)
            if await repin(runtime, row, body, entries):
                return task(db, conv_id, visibility=True)
            # Asking again revives a reviewer that died after admission.
            if staffed_by_preset(row) and not reviewer_is_live(db, row):
                db._exec('UPDATE task_reviews SET reviewer_restarts=0 WHERE conv_id=?', (conv_id,))
                try:
                    await revive_reviewer(runtime, row)
                except (HTTPException, ValueError) as exc:
                    await spawn_refused(runtime, row, getattr(exc, 'detail', str(exc)))
                    raise
            return task(db, conv_id, visibility=True)
        from .orchestrator_stall import resume
        await asyncio.to_thread(resume, db, conv_id)
        entries = await asyncio.to_thread(review_entries, db, conv_id, row, body)
        primary = (row['repositories'] or [{}])[0].get('repository')
        try:
            checkouts = await asyncio.to_thread(
                move_task_review_worktrees, db, conv_id, entries, primary)
        except ReviewError as exc:
            if isinstance(exc, DependencyError):
                from .orchestrator_notices import notify_root, tell
                await notify_root(runtime, row, exc.detail)
                if row.get("reviewer_id"):
                    await tell(runtime, row["reviewer_id"], exc.detail)
            raise HTTPException(exc.status_code, exc.detail) from exc
        await asyncio.to_thread(anchor, db, conv_id)
        db._exec(
            'UPDATE task_reviews SET sha=?,review_worktree=?,repositories=?,what=?,location=?, '
            "findings='',overridden_by=NULL,reviewer_env_gap=0, "
            'review_hold_sha=CASE WHEN ? THEN NULL ELSE review_hold_sha END, '
            'round=CASE WHEN round=0 THEN 1 ELSE round END,reviewer_restarts=0 '
            'WHERE conv_id=?',
            (checkouts[0]['sha'], checkouts[0]['path'], json.dumps(checkouts), body.what, body.where,
             bool(row.get('review_hold_sha') and pairs(checkouts) != pairs(row['repositories'])),
             conv_id))
        row = task(db, conv_id)
        if row['policy'] not in ('none', 'captain'):
            try:
                reviewer = await ensure_reviewer(runtime, row)
            except (HTTPException, ValueError) as exc:
                await spawn_refused(runtime, row, getattr(exc, 'detail', str(exc)))
                raise
        settled = row['policy'] == 'none'
        db._exec('UPDATE task_reviews SET status=?,settled_at=?,reopen_noticed=0 WHERE conv_id=?',
                 ('done' if settled else 'in_review', time.time() if settled else None, conv_id))
        row = task(db, conv_id)
        if row['policy'] not in ('none', 'captain'):
            await brief_reviewer(runtime, row, reviewer)
            handed_to(runtime, row['implementer_id'], reviewer['id'])
        await report(runtime, row)
        await runtime.broadcast_all(ConversationsChangedEvent())
        await flag(runtime, row, f"{body.what} {body.where}")
        return task(db, conv_id, visibility=True)
async def review_verdict(runtime, actor, conv_id, body):
    async with task_lock(runtime, conv_id):
        return await _review_verdict(runtime, actor, conv_id, body)
async def _review_verdict(runtime, actor, conv_id, body):
    db = runtime.db
    captain = None
    if body.override:
        row, captain = require_override(db, actor, conv_id)
    else:
        row = require_task(db, actor, conv_id, reviewer=True)
    if row['status'] == 'in_review' and not verdict_matches(row, body):
        raise HTTPException(409, f"stale or missing review SHA; review current SHA {row['sha']} "
                            'and name all current repository SHAs in the verdict')
    approved = body.verdict == 'approve'
    if approved and row.get('review_hold_sha'):
        raise HTTPException(409, f"review held: captain changes after {row['review_hold_sha'][:7]}; "
                            'hold approval until the implementer re-delivers or the captain releases it')
    changed = db._exec(
        'UPDATE task_reviews SET status=?,findings=?,previous_findings=CASE WHEN ? THEN previous_findings '
        'ELSE ? END,round=round+?,reviewer_restarts=0,'
        "wait_reason='',wait_until=NULL,reviewer_env_gap=0,"
        'report_id=CASE WHEN ? THEN report_id ELSE NULL END,'
        "settled_at=?,reopen_noticed=0,overridden_by=? WHERE conv_id=? AND status='in_review'",
        ('approved' if approved else 'implementing', body.findings, approved, body.findings,
         int(not approved), approved, time.time() if approved else None,
         captain['name'] if captain else None, conv_id))
    if changed.rowcount != 1:
        raise HTTPException(409, 'there is no open review for this task')
    if not approved:
        db._exec('UPDATE task_reviews SET reviewer_nudged=0,reviewer_stall_report_id=NULL WHERE conv_id=?',
                 (conv_id,))
    row = task(db, conv_id)
    if captain:
        # The superseded reviewer hears it once, privately, from the override itself.
        await tell(runtime, row['reviewer_id'],
                   f"Captain @{captain['name']} overrode the review with a '{body.verdict}' "
                   f"verdict: {body.findings}")
    if approved:
        await report(runtime, row)
    else:
        await tell(runtime, row['implementer_id'],
                   f"Changes requested; round {row['round']}: {body.findings}. "
                   'Address these findings, then call request_review again.',
                   source=(actor.attachment_id, actor.conv_id))
        handed_to(runtime, actor.attachment_id, row['implementer_id'])
        await flag(runtime, row, body.findings)
    await runtime.broadcast_all(ConversationsChangedEvent())
    return task(db, conv_id)
