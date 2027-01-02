"""Is the checkout a line works in current, and is it clean?

A root captain briefed itself from a checkout whose ``main`` was 102 commits
behind ``origin/main`` and carried an old, uncommitted plan document. Nothing
told it, so it planned the wrong book; every child line it spawned was cut
from the same stale base. The line hears the checkout report when a captain
is appointed and when a child is born. A machine may not cut a child from
a base that is behind its upstream.

The check never changes the checkout. Pulling, resetting or stashing a
person's working tree is theirs to do; the report says what it found and the
captain asks.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass, replace

from .secret_env import server_child_env

FETCH_TIMEOUT = 20
GIT_TIMEOUT = 5


def _git(cwd: str, *args: str, timeout: int = GIT_TIMEOUT) -> subprocess.CompletedProcess[str]:
    env = server_child_env(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")
    return subprocess.run(["git", "-C", cwd, *args], capture_output=True, encoding="utf-8",
                          errors="replace", env=env, timeout=timeout, check=False)


@dataclass(frozen=True)
class CheckoutHealth:
    sha: str
    branch: str            # "HEAD" when detached
    upstream: str | None   # e.g. origin/main; None when the branch tracks nothing
    fetched: bool          # the upstream was refreshed just now
    ahead: int | None
    behind: int | None
    modified: int          # tracked files with changes
    untracked: int
    status_known: bool = True

    @property
    def stale(self) -> bool:
        return self.behind is not None and self.behind > 0

    @property
    def dirty(self) -> bool:
        return bool(self.modified or self.untracked)


def _count(cwd: str, spec: str) -> int | None:
    try:
        done = _git(cwd, "rev-list", "--count", spec)
    except (OSError, subprocess.SubprocessError):
        return None
    return int(done.stdout.strip()) if done.returncode == 0 and done.stdout.strip() else None


def _divergence(path: str) -> tuple[int | None, int | None]:
    try:
        done = _git(path, "rev-list", "--left-right", "--count", "HEAD...@{upstream}")
        if not done.returncode:
            ahead, behind = done.stdout.split()
            return int(ahead), int(behind)
    except (OSError, subprocess.SubprocessError):
        pass
    # A slow ahead query must not mask a stale checkout.
    return _count(path, "@{upstream}..HEAD"), _count(path, "HEAD..@{upstream}")


def _snapshot(path: str) -> CheckoutHealth | None:
    """Read the branch, cached divergence and file counts in a single Git call."""
    try:
        status = _git(path, "status", "--porcelain=v2", "--branch", "--ahead-behind",
                      "--untracked-files=normal")
    except (OSError, subprocess.SubprocessError):
        status = None
    if status is None or status.returncode:
        # A slow working tree must not hide a stale branch. Read just the refs.
        head = _git(path, "rev-parse", "--short=7", "HEAD")
        if head.returncode or not head.stdout.strip():
            return None
        branch = _git(path, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip() or "HEAD"
        tracking = _git(path, "rev-parse", "--abbrev-ref", "@{upstream}")
        upstream = tracking.stdout.strip() if not tracking.returncode else None
        count = None if upstream else 0
        return CheckoutHealth(head.stdout.strip(), branch, upstream, False, count, count,
                              0, 0, status_known=False)

    headers = {}
    modified = untracked = 0
    for line in status.stdout.split("\n"):
        if line.startswith("# branch."):
            key, _, value = line.removeprefix("# branch.").partition(" ")
            headers[key] = value
        elif line.startswith(("1 ", "2 ", "u ")):
            modified += 1
        elif line.startswith("? "):
            untracked += 1
    oid = headers.get("oid")
    if not oid or oid == "(initial)":
        return None
    branch = headers["head"]
    upstream = headers.get("upstream")
    ahead = behind = None if upstream else 0
    if "ab" in headers:
        ahead, negative_behind = map(int, headers["ab"].split())
        behind = -negative_behind
    return CheckoutHealth(oid[:7], "HEAD" if branch == "(detached)" else branch,
                          upstream, False, ahead, behind, modified, untracked)


def inspect(path: str | None, *, fetch: bool = True) -> CheckoutHealth | None:
    """Refresh a tracked branch when asked, retaining cached counts if offline."""
    if not path or not os.path.isdir(path):
        return None
    try:
        health = _snapshot(path)
    except (OSError, subprocess.SubprocessError):
        return None
    if not health or not health.upstream:
        return health
    if not fetch and health.behind is not None:
        return health
    fetched = False
    if fetch:
        remote = health.upstream.split("/", 1)[0]
        try:
            fetched = _git(path, "fetch", "--quiet", remote, timeout=FETCH_TIMEOUT).returncode == 0
        except (OSError, subprocess.SubprocessError):
            pass
    # A failed fetch can still advance our tracking ref before another ref fails.
    ahead, behind = _divergence(path)
    if behind is None and (health.stale or (not fetched and health.behind is not None)):
        return health  # Only the pre-fetch comparison is reliable.
    return replace(health, fetched=fetched, ahead=ahead, behind=behind)


def _plural(n: int, noun: str) -> str:
    return f"{n} {noun}{'' if n == 1 else 's'}"


def describe(health: CheckoutHealth | None) -> str | None:
    """One line for the room; None outside git."""
    if health is None:
        return None
    where = f"{health.sha} on {health.branch}"
    if health.upstream is None:
        sync = "tracking no upstream"
    elif health.ahead == health.behind == 0:
        sync = f"up to date with {health.upstream}"
    elif not health.ahead and not health.behind:
        sync = f"comparison with {health.upstream} unavailable"
    else:
        parts = []
        if health.behind:
            parts.append(f"{_plural(health.behind, 'commit')} behind")
        if health.ahead:
            parts.append(f"{_plural(health.ahead, 'local commit')} ahead of")
        sync = f"{' and '.join(parts)} {health.upstream}"
    if health.upstream and not health.fetched:
        sync += " (upstream not refreshed)"
    tree = "clean" if health.status_known else "status unavailable"
    if health.dirty:
        bits = []
        if health.modified:
            bits.append(f"{_plural(health.modified, 'modified file')}")
        if health.untracked:
            bits.append(f"{_plural(health.untracked, 'untracked file')}")
        tree = ", ".join(bits)
    text = f"☏ checkout: {where}, {sync}; working tree {tree}"
    if health.stale:
        text += (" — STALE: work planned from here starts in the past. Nobody but a person "
                 "pulls, resets or stashes this checkout; ask before basing anything on it")
    elif health.dirty:
        text += " — uncommitted work belongs to someone; do not stage, stash or discard it"
    return text


def stale_base_reason(health: CheckoutHealth | None) -> str | None:
    """Why a machine may not cut a child line from this checkout, or None."""
    if health is None or not health.stale:
        return None
    return (f"this checkout is {_plural(health.behind, 'commit')} behind {health.upstream}; a "
            "child line cut from it would start in the past — ask the person to bring "
            f"{health.branch} up to date, or create the child or task with base:\"upstream\"")


def default_upstream(path: str | None) -> str | None:
    """The repository's configured upstream default: ``origin/HEAD`` when the
    clone sets it, else the current branch's upstream. None when the checkout
    has neither — there is nothing fetched to cut from."""
    if not path or not os.path.isdir(path):
        return None
    head = _git(path, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
    if head.returncode == 0 and head.stdout.strip():
        return head.stdout.strip()
    tracked = _git(path, "rev-parse", "--abbrev-ref", "@{upstream}")
    if tracked.returncode == 0 and tracked.stdout.strip():
        return tracked.stdout.strip()
    return None


def child_base_ref(
    path: str | None, want_upstream: bool, human: bool, health: CheckoutHealth | None,
) -> tuple[str | None, str | None]:
    """Where a new child line branches from, and why it may not.

    ``(None, None)`` is today's default: the parent checkout's HEAD. With
    ``want_upstream`` — the deliberate cut for a checkout left behind — the
    default upstream is fetched and returned as the start point instead, so
    the stale-checkout refusal does not apply: the child starts at what the
    upstream already has, never in the past.
    """
    if not want_upstream:
        if not human and (reason := stale_base_reason(health)):
            return None, reason
        return None, None
    return fetch_upstream(path)


def fetch_upstream(path: str | None) -> tuple[str | None, str | None]:
    """Fetch the repository's default upstream; ``(ref, None)`` or ``(None, why not)``."""
    ref = default_upstream(path)
    if ref is None:
        return None, ("no upstream to cut from: the repository has neither an origin/HEAD "
                      "nor an upstream on its current branch")
    remote = ref.split("/", 1)[0]
    fetched = _git(path, "fetch", "--quiet", remote, timeout=FETCH_TIMEOUT)
    if fetched.returncode != 0:
        return None, f"the upstream {ref} could not be fetched from {remote}"
    return ref, None
