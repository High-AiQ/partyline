"""Inventory query and path resolution bounds at realistic history sizes."""

import os
from unittest.mock import patch

from partyline import storage_worktree_inventory as inventory, storage_worktrees as worktrees
from partyline.storage_cleanup import result
from partyline.storage_details import details
from partyline.storage_worktree_protection import ProtectionSnapshot
from tests.storage_cleanup_fixture import CleanupFixture


class WorktreeInventoryPerformanceTest(CleanupFixture):
    def test_inventory_and_protection_scale_with_candidates_and_current_owners(self):
        count = 500
        owners = [os.path.join(self.repo, '.partyline-worktrees', f'line-{n}') for n in range(count)]
        paths = [os.path.join(path, 'nested') for path in owners]
        self.db._exec("UPDATE conversations SET cwd=NULL WHERE id='root'")
        with self.db.lock, self.db.conn:
            self.db.conn.executemany(
                'INSERT INTO conversations(id,name,cwd,created_at,archived_at) VALUES(?,?,?,?,?)',
                [(f'owner-{n}', f'owner-{n}', cwd, 0, 1) for n, cwd in enumerate(owners)]
                + [(f'open-{n}', f'open-{n}', cwd + '-open', 0, None) for n, cwd in enumerate(owners)],
            )
            self.db.conn.executemany(
                "INSERT INTO attachments(id,conv_id,name,cwd,status,adapter,command,created_at) "
                "VALUES(?,'root',?,?,'exited','fake','[]',0)",
                [(f'old-{n}', f'old-{n}', paths[n % count]) for n in range(3000)],
            )
            self.db.conn.executemany(
                "INSERT INTO storage_cleanup_kept VALUES(?,'keep decision',1)", [(path,) for path in paths],
            )
        with (
            patch.object(inventory, 'registrations', return_value=dict.fromkeys(paths)),
            patch.object(inventory, 'managed_root', wraps=inventory.managed_root) as managed,
            patch.object(os.path, 'realpath', wraps=os.path.realpath) as canonical,
            patch.object(self.db, '_exec', wraps=self.db._exec) as sql,
            patch('partyline.storage_details.repositories', return_value=[]),
            patch('partyline.storage_details.kept_reason', return_value=None),
        ):
            entries = inventory.candidates(self.db)
            self.assertEqual({path: owner['id'] for _, path, owner in entries},
                             {path: f'owner-{n}' for n, path in enumerate(paths)})
            self.assertLess(managed.call_count, 7 * count)
            self.assertLess(canonical.call_count, 5 * count)
            canonical.reset_mock()
            sql.reset_mock()
            listing = details(self.db, now=0)
            self.assertEqual(len(listing.kept), count)
            self.assertEqual({item.reason for item in listing.kept}, {'keep decision'})
            self.assertLess(sql.call_count, 5 * count)
            self.assertLess(canonical.call_count, 7 * count)

            canonical.reset_mock()
            sql.reset_mock()
            self.assertIsNone(worktrees.in_use(self.db, paths[0]))
            self.assertLessEqual(canonical.call_count, 2)
            self.assertEqual(sql.call_count, 2)

            report = result()
            with patch.object(worktrees, 'protected', side_effect=AssertionError('rechecking a kept path')):
                worktrees.clean_worktrees(self.db, report)
            self.assertEqual(len(report['skipped']), count)

    def test_live_and_restart_planned_paths_and_open_descendants_are_indexed(self):
        root = os.path.join(self.repo, '.partyline-worktrees', 'candidate')
        self.db._exec("UPDATE conversations SET cwd=NULL WHERE id='root'")
        self.att('planned', cwd=os.path.join(root, 'work'))
        self.plan(['planned'])
        self.assertEqual(worktrees.in_use(self.db, root), 'in the saved restart plan')

        self.db.create_conversation('open', 'Open')
        self.db._exec("UPDATE conversations SET cwd=? WHERE id='open'", (os.path.join(root, 'nested'),))
        snapshot = ProtectionSnapshot(self.db)
        self.assertEqual(worktrees.protected(self.db, root, snapshot=snapshot), 'belongs to an open line')
        self.assertEqual(worktrees.protected(self.db, root, {'id': 'open'}, purging=True, snapshot=snapshot),
                         'in the saved restart plan')

        self.db.archive_conversation('open')
        self.db._exec("DELETE FROM restart_plan")
        self.db._exec("UPDATE attachments SET status='starting' WHERE id='planned'")
        self.assertEqual(worktrees.protected(self.db, root), 'its process is running')

    def test_removal_rechecks_a_workspace_adopted_during_recovery(self):
        path = self.child('adopted-during-recovery')

        def adopt(*args, **kwargs):
            self.db.restore_conversation('adopted-during-recovery')
            return None

        with patch.object(worktrees, 'recover', side_effect=adopt):
            report = result()
            worktrees.clean_worktrees(self.db, report)
        self.assertTrue(path.is_dir())
        self.assertIn('belongs to an open line', [item['reason'] for item in report['skipped']])
