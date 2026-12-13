"""Partyline-owned review worktrees: a disposable checkout per reviewed SHA.

Sub-captains used to run ``git worktree add /tmp/...`` for adversarial reviews
and nothing ever pruned them. A review gets a managed home instead: the
facility checks the exact SHA out at ``<repo>/.review/<full sha>``, detached,
records it on the line, and prunes every review worktree of a line when the
line retires or its SHA is accepted. Captains point reviewers at it instead of
teaching raw git; the SHAs themselves stay in the repository, so pruning a
review checkout can never lose the work that was reviewed.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import time

from fastapi import HTTPException, Request

from .auth_guard import request_principal
from .auxiliary_removal import remove_checkout
from .nested_repositories import keep_reason
from .system_notice import post_system_notice
from .hierarchy_contracts import ReviewWorktreeIn, ReviewWorktreeOut
from .worktree_recovery import add_worktree, locked_paths
from .line_worktree import REVIEW_DIR, _exclude, _git, line_cwd, repo_and_worktree, rev
from .machine_scope import deny_unless
from .task_workspaces import workspaces
from .review_scope import ReviewError, resolve_repository  # noqa: F401  (re-exported)

logger = logging.getLogger(__name__)

_SHA = re.compile(r"[0-9a-f]{4,64}")
_SHA_DIR = re.compile(r"[0-9a-f]{40}")


def repo_of(db, conv_id: str) -> str:
    if (spaces := workspaces(db, conv_id)):
        return spaces[0]["repository"]  # a plain task folder is no repository
    root, _worktree = repo_and_worktree(line_cwd(db, conv_id) or "")
    if root is None:
        raise ReviewError(409, "this line does not work inside a git repository")
    return root


def subtree_repository(db, conv_id: str, repository: str) -> str:
    """The repository a review worktree may be created in, for one line."""
    return subtree_repository_line(db, conv_id, repository)[0]


def subtree_repository_line(db, conv_id: str, repository: str) -> tuple[str, str | None]:
    """``(repository root, the subtree line that works in it)`` for one line.

    Empty ``repository`` names the line's own repository and the line itself
    is returned as ``None`` — the caller already has its checkout. A named
    repository is allowed when the line — or any line of its subtree — works
    in it: a captain verifies a candidate against the repository it actually
    affects (finding 2.2), and never reaches outside its subtree. The
    matching line comes back so follow-up work (ignore rules, worktree
    state) probes that line's own checkout, not the caller's.
    """
    return resolve_repository(db, conv_id, repository)


def _registered(root: str, path: str) -> bool:
    """The path is a worktree git actually knows about in this repository."""
    done = _git("worktree", "list", "--porcelain", cwd=root)
    return done.returncode == 0 and f"worktree {path}\n" in done.stdout


def _pinned_at(root: str, path: str, full: str) -> bool:
    """The registered worktree at path is checked out at exactly the requested commit."""
    return _registered(root, path) and rev(path, "rev-parse", "HEAD") == full


def _adopt_private_lfs(root: str, conv_id: str) -> None:
    """Expose a pre-share fence mirror's unpushed LFS objects before the checkout smudges them."""
    from .git_fence import mirror_store
    from .git_fence_lfs import adopt_private_store

    mirror = mirror_store(root, conv_id)
    if mirror:
        try:
            adopt_private_store(os.path.join(root, ".git"), mirror)
        except (OSError, ValueError) as exc:
            raise ReviewError(
                409, f"unpushed Git LFS objects held in this line's fence mirror cannot be "
                     f"exposed to a review checkout ({exc}); resolve the conflicting entry "
                     "under the repository's .git/lfs/objects, then request the review again"
            ) from exc


