"""What a delete must not touch, must not leave behind, and must refuse before it starts."""

import os
from pathlib import Path
from unittest.mock import patch

from partyline import global_sweeps, server
from partyline.auth_guard import Principal
from partyline.conversation_erase import register_erase_route
from fastapi import HTTPException

from partyline.conversation_purge import execute_purge, purge_lines
from partyline.deleting import being_deleted, is_deleting
from partyline.media import MediaStore
from partyline.media_files import prepared_file
from partyline.purge_refs import drop_snapshot_bundles
from partyline.retirement_preview import preview
from partyline.worktree_cleanup import preserve_tip
from partyline.worktree_storage import save_snapshot
from tests.orchestrator_fixture import git
from tests.storage_cleanup_fixture import CleanupFixture


class EraseGuardsTest(CleanupFixture):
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

    def upload(self, line, content=b'abc'):
        message = self.db.add_message(line, 'owner', 'human', 'file')
        return self.media.store(line, message['id'], [prepared_file((content, 'n.txt', 'text/plain'))],
                                None, None)[0].id

    async def test_a_branch_another_checkout_has_out_survives(self):
        self.child('doomed', archived=False)
        other = self.child('neighbour', archived=False)
        git(other, 'checkout', '-q', '-b', 'host-line/doomed')
        self.assertEqual(self.erase('doomed').status_code, 200)
        self.assertIn('host-line/doomed', git(self.repo, 'branch', '--list', 'host-line/doomed'))
        self.assertTrue(other.exists())
        await global_sweeps.settled()

    async def test_task_anchor_and_preserved_worktree_refs_go_too(self):
        cwd = self.child('doomed', archived=False)
        head = git(self.repo, 'rev-parse', 'HEAD')
        git(self.repo, 'update-ref', 'refs/partyline/tasks/doomed', head)
        git(self.repo, 'update-ref', 'refs/partyline/tasks/neighbour', head)
        preserve_tip(self.repo, str(cwd), head)
        self.assertEqual(self.erase('doomed').status_code, 200)
        refs = git(self.repo, 'for-each-ref', '--format=%(refname)').splitlines()
        self.assertEqual([r for r in refs if 'doomed' in r or 'preserved-worktrees' in r], [])
        self.assertIn('refs/partyline/tasks/neighbour', refs)
        await global_sweeps.settled()

    async def test_a_plain_task_folder_is_removed_without_a_recovery_tree(self):
        plain = Path(self.repo) / '.partyline-worktrees' / 'plain-line'
        plain.mkdir(parents=True)
        (plain / 'unique').write_text('content')
        self.db.create_conversation('plain-line', 'plain-line')
        self.db._exec("UPDATE conversations SET parent_id='root',cwd=? WHERE id='plain-line'", (str(plain),))
        with patch('partyline.storage_worktrees.recover_plain') as recover:
            self.assertEqual(self.erase('plain-line').status_code, 200)
        recover.assert_not_called()
        self.assertFalse(plain.exists())
        self.assertEqual(git(self.repo, 'for-each-ref', 'refs/partyline/discarded'), '')
        await global_sweeps.settled()

    async def test_a_stopped_process_session_transcript_goes_with_the_line(self):
        self.child('doomed', archived=False)
        home = self.att('stopped', status='detached', conv='doomed')
        self.assertTrue((home / 'session.jsonl').exists())
        self.assertEqual(self.erase('doomed').status_code, 200)
        self.assertFalse(home.exists())
        await global_sweeps.settled()

    async def test_media_a_surviving_line_quotes_survives_with_that_line(self):
        self.child('doomed', archived=False)
        quoted, private = self.upload('doomed', b'quoted'), self.upload('doomed', b'private')
        self.db.add_message('root', 'someone', 'human',
                            f'forwarded from doomed\n/api/media/{quoted}/slim')
        self.assertEqual(self.erase('doomed').status_code, 200)
        found = self.media.file_for(quoted, 'original')
        self.assertIsNotNone(found)
        self.assertTrue(found[0].is_file())
        self.assertIsNone(self.media.file_for(private, 'original'))
        self.assertEqual(self.db._exec('SELECT conv_id FROM images WHERE id=?', (quoted,)).fetchone()[0],
                         'root')
        await global_sweeps.settled()

    async def test_a_blocked_subtree_changes_nothing(self):
        self.child('parent', archived=False)
        self.child('leaf', archived=False)
        self.db._exec("UPDATE conversations SET parent_id='parent' WHERE id='leaf'")
        self.att('planned', status='detached', conv='parent')
        self.plan(['planned'])
        response = self.erase('parent', include_children='true')
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIsNotNone(self.db.get_conversation('leaf'))
        self.assertIsNotNone(self.db.get_conversation('parent'))

    async def test_an_archived_child_is_previewed_and_erased_only_when_asked(self):
        self.child('parent', archived=False)
        old = self.child('old', archived=True)
        self.db._exec("UPDATE conversations SET parent_id='parent' WHERE id='old'")
        (old / 'unsaved.txt').write_text('dirty')
        self.assertEqual(self.erase('parent').status_code, 409)
        self.assertIsNotNone(self.db.get_conversation('old'))
        shown = preview(self.db, Principal(kind='user', name='person', user_id=1), 'parent', True,
                        include_archived=True)
        lines = {row['id']: row for row in shown['lines']}
        self.assertEqual(set(lines), {'old', 'parent'})
        self.assertEqual(lines['old']['git']['untracked']['count'], 1)
        response = self.erase('parent', include_children='true')
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['purged'], ['old', 'parent'])
        await global_sweeps.settled()

    async def test_forwarded_file_follows_its_new_owner_and_leaves_with_the_last_one(self):
        self.child('doomed', archived=False)
        self.child('keeper', archived=False)
        quoted = self.upload('doomed', b'quoted')
        self.db.add_message('keeper', 'someone', 'human', f'forwarded\n/api/media/{quoted}/slim')
        self.assertEqual(self.erase('doomed').status_code, 200)
        found = self.media.file_for(quoted, 'original')
        self.assertEqual(found[0].parent.name, 'keeper')
        self.assertFalse((Path(self.media.root) / 'doomed').exists())
        self.assertEqual(self.erase('keeper').status_code, 200)
        self.assertIsNone(self.media.file_for(quoted, 'original'))
        left = [p for p in Path(self.media.root).rglob('*') if p.is_file()]
        self.assertEqual(left, [])
        await global_sweeps.settled()

    async def test_a_retryable_refusal_keeps_the_upload_and_the_retry_succeeds(self):
        self.child('doomed', archived=False)
        mine = self.upload('doomed')
        sha = git(self.repo, 'rev-parse', 'HEAD')
        path = os.path.join(self.repo, '.review', 'doomed')
        git(self.repo, 'worktree', 'add', '--detach', path, sha)
        self.db._exec('INSERT INTO review_worktrees(path,conv_id,sha,created_at) VALUES(?,?,?,0)',
                      (path, 'doomed', sha))
        with patch('partyline.review_worktrees.remove_review_path', return_value=False):
            self.assertEqual(self.erase('doomed').status_code, 409)
        self.assertIsNotNone(self.media.file_for(mine, 'original'))
        self.assertEqual(self.erase('doomed').status_code, 200)
        self.assertIsNone(self.media.file_for(mine, 'original'))
        await global_sweeps.settled()

    async def test_recovery_copies_made_when_the_line_was_archived_go_on_purge(self):
        from partyline.worktree_lifecycle import archive_worktree_if_safe
        cwd = self.child('arch', archived=True)
        (cwd / 'dirty.txt').write_text('unsaved')
        archive_worktree_if_safe(self.db, 'arch')
        stem = Path(os.path.splitext(self.db.path)[0])
        self.assertTrue(git(self.repo, 'for-each-ref', 'refs/partyline/discarded'))
        self.assertTrue(list((stem / 'worktree-snapshots').rglob('manifest.json')))
        await execute_purge(self.runtime, self.media, self.db, self.db.get_conversation('arch'))
        self.assertEqual(git(self.repo, 'for-each-ref', 'refs/partyline/discarded'), '')
        self.assertEqual(list((stem / 'worktree-snapshots').rglob('manifest.json')), [])
        await global_sweeps.settled()

    async def test_a_same_named_checkout_in_another_repository_does_not_block_the_branch(self):
        self.child('doomed', archived=False)
        other = Path(self.directory.name) / 'second'
        other.mkdir()
        git(other, 'init', '-q', '-b', 'main')
        git(other, 'commit', '--allow-empty', '-qm', 'base')
        elsewhere = other / '.partyline-worktrees' / 'doomed'
        git(other, 'worktree', 'add', '-q', '-b', 'line/doomed', str(elsewhere))
        self.db.create_conversation('elsewhere', 'elsewhere')
        self.db._exec("UPDATE conversations SET cwd=? WHERE id='elsewhere'", (str(elsewhere),))
        self.assertEqual(self.erase('doomed').status_code, 200)
        self.assertEqual(git(self.repo, 'branch', '--list', 'line/doomed'), '')
        self.assertIn('line/doomed', git(other, 'branch', '--list', 'line/doomed'))
        await global_sweeps.settled()

    async def test_a_checkout_git_will_not_release_keeps_its_row_and_the_line(self):
        self.child('doomed', archived=False)
        sha = git(self.repo, 'rev-parse', 'HEAD')
        path = os.path.join(self.repo, '.review', 'doomed')
        git(self.repo, 'worktree', 'add', '--detach', path, sha)
        self.db._exec('INSERT INTO review_worktrees(path,conv_id,sha,created_at) VALUES(?,?,?,0)',
                      (path, 'doomed', sha))
        with patch('partyline.review_worktrees.remove_review_path', return_value=False):
            response = self.erase('doomed')
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn('auxiliary worktree cleanup failed', response.text)
        self.assertIsNotNone(self.db.get_conversation('doomed'))
        self.assertEqual(self.db._exec('SELECT count(*) FROM review_worktrees').fetchone()[0], 1)
        self.assertTrue(os.path.isdir(path))
        await global_sweeps.settled()

    def hold_back(self, line):
        """Give ``line`` a review checkout git will not release, so erasing it is refused."""
        sha = git(self.repo, 'rev-parse', 'HEAD')
        path = os.path.join(self.repo, '.review', line)
        git(self.repo, 'worktree', 'add', '--detach', path, sha)
        self.db._exec('INSERT INTO review_worktrees(path,conv_id,sha,created_at) VALUES(?,?,?,0)',
                      (path, line, sha))
        return patch('partyline.review_worktrees.remove_review_path', return_value=False)

    async def test_a_recipient_skipped_by_a_batch_still_keeps_the_forwarded_file(self):
        self.child('source')
        self.child('keeper')
        quoted = self.upload('source', b'quoted')
        self.db.add_message('keeper', 'someone', 'human', f'forwarded\n/api/media/{quoted}/slim')
        with self.hold_back('keeper'):
            purged, skipped = await purge_lines(self.runtime, self.media, self.db,
                                                [self.db.get_conversation('source'),
                                                 self.db.get_conversation('keeper')])
        self.assertEqual((purged, [row['id'] for row in skipped]), (['source'], ['keeper']))
        found = self.media.file_for(quoted, 'original')
        self.assertTrue(found[0].is_file())
        self.assertEqual(found[0].parent.name, 'keeper')
        await global_sweeps.settled()

    async def test_a_parent_the_subtree_erase_refuses_keeps_the_childs_forwarded_file(self):
        self.child('parent', archived=False)
        self.child('leaf', archived=False)
        self.db._exec("UPDATE conversations SET parent_id='parent' WHERE id='leaf'")
        quoted = self.upload('leaf', b'quoted')
        self.db.add_message('parent', 'someone', 'human', f'forwarded\n/api/media/{quoted}/slim')
        with self.hold_back('parent'):
            response = self.erase('parent', include_children='true')
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIsNotNone(self.db.get_conversation('parent'))
        self.assertIsNone(self.db.get_conversation('leaf'))
        self.assertTrue(self.media.file_for(quoted, 'original')[0].is_file())
        await global_sweeps.settled()

    async def test_an_interrupted_hand_over_leaves_the_original_readable_and_retries(self):
        from partyline import media_retention
        self.child('doomed', archived=False)
        self.child('keeper', archived=False)
        quoted = self.upload('doomed', b'quoted')
        extra = Path(self.media.root) / 'doomed' / 'extra.bin'
        extra.write_bytes(b'variant')
        self.db._exec("UPDATE images SET thumb_path='doomed/extra.bin' WHERE id=?", (quoted,))
        self.db.add_message('keeper', 'someone', 'human', f'forwarded\n/api/media/{quoted}/slim')
        real, calls = media_retention._stage, []

        def second_refuses(source, target):
            calls.append(target)
            if len(calls) == 2:
                raise OSError('disk refused')
            return real(source, target)

        with patch.object(media_retention, '_stage', second_refuses), self.assertRaises(OSError):
            self.media.delete_conversation('doomed')
        self.assertEqual(self.db._exec('SELECT conv_id FROM images WHERE id=?', (quoted,)).fetchone()[0],
                         'doomed')
        self.assertTrue(self.media.file_for(quoted, 'original')[0].is_file())
        self.assertEqual([p.name for p in (Path(self.media.root) / 'keeper').glob('*') if p.is_file()], [])
        self.media.delete_conversation('doomed')
        found = self.media.file_for(quoted, 'original')
        self.assertEqual(found[0].parent.name, 'keeper')
        self.assertTrue((Path(self.media.root) / 'keeper' / 'extra.bin').is_file())
        self.assertFalse((Path(self.media.root) / 'doomed').exists())
        await global_sweeps.settled()

    async def test_a_snapshot_is_removed_only_for_the_line_that_made_it(self):
        cwd = self.child('first', archived=False)
        (cwd / 'dirty.txt').write_text('unsaved')
        save_snapshot(self.db, self.repo, str(cwd), 'first')
        save_snapshot(self.db, self.repo, str(cwd), None)  # saved before manifests named a line
        drop_snapshot_bundles(self.db, self.repo, 'second', [str(cwd)])
        stem = Path(os.path.splitext(self.db.path)[0])
        self.assertEqual(len(list((stem / 'worktree-snapshots').rglob('manifest.json'))), 2)
        drop_snapshot_bundles(self.db, self.repo, 'first', [str(cwd)])
        left = list((stem / 'worktree-snapshots').rglob('manifest.json'))
        self.assertEqual(len(left), 1)
        self.assertIsNone(__import__('json').loads(left[0].read_text()).get('line'))

    async def test_a_git_refusal_comes_before_the_upload_is_removed(self):
        self.child('doomed', archived=False)
        mine = self.upload('doomed')
        refusal = HTTPException(409, 'could not delete ref')
        with patch('partyline.conversation_purge.clear_refs', side_effect=refusal):
            self.assertEqual(self.erase('doomed').status_code, 409)
        self.assertIsNotNone(self.db.get_conversation('doomed'))
        self.assertTrue(self.media.file_for(mine, 'original')[0].is_file())
        self.assertEqual(self.erase('doomed').status_code, 200)
        self.assertIsNone(self.media.file_for(mine, 'original'))
        await global_sweeps.settled()

    async def test_a_locked_branch_is_refused_before_the_checkout_is_touched(self):
        cwd = self.child('doomed', archived=False)
        (cwd / 'unique.txt').write_text('only copy')
        mine = self.upload('doomed')
        lock = Path(self.repo) / '.git' / 'refs' / 'heads' / 'line' / 'doomed.lock'
        lock.write_text('')
        response = self.erase('doomed')
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn('retry the delete', response.text)
        self.assertEqual((cwd / 'unique.txt').read_text(), 'only copy')
        self.assertIsNotNone(self.db.get_conversation('doomed'))
        self.assertTrue(self.media.file_for(mine, 'original')[0].is_file())
        lock.unlink()
        self.assertEqual(self.erase('doomed').status_code, 200)
        self.assertEqual(git(self.repo, 'branch', '--list', 'line/doomed'), '')
        await global_sweeps.settled()

    async def test_a_recipient_erased_after_the_scan_is_not_given_the_file(self):
        self.child('source', archived=False)
        self.child('gone', archived=False)
        self.child('stays', archived=False)
        quoted = self.upload('source', b'quoted')
        for line in ('gone', 'stays'):
            self.db.add_message(line, 'someone', 'human', f'forwarded\n/api/media/{quoted}/slim')
        stale = self.media.forwarded_elsewhere({'source'})
        self.assertEqual(self.erase('gone').status_code, 200)
        await execute_purge(self.runtime, self.media, self.db, self.db.get_conversation('source'),
                            shared=stale)
        found = self.media.file_for(quoted, 'original')
        self.assertEqual(found[0].parent.name, 'stays')
        self.assertFalse((Path(self.media.root) / 'gone').exists())
        await global_sweeps.settled()

    async def test_a_file_handed_on_keeps_its_other_readers(self):
        for line in ('source', 'first', 'second'):
            self.child(line, archived=False)
        quoted = self.upload('source', b'quoted')
        for line in ('first', 'second'):
            self.db.add_message(line, 'someone', 'human', f'forwarded\n/api/media/{quoted}/slim')
        self.assertEqual(self.erase('source').status_code, 200)
        self.assertEqual(self.erase('first').status_code, 200)
        self.assertEqual(self.media.file_for(quoted, 'original')[0].parent.name, 'second')
        await global_sweeps.settled()

    async def test_uploads_rows_and_temp_go_as_one_step_under_the_erase_lock(self):
        from partyline import conversation_purge
        self.child('doomed', archived=False)
        seen = []
        real = self.media.delete_conversation
        self.media.delete_conversation = lambda *a, **k: (seen.append(conversation_purge._OWNED.locked()),
                                                            real(*a, **k))[1]
        self.assertEqual(self.erase('doomed').status_code, 200)
        self.assertEqual(seen, [True])
        await global_sweeps.settled()

    async def test_a_forward_committed_after_the_scan_still_keeps_the_file(self):
        self.child('doomed', archived=False)
        self.child('reader', archived=False)
        quoted = self.upload('doomed', b'quoted')
        stale = self.media.forwarded_elsewhere({'doomed'})
        self.db.add_message('reader', 'someone', 'human', f'forwarded\n/api/media/{quoted}/slim')
        await execute_purge(self.runtime, self.media, self.db, self.db.get_conversation('doomed'),
                            shared=stale)
        found = self.media.file_for(quoted, 'original')
        self.assertEqual(found[0].parent.name, 'reader')
        self.assertTrue(found[0].is_file())
        await global_sweeps.settled()

    async def test_a_line_being_deleted_cannot_be_forwarded_from(self):
        from partyline.message_forward import forward_router
        self.app.include_router(forward_router(self.runtime))
        self.child('doomed', archived=False)
        self.child('reader', archived=False)
        message = self.db.add_message('doomed', 'owner', 'human', 'hello')
        url = f"/api/conversations/doomed/messages/{message['id']}/forward"
        self.db.retiring_lines = {'doomed'}
        self.assertEqual(self.client.post(url, json={'to': 'reader'}).status_code, 409)
        self.db.retiring_lines = set()
        self.assertEqual(self.client.post(url, json={'to': 'reader'}).status_code, 200)

    async def test_a_line_being_purged_cannot_be_restored(self):
        from unittest.mock import AsyncMock
        from partyline.conversation_routes import register_conversation_routes
        register_conversation_routes(self.app, self.runtime, self.media, None, {}, {}, AsyncMock())
        self.child('doomed')
        url = '/api/conversations/doomed/restore'
        with being_deleted(self.db, ['doomed']):
            response = self.client.post(url)
            self.assertEqual(response.status_code, 409, response.text)
            self.assertIsNotNone(self.db.get_conversation('doomed')['archived_at'])
        self.assertEqual(self.client.post(url).status_code, 200)
        self.assertIsNone(self.db.get_conversation('doomed')['archived_at'])

    async def test_a_known_lock_is_refused_before_any_recovery_data_goes(self):
        cwd = self.child('doomed', archived=False)
        (cwd / 'unique.txt').write_text('only copy')
        head = git(self.repo, 'rev-parse', 'HEAD')
        git(self.repo, 'update-ref', 'refs/partyline/discarded/audit/doomed/head', head)
        save_snapshot(self.db, self.repo, str(cwd), 'doomed')
        (Path(self.repo) / '.git' / 'refs' / 'heads' / 'line' / 'doomed.lock').write_text('')
        self.assertEqual(self.erase('doomed').status_code, 409)
        self.assertIn('refs/partyline/discarded/audit/doomed/head',
                      git(self.repo, 'for-each-ref', '--format=%(refname)'))
        stem = Path(os.path.splitext(self.db.path)[0])
        self.assertEqual(len(list((stem / 'worktree-snapshots').rglob('manifest.json'))), 1)

    async def test_a_lock_on_the_parent_refuses_the_whole_subtree_before_the_child_goes(self):
        self.child('parent', archived=False)
        leaf = self.child('leaf', archived=False)
        self.db._exec("UPDATE conversations SET parent_id='parent' WHERE id='leaf'")
        (Path(self.repo) / '.git' / 'refs' / 'heads' / 'line' / 'parent.lock').write_text('')
        response = self.erase('parent', include_children='true')
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIsNotNone(self.db.get_conversation('leaf'))
        self.assertTrue(leaf.exists())

    async def test_archive_purges_hold_the_forward_guard_until_they_finish(self):
        self.child('one')
        self.child('two')
        seen = []
        real = self.media.delete_conversation

        def watch(conv_id, shared=None):
            seen.append((conv_id, is_deleting(self.db, conv_id)))
            return real(conv_id, shared)

        self.media.delete_conversation = watch
        await execute_purge(self.runtime, self.media, self.db, self.db.get_conversation('one'))
        self.assertEqual(seen, [('one', True)])
        self.assertFalse(is_deleting(self.db, 'one'))
        await purge_lines(self.runtime, self.media, self.db, [self.db.get_conversation('two')])
        self.assertEqual(seen[1], ('two', True))
        self.assertFalse(is_deleting(self.db, 'two'))
        await global_sweeps.settled()

    async def test_overlapping_purges_of_one_line_keep_it_marked_until_the_last_ends(self):
        with being_deleted(self.db, ['one']):
            with being_deleted(self.db, ['one', 'two']):
                self.assertTrue(is_deleting(self.db, 'two'))
            self.assertTrue(is_deleting(self.db, 'one'))
            self.assertFalse(is_deleting(self.db, 'two'))
        self.assertFalse(is_deleting(self.db, 'one'))
        self.db.retiring_lines = {'live'}
        self.assertTrue(is_deleting(self.db, 'live'))
