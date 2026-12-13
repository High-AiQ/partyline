"""Fence mirrors of retired lines and exited legacy attachment folders are reclaimed."""

import hashlib
import os
from pathlib import Path
from unittest.mock import patch

from partyline import git_fence, storage_cleanup as gc, storage_lfs_rescue
from partyline.storage_fence_inventory import retention
from partyline.storage_fences import clean_fences, owners, preserve
from partyline.storage_recovery_space import RecoverySpaceError
from tests.orchestrator_fixture import git
from tests.storage_cleanup_fixture import CleanupFixture


class MirrorFixture(CleanupFixture):
    def mirror_for(self, line, path, tip=True):
        """A real line-keyed mirror whose line branch names a commit only it holds."""
        from partyline.git_fence_root import refresh
        common = git(self.repo, 'rev-parse', '--path-format=absolute', '--git-common-dir')
        mirror = Path(git_fence.refresh_mirror(common, git(path, 'rev-parse', '--absolute-git-dir'), line))
        refresh(common, str(mirror))
        if tip:
            git(path, 'commit', '--allow-empty', '-qm', 'unpublished ' + line)
            target = mirror / 'refs' / 'heads' / 'line' / line
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(git(path, 'rev-parse', 'HEAD') + '\n')
            git(self.repo, 'update-ref', 'refs/heads/line/' + line, git(self.repo, 'rev-parse', 'main'))
        return mirror

    def anchored(self):
        return git(self.repo, 'for-each-ref', '--format=%(objectname)', 'refs/partyline/discarded')


class FenceReclaimTest(MirrorFixture):
    def test_archived_line_mirror_is_reclaimed_after_anchoring_its_tip(self):
        path = self.child('retired')
        mirror = self.mirror_for('retired', path)
        tip = git(path, 'rev-parse', 'HEAD')
        report = gc.cleanup(self.db, line=self.db.get_conversation('retired'))
        self.assertFalse(mirror.exists(), report)
        self.assertFalse(mirror.parent.exists())
        self.assertIn(tip, self.anchored())

    def test_open_line_mirror_is_kept_by_every_sweep(self):
        path = self.child('open', archived=False)
        mirror = self.mirror_for('open', path)
        gc.cleanup(self.db)
        self.assertTrue(mirror.exists())
        self.assertEqual(retention(self.db, mirror.parent), 'line still exists')

    def test_archived_line_with_a_live_or_planned_attachment_keeps_its_mirror(self):
        path = self.child('busy')
        mirror = self.mirror_for('busy', path)
        self.att('busy-live', status='running', conv='busy', cwd=str(path))
        report = gc.cleanup(self.db, line=self.db.get_conversation('busy'))
        self.assertTrue(mirror.exists(), report)
        self.db._exec("UPDATE attachments SET status='detached' WHERE id='busy-live'")
        self.plan(['busy-live'])
        self.assertIn('restart-planned', retention(self.db, mirror.parent))
        self.assertTrue(mirror.exists())

    def test_restored_line_is_kept_again(self):
        path = self.child('revived')
        mirror = self.mirror_for('revived', path, tip=False)
        self.assertIsNone(retention(self.db, mirror.parent))
        self.db.restore_conversation('revived')
        self.assertEqual(retention(self.db, mirror.parent), 'line still exists')

    def test_line_restored_during_preservation_keeps_its_mirror(self):
        path = self.child('flipped')
        mirror = self.mirror_for('flipped', path)
        line = self.db.get_conversation('flipped')
        real = preserve

        def restore_then_preserve(*args):
            reason = real(*args)
            self.db.restore_conversation('flipped')
            return reason

        with patch('partyline.storage_fences.preserve', side_effect=restore_then_preserve):
            report = gc.cleanup(self.db, line=line)
        self.assertTrue(mirror.exists(), report)

    def test_purge_ignores_the_live_row_but_a_plain_line_cleanup_does_not(self):
        path = self.child('purging', archived=False)
        mirror = self.mirror_for('purging', path, tip=False)
        line = self.db.get_conversation('purging')
        self.assertEqual(retention(self.db, mirror.parent, line), 'line still exists')
        self.assertIsNone(retention(self.db, mirror.parent, line, purging=True))

    def test_full_sweep_reclaims_archived_mirror_too(self):
        path = self.child('swept')
        mirror = self.mirror_for('swept', path)
        tip = git(path, 'rev-parse', 'HEAD')
        report = gc.cleanup(self.db)
        self.assertFalse(mirror.exists(), report)
        self.assertIn(tip, self.anchored())

    def test_exited_legacy_attachment_folder_is_reclaimed_on_an_open_line(self):
        name = next(iter(owners(self.db)))
        self.att('exited-legacy', status='detached', conv='root')
        self.att('live-legacy', status='running', conv='root')
        self.att('planned-legacy', status='detached', conv='root')
        self.plan(['planned-legacy'])
        folders = {}
        for ident in ('exited-legacy', 'live-legacy', 'planned-legacy'):
            folders[ident] = self.sessions / 'fence' / ident / name
            folders[ident].mkdir(parents=True)
            git(self.repo, 'clone', '--bare', '--no-hardlinks', self.repo, str(folders[ident]))
        report = gc.cleanup(self.db)
        self.assertFalse(folders['exited-legacy'].exists(), report)
        self.assertTrue(folders['live-legacy'].exists())
        self.assertTrue(folders['planned-legacy'].exists())
        self.assertTrue((self.sessions / 'fence' / 'root').parent.exists())

    def test_open_line_keyed_mirrors_spawn_no_git(self):
        name = next(iter(owners(self.db)))
        for n in range(200):
            self.db.create_conversation(f'open-{n}', f'open-{n}')
            (self.sessions / 'fence' / f'open-{n}' / name).mkdir(parents=True)
        report = gc.result()
        with patch('subprocess.run', side_effect=AssertionError('git spawned')), \
                patch('subprocess.Popen', side_effect=AssertionError('git spawned')):
            clean_fences(self.db, report)
        self.assertEqual(report['skipped'], [])
        self.assertEqual(sum(item['count'] for item in report['retained_mirrors']), 200)