def create_review_worktree(db, conv_id: str, sha: str, repository: str = "") -> dict:
    """Check a SHA out at ``<repo>/.review/<sha>`` and record it on the line.

    The repository is the line's own, or — when named — one a line of its
    subtree works in; the checkout lands in that repository and the record on
    the calling line, so its retirement or acceptance prunes it wherever it
    was created. Creating the same SHA twice returns the same worktree — a
    review that was interrupted picks its checkout back up instead of
    stacking copies.
    """
    conv = db.get_conversation(conv_id)
    if conv is None:
        raise ReviewError(404, "line not found")
    root = subtree_repository(db, conv_id, repository)
    name = (sha or "").strip().lower()
    if not _SHA.fullmatch(name):
        raise ReviewError(400, "pass the commit SHA (hex) to review")
    full = rev(root, "rev-parse", "--verify", "--quiet", f"{name}^{{commit}}")
    if full is None:
        raise ReviewError(400, f"no commit {name} in this repository")
    path = os.path.realpath(os.path.join(root, REVIEW_DIR, full))
    existing = db._exec(
        "SELECT sha, created_at FROM review_worktrees WHERE path=?", (path,)
    ).fetchone()
    if existing and os.path.isdir(path) and _pinned_at(root, path, full):
        return {"conv_id": conv_id, "sha": existing["sha"],
                "path": path, "created_at": existing["created_at"]}
    os.makedirs(os.path.join(root, REVIEW_DIR), exist_ok=True)
    _exclude(root, REVIEW_DIR)
    if os.path.isdir(path) and not _registered(root, path):
        # A directory git does not know is not a review checkout — it may be
        # a crashed or hand-made tree, and adopting it would seat a reviewer
        # somewhere the exact SHA is not checked out. Under .review it is
        # partyline's: replace it, never adopt it.
        if (kept := keep_reason(path)):
            raise ReviewError(409, kept)
        shutil.rmtree(path, ignore_errors=True)
    elif os.path.isdir(path) and not _pinned_at(root, path, full):
        if not remove_review_path(path):
            raise ReviewError(
                409, f"a stale review checkout occupies {path} and git will not release it"
            )
    if not os.path.isdir(path):
        _adopt_private_lfs(root, conv_id)
        _git("worktree", "prune", cwd=root)  # a hand-deleted checkout leaves a stale registration
        done = add_worktree(root, path, "--detach", path, full, git=_git)
        if done.returncode != 0:
            detail = (done.stderr or "").strip().splitlines()
            raise ReviewError(
                409, f"cannot create the review worktree: {detail[-1] if detail else 'git failed'}"
            )
    from .review_dependencies import provision, sources_for
    from .review_environments import changed_files, entries_for
    from .review_install_sandbox import DependencyError
    try:
        changed = changed_files(db, conv_id, root, full)
        provision(path, sources_for(db, conv_id, root), changed, entries_for(db, root, changed))
    except ValueError as exc:
        raise DependencyError(str(exc)) from exc
    created_at = time.time()
    db._exec(
        "INSERT INTO review_worktrees(conv_id,sha,path,created_at) VALUES(?,?,?,?) "
        "ON CONFLICT(path) DO UPDATE SET conv_id=excluded.conv_id, sha=excluded.sha, "
        "created_at=excluded.created_at",
        (conv_id, full, path, created_at),
    )
    return {"conv_id": conv_id, "sha": full, "path": path, "created_at": created_at}


def list_review_worktrees(db, conv_id: str) -> list[dict]:
    return [
        dict(row) for row in db._exec(
            "SELECT conv_id, sha, path, created_at FROM review_worktrees "
            "WHERE conv_id=? ORDER BY created_at", (conv_id,),
        ).fetchall()
    ]


def remove_review_path(path: str, *, errors: list[str] | None = None) -> bool:
    """Delete one review worktree; optionally collect safe refusal diagnostics."""
    return remove_checkout(path, REVIEW_DIR, git=_git, fallback=False, errors=errors)


def prune_accepted_review(db, conv_id: str, sha: str) -> int:
    """Remove the accepted SHA's review worktrees of one line.

    Reviews of other SHAs stay until the line retires: they may still be
    mid-review, and only the accepted hand-off is settled.
    """
    removed = 0
    rows = db._exec(
        "SELECT path FROM review_worktrees WHERE conv_id=? AND sha=?", (conv_id, sha)
    ).fetchall()
    for row in rows:
        if remove_review_path(row["path"]):
            db._exec("DELETE FROM review_worktrees WHERE path=?", (row["path"],))
            removed += 1
    return removed


