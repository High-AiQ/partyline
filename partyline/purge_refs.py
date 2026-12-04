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


def recovery_refs(root: str, line_id: str) -> list[str]:
    """Every ``refs/partyline/discarded/*/<line id>/*`` ref in the repository."""
    marker = DISCARDED.count("/") + 2  # the segment after the audit id
    return [ref for ref in _refs(root, DISCARDED)
            if len(parts := ref.split("/")) > marker and parts[marker] == line_id]


def checked_out(root: str, ignore: tuple[str, ...] = ()) -> set[str]:
    """Branches some worktree of this repository has checked out, except those at ``ignore``."""
    listing = _git("worktree", "list", "--porcelain", cwd=root)
    if listing.returncode:
        return set()
    names, path = set(), ""
    for field in listing.stdout.splitlines():
        if field.startswith("worktree "):
            path = field.removeprefix("worktree ")
        elif field.startswith("branch refs/heads/") and path not in ignore:
            names.add(field.removeprefix("branch refs/heads/"))
    return names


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


def branch_refs(db, root: str, line_id: str, names: list[str], ignore: tuple[str, ...] = ()) -> list[str]:
    """Each named branch and its ``host-``/``mirror-`` siblings that exist and no other line uses.

    ``ignore`` lists checkouts that are about to go, so their branch does not count as busy.
    """
    rest = {name.split("/", 1)[1] if "/" in name else name for name in names}
    busy = checked_out(root, ignore) | owned_elsewhere(db, line_id, root)
    wanted = {prefix + name for name in rest for prefix in BRANCH_PREFIXES} - busy
    return [ref for ref in _refs(root, "refs/heads") if ref.removeprefix("refs/heads/") in wanted]


def _targets(db, conv: dict) -> list[tuple[str, str, str]]:
    """``(repository root, branch name, checkout path)`` for the line's own checkouts."""
    cwd = conv.get("cwd") or ""
    found = [(root, branch_name(cwd), cwd)] if (root := managed_root(cwd)) else []
    found += [(item["repository"], item["branch"], item["path"]) for item in workspaces(db, conv["id"])]
    return [row for row in found if os.path.isdir(row[0])]


def _anchors(root: str, names: list[str]) -> list[str]:
    anchors = {f"{ANCHOR}/{name.removeprefix('line/')}" for name in names}
    return [ref for name in names for ref in _refs(root, f"{ANCHOR}/{name.removeprefix('line/')}")
            if ref in anchors]


def check_locks(db, conv: dict) -> None:
    """Read-only: refuse with 409 if Git holds a lock on any ref this delete will remove.

    Covers recovery refs, preserved-worktree refs, task anchors and branches, so the whole
    selection can be checked before the first line changes.
    """
    targets = _targets(db, conv)
    for root in dict.fromkeys(row[0] for row in targets):
        paths = [path for repo, _, path in targets if repo == root]
        names = [name for repo, name, _ in targets if repo == root]
        refs = [*recovery_refs(root, conv["id"]),
                *(ref for path in paths for ref in preserved_refs(root, path)),
                *_anchors(root, names), *branch_refs(db, root, conv["id"], names, tuple(paths))]
        if not refs:
            continue
        common = _git("rev-parse", "--git-common-dir", cwd=root).stdout.strip() or ".git"
        base = os.path.join(root, common)
        for lock in [*(os.path.join(base, ref + ".lock") for ref in refs),
                     os.path.join(base, "packed-refs.lock")]:
            if os.path.lexists(lock):
                raise HTTPException(409, f"git is holding {lock}; retry the delete")


def clear_refs(db, conv: dict) -> None:
    """Everything of the line's in Git that can go while its checkout still exists.

    Runs before the checkout is removed and only after :func:`check_locks`, so a refusal leaves
    the line, its files and its checkout untouched and the delete can be retried.
    """
    check_locks(db, conv)
    targets = _targets(db, conv)
    for root in dict.fromkeys(row[0] for row in targets):
        paths = [path for repo, _, path in targets if repo == root]
        _delete(root, recovery_refs(root, conv["id"]))
        drop_snapshot_bundles(db, root, conv["id"], paths)
        _delete(root, [ref for path in paths for ref in preserved_refs(root, path)])


def erase_branches(db, conv: dict) -> None:
    """Task anchors and branches of the checkouts that are gone now.

    A refusal here comes after the checkout was removed, so the message says so; the line and its
    uploads stay and a retry finishes the job.
    """
    gone = [(root, name) for root, name, path in _targets(db, conv) if not os.path.lexists(path)]
    for root in dict.fromkeys(root for root, _ in gone):
        names = [name for repo, name in gone if repo == root]
        try:
            _delete(root, [*_anchors(root, names), *branch_refs(db, root, conv["id"], names)])
        except HTTPException as exc:
            raise HTTPException(
                409, f"checkout removed, branch cleanup refused; retry the delete: {exc.detail}") from exc
