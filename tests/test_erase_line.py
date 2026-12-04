"""Deleting a line erases it for good: live processes, rows, uploads, worktrees, branch."""

import asyncio
import os
from pathlib import Path
from unittest.mock import patch

from partyline import global_sweeps, server
from partyline.attachment_tmp import attachment_tmp_dir
from partyline import purge_timing
from partyline.conversation_erase import register_erase_route
from partyline.conversation_purge import execute_purge, execute_purge_all_archived
from partyline.line_rows import BY_ATTACHMENT, BY_LINE
from partyline.media import MediaStore
from partyline.media_files import prepared_file
from tests.orchestrator_fixture import git
from tests.storage_cleanup_fixture import CleanupFixture


class EraseLineTest(CleanupFixture):
    def setUp(self):
        super().setUp()
        self.media = MediaStore(self.db, Path(self.directory.name) / 'media')
        patcher = patch.object(server, 'media', self.media, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        register_erase_route(self.app, lambda: server)
        patcher = patch.dict(os.environ, {'PARTYLINE_TMP_BASE': str(Path(self.directory.name) / 'tmp')})
        patcher.start()
        self.addCleanup(patcher.stop)

    def erase(self, line, **params):
        return self.client.delete(f'/api/conversations/{line}/erase', params=params)

    REQUIRED = {'captain_handovers': {'state': 'offered'}, 'task_reviews': {'status': 'implementing'},
                'lead_heartbeat': {'singleton': 1}, 'line_resource_claims': {}}

    def seed(self, table, **values):
        """One row with every required column filled, so each table can be checked for leftovers."""
        columns = self.db._exec(f'PRAGMA table_info({table})').fetchall()
        values = {**self.REQUIRED.get(table, {}), **values}
        row = {}
        for column in columns:
            name = column['name']
            if name in values:
                row[name] = values[name]
            elif column['notnull'] and column['dflt_value'] is None:
                row[name] = '' if 'CHAR' in column['type'].upper() or 'TEXT' in column['type'].upper() else 0
        self.db._exec(f"INSERT OR IGNORE INTO {table}({','.join(row)}) VALUES({','.join('?' * len(row))})",
                      tuple(row.values()))

    def count(self, table, column, value):
        return self.db._exec(f'SELECT count(*) FROM {table} WHERE {column}=?', (value,)).fetchone()[0]

    def upload(self, line, content=b'abc'):
        message = self.db.add_message(line, 'owner', 'human', 'file')
        file = prepared_file((content, 'name.txt', 'text/plain'))
        return self.media.store(line, message['id'], [file], None, None)[0].id

    async def test_live_line_with_live_process_loses_every_row_file_and_worktree(self):
        cwd = self.child('doomed', archived=False)
        (cwd / 'unsaved.txt').write_text('dirty')
        self.att('worker', status='running', conv='doomed', cwd=str(cwd))
        await self.start(self.db.get_attachment('worker'))
        self.db.add_message('doomed', 'someone', 'human', 'hello')
        mine = self.upload('doomed')
        other = self.upload('root')
        sha = git(self.repo, 'rev-parse', 'HEAD')
        auxiliary = {}
        for folder, table in (('.review', 'review_worktrees'), ('.scratch', 'scratch_worktrees')):
            auxiliary[table] = os.path.join(self.repo, folder, 'doomed')
            git(self.repo, 'worktree', 'add', '--detach', auxiliary[table], sha)
            self.seed(table, path=auxiliary[table], conv_id='doomed', sha=sha)
        for table, column in BY_LINE:
            if table not in auxiliary:
                self.seed(table, **{column: 'doomed'})
        for table in BY_ATTACHMENT:
            self.seed(table, attachment_id='worker')
        self.db._exec("INSERT INTO message_pins(conv_id,message_id,created_at) VALUES('doomed',1,0)")
        tmp = attachment_tmp_dir('worker')
        tmp.mkdir(parents=True)
        (tmp / 'scratch').write_text('x')
        stopped = []
        adapter = self.runtime.live['worker']
        original = adapter.stop

        async def stop():
            stopped.append('worker')
            await original()

        adapter.stop = stop

        response = self.erase('doomed')

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['purged'], ['doomed'])
        self.assertEqual(stopped, ['worker'])
        self.assertNotIn('worker', self.runtime.live)
        self.assertIsNone(self.db.get_conversation('doomed'))
        self.assertIsNone(self.db.get_attachment('worker'))
        for table, column in BY_LINE:
            self.assertEqual(self.count(table, column, 'doomed'), 0, table)
        for table in BY_ATTACHMENT:
            self.assertEqual(self.count(table, 'attachment_id', 'worker'), 0, table)
        for table in ('messages', 'message_pins', 'images'):
            self.assertEqual(self.count(table, 'conv_id', 'doomed'), 0, table)
        self.assertFalse(cwd.exists())
        for path in auxiliary.values():
            self.assertFalse(os.path.exists(path))
        self.assertEqual(git(self.repo, 'branch', '--list', 'line/doomed'), '')
        self.assertFalse((Path(self.media.root) / 'doomed').exists())
        self.assertIsNotNone(self.media.file_for(other, 'original'))
        self.assertIsNone(self.media.file_for(mine, 'original'))
        self.assertFalse(tmp.exists())
        await global_sweeps.settled()

    async def test_retirement_audit_outlives_the_line(self):
        self.child('audited', archived=False)
        self.db._exec("INSERT INTO retirement_audit(id,principal,target,decision,evidence,recovery,"
                      "created_at) VALUES('a','{}','audited','completed','{}','{}',0)")
        self.assertEqual(self.erase('audited').status_code, 200)
        self.assertEqual(self.count('retirement_audit', 'target', 'audited'), 1)

    async def test_subtree_goes_deepest_first_and_siblings_survive(self):
        self.child('parent', archived=False)
        self.db.create_conversation('leaf', 'leaf')
        self.db._exec("UPDATE conversations SET parent_id='parent' WHERE id='leaf'")
        self.db.create_conversation('bystander', 'bystander')
        order = []
        original = server.runtime.db.delete_conversation

        def record(conv_id):
            order.append(conv_id)
            return original(conv_id)

        with patch.object(self.db, 'delete_conversation', side_effect=record):
            self.assertEqual(self.erase('parent').status_code, 409)  # children need the flag
            response = self.erase('parent', include_children='true')
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(order, ['leaf', 'parent'])
        self.assertEqual(response.json()['purged'], ['leaf', 'parent'])
        self.assertIsNotNone(self.db.get_conversation('bystander'))
        self.runtime.broadcast_all.assert_awaited()
        await global_sweeps.settled()

    async def test_a_machine_credential_gets_403_and_nothing_is_touched(self):
        cwd = self.child('safe', archived=False)
        self.actor = self.captain
        response = self.erase('safe')
        self.assertEqual(response.status_code, 403)
        self.assertIsNotNone(self.db.get_conversation('safe'))
        self.assertTrue(cwd.exists())

    async def test_the_shared_sweep_runs_once_in_the_background_for_a_batch(self):
        for n in range(3):
            self.child(f'old{n}')
        swept = []
        with patch.object(global_sweeps, 'sweep', side_effect=lambda db: swept.append(1)):
            result = await execute_purge_all_archived(self.runtime, self.media, self.db)
            await global_sweeps.settled()
        self.assertEqual(len(result['purged']), 3)
        self.assertEqual(swept, [1])

    async def test_a_request_during_a_sweep_earns_one_more_pass(self):
        gate = asyncio.Event()
        passes = []

        async def slow(function, db):
            passes.append(function)
            await gate.wait()

        with patch.object(global_sweeps.asyncio, 'to_thread', side_effect=slow):
            first = global_sweeps.request_sweep(self.db)
            await asyncio.sleep(0)
            self.assertIs(global_sweeps.request_sweep(self.db), first)
            self.assertIs(global_sweeps.request_sweep(self.db), first)
            gate.set()
            await global_sweeps.settled()
        self.assertEqual(len(passes), 2)

    async def test_slow_steps_are_logged_by_name_with_the_line(self):
        ticks = iter([0.0, 0.6, 1.0, 1.1])
        with patch.object(purge_timing, 'clock', side_effect=lambda: next(ticks)):
            with self.assertLogs(purge_timing.logger, 'WARNING') as logs:
                with purge_timing.purge_step('reap_legacy_temp', 'line-1'):
                    pass
                with purge_timing.purge_step('media', 'line-1'):
                    pass
        self.assertEqual(logs.output, [
            'WARNING:partyline.purge_timing:purge step reap_legacy_temp took 600 ms line=line-1'])

    async def test_a_purge_leaves_global_sweeps_out_of_the_request(self):
        self.child('quick', archived=False)
        with patch('partyline.global_sweeps.reap_legacy_temp') as legacy:
            await execute_purge(self.runtime, self.media, self.db, self.db.get_conversation('quick'),
                                sweep=False)
        legacy.assert_not_called()

    async def test_unmerged_work_leaves_no_recovery_copy(self):
        cwd = self.child('unmerged', archived=False)
        git(cwd, 'commit', '--allow-empty', '-qm', 'only here')
        (cwd / 'dirty.txt').write_text('unsaved')
        self.assertEqual(self.erase('unmerged').status_code, 200)
        self.assertEqual(git(self.repo, 'branch', '--list', 'line/unmerged'), '')
        self.assertFalse(cwd.exists())
        self.assertEqual(git(self.repo, 'for-each-ref', 'refs/partyline/discarded'), '')
        await global_sweeps.settled()

    async def test_existing_recovery_refs_and_sibling_branches_go_with_the_line(self):
        cwd = self.child('earlier', archived=False)
        other = self.child('other-line', archived=False)
        head = git(self.repo, 'rev-parse', 'HEAD')
        for line, branch in (('earlier', 'earlier'), ('other-line', 'other-line')):
            for kind in ('snapshot', 'head'):
                git(self.repo, 'update-ref', f'refs/partyline/discarded/audit1/{line}/{kind}', head)
            for prefix in ('host-line', 'mirror-line'):
                git(self.repo, 'update-ref', f'refs/heads/{prefix}/{branch}', head)
        self.assertEqual(self.erase('earlier').status_code, 200)
        refs = git(self.repo, 'for-each-ref', '--format=%(refname)').splitlines()
        self.assertEqual([r for r in refs if '/earlier' in r or '/earlier/' in r], [])
        self.assertIn('refs/partyline/discarded/audit1/other-line/snapshot', refs)
        self.assertIn('refs/heads/host-line/other-line', refs)
        self.assertTrue(other.exists() and not cwd.exists())
        await global_sweeps.settled()