def prune_review_worktrees(db, conv_id: str) -> dict:
    """Drop every review worktree recorded for the line. The SHAs stay in the repo.

    Returns ``{"removed": n, "kept": m}`` — ``kept`` counts worktrees git
    would not release (a locked checkout), whose records stay so a later
    prune or sweep can try again.
    """
    removed = kept = 0
    rows = db._exec(
        "SELECT path FROM review_worktrees WHERE conv_id=?", (conv_id,)
    ).fetchall()
    for row in rows:
        if remove_review_path(row["path"]):
            db._exec("DELETE FROM review_worktrees WHERE path=?", (row["path"],))
            removed += 1
        else:
            kept += 1
    return {"removed": removed, "kept": kept}


def sweep_review_worktrees(db, root: str, *, report=None) -> None:
    """Startup sweep for one repository's ``.review`` directory.

    A checkout whose line is gone, archived, or unrecorded is a leftover —
    the server died mid-review, or the record was lost — and partyline owns
    the directory. Only full-SHA directories are touched, so anything else a
    repository keeps in ``.review`` is never partyline's to delete.
    """
    directory = os.path.join(root, REVIEW_DIR)
    if not os.path.isdir(directory):
        return
    rows = {row["path"]: row["conv_id"] for row in
            db._exec("SELECT path, conv_id FROM review_worktrees").fetchall()}
    from .storage_cleanup import attempt, result
    from .storage_sweep_state import track
    from .storage_worktrees import in_use

    locked = locked_paths(root)
    report = result() if report is None else report
    for name in track(sorted(os.listdir(directory)), report):
        path = os.path.join(directory, name)
        if path in locked or in_use(db, path) or db._exec(
                "SELECT 1 FROM retirement_preserved_paths WHERE path=?", (path,)).fetchone():
            continue
        if not os.path.isdir(path) or not _SHA_DIR.fullmatch(name):
            continue
        conv = db.get_conversation(rows[path]) if path in rows else None
        if conv is not None and not conv.get("archived_at"):
            continue  # a live line is still reviewing here
        def remove(path=path):
            with db._runtime_serialized():
                if reason := in_use(db, path):
                    return reason
                if not remove_review_path(path):
                    return "it could not be removed"
                db._exec("DELETE FROM review_worktrees WHERE path=?", (path,))
            logger.info("review worktree sweep: removed %s", path)
            return None

        attempt(report, path, remove)
    for path in rows:
        if path.startswith(directory + os.sep) and not os.path.isdir(path) and not _registered(root, path):
            db._exec("DELETE FROM review_worktrees WHERE path=?", (path,))


def register_review_routes(app, runtime) -> None:
    @app.post(
        "/api/conversations/{conv_id}/review-worktrees",
        response_model=ReviewWorktreeOut, status_code=201,
    )
    async def create(request: Request, conv_id: str, body: ReviewWorktreeIn):
        db = runtime.db
        # Creation writes into the line's repository: a mutating act, not a read.
        deny_unless(db, request_principal(request), conv_id, "write")
        principal = request_principal(request)
        try:
            done = await asyncio.to_thread(create_review_worktree, db, conv_id, body.sha, body.repository)
        except ReviewError as exc:
            raise HTTPException(exc.status_code, exc.detail) from exc
        await post_system_notice(
            runtime,
            conv_id,
            f"☏ review worktree: {done['path']} — detached at {done['sha'][:12]} for the "
            "adversarial review; partyline prunes it when the line retires or the SHA is accepted",
            actor=principal,
        )
        return done

    @app.get(
        "/api/conversations/{conv_id}/review-worktrees",
        response_model=list[ReviewWorktreeOut],
    )
    def index(request: Request, conv_id: str):
        deny_unless(runtime.db, request_principal(request), conv_id, "read")
        return list_review_worktrees(runtime.db, conv_id)
