"""A deliberate delete leaves no hidden recovery copies of the line in Git.

Retirement files recovery refs under ``refs/partyline/discarded/<audit>/<line id>/``
so a captain's archived work stays recoverable. When a person deletes the line for
good those refs, and the line's own branches, go with it. Git objects may linger
until Git collects them; nothing here runs ``gc``.
"""

from __future__ import annotations

import os

from .line_worktree import _git
from .task_workspaces import workspaces
from .worktree_paths import branch_name, managed_root

DISCARDED = "refs/partyline/discarded"
BRANCH_PREFIXES = ("line/", "host-line/", "mirror-line/")


def _delete(root: str, refs: list[str]) -> None:
    for ref in refs:
        _git("update-ref", "-d", ref, cwd=root)


def drop_recovery_refs(root: str, line_id: str) -> None:
    """Delete every ``refs/partyline/discarded/*/<line id>/*`` ref in the repository."""
    listing = _git("for-each-ref", "--format=%(refname)", DISCARDED, cwd=root)
    if listing.returncode:
        return
    marker = DISCARDED.count("/") + 2  # the segment after the audit id
    _delete(root, [ref for ref in listing.stdout.splitlines()
                   if len(parts := ref.split("/")) > marker and parts[marker] == line_id])


def drop_branches(root: str, names: list[str]) -> None:
    """Delete each named branch, and its ``host-``/``mirror-`` siblings, where they exist."""
    if not names:
        return
    wanted = set()
    for name in names:
        rest = name.split("/", 1)[1] if "/" in name else name
        wanted.update(prefix + rest for prefix in BRANCH_PREFIXES)
    listing = _git("for-each-ref", "--format=%(refname)", "refs/heads", cwd=root)
    if listing.returncode:
        return
    _delete(root, [ref for ref in listing.stdout.splitlines()
                   if ref.removeprefix("refs/heads/") in wanted])


def erase_git_leftovers(db, conv: dict) -> None:
    """Recovery refs always; branches only once the worktree that has them checked out is gone."""
    line_id, cwd = conv["id"], conv.get("cwd") or ""
    branches: dict[str, list[str]] = {}
    if root := managed_root(cwd):
        branches[root] = [branch_name(cwd)] if not os.path.lexists(cwd) else []
    for item in workspaces(db, line_id):
        branches.setdefault(item["repository"], [])
        if not os.path.lexists(item["path"]):
            branches[item["repository"]].append(item["branch"])
    for root, names in branches.items():
        if os.path.isdir(root):
            drop_recovery_refs(root, line_id)
            drop_branches(root, names)
