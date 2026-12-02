"""Native readiness, bounded watch sets and directory creation, with no timed waits."""

import ctypes
import errno
from pathlib import Path
import os
import struct
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from partyline.file_events import FileEvents
from partyline.file_notify_linux import LinuxNotify, MASK
from partyline.file_watch_paths import normalize, plan


class QuietLoop:
    def __init__(self):
        self.readers = {}
        self.callbacks = []
        self.time = 0

    def add_reader(self, descriptor, callback):
        self.readers[descriptor] = callback

    def remove_reader(self, descriptor):
        del self.readers[descriptor]

    def advance(self, seconds):
        self.time += seconds
        for callback in self.callbacks:
            callback()


class FakeInotify:
    def __init__(self):
        self.init_calls = 0
        self.add_calls = []
        self.remove_calls = []
        self.descriptors = {}
        self.fd = None

    def inotify_init1(self, flags):
        self.init_calls += 1
        self.fd = os.open(os.devnull, os.O_RDONLY)
        return self.fd

    def inotify_add_watch(self, fd, raw_path, mask):
        path = os.fsdecode(raw_path)
        status = os.stat(path)
        identity = (status.st_dev, status.st_ino)
        descriptor = next((wd for wd, watched in self.descriptors.items()
                           if watched == identity), None)
        if descriptor is None:
            descriptor = max(self.descriptors, default=40) + 1
            self.descriptors[descriptor] = identity
        self.add_calls.append((fd, path, mask, descriptor))
        return descriptor

    def inotify_rm_watch(self, fd, descriptor):
        self.remove_calls.append((fd, descriptor))
        self.descriptors.pop(descriptor, None)
        return 0


