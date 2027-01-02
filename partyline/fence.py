"""The write fence: every attached process runs inside a platform sandbox
where a protected set — every managed repository and the partyline
database — is read-only, and everything else is writable.

Why: a text brief does not bind a process. Whatever a line's worker is
told, the only durable boundary is the one the kernel enforces at
spawn time. The fence wraps the single place every pty process starts —
``adapters.base.Adapter.start`` — so no adapter can forget it.

The backend is chosen per platform at launch (``backend``): on Linux,
bubblewrap builds a mount namespace — ``/`` bound writable, a full
``/dev`` and ``/proc`` pass through, then every protected repository root
bound read-only, then this line's own
worktree, metadata, review area, and git objects/mirror bound writable
again on top. On Darwin, ``fence_darwin`` feeds ``sandbox-exec`` a
generated profile that denies ``file-write*`` under the protected roots
and the database, then re-allows it under the same carve-outs (no mounts
exist there, so git binds become the weaker documented scope instead).
The environment, the working directory, the process group, and the
network are kept as they were — this is a filesystem fence, not a jail.
A child line's Git needs are layered in by ``git_fence``: shared objects,
a private copy-on-write mirror of refs, and its own worktree metadata.

The protected set is computed fresh at spawn from the database
(``fence_protect.protected_repo_roots``): every non-archived line's
repository root, plus the database file and its sidecars. A repository
not yet known to partyline is therefore writable — a documented
consequence of deriving the set this way. A line whose own ``cwd`` is a
repository's root (the root captain, in the person's checkout) is exempt
from its own repository's protection and keeps that checkout writable,
exactly as before the fence was inverted.

Failure is closed. If the platform's backend exists but cannot run — or
the platform has no backend at all — the process is refused, never
started unconfined. The attach route surfaces that as a 409 with the
reason, the platform, and the switch. The ``write_fence`` feature flag
exists so one restart cycle can turn the fence off in an emergency; the
default is on.

Extra scope is requested, never assumed: a line may be granted more by a
captain above it or by a person, and the grant is recorded on the line
(``conversation_write_grants``), bound writable last so it can restore
access even under a protected root, and visible to the whole room.
"""

from __future__ import annotations

import logging
import os
import sys

from . import docker_bridge_client, docker_relay, features, fence_darwin, fence_protect, git_fence
from . import fence_workspaces
from .argv_limits import (
    MAX_ARGV_TOTAL_BYTES,
    SCOPE_ARGV_HEADROOM_BYTES,
    argv_within_budget,
    effective_execve_total_limit,
    execve_total_bytes,
    validate_argv,
)
from .fence_paths import darwin_write_set, write_set

logger = logging.getLogger(__name__)
BWRAP = "/usr/bin/bwrap"
DEV_ROOT = "/dev"


class FenceUnavailable(RuntimeError):
    """The fence cannot be created; the process must not start unconfined."""


def bwrap_available() -> bool:
    return os.path.isfile(BWRAP) and os.access(BWRAP, os.X_OK)


def backend() -> str:
    """The fence backend this platform gets, decided at launch time:
    bubblewrap on Linux, sandbox-exec on Darwin, restricted tokens on Windows.
    """
    if sys.platform.startswith("linux"):
        return "bubblewrap"
    if sys.platform == "darwin":
        return "sandbox-exec"
    if sys.platform == "win32":
        return "restricted-token"
    return "none"


def backend_available() -> tuple[bool, str]:
    """Whether the platform's backend can run, with a human-readable reason."""
    name = backend()
    if name == "restricted-token":
        from .windows_platform import available
        return available()
    if name == "bubblewrap":
        if bwrap_available():
            return True, ""
        return False, f"{BWRAP} is missing or not executable"
    if name == "sandbox-exec":
        if fence_darwin.sandbox_exec_available():
            return True, ""
        return False, f"{fence_darwin.SANDBOX_EXEC} is missing or not executable"
    return False, f"partyline ships no write-fence backend for platform '{sys.platform}'"


