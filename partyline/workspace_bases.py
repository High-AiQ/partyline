"""Resolve workspace selectors and pin start commits before creating worktrees."""

import os
import subprocess
from dataclasses import dataclass, field

from . import checkout_health
from .line_worktree import rev


class UpstreamUnavailable(Exception):
    """A requested start point cannot be resolved or fetched."""


class InvalidSelector(ValueError):
    """A selector must identify exactly one discovered repository."""


def select_bases(folder: str, repos: list[str], bases: dict[str, str] | None) -> dict[str, str]:
    selected = {}
    for key, ref in (bases or {}).items():
        if not key or "\0" in key:
            raise InvalidSelector(f"invalid repository selector {key!r}")
        if key != "." and os.path.basename(key) == key:
            matches = [repo for repo in repos if os.path.basename(repo) == key]
        else:
            path = os.path.realpath(os.path.join(folder, key))
            matches = [repo for repo in repos if os.path.realpath(repo) == path]
        if not matches:
            raise InvalidSelector(f"unknown repository {key!r}")
        if len(matches) > 1:
            raise InvalidSelector(f"ambiguous repository {key!r}, use an absolute or ./relative path")
        repo = matches[0]
        if repo in selected:
            raise InvalidSelector(f"multiple bases for repository {repo}")
        selected[repo] = ref
    return selected


def _network(repo: str, *args: str) -> str:
    done = checkout_health._git(repo, *args, timeout=checkout_health.FETCH_TIMEOUT)
    if done.returncode:
        raise UpstreamUnavailable(f"{repo}: git {args[0]} failed for {args[-1]}")
    return done.stdout


def _default_branch(repo: str, remote: str) -> str:
    prefix = f"refs/remotes/{remote}/"
    target = rev(repo, "symbolic-ref", "--quiet", prefix + "HEAD")
    if target and target.startswith(prefix):
        return target.removeprefix(prefix)
    for line in _network(repo, "ls-remote", "--symref", "--", remote, "HEAD").splitlines():
        if line.startswith("ref: refs/heads/") and line.endswith("\tHEAD"):
            return line.removeprefix("ref: refs/heads/").removesuffix("\tHEAD")
    raise UpstreamUnavailable(f"{repo}: cannot determine the default branch of {remote}")


def _tracking_ref(repo: str, remote: str, branch: str) -> str:
    if branch == "HEAD":
        branch = _default_branch(repo, remote)
    source = f"refs/heads/{branch}"
    if checkout_health._git(repo, "check-ref-format", source).returncode:
        raise UpstreamUnavailable(f"{repo}: invalid branch {branch!r}")
    target = f"refs/remotes/{remote}/{branch}"
    # A narrow or single-branch clone may omit this branch from its fetch refspec.
    _network(repo, "fetch", "--quiet", "--refmap=", "--", remote, f"+{source}:{target}")
    return target


def _commit(repo: str, ref: str) -> str | None:
    return rev(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{ref}^{{commit}}")


def _explicit_ref(repo: str, ref: str) -> str:
    if not ref or ref.startswith("-") or "\0" in ref or checkout_health._git(
            repo, "check-ref-format", "--allow-onelevel", ref).returncode:
        raise UpstreamUnavailable(f"{repo}: invalid base ref {ref!r}")

    tracking = ref.startswith("refs/remotes/")
    if tracking or not ref.startswith("refs/"):
        name = ref.removeprefix("refs/remotes/")
        remotes = (rev(repo, "remote") or "").splitlines()
        for remote in sorted(remotes, key=len, reverse=True):
            if name.startswith(remote + "/"):
                return _tracking_ref(repo, remote, name[len(remote) + 1:])
        if tracking:
            raise UpstreamUnavailable(f"{repo}: no configured remote for {ref!r}")

    if sha := _commit(repo, ref):
        return sha
    _network(repo, "fetch", "--quiet", "--all")
    return ref


def resolve_start(repo: str, base: str, ref: str | None = None) -> str:
    """Pin an override or fetched base. Never substitute a local tip on fetch failure."""
    try:
        if ref is not None:
            resolved = _explicit_ref(repo, ref)
        elif base == "upstream":
            resolved, error = checkout_health.fetch_upstream(repo)
            if error:
                raise UpstreamUnavailable(f"{repo}: {error}")
        else:
            if "origin" not in (rev(repo, "remote") or "").splitlines():
                raise UpstreamUnavailable(f"{repo}: no origin for the remote default branch")
            resolved = _tracking_ref(repo, "origin", "HEAD")
        if resolved and (sha := _commit(repo, resolved)):
            return sha
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise UpstreamUnavailable(f"{repo}: could not resolve {ref or base}") from exc
    raise UpstreamUnavailable(f"{repo}: cannot resolve {resolved!r} to a commit")


@dataclass
class WorkspacePlan:
    folder: str
    plain: bool
    starts: dict[str, str | None] = field(default_factory=dict)
    stale: list[dict] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)


def plan_bases(folder: str, plain: bool, repos: list[str], base: str,
               bases: dict[str, str] | None, human: bool) -> WorkspacePlan:
    overrides = select_bases(folder, repos, bases)
    plan = WorkspacePlan(folder, plain)
    stale = []
    for repo in repos:
        if repo in overrides or base in ("upstream", "default"):
            plan.starts[repo] = resolve_start(repo, base, overrides.get(repo))
            continue
        health = checkout_health.inspect(repo)
        plan.starts[repo] = head = _commit(repo, "HEAD")
        if health and head and not head.startswith(health.sha):
            raise UpstreamUnavailable(f"{repo}: HEAD changed during inspection, retry creation")
        if not health:
            continue
        name = os.path.relpath(repo, folder)
        if name == ".":
            name = os.path.basename(folder)
        if health.stale:
            plan.stale.append(dict(repository=repo, branch=health.branch, behind=health.behind,
                                   upstream=health.upstream))
            unit = "commit" if health.behind == 1 else "commits"
            stale.append(f"{name} ({health.branch}) {health.behind} {unit} behind {health.upstream}")
        if health.stale or health.dirty or repo == folder:
            notice = checkout_health.describe(health)
            plan.notices.append(notice.replace("☏ checkout:", f"☏ base checkout: {name}", 1))
    if stale and not human:
        raise UpstreamUnavailable("Stale checkouts: " + "; ".join(stale) +
            '. Ask the person to update the checkouts, or create the child or task with '
            'base:"default", base:"upstream", or explicit task bases.')
    return plan
