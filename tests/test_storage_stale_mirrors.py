"""Stale fence mirrors: dangling refs, recorded owners, nested repositories, bulk removal."""

import hashlib
import os
from pathlib import Path
import subprocess
from unittest.mock import patch

from partyline import storage_cleanup as gc
from partyline.storage_fence_owners import OWNER_FILE, mirror_key, owners, recorded_owner
from partyline.storage_fences import clean_fences
from partyline.storage_unavailable_mirrors import NOT_A_MIRROR, PRIVATE_OBJECTS, UNAVAILABLE
from tests.orchestrator_fixture import git
from tests.test_storage_fence_reclaim import MirrorFixture

GONE = 'a' * 40


class DanglingMirrorRefTest(MirrorFixture):
    def retire(self, name):
        path = self.child(name)
        mirror = self.mirror_for(name, path, tip=False)
        return path, mirror, self.db.get_conversation(name)

    def ref(self, mirror, name, value):
        target = mirror / 'refs' / 'heads' / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(value + '\n')

    def mirror_commit(self, mirror, message):
        """A commit written only to the mirror's private object directory."""
        common = git(self.repo, 'rev-parse', '--path-format=absolute', '--git-common-dir')
        env = {**os.environ, 'GIT_OBJECT_DIRECTORY': str(mirror / 'objects'),
               'GIT_ALTERNATE_OBJECT_DIRECTORIES': os.path.join(common, 'objects'),
               'GIT_AUTHOR_NAME': 'T', 'GIT_AUTHOR_EMAIL': 't@example.com',
               'GIT_COMMITTER_NAME': 'T', 'GIT_COMMITTER_EMAIL': 't@example.com'}
        (mirror / 'objects').mkdir(exist_ok=True)
        tree = git(self.repo, 'rev-parse', 'HEAD^{tree}')
        return subprocess.run(['git', 'commit-tree', tree, '-p', 'main', '-m', message], cwd=self.repo,
                              env=env, capture_output=True, text=True, check=True).stdout.strip()

    def test_ref_whose_commit_was_collected_cleans_up(self):
        _path, mirror, line = self.retire('collected')
        self.ref(mirror, 'collected', GONE)
        self.assertFalse((mirror / 'objects').exists())
        report = gc.cleanup(self.db, line=line)
        self.assertFalse(mirror.exists(), report)
        self.assertEqual(report['skipped'], [])
        self.assertNotIn(GONE, self.anchored())

    def test_ref_missing_from_an_existing_but_empty_mirror_store_cleans_up(self):
        _path, mirror, line = self.retire('empty-store')
        self.ref(mirror, 'empty-store', GONE)
        (mirror / 'objects' / 'pack').mkdir(parents=True)
        report = gc.cleanup(self.db, line=line)
        self.assertFalse(mirror.exists(), report)

    def test_mirror_only_commit_is_still_recovered_and_verified(self):
        _path, mirror, line = self.retire('genuine')
        unique = self.mirror_commit(mirror, 'mirror-only work')
        self.ref(mirror, 'genuine', unique)
        self.ref(mirror, 'dangling', GONE)
        self.assertNotEqual(subprocess.run(['git', 'cat-file', '-e', unique], cwd=self.repo).returncode, 0)
        report = gc.cleanup(self.db, line=line)
        self.assertFalse(mirror.exists(), report)
        self.assertIn(unique, self.anchored())
        self.assertEqual(subprocess.run(['git', 'cat-file', '-e', unique], cwd=self.repo).returncode, 0)
        self.assertNotIn(GONE, self.anchored())

    def test_damaged_pack_index_keeps_the_mirror_instead_of_treating_refs_as_dangling(self):
        _path, mirror, line = self.retire('damaged')
        self.ref(mirror, 'damaged', GONE)
        pack = mirror / 'objects' / 'pack'
        pack.mkdir(parents=True)
        (pack / 'pack-0123.idx').write_bytes(b'\xfftOc\x00')  # truncated: the only copy may be inside
        (pack / 'pack-0123.pack').write_bytes(b'PACK')
        report = gc.cleanup(self.db, line=line)
        self.assertTrue(mirror.exists(), report)
        self.assertIn('cannot inspect mirror objects', ' '.join(item['reason'] for item in report['skipped']))

    def test_mirror_only_commit_without_space_keeps_the_mirror(self):
        from partyline.storage_recovery_space import RecoverySpaceError

        _path, mirror, line = self.retire('cramped')
        self.ref(mirror, 'cramped', self.mirror_commit(mirror, 'unsaved'))
        with patch('partyline.storage_fences.require_space', side_effect=RecoverySpaceError('full')):
            report = gc.cleanup(self.db, line=line)
        self.assertTrue(mirror.exists(), report)


