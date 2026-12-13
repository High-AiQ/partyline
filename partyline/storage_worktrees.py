"""Revisit retired and orphaned worktrees, preserving changes before removal."""

import logging
import os

from .line_worktree import _git, rev
from .retirement_nested import linked_owner, surviving_owner
from .retirement_worktree import remove_directory
from .storage_cleanup import attempt, kept
from .storage_removal import RetainedEntries
from . import storage_kept, storage_decisions, storage_sweep_state as sweeps
from .storage_ignored import cache_path, ignored_paths, ignored_reason
from .storage_orphan import dangling_owner, recover_dangling, identity, remove_dangling
from .storage_git import merged_tips, recover, recover_plain, state
from .storage_survey import inside
from .task_workspaces import workspaces
from .storage_worktree_inventory import candidates, registrations
from .storage_worktree_protection import LiveAttachments, ProtectionSnapshot
from .worktree_storage import kept_reason, reclaim_ignored, repositories

logger = logging.getLogger(__name__)


def protected(db, path, owner=None, purging=False, *, snapshot=None):
    return (snapshot if snapshot is not None else ProtectionSnapshot(db)).reason(path, owner, purging)


def in_use(db, path, owner=None):
    return LiveAttachments(db, os.path.realpath).reason(os.path.realpath(path), owner)


def remove_worktree(db, root, path, owner=None, purging=False, *, recovery=None,
                    retry_failed=False, remove_anyway=(), snapshot=None):
    """Recheck ownership and Git evidence at deletion, including nested worktrees."""
    if reason := protected(db, path, owner, purging, snapshot=snapshot):
        return reason
    if not retry_failed and (reason := storage_kept.reason(db, path, suppressed_only=True)):
        return reason
    if os.path.realpath(path) != path or os.path.islink(path):
        return 'worktree paths must be canonical'
    if not os.path.isdir(path):
        import uuid
        tip = registrations(root).get(path)
        if not tip:
            return None
        if not purging and not merged_tips(root, [tip]):
            ref = ('refs/partyline/discarded/storage-' + uuid.uuid4().hex
                   + (f"/{owner['id']}" if owner else '') + '/head')
            if _git('update-ref', ref, tip, cwd=root).returncode:
                return 'cannot preserve missing checkout HEAD'
        with db._runtime_serialized():
            if reason := protected(db, path, owner, purging):
                return reason
            if registrations(root).get(path) != tip:
                return 'missing checkout registration changed; retained'
            done = _git('worktree', 'remove', '--force', path, cwd=root)
            if done.returncode:
                return 'cannot remove missing checkout registration'
        return None
    linked = linked_owner(path)
    if linked and not inside(linked, path):
        root = linked
    dangling = dangling_owner(path)
    if dangling and not inside(dangling, path):
        root = dangling
    errors = []
    nested = repositories(path, check_files=True, errors=errors)
    excluded = tuple(os.path.relpath(error.filename, path) for error in errors)
    if any(name == '.' or name.startswith('..' + os.sep) for name in excluded):
        return 'cannot inspect worktree; retained'
    if dangling:
        excluded += tuple(os.path.normpath(name) for name in ignored_paths(path, dangling)
                          if cache_path(name))
    options = {'excluded': excluded} if excluded else {}
    if (not purging and (dangling or linked) and not any(inside(path, approved) for approved in remove_anyway)
            and (reason := ignored_reason(path, excluded=excluded, common=dangling))):
        if not dangling:
            reclaim_ignored(path)
        return reason
    # Preflight the whole folder before removing any nested checkout.
    for name in nested:
        full = os.path.join(path, name)
        common = surviving_owner(full, path) or dangling_owner(full)
        if common and inside(common, path):
            common = None
        if not common:
            return f'contains independent nested repository {name}; its commits may exist nowhere else'
        if reason := protected(db, full):
            return reason
    for name in nested:
        full = os.path.join(path, name)
        common = linked_owner(full) or dangling_owner(full)
        reason = remove_worktree(db, common, full, owner, purging, recovery=recovery,
                                 retry_failed=retry_failed, remove_anyway=remove_anyway)
        if reason:
            return f'{full}: {reason}'
    if not os.path.isdir(path):
        return None
    if recovery:
        common = rev(root, 'rev-parse', '--path-format=absolute', '--git-common-dir')
        if common:
            recovery.watch(common)
    if dangling:
        if purging:  # a delete keeps no copy; only the identity guards against a change
            algorithm = rev(root, 'rev-parse', '--show-object-format')
            if algorithm not in ('sha1', 'sha256'):
                return 'cannot determine orphan object format; retained'
            before = identity(path, excluded, algorithm)
        else:
            durable = recovery.reachable(root) if recovery else None
            before, algorithm = recover_dangling(root, path, reachable_objects=durable, **options)
        with db._runtime_serialized():
            if reason := protected(db, path, owner, purging):
                return reason
            if identity(path, excluded, algorithm) != before:
                return 'orphan changed after recovery; retained'
            remove_dangling(path, excluded=tuple(os.path.relpath(error.filename, path) for error in errors))
    elif os.path.lexists(os.path.join(path, '.git')):
        before = recover(root, path, owner['id'] if owner else None,
                         **options, **({'discard': True} if purging else {}))
        with db._runtime_serialized():
            if reason := protected(db, path, owner, purging):
                return reason
            if before != state(root, path, owner['id'] if owner else None, **options):
                return 'worktree changed after recovery; retained'
            if (not purging and not any(inside(path, approved) for approved in remove_anyway)
                    and (reason := ignored_reason(path, excluded=excluded))):
                return reason
            remove_directory(path, root, **options)
            _git('worktree', 'remove', '--force', path, cwd=root)
    else:
        # Plain task folders and unregistered leftovers get a tree in a surviving clone.
        repo = root
        if owner and (spaces := workspaces(db, owner['id'])):
            repo = spaces[0]['repository']
        if not purging:
            recover_plain(repo, path, **options)
        with db._runtime_serialized():
            if reason := protected(db, path, owner, purging):
                return reason
            from .storage_cleanup import remove_path
            remove_path(path, **options)

    return None


