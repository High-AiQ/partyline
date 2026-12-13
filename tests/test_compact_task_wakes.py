"""Compact terminal task wakes, role-specific fallback packs, and reviewer hand-off fallbacks."""

import json
import re
from pathlib import Path
from unittest.mock import Mock

from partyline import reports
from partyline.mcp import catalog
from partyline.orchestrator_actions import (
    _BLOCKED,
    _ENV_GAP,
    _EXPRESS,
    _RESUME,
    _REVIEW,
    _SUITE,
    _VERDICT,
    _WAITING,
)
from partyline.orchestrator_contracts import (
    BlockedIn,
    DeliverIn,
    EnvGapIn,
    ResumeIn,
    ReviewRequestIn,
    TaskIn,
    VerdictIn,
    WaitingIn,
)
from partyline.orchestrator_express import deliver
from partyline.orchestrator_notices import WAKE_LIMIT, compact_wake
from partyline.orchestrator_pack import task_pack
from partyline.orchestrator_revive import reviewer_exited
from partyline.orchestrator_service import create_task, request_review, review_verdict
from partyline.orchestrator_sha_check import CUT, UNVERIFIED, sides
from partyline.orchestrator_stall import blocked, resume_work
from partyline.orchestrator_suite import suite_brief
from partyline.resolved_notices import REPORT_WAKE_RE, drop_resolved
from tests.orchestrator_fixture import TaskFixture, git


