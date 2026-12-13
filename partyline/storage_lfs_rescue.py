"""Make a private pre-share LFS store's unique objects available in the repository's store.

Before LFS storage was shared, a fenced line's unpushed LFS objects lived only in
``<mirror>/lfs/objects``, a tree the fenced process itself can rewrite. Every step below
therefore walks directories by file descriptor with ``O_NOFOLLOW`` so a link swapped in
between a check and its use is refused rather than followed. An object already in the
repository counts as a duplicate only when it is a regular file whose digest is its name;
anything else is a conflict, and the caller keeps the private copy.
"""

import contextlib
import hashlib
import os
import re
import stat
import uuid

from .storage_recovery_space import require_space

_OID = re.compile(r'[0-9a-f]{64}')
_ADOPTED = {}  # in this process only: a mirror's tree is writable by the line it belongs to
_CONFLICT = 'conflicting LFS store entry retained: '


def _read_flags():
    # O_NONBLOCK: a planted FIFO must be rejected by its type, never waited on.
    return os.O_RDONLY | os.O_NOFOLLOW | getattr(os, 'O_NONBLOCK', 0)


def _supported():
    return (hasattr(os, 'O_NOFOLLOW') and hasattr(os, 'O_DIRECTORY')
            and os.open in os.supports_dir_fd and os.link in os.supports_dir_fd)


def _write_all(descriptor, chunk):
    view = memoryview(chunk)
    while view:
        written = os.write(descriptor, view)
        if written <= 0:
            raise ValueError('cannot write the LFS object copy completely; mirror retained')
        view = view[written:]


def _sub(parent, name, *, create=False):
    """A directory below ``parent`` without following links; ``None`` when absent."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    for attempt in (0, 1):
        try:
            return os.open(name, flags, dir_fd=parent)
        except FileNotFoundError:
            if not create or attempt:
                return None
            with contextlib.suppress(FileExistsError):
                os.mkdir(name, 0o755, dir_fd=parent)
        except OSError as exc:
            raise ValueError(_CONFLICT + name) from exc
    return None


def _listing(directory):
    with os.scandir(directory) as entries:
        return [(entry.name, entry.is_dir(follow_symlinks=False),
                 entry.is_file(follow_symlinks=False)) for entry in entries]


def _digest(descriptor):
    digest = hashlib.sha256()
    while chunk := os.read(descriptor, 1 << 20):
        digest.update(chunk)
    return digest.hexdigest()


def _identity(descriptor):
    info = os.fstat(descriptor)
    return (info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino)


def _holds(directory, oid):
    """Identity of the valid ``oid`` in ``directory``, ``None`` if absent; else a conflict.

    The identity is taken from the very descriptor that was hashed, before and after, so a
    file rewritten while it was being verified is refused instead of remembered.
    """
    try:
        descriptor = os.open(oid, _read_flags(), dir_fd=directory)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ValueError(_CONFLICT + oid) from exc
    try:
        before = _identity(descriptor)
        if not stat.S_ISREG(os.fstat(descriptor).st_mode) or _digest(descriptor) != oid:
            raise ValueError('conflicting LFS object retained: ' + oid)
        if _identity(descriptor) != before:
            raise ValueError('LFS object changed while it was verified; retained: ' + oid)
        return before
    finally:
        os.close(descriptor)


def _state(directory, oid):
    """Identity of a published regular file without reading it; ``None`` when absent or odd."""
    try:
        descriptor = os.open(oid, _read_flags(), dir_fd=directory)
    except OSError:
        return None
    try:
        return _identity(descriptor) if stat.S_ISREG(os.fstat(descriptor).st_mode) else None
    finally:
        os.close(descriptor)


def _copy(source, directory, oid):
    """Write a verified copy beside the target, then link it in without replacing anything."""
    reader = os.open(oid, _read_flags(), dir_fd=source)
    temporary = '.rescue-' + uuid.uuid4().hex
    try:
        writer = os.open(temporary, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644,
                         dir_fd=directory)
    except BaseException:
        os.close(reader)
        raise
    try:
        if not stat.S_ISREG(os.fstat(reader).st_mode):
            raise ValueError('private LFS object is not a regular file; mirror retained')
        while chunk := os.read(reader, 1 << 20):
            _write_all(writer, chunk)
        os.fsync(writer)
        os.lseek(writer, 0, os.SEEK_SET)
        if _digest(writer) != oid:  # hash what was written, not what was read
            raise ValueError('private LFS object failed its checksum; mirror retained')
        try:
            os.link(temporary, oid, src_dir_fd=directory, dst_dir_fd=directory,
                    follow_symlinks=False)
        except FileExistsError:
            pass
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary, dir_fd=directory)  # drop the extra link before taking identity
        published = _holds(directory, oid)  # whatever is there now must verify
        if published is None:  # a racing entry vanished: retain
            raise ValueError('LFS object changed during adoption; mirror retained')
        return published
    finally:
        os.close(reader)
        os.close(writer)
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary, dir_fd=directory)


def _hex_dirs(directory):
    return sorted(name for name, is_dir, _file in _listing(directory)
                  if is_dir and re.fullmatch(r'[0-9a-f]{2}', name))


def _candidates(objects):
    """``(first, second, oid, size, mtime)`` of every regular content-addressed private file."""
    found = []
    for first in _hex_dirs(objects):
        one = _sub(objects, first)
        if one is None:
            continue
        try:
            for second in _hex_dirs(one):
                two = _sub(one, second)
                if two is None:
                    continue
                try:
                    with os.scandir(two) as entries:
                        for entry in sorted(entries, key=lambda item: item.name):
                            if (entry.is_file(follow_symlinks=False) and _OID.fullmatch(entry.name)
                                    and entry.name[:2] == first and entry.name[2:4] == second):
                                info = entry.stat(follow_symlinks=False)
                                found.append((first, second, entry.name, info.st_size,
                                              info.st_mtime_ns))
                finally:
                    os.close(two)
        finally:
            os.close(one)
    return found


def _store(common, oid, *, create):
    """The repository's directory for ``oid`` as an open descriptor, or ``None`` if absent."""
    descriptor = os.dup(common)
    for part in ('lfs', 'objects', oid[:2], oid[2:4]):
        try:
            following = _sub(descriptor, part, create=create)
        finally:
            os.close(descriptor)
        if following is None:
            return None
        descriptor = following
    return descriptor


