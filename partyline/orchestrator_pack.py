"""Task participants are briefed without the manager-tree worker wait rule."""

from .mention_relay import task_root_captain
from .orchestrator_actions import block
from .orchestrator_store import task
from .orchestrator_suite import suite_brief
from .task_workspaces import workspaces


def _root_sentence(db, conv_id, root_id):
    root = db.get_conversation(root_id) or {}
    captain = task_root_captain(db, conv_id)
    line = f"Root line «{root.get('name', root_id)}»"
    if captain is None:
        return f'{line} has no live captain right now. '
    return (f"{line}, captain @{captain['name']}; mention @{captain['name']} "
            '(line names are not mentionable). ')


def _handles(row, role):
    tag = row.get('tag')
    own = row['reviewer_handle'] if role == 'reviewer' else row['implementer_handle']
    other_role = 'implementer' if role == 'reviewer' else 'reviewer'
    other = row['implementer_handle'] if role == 'reviewer' else (
        row['reviewer_handle'] or (f'review-{tag}'
                                   if tag and row['mode'] not in ('express', 'suite') else None))
    text = f'Your handle is {own}. ' if own else ''
    if other:
        text += f'The {other_role} of this task is {other}. '
    return text


def _workspace_sentence(db, conv_id, role):
    spaces = workspaces(db, conv_id)
    if not spaces:
        return ''
    if role == 'reviewer':
        return 'The task changed one or more repositories; review each checkout you are given. '
    return (f"Worktree per repository ({len(spaces)} on branch {spaces[0]['branch']}). "
            'Commit where changed; never push. request_review() includes every moved repository branch. ')


def _express_guidance(row):
    if row['require_new_tests']:
        return ('The active task policy requires new tests where applicable. Run only tests reaching '
                'changed code; never full suites, e2e suites or whole-suite coverage. List test commands '
                'in the report. ')
    return ('No tests, no test suite, no gates, no commits or review required unless the goal explicitly '
            'asks. If requested, run only tests reaching changed code; never full suites, e2e suites or '
            'whole-suite coverage. List test commands in the report. ')
RESOURCES = (
    'For a declared resource, call acquire_resource(name, note) before the job; wait for a queued grant, '
    'then release_resource(name) when done. Leases are advisory. ')
FENCE = (
    'Read-only/EROFS? POST /api/conversations/<task-id>/write-set {"paths":[...]}. '
    'File every path in one request up front; each request waits for its own decision, '
    'so path-by-path filing stalls. ')
MANNERS = 'No ack-only replies; give results, questions, status changes or react. '


def _express_pack(db, conv_id, role, row):
    scope = row['verification_scope']
    verification = (f'Promotion verification scope: {scope}. ' + (
        'Coordinate the integration suite with the root after promotion. ' if scope == 'full_integration' else
        'Supply scoped evidence before promotion. '))
    return (
        '\n\n## Task line pack\n'
        f"You are the {role}. Your task line id is {conv_id}; its root line id is {row['root_id']}. "
        f"{_handles(row, role)}"
        f"{_root_sentence(db, conv_id, row['root_id'])}"
        'Express task: do the assignment and report results with deliver. '
        f'{_express_guidance(row)}{verification}'
        'Express tasks deliver results with deliver(what, where); they have no review before promotion. '
        'Commit only if promoting; use captain(op="promote_task", '
        'args={conv_id, sha?, review?, verification_scope?, evidence?}) for review/acceptance at that SHA. '
        f'{RESOURCES}{FENCE}{block(conv_id, role, "express")}{MANNERS}'
        'New work on a done task arrives only through the root captain\'s reopen_task. '
        'Never archive or retire this task line. Processes detach after work ships. '
        f"Task goal: {row['goal']}\n"
        f"Current state: {row['status']}. Full current task state: GET /api/conversations/{conv_id}/task."
    )


LIGHT = (
    'Full task: gates scale with the diff. Test changed code only; never the full suite, never e2e suites, '
    'never whole-suite coverage. List every test command and result. Partyline `uv run --locked python -m '
    'partyline.task_gates` prints scoped gates (docs/markdown/skills: none); '
    'applies to implementers/reviewers. ')