class CompactWakeTest(TaskFixture):
    def wakes(self):
        return [
            message['body'] for message in self.db.list_messages('root')
            if message.get('audience_attachment_id') == 'captain'
            and 'needs attention: report' in message['body']
        ]

    async def test_approved_wake_carries_identity_status_round_sha_summary_and_lookup(self):
        await self.create('inspector')
        first = self.commit('first')
        await request_review(self.runtime, self.worker, self.conv_id,
                             ReviewRequestIn(sha=first, what='initial cut', where='mod.py'))
        reviewer = self.principal(self.row()['reviewer_id'])
        await review_verdict(self.runtime, reviewer, self.conv_id,
                             VerdictIn(verdict='changes', findings='add check', sha=first))
        second = self.commit('second')
        await request_review(self.runtime, self.worker, self.conv_id,
                             ReviewRequestIn(sha=second, what='checks: ruff ok, unit ok',
                                             where='mod.py, tests/test_mod.py'))
        row = await review_verdict(self.runtime, reviewer, self.conv_id,
                                   VerdictIn(verdict='approve',
                                             findings='verified at SHA; evidence /var/tmp/out.txt',
                                             sha=second))
        wake = self.wakes()[-1]
        self.assertNotIn('\n', wake)
        self.assertLessEqual(len(wake) - len('@captain '), WAKE_LIMIT)
        for expected in (
            f"needs attention: report {row['report_id']}",
            f"«slice» {row['tag']}",
            'approved',
            'round 2',
            second,
            'checks: ruff ok, unit ok',
            'verified at SHA; evidence /var/tmp/out.txt',
            f'reports(operation="get", report_id={row["report_id"]})',
            f"GET /api/conversations/root/reports/{row['report_id']}",
        ):
            self.assertIn(expected, wake)

    async def test_captain_review_ready_and_express_and_blocked_wakes_match_each_shape(self):
        # Review-ready under captain policy includes in_review, round, SHA and summary.
        await self.create('captain')
        sha = self.commit('ready')
        ready = await request_review(self.runtime, self.worker, self.conv_id,
                                     ReviewRequestIn(sha=sha, what='feature ready', where='a.py'))
        wake = self.wakes()[-1]
        for expected in ('in_review', 'round 1', sha, 'feature ready',
                         f"GET /api/conversations/root/reports/{ready['report_id']}"):
            self.assertIn(expected, wake)

        # Express done omits round 0 and SHA None.
        exp = await create_task(self.runtime, self.captain, 'root', TaskIn(
            name='draft', goal='Write a draft', implementer='builder', mode='express'))
        done = await deliver(self.runtime, self.principal(exp['implementer_id']), exp['conv_id'],
                             DeliverIn(what='draft complete', where='/var/tmp/draft.md'))
        wake = self.wakes()[-1]
        self.assertIn(f"«draft» {done['tag']}", wake)
        self.assertIn('express done', wake)
        self.assertIn('draft complete', wake)
        self.assertIn('/var/tmp/draft.md', wake)
        self.assertNotIn('round 0', wake)
        self.assertNotIn('SHA None', wake)

        # Blocked carries blocker reason; after ack, resuming wakes root with refreshed status.
        await self.create('inspector')
        blk = await blocked(self.runtime, self.worker, self.conv_id,
                            BlockedIn(reason='missing token for sandbox'))
        wake = self.wakes()[-1]
        self.assertIn('blocked', wake)
        self.assertIn('missing token for sandbox', wake)
        self.assertNotIn('round 0', wake)
        self.assertNotIn('SHA None', wake)
        self.assertIn(f"GET /api/conversations/root/reports/{blk['report_id']}", wake)

        blk_record = reports.get(self.db, blk['report_id'])
        reports.acknowledge(self.db, blk_record['id'], 'root', blk_record['revision'])
        await resume_work(self.runtime, self.worker, self.conv_id,
                          ResumeIn(note='token granted, continuing'))
        resumed = self.wakes()[-1]
        self.assertIn('implementing', resumed)
        self.assertIn('unblocked: token granted, continuing', resumed)

    async def test_long_report_is_bounded_preserves_both_ends_warning_tag_and_lookup(self):
        long_name = 'very-long-task-name-' + 'segment-' * 12
        row = await create_task(self.runtime, self.captain, 'root', TaskIn(
            name=long_name, goal='Big task', implementer='builder', review='inspector'))
        self.conv_id = row['conv_id']
        self.worker = self.principal(row['implementer_id'])
        sha = self.commit('big')
        fake = 'deadbeef' * 5
        what = 'START_CHECKS ruff ok unit ok ' + ('detail ' * 80)
        findings = ('middle notes ' * 80) + 'TAIL_EVIDENCE /var/tmp/evidence.txt'
        await request_review(self.runtime, self.worker, self.conv_id,
                             ReviewRequestIn(sha=sha, what=what, where='src/mod.py'))
        reviewer = self.principal(self.row()['reviewer_id'])
        approved = await review_verdict(
            self.runtime, reviewer, self.conv_id,
            VerdictIn(verdict='approve', findings=f'{findings} {fake}', sha=sha))
        wake = self.wakes()[-1].removeprefix('@captain ')
        self.assertNotIn('\n', wake)
        self.assertLessEqual(len(wake), WAKE_LIMIT)
        self.assertIn(approved['tag'], wake)
        self.assertIn(sha, wake)
        self.assertIn('⚠ unverified SHAs:', wake)
        self.assertIn(fake, wake)
        self.assertIn('START_CHECKS', wake)
        self.assertIn('TAIL_EVIDENCE /var/tmp/evidence.txt', wake)
        self.assertIn(CUT, wake)
        self.assertIn(f'reports(operation="get", report_id={approved["report_id"]})', wake)
        self.assertIn(f"GET /api/conversations/root/reports/{approved['report_id']}", wake)

        # Unspaced giant token and tight head budget stay strictly bounded.
        self.assertLessEqual(len(sides('x' * 500, 100)), 100)
        self.assertIn(CUT, sides('x' * 500, 100))
        record = reports.get(self.db, approved['report_id'])
        crowded = dict(approved, repositories=[
            {'repository': f'/long/path/repo-{i}', 'sha': f'{i:040x}'} for i in range(12)
        ])
        tight = compact_wake(self.db, crowded, record)
        self.assertLessEqual(len(tight), WAKE_LIMIT)
        self.assertIn(f"GET /api/conversations/root/reports/{record['id']}", tight)

    async def test_multirepo_full_and_suite_wakes_list_every_repo_sha_once(self):
        top = Path(self.directory.name) / 'workspace'
        top.mkdir()
        repos = {}
        for name in ('alpha', 'beta'):
            repo = top / name
            repo.mkdir()
            git(repo, 'init', '-q', '-b', 'main')
            git(repo, 'commit', '-q', '--allow-empty', '-m', 'initial')
            repos[name] = str(repo)
        self.db._exec("UPDATE conversations SET cwd=? WHERE id='root'", (str(top),))

        await self.create('none')
        shas = {}
        for name in ('alpha', 'beta'):
            tree = Path(self.db.get_conversation(self.conv_id)['cwd']) / name
            (tree / f'{name}.txt').write_text(name)
            git(tree, 'add', f'{name}.txt')
            git(tree, 'commit', '-q', '-m', f'add {name}')
            shas[name] = git(tree, 'rev-parse', 'HEAD')
        done = await request_review(self.runtime, self.worker, self.conv_id,
                                    ReviewRequestIn(what='both repos updated', where='alpha, beta'))
        wake = self.wakes()[-1].removeprefix('@captain ')
        self.assertLessEqual(len(wake), WAKE_LIMIT)
        for name, sha in shas.items():
            self.assertIn(f'{repos[name]} {sha}', wake)
            self.assertEqual(wake.count(sha), 1)

        # Single-repo suite also lists its integration SHA exactly once.
        suite = await create_task(self.runtime, self.captain, 'root', TaskIn(
            name='batch', goal='Test batch', implementer='builder', mode='suite',
            repository=repos['alpha'], batch=[done['tag']]))
        cwd = Path(self.db.get_conversation(suite['conv_id'])['cwd']) / 'alpha'
        git(cwd, 'switch', '-c', 'integration/one', 'main')
        (cwd / 'int.txt').write_text('ok')
        git(cwd, 'add', 'int.txt')
        git(cwd, 'commit', '-q', '-m', 'integrate')
        tip = git(cwd, 'rev-parse', 'HEAD')
        delivered = await deliver(self.runtime, self.principal(suite['implementer_id']),
                                  suite['conv_id'],
                                  DeliverIn(what='all suites PASS', where=f'integration/one {tip}'))
        suite_wake = self.wakes()[-1].removeprefix('@captain ')
        self.assertIn('suite done', suite_wake)
        self.assertIn(f'SHA {tip}', suite_wake)
        self.assertEqual(suite_wake.count(f'SHA {tip}'), 1)
        self.assertIn('all suites PASS', suite_wake)
        self.assertIn(f"GET /api/conversations/root/reports/{delivered['report_id']}", suite_wake)

    async def test_acknowledged_compact_wake_drops_on_resume_and_pointer_stays_compatible(self):
        self.assertEqual(
            reports.report_pointer(7, 'root'),
            'needs attention: report 7; fetch with reports(operation="get", report_id=7) '
            'or GET /api/conversations/root/reports/7',
        )
        for sample in (
            '@captain needs attention: report 7',
            '@captain needs attention: report 7 from line child',
            f"@captain {reports.report_pointer(7, 'root')}",
            '@captain needs attention: report 7 — «slice» abc: approved; full report: GET /x',
        ):
            self.assertEqual(REPORT_WAKE_RE.fullmatch(sample).group(1), '7')
        self.assertIsNone(REPORT_WAKE_RE.fullmatch('@captain needs attention: report 7 looks odd'))
        await self.create('none')
        sha = self.commit('done')
        row = await request_review(self.runtime, self.worker, self.conv_id,
                                   ReviewRequestIn(sha=sha, what='shipped', where='a.py'))
        wake_msg = next(
            message for message in self.db.list_messages('root')
            if message.get('audience_attachment_id') == 'captain'
            and 'needs attention: report' in message['body']
        )
        # Unacknowledged wake is retained; once acknowledged, drop_resolved drops it.
        kept = drop_resolved(self.runtime, {'id': 'captain', 'conv_id': 'root'}, [wake_msg])
        self.assertEqual([m['id'] for m in kept], [wake_msg['id']])
        record = reports.get(self.db, row['report_id'])
        reports.acknowledge(self.db, record['id'], 'root', record['revision'])
        dropped = drop_resolved(self.runtime, {'id': 'captain', 'conv_id': 'root'}, [wake_msg])
        self.assertEqual(dropped, [])

    async def test_reviewer_second_exit_uses_compact_wake(self):
        await self.create('inspector')
        sha = self.commit('rev')
        row = await request_review(self.runtime, self.worker, self.conv_id,
                                   ReviewRequestIn(sha=sha, what='ready', where='x.py'))
        self.db._exec("UPDATE task_reviews SET reviewer_restarts=1 WHERE conv_id=?", (self.conv_id,))
        self.db._exec("UPDATE attachments SET status='exited' WHERE id=?", (row['reviewer_id'],))
        await reviewer_exited(self.runtime, row['reviewer_id'])
        wake = self.wakes()[-1].removeprefix('@captain ')
        self.assertNotIn('\n', wake)
        self.assertLessEqual(len(wake), WAKE_LIMIT)
        self.assertIn(f"«slice» {row['tag']}", wake)
        self.assertIn('in_review', wake)
        self.assertIn('round 1', wake)
        self.assertIn(sha, wake)
        self.assertIn('reviewer stopped again', wake)
        self.assertNotIn(UNVERIFIED, wake)