def _shared_state(common, candidates):
    """Identity of every shared copy, or ``None`` if one is missing: ctime cannot be forged."""
    found = []
    for item in candidates:
        target = _store(common, item[2], create=False)
        if target is None:
            return None
        try:
            state = _state(target, item[2])
        finally:
            os.close(target)
        if state is None:
            return None
        found.append(state)
    return found


def rescue(mirror, common, *, trust_cache=False):
    """Copy every private LFS blob of ``mirror`` that ``common`` lacks into ``common``.

    ``trust_cache`` lets a repeated call in this process skip the checksum pass when the
    private store and every shared copy (size, times, inode, taken from the files that were
    hashed) are unchanged since a call that succeeded; cleanup never trusts it. Nothing
    private is deleted here: the mirror's own removal frees it, once this has returned.
    Where no-follow descriptor operations are unavailable, a mirror holding a private
    store is retained rather than read unsafely.
    """
    if not os.path.lexists(os.path.join(mirror, 'lfs', 'objects')):
        return  # an ordinary mirror: nothing to adopt, on any platform
    if not _supported():
        raise ValueError('cannot adopt private LFS objects safely on this platform; mirror retained')
    try:
        mirror_fd = os.open(mirror, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise ValueError(_CONFLICT + str(mirror)) from exc
    with contextlib.ExitStack() as stack:
        stack.callback(os.close, mirror_fd)
        lfs = _sub(mirror_fd, 'lfs')
        if lfs is None:
            return
        stack.callback(os.close, lfs)
        objects = _sub(lfs, 'objects')
        if objects is None:
            return
        stack.callback(os.close, objects)
        candidates = _candidates(objects)
        if not candidates:
            return
        common_fd = os.open(common, os.O_RDONLY | os.O_DIRECTORY)
        stack.callback(os.close, common_fd)

        def fingerprint(found):
            return hashlib.sha256(repr((candidates, found)).encode()).hexdigest()

        key = str(mirror)
        cached = _ADOPTED.get(key) if trust_cache else None  # one read: other threads edit it
        if cached is not None:
            current = _shared_state(common_fd, candidates)
            if current is not None and fingerprint(current) == cached:
                return
        _ADOPTED.pop(key, None)
        known, missing = {}, []
        for item in candidates:
            target = _store(common_fd, item[2], create=False)
            try:
                state = None if target is None else _holds(target, item[2])
            finally:
                if target is not None:
                    os.close(target)
            if state is None:
                missing.append(item)
            else:
                known[item[2]] = state
        if missing:
            require_space(common, None, required_bytes=sum(item[3] for item in missing))
        for first, second, oid, _size, _time in missing:
            target = _store(common_fd, oid, create=True)
            one = _sub(objects, first)
            two = _sub(one, second) if one is not None else None
            try:
                if target is None:
                    raise ValueError(_CONFLICT + oid)
                if two is not None:
                    known[oid] = _copy(two, target, oid)
            finally:
                for descriptor in (target, two, one):
                    if descriptor is not None:
                        os.close(descriptor)
        if trust_cache and all(item[2] in known for item in candidates):
            _ADOPTED[key] = fingerprint([known[item[2]] for item in candidates])
