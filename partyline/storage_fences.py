"""Reclaim purged lines' private refs only after anchoring every tip in its owner."""

import errno
import subprocess
import uuid

from .line_worktree import _git, rev
from .storage_cleanup import attempt, kept, remove_path
from . import storage_kept, storage_decisions, storage_sweep_state as sweeps
from .storage_mirror import MirrorUnreadable, repository_view
from .storage_recovery_space import require_space
from .storage_fence_inventory import folders, mirrors, retention, summarize
from .storage_lfs_rescue import rescue
from .storage_fence_owners import owners, recorded_owner
from .storage_unavailable_mirrors import (
    NOT_A_MIRROR, PRIVATE_OBJECTS, UNAVAILABLE, has_private_objects, recognized)
from .secret_env import server_child_env


def preserve(mirror, root, common):
    if mirror.is_symlink():
        return 'symbolic mirror retained'
    with repository_view(mirror, common) as view:
        if reason := preserve_view(mirror, view, root, common):
            return reason
    rescue(str(mirror), common)  # a pre-share private LFS store may hold unpushed objects
    return None


def mirror_refs(view):
    done = subprocess.run(['git', '--git-dir', str(view), 'for-each-ref',
                           '--format=%(objectname) %(refname)'],
                          env=server_child_env(), capture_output=True, text=True, timeout=30)
    if done.returncode or done.stderr.strip():
        raise MirrorUnreadable('cannot inspect mirror refs: ' + done.stderr.strip())
    return done.stdout.splitlines()


def recoverable(view, tip):
    """Whether the mirror's own object store (the view also reaches the repository's) has ``tip``."""
    done = subprocess.run(['git', '--git-dir', str(view), 'cat-file', '-e', tip],
                          env=server_child_env(), capture_output=True, text=True, timeout=30)
    if done.returncode > 1 or done.stderr.strip():  # a damaged pack may hold the only copy
        raise ValueError('cannot inspect mirror objects: ' + done.stderr.strip())
    return done.returncode == 0


def preserve_view(mirror, view, root, common):
    before = mirror_refs(view)
    durable = _git('for-each-ref', '--format=%(objectname)', cwd=root)
    if durable.returncode:
        raise ValueError('cannot inspect repository refs')
    anchored = set(durable.stdout.splitlines())
    for entry in before:
        tip, ref = entry.split(' ', 1)
        if tip in anchored:
            continue
        recovery = ('refs/partyline/discarded/storage-' + uuid.uuid4().hex
                    + f'/{mirror.parent.name}/mirror')  # fence folders are keyed by line id
        if _git('cat-file', '-e', tip, cwd=root).returncode:
            if not recoverable(view, tip):
                continue  # a dangling pointer: no object for it survives anywhere
            require_space(common, mirror / 'objects', registered=False)
            done = subprocess.run(['git', 'fetch', '--no-write-fetch-head', str(view),
                                   f'{ref}:{recovery}'], cwd=root,
                                  env=server_child_env(), capture_output=True, text=True, timeout=30)
            if done.returncode:
                raise ValueError('cannot recover mirror-only objects: ' + done.stderr.strip())
        elif _git('update-ref', recovery, tip, cwd=root).returncode:
            raise ValueError('cannot anchor mirror ref')
        if (rev(root, 'rev-parse', '--verify', recovery) != tip or
                _git('cat-file', '-e', tip, cwd=root).returncode):
            raise ValueError('mirror recovery verification failed')
    with repository_view(mirror, common) as current:
        if mirror_refs(current) != before:
            raise ValueError('mirror refs changed during recovery; retained')
    return None


def clean_fences(db, report, line=None, *, retry_failed=False, recovery=None, discard=False,
                 remove_unavailable_mirrors=False):
    repositories = None
    for folder in sweeps.track(list(folders(db, line)), report):
        reason = retention(db, folder, line, purging=discard)
        entries = mirrors(folder, lambda path, error: kept(report, path, error))
        if reason:
            summarize(report['retained_mirrors'], db, folder, reason, len(entries))
            continue
        for mirror in entries:
            if not retry_failed and (failure := storage_kept.reason(db, mirror)) and (
                    storage_kept.reason(db, mirror, suppressed_only=True) or
                    storage_decisions.unchanged(db, mirror)):
                kept(report, mirror, failure)
                continue
            if repositories is None:
                repositories = owners(db, line)

            def clean(mirror=mirror, folder=folder, repositories=repositories):
                if reason := retention(db, folder, line, purging=discard):
                    return reason
                owner = repositories.get(mirror.name) or (None if discard else recorded_owner(mirror))
                unowned = owner is None and not discard
                if unowned:
                    # Ref-only pointers lose no data; any private object keeps the mirror.
                    reason = (UNAVAILABLE if not remove_unavailable_mirrors else
                              NOT_A_MIRROR if not recognized(mirror) else
                              PRIVATE_OBJECTS if has_private_objects(mirror) else None)
                    if reason:
                        storage_kept.remember(db, mirror, reason)
                        return reason
                suppress = False
                try:
                    reason = None
                    if not discard and not unowned:  # a deliberate delete anchors nothing
                        root, common = owner
                        if recovery:
                            recovery.watch(common)
                        reason = preserve(mirror, root, common)
                except (OSError, ValueError, subprocess.SubprocessError) as exc:
                    reason = str(exc)
                    suppress = isinstance(exc, MirrorUnreadable) or (
                        isinstance(exc, OSError) and exc.errno in (errno.EACCES, errno.EPERM))
                if reason:
                    storage_kept.remember(db, mirror, reason, suppress_retry=suppress)
                    return reason
                with db._runtime_serialized():
                    if reason := retention(db, folder, line, purging=discard):
                        return reason
                    if unowned and not recognized(mirror):
                        return NOT_A_MIRROR
                    if unowned and has_private_objects(mirror):
                        return PRIVATE_OBJECTS
                    remove_path(mirror)
                    storage_kept.forget(db, mirror)
                    return None
            attempt(report, mirror, clean)
            if mirror.is_dir() and storage_kept.reason(db, mirror):
                storage_decisions.remember(db, mirror)
        try:
            folder.rmdir()
        except OSError:
            pass  # Kept mirrors or an unknown file remain.
