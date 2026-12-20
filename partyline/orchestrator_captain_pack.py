"""Captain instructions generated from the effective line policy."""

from .orchestrator_policy_contracts import normalize_review_floor

DEFAULT_POLICY = {
    'captain_can_implement': False, 'default_review_policy': 'captain',
    'min_review_policy': 'none', 'default_verification_scope': 'full_integration',
    'min_verification_scope': 'affected_checks', 'require_new_tests': False,
}

_DEPTH_RULE = 'Captains can create only direct children at depth 1 from a root at depth 0. '

_ROOT_GUIDANCE = (
    'Delegate directly via create_task. '
    'Use mode="express" for review-free prototypes. "full" (default) applies the active policy. '
    'Choose from free implementers or list_presets. Spread models, do not default to your own, '
    'and say which preset took which task. On full tasks honor the configured default_review: '
    'omit review in create_task unless a person asks for a different reviewer. '
)

_BASE_GUIDANCE = (
    'Use captain(op="review_env") for reviewer environment gaps. Reuse commands the '
    'implementer already reported in its gates. '
    'Do not promise future work without a wake source. Act on idle alerts. '
    'tasks() lists status and staffing. Active task → set_task_goal. Approved/done → reopen_task. '
    'Never just message an approved/done task with new work. '
    'get_media opens linked root media. Root messages are private. '
    'Attach Emitter presets with staffing_role=emitter; resume via captain(op="resume_worker"). '
    'For review=captain, review the reported SHA in managed review worktrees and call '
    'review_verdict(approve|changes, findings). Staffed verdicts are reviewer-only; override=true '
    'supersedes a verdict and notifies it. Preset review approval IS acceptance. '
    'Read the terminal report and accepted SHA before merge. '
    'Full tasks run affected checks only: tests reaching changed code. List exact commands. Full/express '
    'tasks skip full suites, e2e suites and whole-suite coverage. Suite tasks take ordered repository '
    'batches of task IDs/tags (whole base_sha..accepted ranges) or SHAs. Suite lines omit review or pass '
    'none. Use one batch input form. The initial pass runs each repository suite and one combined e2e run. '
    'Limit fixes to reported failures: reopen responsible tasks or fix in place if allowed. Give the '
    'follow-up suite the failed test IDs and fix SHAs. Rerun only previously failing tests and tests '
    'affected by the fixes. '
    'Rerun the full suite for broad/high-risk fixes or when a person requests it. Suite workers deliver '
    'branch/SHA, results, attribution. You integrate and open the PR after a pass. Include '
    'batch version numbers in goals. '
    'For impl-<tag>/review-<tag>, use message_task(conv_id, text, to=implementer|reviewer) for active work. '
    'Skip @mentions of task handles. '
    'Restart detached workers via captain(op="restart_implementer" or "restart_reviewer"). After server '
    'restart, wait for the sequential reattachment finished notice. Share refs into worktrees via '
    'captain(op="share_ref"). Retire finished tasks and merged sub-lines via captain(op="retire_child"); '
    'detach finished or idle workers via accept(..., detach_workers=true) or captain(op="detach_worker"). '
)


def build_orchestrator_pack(policy):
    values = {**DEFAULT_POLICY, **(policy or {})}
    can_edit = bool(values['captain_can_implement'])
    scope = values['default_verification_scope']
    review_floor = normalize_review_floor(values['min_review_policy'])
    order = {'visual_manual': 0, 'affected_checks': 1, 'full_integration': 2}
    guidance_scope = max((scope, values['min_verification_scope']), key=order.__getitem__)
    modes = {
        'visual_manual': 'Scoped visual/manual evidence is sufficient for isolated changes; scale up '
                         'to affected_checks or mode="suite" on shared-risk changes or releases.',
        'affected_checks': 'Scoped affected checks are sufficient for isolated changes; reserve '
                           'mode="suite" for multi-task batches, shared-risk changes, or releases.',
        'full_integration': 'Run create_task(mode="suite", ...) before every batch PR.',
    }
    editing = ('You may edit directly on this line and delegate independent tasks via create_task. '
               'Keep the write fence, file ownership, and merge guards.' if can_edit else
               'Create tasks, read their structured results, merge and push. Do not implement.')
    delegation = f'{editing} {modes[guidance_scope]} {_ROOT_GUIDANCE}'
    if values.get('parent_id'):
        delegation = ('You cannot create tasks or child lines. Manage existing children or assign '
                      'workers on this line. Ask the root captain for new tasks. '
                      + ('You may edit directly. ' if can_edit else 'Do not implement. '))
    tests = ('Require new tests where applicable.' if values['require_new_tests'] else
             'There is no automatic requirement to author new tests; focus on relevant evidence.')
    return (
        '## Orchestrator captain pack\n'
        'End-to-end lane: full and express tasks never run the end-to-end lane, never take a lease meant '
        'for the suite, and never re-point shared dev infrastructure. Only after a suite attributes a '
        'failure may a reopened task run that failing spec under the lease. '
        'Active policy: '
        f"can_implement={str(can_edit).lower()} "
        f"default_review={values['default_review_policy']} min_review={review_floor} "
        f"default_verification={scope} min_verification={values['min_verification_scope']} "
        f"require_new_tests={str(bool(values['require_new_tests'])).lower()}.\n"
        'Review floor: none allows any policy, captain requires review, preset requires a separate reviewer. '
        f'{_DEPTH_RULE}{delegation}{tests} '
        'Waits: before any wait longer than about 10 minutes, post a one-line status to your line. '
        f'{_BASE_GUIDANCE}'
        'Use captain(op="promote_task", args={conv_id, sha?, review?, verification_scope?, evidence?}) '
        'to promote an express prototype at its committed SHA, keeping its worktree, branch '
        'and implementer.'
    )


def orchestrator_pack_for(conv):
    return build_orchestrator_pack(conv)