class RolePacksAndFallbackTest(TaskFixture):
    async def test_each_role_pack_carries_only_its_own_endpoints_payloads_and_no_recap(self):
        # Full implementer and reviewer.
        full = await self.create('inspector')
        full_id = full['conv_id']
        impl_pack = task_pack(self.db, full_id, 'implementer')
        rev_pack = task_pack(self.db, full_id, 'reviewer')

        # Express implementer.
        exp = await create_task(self.runtime, self.captain, 'root', TaskIn(
            name='mock', goal='Draft mockup', implementer='builder', mode='express'))
        exp_id = exp['conv_id']
        exp_pack = task_pack(self.db, exp_id, 'implementer')

        # Suite implementer (both task_pack and suite_brief directly).
        sha = self.commit('for-suite')
        await self.create('none')
        acc = await request_review(self.runtime, self.worker, self.conv_id,
                                   ReviewRequestIn(sha=self.commit('acc'), what='ok', where='a.py'))
        suite = await create_task(self.runtime, self.captain, 'root', TaskIn(
            name='batch', goal='Run full suites', implementer='builder', mode='suite',
            repository=self.repo, batch=[acc['tag']]))
        suite_id = suite['conv_id']
        suite_pack = task_pack(self.db, suite_id, 'implementer')
        brief_text = suite_brief(suite)
        self.assertTrue(sha)

        cases = [
            ('full_implementer', impl_pack, full_id,
             [f'POST /api/conversations/{full_id}/request-review',
              f'POST /api/conversations/{full_id}/blocked',
              f'POST /api/conversations/{full_id}/waiting',
              f'POST /api/conversations/{full_id}/task/resume',
              '"sha":"<sha>","what":"...","where":"..."',
              '"repositories":[{"repository":"...","sha":"..."}]',
              '"reason":"..."', '"seconds":900', '"note":"..."',
              'request_review and blocked already deliver the compact terminal summary'],
             ['/review-verdict', '/env-gap', '/deliver', 'review_verdict', 'env_gap', 'deliver(']),
            ('full_reviewer', rev_pack, full_id,
             [f'POST /api/conversations/{full_id}/review-verdict',
              f'POST /api/conversations/{full_id}/env-gap',
              f'POST /api/conversations/{full_id}/waiting',
              '"verdict":"approve"|"changes","findings":"...","sha":"<reviewed SHA>"',
              '"repositories":[{"repository":"...","sha":"..."}]',
              '"repository":"...","subpath":".","what_failed":"...","tried":"..."',
              '"reason":"..."', '"seconds":900',
              'review_verdict already delivers the compact terminal summary'],
             ['/request-review', '/blocked', '/task/resume', '/deliver',
              'request_review', 'blocked(', 'resume_work', 'deliver(']),
            ('express', exp_pack, exp_id,
             [f'POST /api/conversations/{exp_id}/deliver',
              f'POST /api/conversations/{exp_id}/blocked',
              f'POST /api/conversations/{exp_id}/waiting',
              f'POST /api/conversations/{exp_id}/task/resume',
              '"what":"...","where":"..."', '"reason":"..."', '"seconds":900', '"note":"..."',
              'deliver and blocked already deliver the compact terminal summary'],
             ['/request-review', '/review-verdict', '/env-gap',
              'request_review', 'review_verdict', 'env_gap', 'repositories']),
            ('suite_pack', suite_pack, suite_id,
             [f'POST /api/conversations/{suite_id}/deliver',
              f'POST /api/conversations/{suite_id}/blocked',
              f'POST /api/conversations/{suite_id}/waiting',
              f'POST /api/conversations/{suite_id}/task/resume',
              '"what":"...","where":"...","repositories":[{"repository":"...","sha":"..."}]',
              '"reason":"..."', '"seconds":900', '"note":"..."',
              'deliver and blocked already deliver the compact terminal summary'],
             ['/request-review', '/review-verdict', '/env-gap',
              'request_review', 'review_verdict', 'env_gap']),
            ('suite_brief', brief_text, suite_id,
             ['Role actions & fallback.',
              f'POST /api/conversations/{suite_id}/deliver',
              f'POST /api/conversations/{suite_id}/blocked',
              f'POST /api/conversations/{suite_id}/waiting',
              f'POST /api/conversations/{suite_id}/task/resume',
              'deliver and blocked already deliver the compact terminal summary'],
             ['/request-review', '/review-verdict', '/env-gap',
              'request_review', 'review_verdict', 'env_gap']),
        ]
        for label, text, _cid, required, forbidden in cases:
            with self.subTest(label=label):
                self.assertIn('Role actions & fallback.', text)
                self.assertIn('captain(op="<tool>", args={...})', text)
                self.assertIn('not extras', text)
                self.assertIn('agent_client.py', text)
                self.assertIn('duplicate chat recap', text)
                for item in required:
                    self.assertIn(item, text)
                for item in forbidden:
                    self.assertNotIn(item, text)

    def test_documented_json_templates_validate_against_pydantic_contracts(self):
        ReviewRequestIn.model_validate(json.loads(_REVIEW.replace('<sha>', 'a' * 40)))
        VerdictIn.model_validate(json.loads(
            _VERDICT.replace('"approve"|"changes"', '"approve"').replace('<reviewed SHA>', 'a' * 40)))
        EnvGapIn.model_validate(json.loads(_ENV_GAP))
        WaitingIn.model_validate(json.loads(_WAITING))
        BlockedIn.model_validate(json.loads(_BLOCKED))
        ResumeIn.model_validate(json.loads(_RESUME))
        DeliverIn.model_validate(json.loads(_EXPRESS))
        DeliverIn.model_validate(json.loads(_SUITE.replace('"sha":"..."', f'"sha":"{"a" * 40}"')))

    def test_captain_dispatcher_runs_role_ops_while_extras_refuses_them(self):
        ops = (
            ('request_review', {'sha': 'a' * 40, 'what': 'w', 'where': 'loc'}, 'request-review'),
            ('review_verdict', {'verdict': 'approve', 'findings': 'ok', 'sha': 'a' * 40}, 'review-verdict'),
            ('deliver', {'what': 'w', 'where': 'loc'}, 'deliver'),
            ('blocked', {'reason': 'r'}, 'blocked'),
            ('waiting', {'reason': 'r', 'seconds': 60}, 'waiting'),
            ('resume_work', {'note': 'n'}, 'task/resume'),
            ('env_gap', {'repository': 'r', 'subpath': '.', 'what_failed': 'f', 'tried': 't'}, 'env-gap'),
        )
        for op, args, tail in ops:
            state = {'actions': [op], 'kind': 'machine', 'role': 'worker', 'is_lead': False}
            client = Mock(home='conv-1')
            client.request.return_value = {'ok': True}
            with self.subTest(op=op):
                catalog.dispatch(client, 'captain', {'op': op, 'args': args}, state)
                self.assertEqual(client.request.call_args[0][0], 'POST')
                self.assertEqual(client.request.call_args[0][1], f'/api/conversations/conv-1/{tail}')
                with self.assertRaises(ValueError):
                    catalog.dispatch(client, 'extras', {'op': op, 'args': args}, state)

    async def test_reviewer_handoff_wake_carries_review_verdict_and_env_gap_fallback(self):
        await self.create('inspector')
        sha = self.commit('handoff')
        row = await request_review(self.runtime, self.worker, self.conv_id,
                                   ReviewRequestIn(sha=sha, what='fix', where='code.py'))
        handoffs = [
            message['body'] for message in self.db.list_messages(self.conv_id)
            if message.get('audience_attachment_id') == row['reviewer_id']
            and 'Review round 1' in message['body']
        ]
        self.assertEqual(len(handoffs), 1)
        body = handoffs[0]
        for expected in (
            'review_verdict',
            f'POST /api/conversations/{self.conv_id}/review-verdict',
            f'"sha":"{sha}"',
            '"verdict":"approve"|"changes"',
            '"findings":"..."',
            f'POST /api/conversations/{self.conv_id}/env-gap',
            'captain(op="<tool>", args={...})',
            'agent_client.py',
        ):
            self.assertIn(expected, body)
        self.assertIsNone(re.search(r'"repositories":\[', body))

    async def test_multirepo_reviewer_handoff_includes_repositories_fallback(self):
        top = Path(self.directory.name) / 'workspace'
        top.mkdir()
        for name in ('alpha', 'beta'):
            repo = top / name
            repo.mkdir()
            git(repo, 'init', '-q', '-b', 'main')
            git(repo, 'commit', '-q', '--allow-empty', '-m', 'initial')
        self.db._exec("UPDATE conversations SET cwd=? WHERE id='root'", (str(top),))

        await self.create('inspector')
        for name in ('alpha', 'beta'):
            tree = Path(self.db.get_conversation(self.conv_id)['cwd']) / name
            (tree / f'{name}.txt').write_text(name)
            git(tree, 'add', f'{name}.txt')
            git(tree, 'commit', '-q', '-m', f'add {name}')
        row = await request_review(self.runtime, self.worker, self.conv_id,
                                   ReviewRequestIn(what='both', where='alpha, beta'))
        handoff = next(
            message['body'] for message in self.db.list_messages(self.conv_id)
            if message.get('audience_attachment_id') == row['reviewer_id']
            and 'Review round 1' in message['body']
        )
        self.assertIn(f'POST /api/conversations/{self.conv_id}/review-verdict', handoff)
        self.assertIn('"repositories":[{"repository":"...","sha":"..."}]', handoff)
