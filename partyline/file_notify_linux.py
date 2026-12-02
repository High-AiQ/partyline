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
        self.paths = {}  # path -> (watch descriptor, identity, subscriber -> mask)
        self.descriptors = {}  # watch descriptor -> path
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
        if current:
            self.remove(subscriber, path)

        shared = self.paths.get(path)
        if shared and shared[1] != identity:
            # A replaced directory invalidates the old registration for all users.
            masks = dict(shared[2])
            self._forget(path, shared[0])
            self.api.inotify_rm_watch(self.fd, shared[0])
            shared = None
        else:
            masks = dict(shared[2]) if shared else {}
        masks[subscriber] = MASK
        mask = 0
        for registered_mask in masks.values():
            mask |= registered_mask
        descriptor = self.api.inotify_add_watch(self.fd, os.fsencode(path), mask)
        if descriptor < 0:
            error = ctypes.get_errno()
            if error == errno.ENOENT:
                raise FileNotFoundError(error, 'inotify_add_watch', str(path))
            raise OSError(error, f'inotify_add_watch: {path}')
        if shared and shared[0] != descriptor:
            self.descriptors.pop(shared[0], None)
        self.paths[path] = (descriptor, identity, masks)
        self.descriptors[descriptor] = path
        for owner in masks:
            owner.watches[path] = (descriptor, identity)

    def remove(self, subscriber, path):
        registration = subscriber.watches.pop(path, None)
        if registration is None:
            return
        descriptor, _ = registration
        shared = self.paths.get(path)
        if shared is None or shared[0] != descriptor:
            return
        masks = dict(shared[2])
        masks.pop(subscriber, None)
        if not masks:
            self._forget(path, descriptor)
            self.api.inotify_rm_watch(self.fd, descriptor)
            return
        mask = 0
        for registered_mask in masks.values():
            mask |= registered_mask
        replacement = self.api.inotify_add_watch(self.fd, os.fsencode(path), mask)
        if replacement < 0:
            error = ctypes.get_errno()
            self._forget(path, descriptor)
            for owner in masks:
                owner.watches.pop(path, None)
                owner.failed(OSError(error, f'inotify_add_watch: {path}'))
            return
        self.paths[path] = (replacement, shared[1], masks)
        if replacement != descriptor:
            self.descriptors.pop(descriptor, None)
        self.descriptors[replacement] = path
        for owner in masks:
            owner.watches[path] = (replacement, shared[1])

    def _forget(self, path, descriptor):
        shared = self.paths.pop(path, None)
        if shared is not None:
            self.descriptors.pop(descriptor, None)
            for owner in shared[2]:
                owner.watches.pop(path, None)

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
        try:
            while True:
                try:
                    data = os.read(self.fd, 65536)
                except BlockingIOError:
                    break
                if not data:
                    raise OSError('inotify descriptor closed unexpectedly')
                self._dispatch(data)
        except Exception as exc:
            for subscriber in list(self.subscribers):
                subscriber.failed(exc)

    def _dispatch(self, data):
        offset = 0
        while offset + HEADER.size <= len(data):
            descriptor, mask, _, length = HEADER.unpack_from(data, offset)
            raw = data[offset + HEADER.size:offset + HEADER.size + length]
            name = os.fsdecode(raw.split(b'\0')[0])
            offset += HEADER.size + length
            if mask & IN_Q_OVERFLOW:
                # An overflow loses arbitrary events: wake every subscriber so its owner
                # performs its ordinary authoritative rescan, including when paths vanished.
                for subscriber in list(self.subscribers):
                    subscriber.changed(set(subscriber.watches))
                continue
            path = self.descriptors.get(descriptor)
            if path is None:
                continue
            shared = self.paths.get(path)
            if shared is None:
                continue
            owners = list(shared[2])
            changed_path = path / name if name else path
            if mask & IN_IGNORED:
                self._forget(path, descriptor)
            for subscriber in owners:
                subscriber.changed({changed_path})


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