def _refusal(reason: str, remedy: str = "") -> str:
    """Describe the probe failure and the person-side remedy for an attach 409."""
    if not remedy:
        from .fence_probe import remedy as install_remedy

        remedy = install_remedy()
    advice = f" Remedy: {remedy}" if remedy else ""
    return f"{reason}.{advice}"


def existing(paths: list[str]) -> list[str]:
    """Bind sources must exist; a missing path grants or protects nothing."""
    return [p for p in paths if os.path.lexists(p)]


def _inside(path: str, root: str) -> bool:
    """Separator-safe containment: ``/a/bc`` is not inside ``/a/b``."""
    root = root.rstrip(os.sep)
    if not root:
        return True  # "/" contains every absolute path
    return path == root or path.startswith(root + os.sep)


def _grant_paths(att: dict) -> list[str]:
    """Grants that still need a bind: resolved, regular, and not already
    writable.

    A grant outside every protected root is dropped: the fence leaves the
    rest of the filesystem writable, so the bind is pointless — and a grant
    reached through a symlinked parent (``/var/run`` → ``/run``) resolves
    outside the sandbox root, where bubblewrap refuses the bind and the
    process dies before its CLI starts (2.18). Sockets, devices and fifos
    are dropped too: only regular files and directories bind, each onto its
    own resolved path.
    """
    protected = _protected_roots(att)
    kept: list[str] = []
    for grant in att.get("write_grants") or []:
        raw = str(grant.get("path", ""))
        if not raw:
            continue
        if not os.path.exists(raw):
            logger.warning("write-set grant %s inactive: path does not exist", raw)
            continue
        resolved = os.path.realpath(raw)
        if not any(_inside(resolved, root) for root in protected):
            continue  # already writable outside the protected set
        if not (os.path.isfile(resolved) or os.path.isdir(resolved)):
            continue  # a socket, device or fifo: nothing to bind
        kept.append(resolved)
    return kept


def _protected_roots(att: dict) -> list[str]:
    """This attachment's protected repository roots, minus its own — a root
    captain's checkout is exempt from its own repository's protection. A cron run
    gets no exemption: it reads the checkout it works in."""
    own = None if att.get("cron_reports_dir") else fence_protect.own_repo_root(att.get("cwd") or "")
    return [root for root in existing(att.get("protected_roots") or []) if root != own]


def _fence_args(att: dict) -> list[str]:
    return (att.get("adapter_metadata") or {}).get("fence_args") or []


def _build_bwrap_argv(att: dict, command: list[str]) -> list[str]:
    argv = [BWRAP, "--bind", "/", "/", "--dev-bind", DEV_ROOT, DEV_ROOT,
            "--proc", "/proc", "--unshare-user"]
    # Docker relays (docker_relay): hide every line's directory, then bind
    # back only this line's own, so no other line can reach a relay. The
    # trigger is a grant row anywhere on the host, not a directory on disk, so
    # a line that starts before the first grant is hidden too; with no grant
    # anywhere the argv is exactly what it was before relays existed.
    if att.get("docker_relays_exist"):
        # The bridge socket is the server's alone: hidden from everyone, bound back to no one.
        argv += ["--tmpfs", docker_relay.ensure_root(), "--tmpfs", docker_bridge_client.ensure_root()]
        own = os.path.dirname(att.get("docker_socket") or "")
        if own and not existing([own]):
            logger.warning("docker relay directory %s is missing; not binding it", own)
        elif own:
            argv += ["--bind", own, own]
    for root in _protected_roots(att):
        argv += ["--ro-bind", root, root]
    for src, dst, read_only in write_set(att):
        argv += ["--ro-bind" if read_only else "--bind", src, dst]
    for path in existing(att.get("db_paths") or []):
        argv += ["--ro-bind", path, path]
    for path in _grant_paths(att):
        argv += ["--bind", path, path]
    tail = list(command) + [flag for flag in _fence_args(att) if flag not in command]
    return argv + ["--die-with-parent", "--"] + tail