class RecordedOwnerTest(MirrorFixture):
    def common(self):
        return git(self.repo, 'rev-parse', '--path-format=absolute', '--git-common-dir')

    def test_refresh_records_the_owner_and_the_overlay_never_copies_one(self):
        common = self.common()
        Path(common, OWNER_FILE).write_text('/elsewhere\n')  # a stray file in the repository itself
        mirror = self.mirror_for('recorded', self.child('recorded'), tip=False)
        self.assertEqual((mirror / OWNER_FILE).read_text().strip(), common)
        self.assertEqual(recorded_owner(mirror), (self.repo, common))

    def test_record_must_match_the_folder_name_and_a_real_git_directory(self):
        common = self.common()
        folder = Path(self.directory.name) / 'forged'
        folder.mkdir()
        cases = [('/missing/.git', mirror_key('/missing/.git')),
                 (common, 'git-0000000000000000'),
                 ('relative', mirror_key('relative')),
                 (self.directory.name, mirror_key(self.directory.name))]
        for text, name in cases:
            mirror = folder / name
            mirror.mkdir()
            (mirror / OWNER_FILE).write_text(text)
            self.assertIsNone(recorded_owner(mirror), text)

    def test_record_is_never_read_through_a_link(self):
        common = self.common()
        mirror = Path(self.directory.name) / mirror_key(common)
        mirror.mkdir()
        real = Path(self.directory.name) / 'real-owner'
        real.write_text(common)
        (mirror / OWNER_FILE).symlink_to(real)
        self.assertIsNone(recorded_owner(mirror))

    def test_purged_line_mirror_is_anchored_through_its_recorded_owner(self):
        path = self.child('purged-owner')
        mirror = self.mirror_for('purged-owner', path)
        tip = (mirror / 'refs' / 'heads' / 'line' / 'purged-owner').read_text().strip()
        self.assertNotIn(tip, git(self.repo, 'for-each-ref', '--format=%(objectname)'))
        report = gc.result()
        with patch('partyline.storage_fences.owners', return_value={}):
            clean_fences(self.db, report, self.db.get_conversation('purged-owner'))
        self.assertFalse(mirror.exists(), report)
        self.assertIn(tip, self.anchored())


class NestedRepositoryOwnerTest(MirrorFixture):
    def clone(self, parent, *names):
        folder = Path(parent, *names)
        folder.mkdir(parents=True)
        git(folder, 'init', '-q', '-b', 'main')
        git(folder, 'commit', '-q', '--allow-empty', '-m', 'nested')
        return folder, git(folder, 'rev-parse', '--path-format=absolute', '--git-common-dir')

    def key(self, common):
        return 'git-' + hashlib.sha256(common.encode()).hexdigest()[:16]

    def test_clones_inside_a_plain_parent_folder_own_their_mirrors(self):
        parent = Path(self.directory.name) / 'plain'
        _near, near = self.clone(parent, 'one', 'clone')
        _skipped, skipped = self.clone(parent, 'node_modules', 'pkg')
        _deep, deep = self.clone(parent, 'a', 'b', 'c', 'd', 'e')
        self.db.create_conversation('plain-line', 'Plain')
        self.db._exec('UPDATE conversations SET cwd=? WHERE id=?', (str(parent), 'plain-line'))
        found = owners(self.db)
        self.assertEqual(found[self.key(near)][1], near)
        self.assertNotIn(self.key(skipped), found)
        self.assertNotIn(self.key(deep), found)

    def test_repositories_beneath_an_outer_repository_are_found_too(self):
        parent = Path(self.directory.name) / 'outer-parent'
        outer, outer_common = self.clone(parent, 'outer')
        _inner, inner_common = self.clone(outer, 'inner')
        self.db.create_conversation('outer-line', 'Outer')
        self.db._exec('UPDATE conversations SET cwd=? WHERE id=?', (str(parent), 'outer-line'))
        found = owners(self.db)
        self.assertIn(self.key(outer_common), found)
        self.assertIn(self.key(inner_common), found)

    def test_line_scoped_discovery_scans_its_attachment_folders(self):
        parent = Path(self.directory.name) / 'attached'
        _clone, common = self.clone(parent, 'inner')
        self.db.create_conversation('att-line', 'Att')
        self.db.add_attachment('att-1', 'att-line', 'att-1', 'fake', ['fake'], str(parent))
        found = owners(self.db, self.db.get_conversation('att-line'))
        self.assertIn(self.key(common), found)


