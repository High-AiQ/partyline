"""A deliberate delete leaves no hidden recovery copies of the line in Git.

Retirement files recovery refs under ``refs/partyline/discarded/<audit>/<line id>/``,
path-keyed preserved-worktree refs and a task anchor, so a captain's archived work
stays recoverable. When a person deletes the line for good those refs, and the line's
own branches, go with it. Git objects may linger until Git collects them; nothing
here runs ``gc``. A branch another checkout or line still uses is never deleted, and
a Git refusal is raised so the line's rows stay and the delete can be retried.
"""

from __future__ import annotations

import json
import os
import shutil

from fastapi import HTTPException

from .line_worktree import _git
from .task_workspaces import ANCHOR, workspaces
from .worktree_cleanup import preserved_refs
from .worktree_storage import snapshot_root
from .worktree_paths import branch_name, managed_root

DISCARDED = "refs/partyline/discarded"
BRANCH_PREFIXES = ("line/", "host-line/", "mirror-line/")


def _delete(root: str, refs: list[str]) -> None:
    for ref in refs:
        done = _git("update-ref", "-d", ref, cwd=root)
        if done.returncode:
            raise HTTPException(409, f"could not delete {ref}: {done.stderr.strip()[:200]}")


def _refs(root: str, pattern: str) -> list[str]:
    listing = _git("for-each-ref", "--format=%(refname)", pattern, cwd=root)
    return listing.stdout.splitlines() if listing.returncode == 0 else []


def drop_recovery_refs(root: str, line_id: str) -> None:
    """Delete every ``refs/partyline/discarded/*/<line id>/*`` ref in the repository."""
    marker = DISCARDED.count("/") + 2  # the segment after the audit id
    _delete(root, [ref for ref in _refs(root, DISCARDED)
                   if len(parts := ref.split("/")) > marker and parts[marker] == line_id])


def checked_out(root: str) -> set[str]:
    """Branches some worktree of this repository has checked out."""
    listing = _git("worktree", "list", "--porcelain", cwd=root)
    return {field.removeprefix("branch refs/heads/") for field in listing.stdout.splitlines()
            if field.startswith("branch refs/heads/")} if listing.returncode == 0 else set()


def owned_elsewhere(db, line_id: str, root: str) -> set[str]:
    """Full branch names that another line's checkout or task workspace in this repository uses."""
    names = {branch_name(row["cwd"]) for row in db._exec(
        "SELECT cwd FROM conversations WHERE id<>? AND cwd IS NOT NULL AND cwd<>''", (line_id,))
        if managed_root(row["cwd"]) == root}
    names |= {row["branch"] for row in db._exec(
        "SELECT branch FROM task_workspaces WHERE conv_id<>? AND repository=?", (line_id, root))}
    return {prefix + name.split("/", 1)[1] for name in names if "/" in name for prefix in BRANCH_PREFIXES}


def drop_snapshot_bundles(db, root: str, line_id: str, paths: list[str]) -> None:
    """Remove the saved snapshots whose manifest names this line.

    A checkout path is reused by later lines, so the path alone proves nothing; bundles saved
    before manifests carried a line id are kept.
    """
    for path in paths:
        directory = snapshot_root(db, root, path)
        for manifest in directory.glob("*/manifest.json"):
            try:
                owner = json.loads(manifest.read_text(encoding="utf-8")).get("line")
            except (OSError, ValueError):
                continue
            if owner == line_id:
                shutil.rmtree(manifest.parent, ignore_errors=True)
        if directory.is_dir() and not any(directory.glob("*/manifest.json")):
            shutil.rmtree(directory, ignore_errors=True)  # only kept.json notes are left


def drop_branches(db, root: str, line_id: str, names: list[str]) -> None:
    """Delete each named branch and its ``host-``/``mirror-`` siblings, unless another line uses it."""
    if not names:
        return
    rest = {name.split("/", 1)[1] if "/" in name else name for name in names}
    busy = checked_out(root) | owned_elsewhere(db, line_id, root)
    wanted = {prefix + name for name in rest for prefix in BRANCH_PREFIXES} - busy
    _delete(root, [ref for ref in _refs(root, "refs/heads")
                   if ref.removeprefix("refs/heads/") in wanted])


def erase_git_leftovers(db, conv: dict) -> None:
    """Recovery refs always; branches only once the worktree that has them checked out is gone."""
    line_id, cwd = conv["id"], conv.get("cwd") or ""
    branches: dict[str, list[str]] = {}
    paths: dict[str, list[str]] = {}
    if root := managed_root(cwd):
        branches[root] = [branch_name(cwd)] if not os.path.lexists(cwd) else []
        paths[root] = [cwd]
    for item in workspaces(db, line_id):
        branches.setdefault(item["repository"], [])
        paths.setdefault(item["repository"], []).append(item["path"])
        if not os.path.lexists(item["path"]):
            branches[item["repository"]].append(item["branch"])
    for root, names in branches.items():
        if not os.path.isdir(root):
            continue
        drop_recovery_refs(root, line_id)
        drop_snapshot_bundles(db, root, line_id, paths.get(root, []))
        _delete(root, [ref for path in paths.get(root, []) for ref in preserved_refs(root, path)])
        _delete(root, [ref for name in names for ref in
                       _refs(root, f"{ANCHOR}/{name.removeprefix('line/')}")
                       if ref == f"{ANCHOR}/{name.removeprefix('line/')}"])
        drop_branches(db, root, line_id, names)
