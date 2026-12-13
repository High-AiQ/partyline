"""Mirrors whose owning repository is gone: what a person may clear in bulk.

Such a mirror cannot anchor its refs anywhere. When it holds only ref text pointers (no
private ``objects/`` or ``lfs/objects/`` files) removing it loses no blob or commit data,
so one deliberate request may clear them all; any private object keeps its mirror.
"""

import os
import re
from pathlib import Path

UNAVAILABLE = 'owning repository is unavailable; mirror refs retained'
PRIVATE_OBJECTS = 'owning repository is unavailable; mirror contains private objects'
NOT_A_MIRROR = 'owning repository is unavailable; not a recognized mirror directory'
MIRROR_NAME = re.compile(r'git-[0-9a-f]{16}')


def recognized(mirror) -> bool:
    """Only a real ``git-<hash>`` directory is a mirror; any other entry is never bulk-deleted."""
    path = Path(mirror)
    return bool(MIRROR_NAME.fullmatch(path.name)) and path.is_dir() and not path.is_symlink()


def has_private_objects(mirror) -> bool:
    """True when a private object store holds any entry that is not an empty directory."""
    if Path(mirror).is_symlink():
        return True
    if os.path.islink(os.path.join(mirror, 'lfs')):
        return True
    for store in ('objects', os.path.join('lfs', 'objects')):
        path = os.path.join(mirror, store)
        if not os.path.lexists(path):
            continue
        if os.path.islink(path) or not os.path.isdir(path):
            return True
        failed = []
        for _base, _dirs, files in os.walk(path, followlinks=False, onerror=failed.append):
            if files:
                return True
        if failed:
            return True  # an unreadable store is not proof that it is empty
    return False


def removable(reason, mirror) -> bool:
    """Whether a kept mirror is an unavailable-owner one the bulk action would clear."""
    return reason == UNAVAILABLE and recognized(mirror) and not has_private_objects(mirror)