@unittest.skipUnless(sys.platform == 'linux', 'native Linux descriptor')
class NativeLinuxTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.loop = QuietLoop()

    def backend(self, loop, changed, failed):
        return LinuxNotify(self.loop, changed, failed)

    async def test_database_in_home_registers_one_watch_despite_nested_directories(self):
        for n in range(100):
            (self.root / f'project-{n}' / 'node_modules' / 'deep').mkdir(parents=True)
        async with FileEvents(self.root / 'partyline.db', backend=self.backend) as events:
            lines = Path(f'/proc/self/fdinfo/{events.watcher.fd}').read_text().splitlines()
            self.assertEqual(sum(line.startswith('inotify wd:') for line in lines), 1)
            self.assertEqual(set(events.watcher.watches), {self.root})

    async def test_reader_registration_failure_closes_the_native_descriptor(self):
        loop = Mock(add_reader=Mock(side_effect=OSError('no reader')))
        api = FakeInotify()
        with patch('partyline.file_notify_linux.os.close', wraps=os.close) as close:
            with self.assertRaisesRegex(OSError, 'no reader'):
                LinuxNotify(loop, Mock(), Mock(), api)
            close.assert_called_once()

    async def test_idle_virtual_hour_schedules_no_work_and_reads_nothing(self):
        with patch('partyline.file_notify_linux.os.read', wraps=os.read) as read:
            async with FileEvents(self.root / 'db', backend=self.backend) as events:
                for _ in range(60):
                    self.loop.advance(60)
                self.assertEqual(events.changes.version, 0)
                self.assertEqual(self.loop.callbacks, [])
                self.assertEqual(len(self.loop.readers), 1)
                read.assert_not_called()
            self.assertEqual(self.loop.readers, {})

    async def test_missing_parents_rearm_one_level_down_on_creation(self):
        target = self.root / 'first' / 'second' / 'transcript.jsonl'
        async with FileEvents(target, backend=self.backend) as events:
            self.assertEqual(set(events.watcher.watches), {self.root})
            (self.root / 'first').mkdir()
            events.watcher.readable()
            await events.wait()
            self.assertEqual(set(events.watcher.watches), {self.root / 'first'})
            target.parent.mkdir()
            events.watcher.readable()
            await events.wait()
            self.assertEqual(set(events.watcher.watches), {target.parent})
            target.write_text('created before the consumer scans')
            events.watcher.readable()
            await events.wait()
            self.assertEqual(target.read_text(), 'created before the consumer scans')

    async def test_parent_removed_between_stat_and_add_rearms_ancestor_then_recreation(self):
        target = self.root / 'session' / 'transcript'
        target.parent.mkdir()
        api = ctypes.CDLL(None, use_errno=True)
        native_add = api.inotify_add_watch
        native_add.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
        removed = False

        def delete_before_add(descriptor, raw, mask):
            nonlocal removed
            if os.fsdecode(raw) == str(target.parent) and not removed:
                target.parent.rmdir()  # LinuxNotify.add already completed path.stat().
                removed = True
                ctypes.set_errno(errno.ENOENT)
                return -1
            return native_add(descriptor, raw, mask)

        api.inotify_add_watch = Mock(side_effect=delete_before_add)

        def factory(_, changed, failed):
            return LinuxNotify(self.loop, changed, failed, api)

        async with FileEvents(target, backend=factory) as events:
            self.assertTrue(removed)
            self.assertEqual(set(events.watcher.watches), {self.root})
            target.parent.mkdir()
            target.write_text('first record')
            events.watcher.readable()
            self.assertGreater(events.changes.version, 0)
            await events.wait()
            self.assertEqual(set(events.watcher.watches), {target.parent})
            target.write_text('later record')
            observed = events.changes.version
            events.watcher.readable()
            self.assertGreater(events.changes.version, observed)
            await events.wait()
            self.assertEqual(target.read_text(), 'later record')

    async def test_whole_missing_tree_created_before_notification_is_not_lost(self):
        target = self.root / 'one' / 'two' / 'transcript'
        async with FileEvents(target, backend=self.backend) as events:
            target.parent.mkdir(parents=True)
            target.write_text('already complete')
            events.watcher.readable()
            await events.wait()
            self.assertEqual(set(events.watcher.watches), {target.parent})
            self.assertEqual(target.read_text(), 'already complete')

    async def test_rotation_unlink_and_recreate_keep_directory_registration(self):
        target = self.root / 'transcript.jsonl'
        target.write_text('old')
        async with FileEvents(target, backend=self.backend) as events:
            target.rename(target.with_suffix('.old'))
            target.write_text('new')
            events.watcher.readable()
            await events.wait()
            target.unlink()
            events.watcher.readable()
            await events.wait()
            target.write_text('replacement')
            events.watcher.readable()
            await events.wait()
            self.assertEqual(len(events.watcher.watches), 1)

    async def test_directory_itself_can_be_removed_and_replaced(self):
        directory = self.root / 'session'
        directory.mkdir()
        async with FileEvents(directory / 'transcript', backend=self.backend) as events:
            directory.rmdir()
            events.watcher.readable()
            await events.wait()
            self.assertEqual(set(events.watcher.watches), {self.root})
            directory.mkdir()
            events.watcher.readable()
            await events.wait()
            self.assertEqual(set(events.watcher.watches), {directory})

    async def test_shallow_wildcards_follow_only_declared_depth(self):
        transcript = self.root / 'projects' / 'one' / 'session.jsonl'
        ignored = transcript.parent / 'node_modules' / 'deep'
        ignored.mkdir(parents=True)
        async with FileEvents(self.root / 'projects' / '*' / 'session.jsonl',
                              backend=self.backend) as events:
            self.assertEqual(set(events.watcher.watches), {transcript.parent.parent, transcript.parent})
            transcript.write_text('structured record')
            events.watcher.readable()
            await events.wait()
            self.assertFalse(any('node_modules' in path.parts for path in events.watcher.watches))

    async def test_kernel_overflow_wakes_consumer_to_rescan(self):
        async with FileEvents(self.root / 'file', backend=self.backend) as events:
            overflow = struct.pack('iIII', -1, 0x4000, 0, 0)
            with patch('partyline.file_notify_linux.os.read',
                       side_effect=[overflow, BlockingIOError]):
                events.watcher.readable()
            self.assertEqual(events.changes.version, 1)
            await events.wait()

    async def test_file_events_share_instance_and_refcount_overlapping_watches(self):
        api = FakeInotify()
        target = self.root / 'file'

        def backend(loop, changed, failed):
            return LinuxNotify(self.loop, changed, failed, api)

        first = FileEvents(target, backend=backend)
        second = FileEvents(self.root / 'other', backend=backend)
        await first.__aenter__()
        await second.__aenter__()
        self.assertEqual(api.init_calls, 1)
        self.assertEqual(first.watcher.fd, second.watcher.fd)
        self.assertEqual(len(first.watcher.watches), 1)
        self.assertEqual(len(second.watcher.watches), 1)
        self.assertEqual(len(api.add_calls), 1)
        self.assertEqual(api.add_calls[0][2], MASK)
        shared_path = self.root
        wd = first.watcher.watches[shared_path][0]
        with patch('partyline.file_notify_linux.os.read', side_effect=[
                struct.pack('iIII', wd, 0x2, 0, 5) + b'file\0', BlockingIOError]):
            first.watcher.readable()
        self.assertEqual(first.changes.version, 1)
        self.assertEqual(second.changes.version, 0)

        await first.__aexit__()
        self.assertEqual(api.remove_calls, [])
        self.assertEqual(len(api.add_calls), 1)  # releasing a peer never re-adds the watch
        with patch('partyline.file_notify_linux.os.read', side_effect=[
                struct.pack('iIII', wd, 0x2, 0, 6) + b'other\0', BlockingIOError]):
            second.watcher.readable()
        self.assertEqual(second.changes.version, 1)
        await second.__aexit__()
        self.assertEqual(api.remove_calls, [(api.fd, wd)])
        self.assertEqual(self.loop.readers, {})

    async def test_overflow_wakes_every_shared_instance_subscriber(self):
        api = FakeInotify()

        def backend(loop, changed, failed):
            return LinuxNotify(self.loop, changed, failed, api)

        first = FileEvents(self.root / 'first', backend=backend)
        second = FileEvents(self.root / 'second', backend=backend)
        await first.__aenter__()
        await second.__aenter__()
        overflow = struct.pack('iIII', -1, 0x4000, 0, 0)
        with patch('partyline.file_notify_linux.os.read',
                   side_effect=[overflow, BlockingIOError]):
            first.watcher.readable()
        self.assertEqual(first.changes.version, 1)
        self.assertEqual(second.changes.version, 1)
        wd = first.watcher.watches[self.root][0]
        ignored = struct.pack('iIII', wd, 0x8000, 0, 0)
        with patch('partyline.file_notify_linux.os.read',
                   side_effect=[ignored, BlockingIOError]):
            first.watcher.readable()
        self.assertEqual(first.changes.version, 2)
        self.assertEqual(second.changes.version, 2)
        await first.__aexit__()
        await second.__aexit__()

    async def test_inode_aliases_keep_separate_routes_until_both_release(self):
        api = FakeInotify()
        alias = self.root / 'alias'
        alias.symlink_to(self.root, target_is_directory=True)
        changed_one, changed_two = Mock(), Mock()
        first = LinuxNotify(self.loop, changed_one, Mock(), api)
        second = LinuxNotify(self.loop, changed_two, Mock(), api)
        first.add(self.root)
        second.add(alias)
        descriptor = first.watches[self.root][0]
        self.assertEqual(second.watches[alias][0], descriptor)

        first.remove(self.root)
        self.assertEqual(api.remove_calls, [])
        self.assertNotIn(self.root, first.watches)
        self.assertIn(alias, second.watches)
        with patch('partyline.file_notify_linux.os.read', side_effect=[
                struct.pack('iIII', descriptor, 0x2, 0, 6) + b'child\0',
                BlockingIOError]):
            second.readable()
        changed_one.assert_not_called()
        changed_two.assert_called_once_with({alias / 'child'})

        await first.close()
        await second.close()
        self.assertEqual(api.remove_calls, [(api.fd, descriptor)])

    async def test_replaced_directory_moves_all_subscribers_and_retires_old_inode(self):
        api = FakeInotify()
        first = LinuxNotify(self.loop, Mock(), Mock(), api)
        second = LinuxNotify(self.loop, Mock(), Mock(), api)
        first.add(self.root)
        second.add(self.root)
        old_descriptor = first.watches[self.root][0]
        moved = self.root.with_name(self.root.name + '-moved')
        self.root.rename(moved)
        with self.assertRaises(FileNotFoundError):
            first.add(self.root)
        self.assertEqual(second.watches[self.root][0], old_descriptor)
        self.root.mkdir()

        first.add(self.root)
        new_descriptor = first.watches[self.root][0]
        self.assertNotEqual(new_descriptor, old_descriptor)
        self.assertEqual(second.watches[self.root][0], new_descriptor)
        self.assertIn((api.fd, old_descriptor), api.remove_calls)

        await first.close()
        self.assertNotIn((api.fd, new_descriptor), api.remove_calls)
        await second.close()
        self.assertIn((api.fd, new_descriptor), api.remove_calls)

    async def test_events_in_one_read_drain_are_batched_per_subscriber(self):
        api = FakeInotify()
        changed = Mock()
        watcher = LinuxNotify(self.loop, changed, Mock(), api)
        watcher.add(self.root)
        descriptor = watcher.watches[self.root][0]
        events = (struct.pack('iIII', descriptor, 0x2, 0, 6) + b'first\0' +
                  struct.pack('iIII', descriptor, 0x2, 0, 7) + b'second\0')
        with patch('partyline.file_notify_linux.os.read',
                   side_effect=[events, BlockingIOError]):
            watcher.readable()
        changed.assert_called_once_with({self.root / 'first', self.root / 'second'})
        await watcher.close()

    async def test_overflow_is_unconditional_even_without_registered_paths(self):
        api = FakeInotify()

        def backend(loop, changed, failed):
            return LinuxNotify(self.loop, changed, failed, api)

        async with FileEvents(self.root / 'file', backend=backend) as events:
            watcher = events.watcher
            watcher.retain(set())
            self.assertEqual(watcher.watches, {})
            overflow = struct.pack('iIII', -1, 0x4000, 0, 0)
            with patch('partyline.file_notify_linux.os.read',
                       side_effect=[overflow, BlockingIOError]):
                watcher.readable()
            self.assertEqual(events.changes.version, 1)
            self.assertEqual(set(watcher.watches), {self.root})


