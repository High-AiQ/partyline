"""Classify fence homes from ownership rows before any Git subprocess or byte walk."""

from pathlib import Path

from . import git_fence
from .storage_cleanup import attachment_reason
from .storage_survey import planned_ids


def retention(db, folder, line=None, *, purging=False):
    """Why a fence folder must stay, or ``None`` when its mirrors can be reclaimed.

    Current folders are keyed by line id and live as long as the line is
    unarchived. A folder keyed by an attachment id is the older layout: its
    mirror is dead once that attachment is neither live nor restart-planned,
    whatever happens to the line. An archived line's mirror is reclaimed
    once none of its attachments is live or planned (a restored one is kept again,
    even mid-cleanup; only an explicit purge ignores the live row); ``preserve`` anchors
    every tip first, so a worktree retained on disk loses no commit.
    """
    attachment = db.get_attachment(folder.name)
    owner_id = attachment['conv_id'] if attachment else folder.name
    owner = db.get_conversation(owner_id)
    if (owner and attachment is None and not owner.get('archived_at')
            and not (purging and line and owner_id == line['id'])):
        return 'line still exists'
    if reason := attachment_reason(db, folder.name):
        return reason
    if attachment is not None:
        return None
    ids = {att['id'] for att in db.list_attachments(owner_id)}
    if ids & planned_ids(db) or any(attachment_reason(db, ident) for ident in ids):
        return 'line has a live or restart-planned attachment'
    return None


def folders(db, line=None):
    base = Path(git_fence.FENCE_ROOT)
    if not base.is_dir() or base.is_symlink():
        return
    allowed = {line['id'], *(att['id'] for att in db.list_attachments(line['id']))} if line else None
    for folder in sorted(base.iterdir()):
        if not folder.is_dir() or folder.is_symlink():
            continue
        if allowed is None or folder.name in allowed:
            yield folder


def mirrors(folder, onerror):
    try:
        return sorted(folder.iterdir())
    except OSError as exc:
        onerror(str(folder), str(exc))
        return []


def summarize(entries, db, folder, reason, count):
    if not count:
        return
    attachment = db.get_attachment(folder.name)
    owner_id = attachment['conv_id'] if attachment else folder.name
    owner = db.get_conversation(owner_id) or {}
    for item in entries:
        if item['owner_id'] == owner_id and item['reason'] == reason:
            item['count'] += count
            return
    entries.append({'owner_id': owner_id, 'name': owner.get('name') or owner_id,
                    'reason': reason, 'count': count})
