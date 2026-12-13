"""Partyline never deletes a directory that contains a git repository of its own.

A task line once kept two separate clones inside its managed worktree; they were
ignored by the project repository, so ``git status`` called the worktree clean,
and ``git worktree remove --force`` deleted the clones with every commit that
existed nowhere else (`docs/lessons.md`). Every place that removes a worktree or
checkout asks here first: a directory holding a nested repository is kept, counts
as not clean, and is named in the result. ``discard`` does not waive it.
"""

import logging
import os
import subprocess

from .line_worktree import _git, rev

logger = logging.getLogger(__name__)

SKIP = frozenset({"node_modules"})
MAX_DEPTH = 8


def git_clean(directory: str, mirror: str | None = None) -> bool:
    """A shared index can be ahead of host HEAD. Check it and the files separately."""
    try:
        if mirror:
            if rev(directory, "rev-parse", "--verify", "--end-of-options", f"{mirror}^{{commit}}") != mirror:
                return False
            for args in (("diff", "--quiet"), ("diff", "--cached", "--quiet")):
                if _git(*args, mirror, "--", cwd=directory).returncode:
                    return False
            done = _git("ls-files", "--others", "--exclude-standard", "-z", cwd=directory)
        else:
            done = _git("status", "--porcelain", "--untracked-files=all", cwd=directory)
        return done.returncode == 0 and not done.stdout
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return False


def clean_worktree(directory: str, mirror: str | None = None) -> bool:
    """A git worktree of another clone (its `.git` file points back at it) with nothing uncommitted."""
    link = os.path.join(directory, ".git")
    try:
        if os.path.islink(link) or not os.path.isfile(link):
            return False
        with open(link, encoding="utf-8") as file:
            text = file.read().strip()
        gitdir = text.removeprefix("gitdir:").strip()
        with open(os.path.join(gitdir, "gitdir"), encoding="utf-8") as file:
            back = file.read().strip()
        registered = os.path.basename(os.path.dirname(gitdir)) == "worktrees"
        if not registered or os.path.realpath(back) != os.path.realpath(link):
            return False
    except (OSError, UnicodeError):
        return False
    return git_clean(directory, mirror)


def nested_repositories(path: str, max_depth: int = MAX_DEPTH, skip: frozenset = SKIP,
                        lenient: bool = False, mirrors: dict[str, str] | None = None) -> list[str]:
    """Every directory under ``path`` holding a ``.git`` (directory or file), relative.

    ``lenient`` leaves out a clean, registered worktree of a clone: its commits live in that
    clone, and a task's workspace is removed through git (`task_teardown`). The path's own
    ``.git`` is not nested. Ignored files count; ``node_modules`` is skipped,
    a repository is reported and not entered, and the walk stops ``max_depth`` levels down.
    """
    found: list[str] = []

    def walk(directory: str, depth: int) -> None:
        if directory != path and os.path.lexists(os.path.join(directory, ".git")):
            if not (lenient and clean_worktree(directory, (mirrors or {}).get(directory))):
                found.append(os.path.relpath(directory, path))
            return
        try:
            entries = list(os.scandir(directory))
        except OSError:
            return
        for entry in entries:
            if (depth < max_depth and entry.name not in skip and entry.name != ".git"
                    and entry.is_dir(follow_symlinks=False)):
                walk(entry.path, depth + 1)

    walk(path, 0)
    return sorted(found)


def keep_reason(path: str, lenient: bool = False,
                mirrors: dict[str, str] | None = None) -> str | None:
    """``kept <path>: contains repositories …`` when ``path`` must not be deleted, else None."""
    if not os.path.isdir(path):
        return None
    nested = nested_repositories(path, lenient=lenient, mirrors=mirrors)
    if not nested:
        return None
    reason = f"kept {path}: contains repositories {', '.join(nested)}"
    logger.warning(reason)
    return reason