class PlanningTests(unittest.IsolatedAsyncioTestCase):
    async def test_directory_self_events_absent_adds_only_one_shallow_guard(self):
        watcher = Mock(add=Mock(), retain=Mock(), close=AsyncMock(),
                       file_vnodes=False, directory_self_events=False)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            async with FileEvents(root / 'file', backend=lambda *a: watcher):
                self.assertEqual({call.args[0] for call in watcher.add.call_args_list}, {root, root.parent})

    async def test_registration_failure_closes_partial_watcher(self):
        watcher = Mock(add=Mock(side_effect=PermissionError('denied')), close=AsyncMock())
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(PermissionError):
                async with FileEvents(Path(directory) / 'file', backend=lambda *a: watcher):
                    self.fail('entered without observation')
        watcher.close.assert_awaited_once()

    def test_recursive_glob_is_refused_and_watch_budget_is_bounded(self):
        with self.assertRaisesRegex(ValueError, 'bounded'):
            normalize('/home/user/**/transcript')
        with tempfile.TemporaryDirectory() as directory:
            for n in range(4):
                (Path(directory) / str(n)).mkdir()
            with patch('partyline.file_watch_paths.MAX_WATCHES', 3):
                with self.assertRaisesRegex(OSError, '4096'):
                    plan([Path(directory) / '*' / 'file'], Mock())

    async def test_late_native_callback_after_close_is_ignored(self):
        watcher = Mock(add=Mock(), retain=Mock(), close=AsyncMock(),
                       file_vnodes=False, directory_self_events=True)
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'file'
            async with FileEvents(target, backend=lambda *a: watcher) as events:
                pass
            events.changed({target})
            events.failed(OSError('late completion'))
            self.assertEqual(events.changes.version, 0)
