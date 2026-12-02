"""Share one non-recursive inotify descriptor among a loop's filesystem watchers.

The descriptor is released when the final ``LinuxNotify`` subscriber closes.
"""

import ctypes
import errno
import os
import struct
import weakref

MASK = 0x2 | 0x4 | 0x8 | 0x40 | 0x80 | 0x100 | 0x200 | 0x400 | 0x800
IN_Q_OVERFLOW = 0x4000
IN_IGNORED = 0x8000
HEADER = struct.Struct('iIII')

_multiplexers = weakref.WeakKeyDictionary()


def _signature(function, argtypes):
    """ctypes functions accept signatures; small fake APIs often use bound methods."""
    try:
        function.argtypes = argtypes
    except (AttributeError, TypeError):
        pass


def _api_default():
    api = ctypes.CDLL(None, use_errno=True)
    _configure_api(api)
    return api


def _configure_api(api):
    _signature(api.inotify_init1, [ctypes.c_int])
    _signature(api.inotify_add_watch, [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32])
    _signature(api.inotify_rm_watch, [ctypes.c_int, ctypes.c_int])


class _Multiplexer:
    def __init__(self, loop, api):
        self.loop, self.api = loop, api
        self.fd = api.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if self.fd < 0:
            raise OSError(ctypes.get_errno(), 'inotify_init1')
        self.subscribers = set()
        self.paths = {}  # path -> (watch descriptor, inode entry)
        self.descriptors = {}  # watch descriptor -> path -> inode entry
        try:
            loop.add_reader(self.fd, self.readable)
        except BaseException:
            os.close(self.fd)
            raise

    def subscribe(self, subscriber):
        self.subscribers.add(subscriber)

    def add(self, subscriber, path):
        status = path.stat()
        identity = (status.st_dev, status.st_ino)
        current = subscriber.watches.get(path)
        if current and current[1] == identity:
            return
        previous = self.paths.get(path)
        if previous and previous[1]['identity'] == identity:
            entry = previous[1]
            entry['subscribers'][subscriber] = MASK
            subscriber.watches[path] = (previous[0], identity)
            return

        # A replacement path carries all subscribers onto the new inode. Add it before
        # retiring the old route, so a transient ENOENT leaves peers' old watch intact.
        subscribers = dict(previous[1]['subscribers']) if previous else {}
        subscribers[subscriber] = MASK
        mask = 0
        for registered_mask in subscribers.values():
            mask |= registered_mask
        descriptor = self.api.inotify_add_watch(self.fd, os.fsencode(path), mask)
        if descriptor < 0:
            error = ctypes.get_errno()
            if error == errno.ENOENT:
                raise FileNotFoundError(error, 'inotify_add_watch', str(path))
            raise OSError(error, f'inotify_add_watch: {path}')
        if previous:
            self._retire_path(path, previous[0], remove_watch=previous[0] != descriptor)
        entry = self.descriptors.get(descriptor, {}).get(path)
        if entry is None or entry['identity'] != identity:
            entry = {'identity': identity, 'subscribers': subscribers}
            self.descriptors.setdefault(descriptor, {})[path] = entry
        else:
            entry['subscribers'].update(subscribers)
        self.paths[path] = (descriptor, entry)
        for owner in entry['subscribers']:
            owner.watches[path] = (descriptor, identity)

    def remove(self, subscriber, path):
        registration = subscriber.watches.pop(path, None)
        if registration is None:
            return
        descriptor, _ = registration
        current = self.paths.get(path)
        if current is None or current[0] != descriptor:
            return
        current[1]['subscribers'].pop(subscriber, None)
        if not current[1]['subscribers']:
            self._retire_path(path, descriptor, remove_watch=True)

    def _retire_path(self, path, descriptor, remove_watch):
        current = self.paths.pop(path, None)
        entries = self.descriptors.get(descriptor)
        if current is not None:
            for owner in current[1]['subscribers']:
                owner.watches.pop(path, None)
        if entries is not None:
            entries.pop(path, None)
            if not entries:
                self.descriptors.pop(descriptor, None)
                if remove_watch:
                    self.api.inotify_rm_watch(self.fd, descriptor)

    def release(self, subscriber):
        for path in list(subscriber.watches):
            self.remove(subscriber, path)
        self.subscribers.discard(subscriber)
        if not self.subscribers:
            self.loop.remove_reader(self.fd)
            os.close(self.fd)
            _multiplexers.pop(self.loop, None)

    def retain(self, subscriber, paths):
        for path in subscriber.watches.keys() - paths:
            self.remove(subscriber, path)

    def readable(self):
        batch = {}
        try:
            while True:
                try:
                    data = os.read(self.fd, 65536)
                except BlockingIOError:
                    break
                if not data:
                    raise OSError('inotify descriptor closed unexpectedly')
                self._dispatch(data, batch)
        except Exception as exc:
            for subscriber in list(self.subscribers):
                subscriber.failed(exc)
            return
        for subscriber, paths in batch.items():
            subscriber.changed(paths)

    def _dispatch(self, data, batch):
        offset = 0
        while offset + HEADER.size <= len(data):
            descriptor, mask, _, length = HEADER.unpack_from(data, offset)
            raw = data[offset + HEADER.size:offset + HEADER.size + length]
            name = os.fsdecode(raw.split(b'\0')[0])
            offset += HEADER.size + length
            if mask & IN_Q_OVERFLOW:
                # None is an unconditional rescan pulse, even for a subscriber with no paths.
                for subscriber in list(self.subscribers):
                    batch[subscriber] = None
                continue
            entries = self.descriptors.get(descriptor)
            if entries is None:
                continue
            if mask & IN_IGNORED:
                for path, entry in list(entries.items()):
                    for subscriber in entry['subscribers']:
                        batch.setdefault(subscriber, set())
                        if batch[subscriber] is not None:
                            batch[subscriber].add(path)
                    self._retire_path(path, descriptor, remove_watch=False)
                continue
            for path, entry in entries.items():
                changed_path = path / name if name else path
                for subscriber in entry['subscribers']:
                    batch.setdefault(subscriber, set())
                    if batch[subscriber] is not None:
                        batch[subscriber].add(changed_path)


class LinuxNotify:
    """A subscriber facade over the loop's shared inotify descriptor."""

    file_vnodes = False
    directory_self_events = True

    def __init__(self, loop, changed, failed, api=None):
        self.loop, self.changed, self.failed = loop, changed, failed
        self.watches = {}
        self.closed = False
        multiplexer = _multiplexers.get(loop)
        if multiplexer is None:
            api = api or _api_default()
            if api is not None:
                _configure_api(api)
            multiplexer = _Multiplexer(loop, api)
            _multiplexers[loop] = multiplexer
        elif api is not None and multiplexer.api is not api:
            raise ValueError('one inotify API must be used per event loop')
        self.multiplexer = multiplexer
        multiplexer.subscribe(self)

    @property
    def fd(self):
        return self.multiplexer.fd

    def add(self, path):
        self.multiplexer.add(self, path)

    def remove(self, path):
        self.multiplexer.remove(self, path)

    def retain(self, paths):
        self.multiplexer.retain(self, paths)

    def readable(self):
        self.multiplexer.readable()

    async def close(self):
        if not self.closed:
            self.closed = True
            self.multiplexer.release(self)