class PrivateLfsStoreRescueTest(MirrorFixture):
    """A pre-share mirror's private LFS objects reach the repository before deletion."""

    def blob(self, root, data):
        oid = hashlib.sha256(data).hexdigest()
        path = Path(root) / 'lfs' / 'objects' / oid[:2] / oid[2:4] / oid
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def setUp(self):
        super().setUp()
        self.line_path = self.child('lfs-line')
        self.mirror = self.mirror_for('lfs-line', self.line_path)
        self.common = git(self.repo, 'rev-parse', '--path-format=absolute', '--git-common-dir')

    def clean(self):
        return gc.cleanup(self.db, line=self.db.get_conversation('lfs-line'))

    def test_unique_blobs_are_copied_and_duplicates_are_freed(self):
        unique = self.blob(self.mirror, b'unpushed payload')
        shared = self.blob(self.mirror, b'already shared')
        existing = self.blob(self.common, b'already shared')
        existing.write_bytes(b'already shared')
        (self.mirror / 'lfs' / 'tmp').mkdir()
        (self.mirror / 'lfs' / 'tmp' / 'partial').write_bytes(b'staging')
        report = self.clean()
        self.assertFalse(self.mirror.exists(), report)
        rescued = Path(self.common) / unique.relative_to(self.mirror)
        self.assertEqual(rescued.read_bytes(), b'unpushed payload')
        kept = Path(self.common) / shared.relative_to(self.mirror)
        self.assertEqual(kept.read_bytes(), b'already shared')
        self.assertFalse((Path(self.common) / 'lfs' / 'tmp').exists())

    def conflict(self, make):
        private = self.blob(self.mirror, b'content')
        target = Path(self.common) / private.relative_to(self.mirror)
        make(target)
        report = self.clean()
        self.assertTrue(self.mirror.exists(), report)
        self.assertTrue(private.exists())
        self.assertTrue(any('conflicting' in item['reason'] for item in report['skipped']), report)
        return target

    def test_corrupt_existing_object_is_never_trusted_or_overwritten(self):
        def corrupt(target):
            target.parent.mkdir(parents=True)
            target.write_bytes(b'host copy is damaged')
        target = self.conflict(corrupt)
        self.assertEqual(target.read_bytes(), b'host copy is damaged')

    def test_directory_or_dangling_link_in_the_way_keeps_the_mirror(self):
        def directory(target):
            target.mkdir(parents=True)
        self.assertTrue(self.conflict(directory).is_dir())

    def test_dangling_link_in_the_way_keeps_the_mirror(self):
        def dangling(target):
            target.parent.mkdir(parents=True)
            target.symlink_to(Path(self.directory.name) / 'nowhere')
        self.assertTrue(self.conflict(dangling).is_symlink())

    def test_symbolic_parent_keeps_the_mirror(self):
        elsewhere = Path(self.directory.name) / 'elsewhere'
        elsewhere.mkdir()

        def linked(target):
            target.parent.parent.mkdir(parents=True)
            target.parent.symlink_to(elsewhere)
        self.conflict(linked)
        self.assertEqual(os.listdir(elsewhere), [])

    def test_competing_entry_that_vanishes_keeps_the_mirror(self):
        private = self.blob(self.mirror, b'content')
        with patch.object(storage_lfs_rescue, '_supported', return_value=True), \
                patch('os.link', side_effect=FileExistsError) as link:
            report = self.clean()
        link.assert_called()  # the collision branch really ran
        self.assertTrue(self.mirror.exists(), report)
        self.assertTrue(private.exists())
        self.assertFalse((Path(self.common) / private.relative_to(self.mirror)).exists())

    def test_short_writes_are_completed(self):
        private = self.blob(self.mirror, b'payload ' * 50)
        write = os.write
        with patch('os.write', side_effect=lambda fd, data: write(fd, bytes(data)[:7])):
            report = self.clean()
        self.assertFalse(self.mirror.exists(), report)
        copied = Path(self.common) / private.relative_to(self.mirror)
        self.assertEqual(copied.read_bytes(), b'payload ' * 50)

    def test_a_truncated_copy_is_never_published(self):
        private = self.blob(self.mirror, b'payload ' * 50)
        with patch('os.write', side_effect=lambda fd, data: len(data)):  # claims success, writes nothing
            report = self.clean()
        self.assertTrue(self.mirror.exists(), report)
        self.assertTrue(private.exists())
        self.assertFalse((Path(self.common) / private.relative_to(self.mirror)).exists())

    def test_cache_does_not_hide_a_vanished_shared_copy(self):
        private = self.blob(self.mirror, b'payload')
        target = Path(self.common) / private.relative_to(self.mirror)
        storage_lfs_rescue.rescue(str(self.mirror), self.common, trust_cache=True)
        self.assertEqual(target.read_bytes(), b'payload')
        target.unlink()
        storage_lfs_rescue.rescue(str(self.mirror), self.common, trust_cache=True)
        self.assertEqual(target.read_bytes(), b'payload')

    def test_cache_does_not_hide_a_same_size_replacement(self):
        private = self.blob(self.mirror, b'payload')
        target = Path(self.common) / private.relative_to(self.mirror)
        storage_lfs_rescue.rescue(str(self.mirror), self.common, trust_cache=True)
        stat = target.stat()
        target.write_bytes(b'PAYLOAD')  # same size, then the times are put back
        os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        with self.assertRaises(ValueError):
            storage_lfs_rescue.rescue(str(self.mirror), self.common, trust_cache=True)
        self.assertEqual(private.read_bytes(), b'payload')

    def test_an_overlapping_rescue_evicting_the_cache_entry_is_harmless(self):
        self.blob(self.mirror, b'payload')
        storage_lfs_rescue.rescue(str(self.mirror), self.common, trust_cache=True)
        real = storage_lfs_rescue._shared_state

        def evicted(*args):
            storage_lfs_rescue._ADOPTED.clear()  # another thread's uncached rescue
            return real(*args)

        with patch.object(storage_lfs_rescue, '_shared_state', evicted):
            storage_lfs_rescue.rescue(str(self.mirror), self.common, trust_cache=True)

    def test_a_write_that_makes_no_progress_fails_instead_of_looping(self):
        private = self.blob(self.mirror, b'payload')
        with patch('os.write', return_value=0), self.assertRaises(ValueError):
            storage_lfs_rescue.rescue(str(self.mirror), self.common)
        self.assertTrue(private.exists())
        self.assertFalse((Path(self.common) / private.relative_to(self.mirror)).exists())

    def test_file_rewritten_while_it_is_verified_is_not_remembered(self):
        private = self.blob(self.mirror, b'payload')
        target = Path(self.common) / private.relative_to(self.mirror)
        target.parent.mkdir(parents=True)
        target.write_bytes(b'payload')  # a valid shared copy, about to be verified
        real = storage_lfs_rescue._digest
        calls = []

        def tampered(descriptor):
            result = real(descriptor)
            if not calls:  # the shared copy is rewritten, same size, right after it was hashed
                calls.append(1)
                target.write_bytes(b'PAYLOAD')
            return result

        with patch.object(storage_lfs_rescue, '_digest', tampered), self.assertRaises(ValueError):
            storage_lfs_rescue.rescue(str(self.mirror), self.common, trust_cache=True)
        # Nothing was cached from that pass, so the next adoption verifies again and refuses.
        with self.assertRaises(ValueError):
            storage_lfs_rescue.rescue(str(self.mirror), self.common, trust_cache=True)
        self.assertEqual(private.read_bytes(), b'payload')

    def test_platform_without_no_follow_support_still_cleans_ordinary_mirrors(self):
        with patch.object(storage_lfs_rescue, '_supported', return_value=False):
            report = self.clean()
        self.assertFalse(self.mirror.exists(), report)

    def test_platform_without_no_follow_support_retains_legacy_stores(self):
        private = self.blob(self.mirror, b'legacy')
        with patch.object(storage_lfs_rescue, '_supported', return_value=False):
            report = self.clean()
        self.assertTrue(self.mirror.exists(), report)
        self.assertTrue(private.exists())

    def test_special_files_never_block_and_are_never_trusted(self):
        private = self.blob(self.mirror, b'content')
        target = Path(self.common) / private.relative_to(self.mirror)
        target.parent.mkdir(parents=True)
        os.mkfifo(target)
        with self.assertRaises(ValueError):
            storage_lfs_rescue.rescue(str(self.mirror), self.common, trust_cache=True)
        self.assertTrue(private.exists())

    def test_linked_mirror_root_is_refused(self):
        self.blob(self.mirror, b'content')
        link = Path(self.directory.name) / 'mirror-link'
        link.symlink_to(self.mirror)
        with self.assertRaises(ValueError):
            storage_lfs_rescue.rescue(str(link), self.common)

    def test_valid_existing_object_is_a_duplicate(self):
        private = self.blob(self.mirror, b'content')
        host = self.blob(self.common, b'content')
        self.clean()
        self.assertFalse(self.mirror.exists())
        self.assertEqual(host.read_bytes(), b'content')
        self.assertFalse(private.exists())

    def test_corrupt_blob_keeps_the_mirror(self):
        private = self.blob(self.mirror, b'content')
        private.write_bytes(b'tampered')
        report = self.clean()
        self.assertTrue(self.mirror.exists(), report)
        self.assertTrue(any('checksum' in item['reason'] for item in report['skipped']))
        self.assertFalse((Path(self.common) / private.relative_to(self.mirror)).exists())

    def test_links_and_strays_are_not_followed_or_copied(self):
        outside = Path(self.directory.name) / 'outside'
        outside.write_bytes(b'host secret')
        oid = hashlib.sha256(b'host secret').hexdigest()
        link = self.mirror / 'lfs' / 'objects' / oid[:2] / oid[2:4] / oid
        link.parent.mkdir(parents=True)
        link.symlink_to(outside)
        (self.mirror / 'lfs' / 'objects' / 'stray').write_bytes(b'x')
        self.clean()
        self.assertFalse((Path(self.common) / 'lfs').exists())
        self.assertEqual(outside.read_bytes(), b'host secret')

    def test_symbolic_repository_store_keeps_the_mirror(self):
        self.blob(self.mirror, b'content')
        target = Path(self.directory.name) / 'elsewhere'
        target.mkdir()
        os.symlink(target, Path(self.common) / 'lfs')
        report = self.clean()
        self.assertTrue(self.mirror.exists(), report)
        self.assertEqual(os.listdir(target), [])

    def test_missing_space_keeps_the_mirror(self):
        self.blob(self.mirror, b'content')
        with patch('partyline.storage_lfs_rescue.require_space', side_effect=RecoverySpaceError('full')):
            report = self.clean()
        self.assertTrue(self.mirror.exists(), report)
        self.assertFalse((Path(self.common) / 'lfs').exists())

    def test_mirror_without_a_private_store_is_unaffected(self):
        self.clean()
        self.assertFalse(self.mirror.exists())
        self.assertFalse((Path(self.common) / 'lfs').exists())