def _verification_guidance(row):
    scope = row['verification_scope']
    guidance = {
        'visual_manual': 'Use scoped visual/manual evidence; scale up when shared risk requires it.',
        'affected_checks': 'Run scoped checks reaching changed code.',
        'full_integration': 'Coordinate the integration suite with the root captain.',
    }[scope]
    tests = ('Author new tests where applicable.' if row['require_new_tests'] else
             'There is no automatic requirement to author new tests; focus on relevant evidence.')
    return (f"verification_scope={scope} require_new_tests="
            f"{str(bool(row['require_new_tests'])).lower()}. {guidance} {tests} ")


def _suite_pack(db, conv_id, role, row):
    return (
        '\n\n## Task line pack\n'
        f"You are the {role}. Your task line id is {conv_id}; its root line id is {row['root_id']}. "
        f"{_handles(row, role)}{_root_sentence(db, conv_id, row['root_id'])}"
        f'{suite_brief(row)}{RESOURCES}{FENCE}{MANNERS}'
        'Never archive or retire this task line. '
        f"Task goal: {row['goal']}\n"
        f"Current state: {row['status']}. Full current task state: GET /api/conversations/{conv_id}/task.")


_IMPL_ROLE = (
    'The implementer follows the assigned goal and calls request_review(sha, what, where). '
    'request_review is the hand-off: the server staffs the reviewer and notifies it — '
    'never @mention review-<tag>/impl-<tag> handles, your task, or its line name, '
    'because a handle with no live process reaches nobody. ')
_REVIEWER_ROLE = (
    'Work only in the managed review checkout at the exact requested SHA; do not implement or push. '
    'Never @mention review-<tag>/impl-<tag> handles, your task, or its line name; your structured '
    'call is the hand-off. ')


def _full_pack(db, conv_id, role, row):
    is_reviewer = role == 'reviewer'
    return (
        '\n\n## Task line pack\n'
        f"You are the {role}. Your task line id is {conv_id}; its root line id is {row['root_id']}. "
        f"One implementer, policy {row['policy']}. "
        f"{_handles(row, role)}"
        f"{_root_sentence(db, conv_id, row['root_id'])}"
        f'{_verification_guidance(row)}'
        f"{_workspace_sentence(db, conv_id, role)}"
        'For reviewer environment gaps, reuse implementer setup/test commands; use captain(op=review_env). '
        f'{RESOURCES}{"" if is_reviewer else FENCE}'
        f'{_REVIEWER_ROLE if is_reviewer else _IMPL_ROLE}'
        f'{block(conv_id, role, "full")}{MANNERS}'
        'Without a structured call or peer, one reminder precedes a stalled report. '
        'The server selects and reuses the reviewer; workers cannot attach one. '
        'New work on an approved or done task arrives only through the root captain\'s reopen_task. '
        'Approval is acceptance; changes ring the implementer with no round cap. '
        'Use structured tools for state, never chat verdicts. '
        'The root captain receives one terminal report and always merges and pushes. '
        'Never archive or retire this task line; processes detach after work ships. '
        f'{LIGHT}'
        f"Task goal: {row['goal']}\n"
        f"Current state: {row['status']}, round {row['round']}, SHA {row['sha']}, "
        f"review checkout {row['review_worktree']}. "
        f"Request: {row['what'][:300]} — {row['location'][:200]}. "
        f"Findings: {row['findings'][:400]}. "
        f"Full current task state: GET /api/conversations/{conv_id}/task."
    )


def task_pack(db, conv_id, role):
    if db is None or not hasattr(db, '_exec'):
        return ''
    row = task(db, conv_id)
    if not row:
        return ''
    if row['mode'] == 'suite':
        return _suite_pack(db, conv_id, role, row)
    if row['mode'] == 'express':
        return _express_pack(db, conv_id, role, row)
    return _full_pack(db, conv_id, role, row)


def task_rebrief(db, att):
    row = task(db, att['conv_id'])
    if row is None or att['id'] not in (row['implementer_id'], row['reviewer_id']):
        return ''
    role = 'reviewer' if row['reviewer_id'] == att['id'] else 'implementer'
    return task_pack(db, att['conv_id'], role)