class UnavailableMirrorTest(MirrorFixture):
    NAME = 'git-0123456789abcdef'

    def orphan(self, line, *, files=()):
        path = self.child(line)
        mirror = self.sessions / 'fence' / line / self.NAME
        (mirror / 'refs' / 'heads').mkdir(parents=True)
        (mirror / 'refs' / 'heads' / 'work').write_text(GONE + '\n')
        for name in files:
            target = mirror / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text('data')
        return path, mirror

    def test_default_cleanup_retains_the_mirror_with_a_clear_reason(self):
        _path, mirror = self.orphan('keep')
        report = gc.cleanup(self.db, line=self.db.get_conversation('keep'))
        self.assertTrue(mirror.exists())
        self.assertEqual([item['reason'] for item in report['skipped']], [UNAVAILABLE])

    def test_bulk_request_removes_only_ref_only_mirrors(self):
        _a, plain = self.orphan('plain')
        (plain / 'objects' / 'info').mkdir(parents=True)  # empty directories hold no object
        _b, objects = self.orphan('packs', files=['objects/pack/pack-1.pack'])
        _c, lfs = self.orphan('blobs', files=['lfs/objects/aa/bb/aabb'])
        report = gc.cleanup(self.db, retry_failed=True, remove_unavailable_mirrors=True)
        self.assertFalse(plain.exists(), report)
        reasons = {item['path']: item['reason'] for item in report['skipped']}
        for mirror in (objects, lfs):
            self.assertTrue(mirror.exists())
            self.assertEqual(reasons[str(mirror)], PRIVATE_OBJECTS)

    def test_bulk_request_deletes_only_recognized_mirror_directories(self):
        _path, mirror = self.orphan('stray')
        note = mirror.parent / 'notes.txt'
        note.write_text('not a mirror')
        folder = mirror.parent / 'plain-folder'
        folder.mkdir()
        report = gc.cleanup(self.db, retry_failed=True, remove_unavailable_mirrors=True)
        self.assertFalse(mirror.exists(), report)
        self.assertEqual(note.read_text(), 'not a mirror')
        self.assertTrue(folder.exists())
        reasons = {item['path']: item['reason'] for item in report['skipped']}
        self.assertEqual(reasons[str(note)], NOT_A_MIRROR)
        self.assertEqual(reasons[str(folder)], NOT_A_MIRROR)
        listing = self.client.get('/api/storage/details').json()['kept']
        self.assertFalse(any(row.get('unavailable_mirror') for row in listing if row['path'] == str(note)))

    def test_bulk_request_never_touches_a_live_line(self):
        path = self.child('live', archived=False)
        mirror = self.mirror_for('live', path, tip=False)
        stray = self.sessions / 'fence' / 'live' / self.NAME
        (stray / 'refs').mkdir(parents=True)
        report = gc.cleanup(self.db, retry_failed=True, remove_unavailable_mirrors=True)
        self.assertTrue(mirror.exists() and stray.exists(), report)

    def test_line_reopened_before_removal_keeps_its_mirror(self):
        _path, mirror = self.orphan('reopened')
        original = clean_fences.__globals__['has_private_objects']

        def restore_then_check(target):
            self.db._exec('UPDATE conversations SET archived_at=NULL WHERE id=?', ('reopened',))
            return original(target)

        with patch('partyline.storage_fences.has_private_objects', side_effect=restore_then_check):
            report = gc.cleanup(self.db, retry_failed=True, remove_unavailable_mirrors=True)
        self.assertTrue(mirror.exists(), report)

    def test_api_flag_reaches_the_sweep_and_reports_removable_items(self):
        _path, mirror = self.orphan('route')
        first = self.client.post('/api/storage/cleanup').json()
        item = next(row for row in first['skipped'] if row['path'] == str(mirror))
        self.assertTrue(item['unavailable_mirror'])
        self.assertTrue(mirror.exists())
        details = self.client.get('/api/storage/details').json()
        listed = next(row for row in details['kept'] if row['path'] == str(mirror))
        self.assertTrue(listed['unavailable_mirror'])
        second = self.client.post('/api/storage/cleanup', json={'remove_unavailable_mirrors': True})
        self.assertEqual(second.status_code, 200, second.text)
        self.assertFalse(mirror.exists(), second.text)
        self.assertIn(str(mirror), second.json()['removed'])