def _bwrap_argv(att: dict, command: list[str]) -> list[str]:
    return validate_argv(_build_bwrap_argv(att, command))


def _darwin_scope(att: dict) -> tuple[list[str], list[str], list[str], list[str]]:
    """The ``(deny, allow)`` path lists ``fence_darwin.profile`` needs:
    protected roots plus the database to deny, carve-outs plus grants to
    allow back in.
    """
    cwd = att.get("cwd") or ""
    deny = _protected_roots(att) + existing(att.get("db_paths") or [])
    nested = fence_workspaces.checkouts(att)
    deny_git = git_fence.darwin_protected_git_paths(cwd)
    deny_git += [p for path in nested for p in git_fence.darwin_protected_git_paths(path)]
    allow = darwin_write_set(att) + _grant_paths(att)
    allow_git = [] if att.get("cron_reports_dir") else existing(
        [git_fence._worktree_gitdir(path) or "" for path in [cwd, *nested]])
    return deny, allow, deny_git, allow_git


def command_argv(att: dict, command: list[str]) -> list[str]:
    """A fenced argv for a one-off command run as this attachment (5.6).

    Same write set, same protected roots, same fence args a spawned process
    of this line would get — so gate commands declared by a captain never
    run unfenced inside the server.
    """
    from . import fence_probe

    if not features.enabled("write_fence"):
        raise FenceUnavailable(_refusal("the write fence is disabled"))
    result = fence_probe.cached_result()
    if result is not None and not result[0]:
        raise FenceUnavailable(_refusal(result[1], result[2]))
    available, reason = backend_available()
    if not available:
        raise FenceUnavailable(_refusal(reason))
    if backend() == "restricted-token":
        # WindowsRuntime applies the restricted token around ConPTY itself; a
        # one-off subprocess here would get no token at all. 501, never a
        # fake fence.
        raise FenceUnavailable(_refusal(
            "gate commands cannot be fenced on this backend"))
    if backend() == "sandbox-exec":
        from . import fence_darwin

        deny, allow, deny_git, allow_git = _darwin_scope(att)
        return fence_darwin.argv(deny, allow, deny_git, allow_git,
                                 command, _fence_args(att))
    return _bwrap_argv(att, command)


def _wrap_launch(att: dict, command: list[str], fenced: bool) -> list[str]:
    if not fenced:
        return list(command)
    if backend() == "restricted-token":
        # WindowsRuntime establishes verified permissions before resuming ConPTY.
        return list(command) + _fence_args(att)
    if backend() == "sandbox-exec":
        deny, allow, deny_git, allow_git = _darwin_scope(att)
        return fence_darwin.argv(deny, allow, deny_git, allow_git,
                                 command, _fence_args(att))
    return _build_bwrap_argv(att, command)


def launch_argv(adapter, *, env=None) -> list[str]:
    """Build a fenced spawn argv; adapters may replace incompatible CLI sandboxes."""
    if callable(revalidate := getattr(adapter, "_revalidate_before_launch", None)):
        revalidate()
    from . import fence_probe

    result = fence_probe.cached_result()
    if result is not None and not result[0]:
        raise FenceUnavailable(_refusal(result[1], result[2]))
    fenced = features.enabled("write_fence")
    if fenced:
        available, reason = backend_available()
        if not available:
            raise FenceUnavailable(_refusal(reason))
    headroom = SCOPE_ARGV_HEADROOM_BYTES if sys.platform.startswith("linux") else 0
    total_limit = MAX_ARGV_TOTAL_BYTES - headroom
    execve_limit = effective_execve_total_limit() - headroom
    argv = _wrap_launch(adapter.att, adapter.build_command(), fenced)
    if (not argv_within_budget(argv, total_limit=total_limit)
            or (env is not None and execve_total_bytes(argv, env) > execve_limit)):
        from .adapters.argv_budget import demote_staged_startup_prompt

        if demote_staged_startup_prompt(adapter):
            argv = _wrap_launch(adapter.att, adapter.build_command(), fenced)
    return validate_argv(argv, total_limit=total_limit)