def clean_worktrees(db, report, line=None, *, purging=False, retry_failed=False, recovery=None,
                    remove_anyway=()):
    entries = candidates(db, line)
    remove_anyway = frozenset(path for root, path, _owner in entries
                             if path in remove_anyway and 'ignored files outside known caches' in
                             (storage_kept.reason(db, path) or kept_reason(db, root, path) or ''))
    snapshot = ProtectionSnapshot(db)
    for root, path, owner in sweeps.track(entries, report):
        if line and (not owner or owner['id'] != line['id']):
            continue
        if owner and not owner.get('archived_at') and line is None:
            continue
        if not retry_failed and (reason := storage_kept.reason(db, path)) and (
                storage_kept.reason(db, path, suppressed_only=True) or storage_decisions.unchanged(db, path)):
            kept(report, path, reason)
            continue

        if reason := protected(db, path, owner, purging, snapshot=snapshot):
            kept(report, path, reason)
            continue

        if retry_failed:
            storage_kept.forget(db, path)

        def clean(root=root, path=path, owner=owner):
            try:
                return remove_worktree(db, root, path, owner, purging, recovery=recovery,
                                       retry_failed=retry_failed, remove_anyway=remove_anyway,
                                       snapshot=snapshot)
            except RetainedEntries as exc:
                storage_kept.remember(db, path, str(exc), suppress_retry=True)
                raise

        skipped = len(report['skipped'])
        attempt(report, path, clean)
        if os.path.isdir(path):
            reason = (report['skipped'][-1]['reason'] if len(report['skipped']) > skipped
                      else 'cleanup incomplete')
            storage_kept.remember(db, path, reason, suppress_retry=bool(
                storage_kept.reason(db, path, suppressed_only=True)))
            storage_decisions.remember(db, path)
        else:
            storage_kept.forget(db, path)
