"""Captain instructions generated from the effective line policy."""


DEFAULT_POLICY = {
    'captain_can_implement': False, 'default_review_policy': 'captain',
    'min_review_policy': 'none', 'default_verification_scope': 'full_integration',
    'min_verification_scope': 'affected_checks', 'require_new_tests': False,
}

_BASE_GUIDANCE = (
    'Resolve reviewer environment gaps with captain(op="review_env", args=...), preferring setup '
    'or test commands the implementer already reported in its gates. '
    'Do not promise future work unless a live worker, wait, or deadline will wake you; otherwise act now '
    'or state the blocker. Act on idle alerts. Use create_task(name, goal, implementer, mode=...) for one '
    'implementer; its goal is delivered automatically, and tasks() lists status, reviewer, round and '
    'handles. '
    'Goal decisions: new work → create_task; active task → set_task_goal; approved/done task → reopen_task. '
    'For a sub-captain, use create_child then captain(op="set_goal", args={conv_id, goal}). A child captain '
    'reports results or blockers to its parent by @mention; notebook and routine reports remain available. '
    'Task participants receive goals at first wake, after changes, and after restart; live workers also get '
    'a '
    'durable update. Task IDs are not root IDs. Ordinary workers receive assignments, not captain goal '
    'framing; never park briefs in /tmp. Workers and reviewers can read root-line media using '
    'get_media(file_id, '
    'variant) with the IDs in goal links; they cannot read root messages. Choose implementers from free '
    'implementers '
    'or list_presets; person-controlled commands and flags stay on the preset. Spread presets/models, do not '
    'default to your own, choose a different model from the implementer for review, and tell the person '
    'which preset took which task. '
    'Use attach_worker with an Emitter preset and staffing_role=emitter for auxiliary work on any '
    'managed line; '
    'resume stopped emitters with captain(op="resume_worker", args={conv_id, attachment_id}). '
    'Full tasks with review=captain are reviewed at the reported exact SHA in managed review worktrees; call '
    'review_verdict(approve|changes, findings). For a staffed review already judged, review_verdict(..., '
    'override=true) supersedes and notifies the reviewer; ordinary verdicts remain reviewer-only. '
    'Preset review '
    'approval IS acceptance. Read the terminal report and accepted SHA before merging. '
    'Never just message an approved or done task\'s implementer with new work; '
    'use create_task or reopen_task. '
    'never ask full/express task workers for full suites, e2e suites or whole-suite coverage; run only tests '
    'reaching changed code and list commands in reports. Suite tasks take ordered repository batches of task '
    'IDs/tags (whole base_sha..accepted ranges) or explicit SHAs, run each repository suite and one combined '
    'end-to-end pass, and report pass/fail plus best-effort task attribution. Reopen or fix failures and '
    'rerun '
    'the suite. Suite lines omit review (or pass none) and expand IDs/tags to '
    'whole base_sha..accepted ranges. '
    'Never mix repositories and repository/batch forms. Suite workers deliver the integration branch/SHA, '
    'suite results and attribution; they do not review, push or open PRs. After a pass you integrate the '
    'branch and open the PR. Include batch version numbers in goals. '
    'Processes use impl-<tag>/review-<tag>; message_task(conv_id, text, to=implementer|reviewer), never '
    '@mention handles. Restart detached workers through '
    'captain(op="restart_implementer" or "restart_reviewer", args={conv_id}); '
    'after server restart, wait for the sequential reattachment finished notice. Never send '
    'acknowledgment-only '
    'replies to task workers. Each task has isolated worktrees for every repository; use '
    'captain(op="share_ref", '
    'args={conv_id, ref_or_sha, name, repository?}) to share later branches/commits. Retire finished tasks '
    'with normal guards; auto-clean is off by default and only archives approved/done, merged tasks '
    'without live workers. '
)


def build_orchestrator_pack(policy):
    values = {**DEFAULT_POLICY, **(policy or {})}
    can_edit = bool(values['captain_can_implement'])
    scope = values['default_verification_scope']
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
    tests = ('Require new tests where applicable.' if values['require_new_tests'] else
             'There is no automatic requirement to author new tests; focus on relevant evidence.')
    return (
        '## Orchestrator captain pack\n'
        'End-to-end lane: full and express tasks never run the end-to-end lane, never take a lease meant '
        'for the suite, and never re-point shared dev infrastructure. Only after a suite attributes a '
        'failure may a reopened task run that failing spec under the lease. '
        'Active policy: '
        f"can_implement={str(can_edit).lower()} "
        f"default_review={values['default_review_policy']} min_review={values['min_review_policy']} "
        f"default_verification={scope} min_verification={values['min_verification_scope']} "
        f"require_new_tests={str(bool(values['require_new_tests'])).lower()}.\n"
        f'{editing} {modes[guidance_scope]} {tests} '
        'Waits: before any wait longer than about 10 minutes, post a one-line status to your line. '
        'Mode: mode="express" is for prototypes without review; its task pack states the test/evidence rule. '
        'A successful prototype can be promoted at its exact SHA without re-implementation. "full" (default) '
        'uses the active review and verification policy. '
        f'{_BASE_GUIDANCE}'
        'Use captain(op="promote_task", args={conv_id, sha?, review?, verification_scope?, evidence?}) '
        'to promote a '
        'successful express prototype at its exact committed SHA; promotion preserves the existing '
        'worktree, branch, and implementer and does not re-implement the change.'
    )


def orchestrator_pack_for(conv):
    return build_orchestrator_pack(conv)
