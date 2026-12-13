"""On-demand inventory for kept worktrees and idle, open lines."""

import os
import time

from pydantic import BaseModel, Field

from .storage_worktrees import candidates, protected
from . import storage_kept, storage_sweep_state
from .storage_cleanup_contracts import StorageCleanupStatus
from .storage_fence_inventory import folders, mirrors, retention, summarize
from .storage_survey import Budget
from .storage_unavailable_mirrors import removable
from .storage_worktree_protection import ancestors, ProtectionSnapshot
from .worktree_storage import kept_reason, repositories


class StoragePath(BaseModel):
    path: str
    reason: str
    size_bytes: int
    remove_anyway_allowed: bool = False
    unavailable_mirror: bool = False


class IdleLine(BaseModel):
    id: str
    name: str
    idle_since: float
    size_bytes: int


class MirrorRetention(BaseModel):
    owner_id: str
    name: str
    reason: str
    count: int


class StorageDetails(BaseModel):
    cleanup_status: StorageCleanupStatus
    kept: list[StoragePath]
    idle_lines: list[IdleLine]
    retained_mirrors: list[MirrorRetention] = Field(default_factory=list)


class CleanupKept(BaseModel):
    path: str
    reason: str
    size_bytes: int = 0
    remove_anyway_allowed: bool = False
    unavailable_mirror: bool = False


class CleanupResult(BaseModel):
    removed: list[str]
    freed_bytes: int
    skipped: list[CleanupKept]
    retained_mirrors: list[MirrorRetention] = Field(default_factory=list)


def details(db, now=None):
    now = time.time() if now is None else now
    budget = Budget()
    kept, by_owner, retained = [], {}, []
    snapshot = ProtectionSnapshot(db)
    for root, path, owner in candidates(db):
        size = budget.size(path)
        if owner:
            by_owner.setdefault(owner['id'], {}).setdefault(os.path.realpath(path), size)
        if owner and not owner.get('archived_at'):
            continue
        try:
            nested = repositories(path)
        except OSError as exc:
            nested = []
            kept.append(StoragePath(path=path, reason=str(exc), size_bytes=size))
            continue
        previous = storage_kept.reason(db, path) or kept_reason(db, root, path)
        reason = protected(db, path, owner, snapshot=snapshot) or previous or (
            'contains nested repositories: ' + ', '.join(nested) if nested else
            'awaiting cleanup; changes will be saved in recovery refs')
        kept.append(StoragePath(path=path, reason=reason, size_bytes=size,
                                remove_anyway_allowed='ignored files outside known caches' in reason))
    for folder in folders(db):
        owner_reason = retention(db, folder)
        def failed(path, reason):
            kept.append(StoragePath(path=path, reason=reason, size_bytes=0))

        entries = mirrors(folder, failed)
        if owner_reason:
            summarize(retained, db, folder, owner_reason, len(entries))
            continue
        for mirror in entries:
            reason = storage_kept.reason(db, mirror) or 'awaiting mirror recovery and cleanup'
            kept.append(StoragePath(path=str(mirror), reason=reason, size_bytes=budget.size(mirror),
                                    unavailable_mirror=removable(reason, mirror)))
    idle = []
    for line in db.list_conversations():
        if line['id'] in snapshot.attachments.running_lines:
            continue
        latest = db._exec('SELECT MAX(created_at) latest FROM messages WHERE conv_id=?',
                          (line['id'],)).fetchone()['latest']
        since = max(line['created_at'], latest or 0)
        if now - since > 14 * 86400:
            paths = by_owner.get(line['id'], {})
            size = sum(size for path, size in paths.items()
                       if not any(parent in paths for parent in ancestors(path)))
            idle.append(IdleLine(id=line['id'], name=line['name'], idle_since=since,
                                 size_bytes=size))
    return StorageDetails(kept=kept, idle_lines=idle, cleanup_status=storage_sweep_state.status(db),
                          retained_mirrors=[MirrorRetention(**item) for item in retained])
