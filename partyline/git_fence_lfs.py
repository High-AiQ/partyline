"""Shared Git LFS object storage for fenced worktrees.

A line's private mirror covers the repository's ``.git`` directory, so
without a carve-out every fenced worktree would see an empty ``.git/lfs/``,
download or copy the whole object store into its mirror, and keep any new
unpushed object where neither the person's checkout nor a review worktree
can read it.

The carve-out binds the real ``.git/lfs`` directory writable over the
mirror, as ONE mount. git-lfs stages clean/smudge output in ``lfs/tmp`` and
``rename()``s it into ``lfs/objects``; Linux refuses that rename across two
bind mounts (``EXDEV``), so ``objects`` and ``tmp`` must never be bound
separately. ``lfs/`` holds only content-addressed objects, staging and
download scratch, and caches: no config, hooks, or refs.
"""

from __future__ import annotations

import os
import re

from .git_fence_root import ensure_directory

_SCAN_LIMIT = 1 << 20


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as file:
            return file.read(_SCAN_LIMIT)
    except OSError:
        return ""


_FILTER_SECTION = re.compile(r'^\s*\[\s*filter(?:\s+"lfs"|\.lfs)\s*\]', re.IGNORECASE | re.MULTILINE)


def _config_declares_lfs(common: str) -> bool:
    """A ``[filter "lfs"]`` section header, not a comment or another filter's name."""
    return bool(_FILTER_SECTION.search(_read(os.path.join(common, "config"))))


def _attributes_declare_lfs(cwd: str) -> bool:
    """A ``filter=lfs`` attribute on a non-comment line; ``filter=lfs-other`` does not count."""
    for line in _read(os.path.join(cwd, ".gitattributes")).splitlines():
        words = line.split()
        if words and not words[0].startswith("#") and "filter=lfs" in words[1:]:
            return True
    return False


def uses_lfs(cwd: str, common: str) -> bool:
    """Whether the repository stores objects in Git LFS (no side effects)."""
    return (os.path.isdir(os.path.join(common, "lfs")) or _config_declares_lfs(common)
            or _attributes_declare_lfs(cwd))


def lfs_bind(cwd: str, common: str, mirror: str) -> list[tuple[str, str, bool]]:
    """The single writable ``lfs`` bind, or ``[]`` when LFS is unused or unsafe.

    A symbolic or non-directory ``.git/lfs`` is never followed: bubblewrap
    would resolve it to wherever it points, so the line keeps a private store.
    """
    if not uses_lfs(cwd, common):
        return []
    real = os.path.join(common, "lfs")
    if os.path.islink(real) or (os.path.lexists(real) and not os.path.isdir(real)):
        return []
    os.makedirs(real, exist_ok=True)
    private = os.path.join(mirror, "lfs")
    ensure_directory(private)  # the mountpoint, never a planted link
    try:
        adopt_private_store(common, mirror)
    except (OSError, ValueError):
        return []  # a store that cannot be merged safely stays private rather than hidden
    return [(real, real, False)]


def adopt_private_store(common: str, mirror: str) -> None:
    """Copy a pre-share private LFS store into the repository's, before it is overlaid.

    Private objects are never removed here (an older process may still use them);
    storage cleanup frees them with the mirror. Raises ``ValueError`` on a conflicting
    or unverifiable entry.
    """
    from .storage_lfs_rescue import rescue  # the storage layer imports this module

    rescue(mirror, common, trust_cache=True)


def darwin_lfs_paths(common: str) -> list[str]:
    """The ``lfs`` directory Darwin must name so a symlink is never followed."""
    real = os.path.join(common, "lfs")
    return [real] if os.path.isdir(real) and not os.path.islink(real) else []
