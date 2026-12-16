"""Task creation pins real Git commits across a tree of independent clones."""

from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock, patch

from partyline import checkout_health
from partyline.mcp import captain_schemas, catalog, tools_captain, tools_tasks
from partyline.task_workspaces import WorkspaceUnavailable, workspaces
from tests.orchestrator_fixture import TaskFixture, git
from tests.test_task_upstream_base import UpstreamFixture


class WorkspaceBasesTest(UpstreamFixture, TaskFixture):
    def submit(self, name='build', **kwargs):
        return self.client.post('/api/conversations/root/tasks', json=dict(
            name=name, goal='Build', implementer='builder', review='captain', **kwargs))

    def create_ok(self, *args, **kwargs):
        response = self.submit(*args, **kwargs)
        self.assertEqual(response.status_code, 201, response.text)
        self.assertIsNone(response.json()['creation_error'])
        return response.json()

    def nested(self, name):
        path = Path(self.repo, name)
        path.mkdir(parents=True)
        git(path, 'init', '-q', '-b', 'main')
        git(path, 'commit', '--allow-empty', '-qm', name)
        return str(path)

    def starts(self, row):
        actual = {item['repository']: item['sha'] for item in row['repositories']}
        self.assertEqual(actual, {item['repository']: item['base_sha'] for item in row['repositories']})
        spaces = workspaces(self.db, row['conv_id'])
        self.assertEqual(actual, {item['repository']: item['base_sha'] for item in spaces})
        for space in spaces:
            self.assertEqual(git(space['path'], 'rev-parse', 'HEAD'), actual[space['repository']])
        return actual

    def feature(self, path, *, symbolic):
        moved = self.behind(path)
        git(path, 'switch', '-qc', 'feature')
        git(path, 'commit', '-q', '--allow-empty', '-m', 'feature')
        git(path, 'push', '-qu', 'origin', 'feature')
        git(path, 'remote', 'set-head', 'origin', 'main' if symbolic else '-d')
        git(path, 'config', 'remote.origin.fetch', '+refs/heads/feature:refs/remotes/origin/feature')
        return moved

    def test_remote_default_with_and_without_local_symbolic_head_on_feature_checkouts(self):
        nested = self.nested('group/inner')
        expected = {self.repo: self.feature(self.repo, symbolic=True),
                    nested: self.feature(nested, symbolic=False)}
        Path(nested, 'notes').write_text('untracked')
        self.actor = self.captain
        with patch.object(checkout_health, 'inspect', side_effect=AssertionError('not a HEAD cut')):
            row = self.create_ok(base='default')
        self.assertEqual(self.starts(row), expected)
        for repo in expected:
            self.assertEqual(git(repo, 'branch', '--show-current'), 'feature')
            self.assertNotEqual(git(repo, 'rev-parse', 'HEAD'), expected[repo])
            self.assertEqual(git(repo, 'rev-parse', '@{upstream}'), git(repo, 'rev-parse', 'HEAD'))
        self.assertEqual(Path(nested, 'notes').read_text(), 'untracked')

    def test_default_fails_without_origin_or_when_default_is_missing_or_unfetchable(self):
        nested = self.nested('inner')
        self.behind(self.repo)
        for case in ('no origin', 'no default', 'missing branch', 'offline'):
            with self.subTest(case=case):
                if case == 'no default':
                    self.feature(nested, symbolic=False)
                    remote = git(nested, 'remote', 'get-url', 'origin')
                    git(remote, 'symbolic-ref', 'HEAD', 'refs/heads/gone')
                if case == 'missing branch':
                    git(nested, 'symbolic-ref', 'refs/remotes/origin/HEAD', 'refs/remotes/origin/gone')
                if case == 'offline':
                    git(nested, 'remote', 'set-head', 'origin', 'main')
                    git(nested, 'remote', 'set-url', 'origin', str(Path(nested, 'gone')))
                response = self.submit(base='default')
                self.assertEqual(response.status_code, 409, response.text)
                self.assertIn(nested, response.json()['detail'])
                self.assertEqual(self.line_names(), ['Root'])
                self.assertEqual(git(self.repo, 'branch', '--list', 'line/*'), '')

    def test_selectors_and_local_refs_with_head_fallback_and_start_notices(self):
        inner, other, omitted = [self.nested(name) for name in ('one/a', 'two/b', 'three/c')]
        initial = {p: git(p, 'rev-parse', 'HEAD') for p in (self.repo, inner, other, omitted)}
        for repo in initial:
            git(repo, 'tag', 'start')
            git(repo, 'branch', 'stable')
            git(repo, 'commit', '-q', '--allow-empty', '-m', 'advance')
        initial[omitted] = git(omitted, 'rev-parse', 'HEAD')
        for number, root in enumerate(('.', self.repo, Path(self.repo).name)):
            row = self.create_ok(f'cut-{number}', bases={
                root: initial[self.repo][:7], 'one/a': 'refs/heads/stable', 'b': 'start'})
            self.assertEqual(self.starts(row), initial)
            notice = self.db.list_messages(row['conv_id'])[0]['body']
            for repo, sha in initial.items():
                self.assertIn(f'{repo} ({sha})', notice)

    def test_remote_refs_refresh_and_missing_sha_is_fetched_with_default_fallback(self):
        a, b, c = [self.nested(name) for name in ('a', 'b', 'c')]
        expected = {path: self.behind(path) for path in (self.repo, a, b, c)}
        git(b, 'remote', 'rename', 'origin', 'alternate')
        for path in expected:
            self.assertNotEqual(git(path, 'rev-parse', 'HEAD'), expected[path])
        row = self.create_ok(base='default', bases={
            a: 'origin/main', 'b': 'refs/remotes/alternate/main', 'c': expected[c][:9]})
        self.assertEqual(self.starts(row), expected)

    def test_override_without_remote_and_stale_nested_fallback(self):
        nested = self.nested('part')
        moved = self.behind(nested)
        root = git(self.repo, 'rev-parse', 'HEAD')
        self.actor = self.captain
        for mode in ('upstream', 'default'):
            with patch.object(checkout_health, 'inspect', side_effect=AssertionError('not a HEAD cut')):
                row = self.create_ok(mode, bases={'.': root}, base=mode)
            self.assertEqual(self.starts(row), {self.repo: root, nested: moved})
            self.assertEqual(git(nested, 'branch', '--show-current'), 'main')
            self.assertNotEqual(git(nested, 'rev-parse', 'HEAD'), moved)

    def test_bad_selectors_or_refs_fail_before_any_placement(self):
        a = self.nested('one/inner')
        self.nested('two/inner')
        self.behind(a)
        git(a, 'remote', 'set-url', 'origin', str(Path(a, 'missing')))
        for overrides, status, reason in (
                ({'unknown': 'HEAD'}, 400, 'unknown'), ({'inner': 'HEAD'}, 400, 'ambiguous'),
                ({'one/inner': 'main', a: 'HEAD'}, 400, 'multiple'),
                ({'.': 'missing'}, 409, self.repo), ({'.': '--help'}, 409, self.repo),
                ({'.': ''}, 409, self.repo), ({a: 'origin/main'}, 409, a)):
            with self.subTest(bases=overrides):
                response = self.submit(bases=overrides)
                self.assertEqual(response.status_code, status, response.text)
                self.assertIn(reason, response.json()['detail'])
                self.assertEqual(self.line_names(), ['Root'])
                self.assertFalse(Path(self.repo, '.partyline-worktrees').exists())

    def test_retry_keeps_resolved_shas_and_review_preserves_starts(self):
        a = self.nested('inner')
        bases = {'.': 'main', 'inner': 'HEAD'}
        row = self.create_ok(bases=bases)
        expected = self.starts(row)
        git(a, 'commit', '-q', '--allow-empty', '-m', 'advance')
        retry = self.create_ok(bases=dict(reversed(list(bases.items()))))
        self.assertEqual(retry, row)
        for change in ({}, {'bases': {'.': 'main'}}, {'base': 'default', 'bases': bases}):
            self.assertEqual(self.submit(**change).status_code, 409)
        self.conv_id = row['conv_id']
        tip = self.commit()
        path = f'/api/conversations/{self.conv_id}'
        self.actor = self.principal(row['implementer_id'])
        result = self.client.post(path + '/request-review', json={'what': 'work', 'where': 'root'})
        self.assertEqual(result.status_code, 200, result.text)
        self.actor = self.captain
        detail = self.client.get(path + '/task').json()
        self.assertEqual([r['sha'] for r in detail['repositories']], [tip])
        self.assertEqual(detail['repositories'][0]['base_sha'], expected[self.repo])
        self.assertEqual({r['repository']: r['base_sha'] for r in detail['workspaces']}, expected)

    def test_retry_after_failed_placement_uses_reserved_commits(self):
        moved = self.behind(self.repo)
        with patch('partyline.task_workspaces._add', side_effect=WorkspaceUnavailable('interrupted')):
            failed = self.submit(base='default').json()
        self.assertIn('interrupted', failed['creation_error'])
        git(self.repo, 'remote', 'remove', 'origin')
        row = self.create_ok(base='default')
        self.assertEqual(row['conv_id'], failed['conv_id'])
        self.assertEqual(self.starts(row), {self.repo: moved})

    def assert_stale_nested(self, response):
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn('group/part (main) 1 commit behind origin/main', response.json()['detail'])
        self.assertEqual(self.line_names(), ['Root'])

    def test_partial_fetch_still_refuses_a_newly_stale_nested_head(self):
        nested = self.nested('group/part')
        moved = self.behind(nested)
        git(git(nested, 'remote', 'get-url', 'origin'), 'branch', 'other', moved)
        Path(nested, '.git/refs/remotes/origin/other.lock').touch()
        self.actor = self.captain
        self.assert_stale_nested(self.submit())
        self.assertEqual(git(nested, 'rev-parse', 'origin/main'), moved)

    def test_fetch_timeout_still_refuses_a_known_stale_nested_head(self):
        nested = self.nested('group/part')
        self.behind(nested)
        git(nested, 'fetch', '-q', 'origin')
        self.actor = self.captain
        original = checkout_health._git

        def timeout(repo, *args, **kwargs):
            if repo == nested and args[0] == 'fetch':
                raise subprocess.TimeoutExpired('git fetch', 20)
            return original(repo, *args, **kwargs)

        with patch.object(checkout_health, '_git', side_effect=timeout):
            info = checkout_health.inspect(nested)
            self.assertFalse(info.fetched)
            self.assertEqual(info.behind, 1)
            self.assert_stale_nested(self.submit())

    def test_status_timeout_preserves_stale_counts_and_marks_dirtiness_unknown(self):
        nested = self.nested('group/part')
        self.behind(nested)
        self.actor = self.captain
        original = checkout_health._git

        def timeout(repo, *args, **kwargs):
            if repo == nested and args[0] == 'status':
                raise subprocess.TimeoutExpired('git status', 5)
            return original(repo, *args, **kwargs)

        with patch.object(checkout_health, '_git', side_effect=timeout):
            response = self.submit()
            info = checkout_health.inspect(nested, fetch=False)
        self.assert_stale_nested(response)
        self.assertEqual(info.behind, 1)
        self.assertIn('working tree status unavailable', checkout_health.describe(info))

    def test_recovered_placement_replays_original_checkout_notices_once(self):
        nested = self.nested('inner')
        self.behind(nested)
        notes = Path(nested, 'notes')
        notes.write_text('dirty')
        start = git(nested, 'rev-parse', 'HEAD')
        with patch('partyline.task_workspaces._add', side_effect=WorkspaceUnavailable('interrupted')):
            failed = self.submit().json()
        self.assertIn('interrupted', failed['creation_error'])
        notes.unlink()
        git(nested, 'merge', '--ff-only', 'origin/main')
        row = self.create_ok()
        self.assertEqual(row['conv_id'], failed['conv_id'])
        self.assertEqual(self.starts(row)[nested], start)
        self.assertEqual(row['stale_repositories'][0]['repository'], nested)
        self.create_ok()
        messages = [m['body'] for m in self.db.list_messages(row['conv_id'])]
        notice, = [text for text in messages if 'base checkout: inner' in text]
        self.assertIn('STALE', notice)
        self.assertIn('1 untracked file', notice)
        self.assertIn(start, messages[0])

    def test_machine_refusal_lists_all_stale_repositories_and_skips_only_overrides(self):
        a, b = self.nested('group/a'), self.nested('group/b')
        first, second = self.behind(a), self.behind(b)
        self.actor = self.captain
        response = self.submit()
        self.assertEqual(response.status_code, 409, response.text)
        detail = response.json()['detail']
        for name in ('group/a', 'group/b'):
            self.assertIn(f'{name} (main) 1 commit behind origin/main', detail)
        for word in ('update', 'default', 'upstream', 'bases'):
            self.assertIn(word, detail)
        with patch.object(checkout_health, 'inspect', wraps=checkout_health.inspect) as inspect:
            response = self.submit(bases={'a': 'origin/main'})
            self.assertEqual(response.status_code, 409)
            self.assertNotIn('group/a', response.json()['detail'])
            self.assertIn('group/b', response.json()['detail'])
            self.assertEqual([c.args[0] for c in inspect.call_args_list], [self.repo, b])
        self.assertEqual(self.line_names(), ['Root'])
        row = self.create_ok(bases={'a': 'origin/main', b: 'origin/main'})
        self.assertEqual(row['stale_repositories'], [])
        self.assertEqual(self.starts(row), {self.repo: git(self.repo, 'rev-parse', 'HEAD'),
                                            a: first, b: second})

    def test_human_sees_all_stale_repositories_and_dirty_notices_in_plain_folder(self):
        self.repo = str(Path(self.directory.name, 'plain'))
        self.db._exec("UPDATE conversations SET cwd=? WHERE id='root'", (self.repo,))
        a, b, dirty = [self.nested(name) for name in ('a', 'b', 'dirty')]
        for repo in (a, b):
            self.behind(repo)
        Path(dirty, 'notes').write_text('uncommitted')
        row = self.create_ok()
        self.assertEqual(self.starts(row), {repo: git(repo, 'rev-parse', 'HEAD') for repo in (a, b, dirty)})
        expected = [dict(repository=p, branch='main', behind=1, upstream='origin/main') for p in (a, b)]
        self.assertEqual(row['stale_repositories'], expected)
        self.assertEqual(self.create_ok()['stale_repositories'], expected)
        self.assertEqual(self.client.get(f"/api/conversations/{row['conv_id']}/task").json()[
            'stale_repositories'], expected)
        notices = [m['body'] for m in self.db.list_messages(row['conv_id'])
                   if '☏ base checkout:' in m['body']]
        self.assertEqual(len(notices), 3)
        for name in ('a', 'b'):
            self.assertTrue(any(f'checkout: {name} ' in n and 'STALE' in n for n in notices))
        self.assertTrue(any('checkout: dirty ' in n and '1 untracked file' in n for n in notices))

    def test_mcp_advertises_and_forwards_bases(self):
        state = {'actions': ['create_task']}
        properties = catalog.slim(tools_tasks.tool_list(state)[0])['inputSchema']['properties']
        self.assertIn('default', properties['base']['enum'])
        self.assertIn({'type': 'object', 'additionalProperties': {'type': 'string'}},
                      properties['bases']['anyOf'])
        self.assertIn('default', captain_schemas.schema('create_child')['properties']['base']['enum'])
        args = dict(name='part', goal='Build', implementer='builder',
                    base='default', bases={'.': 'refs/heads/main'})
        client = SimpleNamespace(home='root', request=Mock(return_value={}))
        tools_captain.call(client, 'captain', {'op': 'create_task', 'args': args}, state)
        client.request.assert_called_once_with('POST', '/api/conversations/root/tasks', args)
