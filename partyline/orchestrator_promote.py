"""Promote a committed express prototype without creating another task line."""

import json
import time

from fastapi import HTTPException

from .contracts import ConversationsChangedEvent
from .orchestrator_contracts import PromoteIn, ReviewRequestIn
from .orchestrator_notices import report, tell
from .orchestrator_revive import task_lock
from .orchestrator_store import VERIFICATION_ORDER, require_task_or_root, task, validate_policy
from .task_workspaces import anchor, moved, workspaces


def _commits(db, row, body):
    spaces = workspaces(db, row['conv_id'])
    changed = {repo: sha for repo, sha in moved(db, row['conv_id'])}
    if body.repositories:
        selected = {item.repository: item.sha for item in body.repositories}
        if set(selected) - {space['repository'] for space in spaces}:
            raise HTTPException(400, 'repositories must name this task\'s workspaces')
        changed.update(selected)
    if body.sha:
        if len(spaces) != 1:
            raise HTTPException(400, 'pass repositories for a task with multiple workspaces')
        changed[spaces[0]['repository']] = body.sha
    if not changed:
        raise HTTPException(409, 'express task has no commits beyond its base SHA')
    result = []
    from .line_worktree import rev, _git
    for space in spaces:
        sha = changed.get(space['repository'])
        if not sha:
            continue
        full = rev(space['path'], 'rev-parse', '--verify', '--quiet', f'{sha}^{{commit}}')
        if not full or full == space['base_sha']:
            raise HTTPException(409, f"{space['repository']} has no task commit beyond base_sha")
        base_reaches = _git('merge-base', '--is-ancestor', space['base_sha'], full, cwd=space['path'])
        tip = next((moved_sha for repo, moved_sha in moved(db, row['conv_id'])
                    if repo == space['repository']), None)
        if base_reaches.returncode or not tip or _git(
                'merge-base', '--is-ancestor', full, tip, cwd=space['path']).returncode:
            raise HTTPException(409, 'SHA must be a commit on the task branch beyond base_sha')
        result.append({'repository': space['repository'], 'sha': full, 'path': space['path']})
    if not result:
        raise HTTPException(409, 'express task has no commits beyond its base SHA')
    return result


async def promote_task(runtime, actor, conv_id, body: PromoteIn):
    db = runtime.db
    row, is_root = require_task_or_root(db, actor, conv_id)
    if actor.kind != 'user' and not is_root:
        raise HTTPException(403, 'only the root captain or a person may promote an express task')
    if row['mode'] != 'express':
        raise HTTPException(409, 'only express tasks can be promoted')
    root = db.get_conversation(row['root_id'])
    policy = validate_policy(db, body.review or root['default_review_policy'])
    scope = body.verification_scope or row.get('verification_scope') or root['default_verification_scope']
    if VERIFICATION_ORDER[scope] < VERIFICATION_ORDER[root['min_verification_scope']]:
        raise HTTPException(403, 'verification scope is below the person-set minimum')
    if policy == 'none' and root['min_review_policy'] != 'none':
        raise HTTPException(403, 'review policy is below the person-set minimum')
    repos = _commits(db, row, body)
    primary = repos[0]
    async with task_lock(runtime, conv_id):
        row = task(db, conv_id)
        if row['mode'] != 'express':
            raise HTTPException(409, 'task was already promoted')
        previous = {key: row.get(key) for key in (
            'mode', 'policy', 'verification_scope', 'sha', 'repositories', 'what', 'location',
            'findings', 'status', 'settled_at', 'review_worktree', 'round', 'report_id',
            'reopen_noticed')}
        anchor(db, conv_id)
        db._exec('UPDATE task_reviews SET mode="full",policy=?,verification_scope=?,sha=?,repositories=?,'
                 'what=?,location=?,findings=?,status=?,settled_at=?,'
                 'round=CASE WHEN round=0 THEN 1 ELSE round END,report_id=NULL '
                 'WHERE conv_id=?',
                 (policy, scope, primary['sha'], json.dumps(repos), 'Promoted express prototype',
                  ', '.join(item['repository'] for item in repos), body.evidence,
                  'implementing', None, conv_id))
        if policy == 'none':
            from .accept_history import record_accept
            from .task_accept import plan, record_others, settle_unmoved
            row = task(db, conv_id)
            _own, others = plan(db, conv_id, row, primary['sha'])
            settle_unmoved(db, conv_id, primary['sha'], row)
            record_accept(db, conv_id, primary['sha'], actor.name,
                          [body.evidence] if body.evidence else [])
            record_others(db, conv_id, others, actor.name)
            db._exec("UPDATE task_reviews SET status='approved',settled_at=?,reopen_noticed=0 "
                     'WHERE conv_id=?', (time.time(), conv_id))
            await report(runtime, task(db, conv_id))
            await runtime.broadcast_all(ConversationsChangedEvent())
            return task(db, conv_id, visibility=True)
    from .orchestrator_service import request_review
    synthetic = type('Promoter', (), {'kind': 'machine', 'attachment_id': row['implementer_id']})()
    try:
        result = await request_review(runtime, synthetic, conv_id, ReviewRequestIn(
            repositories=[{'repository': item['repository'], 'sha': item['sha']} for item in repos],
            what=_what(body), where=', '.join(item['repository'] for item in repos)))
    except Exception:
        async with task_lock(runtime, conv_id):
            _restore(db, conv_id, previous)
        raise
    row = task(db, conv_id)
    await tell(runtime, row['implementer_id'],
               f'Your express task was promoted in place for review at {primary["sha"]}.')
    return result


def _restore(db, conv_id, previous):
    db._exec('UPDATE task_reviews SET mode=?,policy=?,verification_scope=?,sha=?,repositories=?,what=?, '
             'location=?,findings=?,status=?,settled_at=?,review_worktree=?,round=?,report_id=?, '
             'reopen_noticed=? WHERE conv_id=?',
             tuple(json.dumps(previous[key]) if key == 'repositories' and
                   isinstance(previous[key], list) else previous[key]
                   for key in ('mode', 'policy', 'verification_scope', 'sha', 'repositories', 'what',
                               'location', 'findings', 'status', 'settled_at', 'review_worktree',
                               'round', 'report_id', 'reopen_noticed')) + (conv_id,))


def _what(body):
    evidence = f" Evidence: {body.evidence.strip()}" if body.evidence.strip() else ''
    return ('Promoted express prototype.' + evidence)[:1000]
