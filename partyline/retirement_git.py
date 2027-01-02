"""Bounded Git evidence and recoverable snapshots for explicit retirement."""

import hashlib
import os
import shutil
import stat
import subprocess
import tempfile

from fastapi import HTTPException

from .git_fence import mirror_branch_ref
from .line_worktree import _git, line_cwd
from .retirement_nested import file_kind, nested_evidence
from .retirement_errors import git_reason, operation_reason, safe_text
from .retirement_worktree import check_line
from .worktree_lifecycle import _base_ref, _default_branch, _in_history
from .worktree_paths import branch_name, managed_root
from .secret_env import server_child_env

MAX_FILES = 2000
MAX_BYTES = 256 * 1024 * 1024
MAX_IGNORED_FILES = 100000
MAX_IGNORED_BYTES = 4 * 1024 * 1024 * 1024
HASH_BYTES = 1024 * 1024
MAX_HASH_BYTES = 16 * 1024 * 1024
DISPLAY = 100
BLOB_MODES = ("100644", "100755", "120000")


def git(cwd, *args):
    try:
        done = _git(*args, cwd=cwd)
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        raise HTTPException(409, git_reason(exc=exc)) from exc
    if done.returncode:
        raise HTTPException(409, git_reason(done))
    return done.stdout


def _try_git(cwd, *args):
    try:
        return _git(*args, cwd=cwd)
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        raise HTTPException(409, git_reason(exc=exc)) from exc


def _paths(cwd, *args):
    return [p for p in git(cwd, *args).split('\0') if p]


def tracked_modes(cwd):
    """``path -> index mode``; a checkout may hold something else at a tracked path."""
    modes = {}
    for entry in git(cwd, "ls-files", "-s", "-z").split('\0'):
        if entry:
            meta, _, path = entry.partition('\t')
            modes[path] = meta.split(' ', 1)[0]
    return modes


def _tracked_blob(path, modes):
    """The mode when Git itself tracks ``path`` as a blob (a file or a symlink).

    Git reports a directory as ``dir/`` and a checkout can hold a directory where
    a tracked symlink used to be, so both spellings resolve to the tracked path.
    """
    mode = (modes or {}).get(path) or (modes or {}).get(path.rstrip('/'))
    return mode if mode in BLOB_MODES else None


def file_evidence(cwd, paths, *, ignored=False, tracked=None, conv_id=None,
                  suite_branches=None):
    """Hash small dirty files; large files use lstat identity and timestamps.

    A path Git tracks as a blob is accepted whatever the checkout holds at it: a
    committed symlink replaced by a directory (or Git's ``dir/`` spelling of an
    ignored directory) is the line's own tracked content, not an unsafe file.
    Genuinely unsafe working-tree entries stay refused: an untracked directory,
    FIFO, socket, device or submodule carries bytes no bounded evidence covers.
    Clean nested linked worktrees require a branch in a surviving owning repo.
    """
    evidence, total, hashed = [], 0, 0
    file_limit = MAX_IGNORED_FILES if ignored else MAX_FILES
    byte_limit = MAX_IGNORED_BYTES if ignored else MAX_BYTES
    if len(paths) > file_limit:
        path = sorted(paths)[file_limit]
        try:
            kind = file_kind(os.lstat(os.path.join(cwd, path)).st_mode)
        except FileNotFoundError:
            kind = "deleted"
        raise HTTPException(409, f"retirement exceeds {file_limit} file limit at {path} ({kind})")
    for path in sorted(paths):
        full = os.path.join(cwd, path)
        try:
            info = os.lstat(full)
        except FileNotFoundError:
            evidence.append([path, "deleted"])
            continue
        total += info.st_size
        if total > byte_limit:
            raise HTTPException(409, f"retirement exceeds {byte_limit} byte limit at {path} "
                                f"({file_kind(info.st_mode)})")
        row = [path, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino]
        if stat.S_ISLNK(info.st_mode):
            row.append(os.readlink(full))
        elif stat.S_ISREG(info.st_mode):
            if not ignored and info.st_size <= HASH_BYTES and hashed + info.st_size <= MAX_HASH_BYTES:
                with open(full, 'rb') as stream:
                    row.append(hashlib.sha256(stream.read(HASH_BYTES + 1)).hexdigest())
                hashed += info.st_size
        elif stat.S_ISDIR(info.st_mode) and (nested := nested_evidence(
                cwd, path, conv_id, (suite_branches or {}).get(
                    os.path.realpath(os.path.join(cwd, path))))):
            row = nested
        elif (mode := _tracked_blob(path, tracked)):
            row.extend(["tracked", mode])
        else:
            raise HTTPException(409, f"retirement contains unsupported file type: {path} "
                                f"({file_kind(info.st_mode)})")
        evidence.append(row)
    return evidence, total


def inspect_git(db, conv):
    check_line(db, conv)
    cwd = conv.get("cwd") or ""
    root = managed_root(cwd)
    if not root or not os.path.isdir(cwd) or not os.path.lexists(os.path.join(cwd, ".git")):
        return None  # a task folder holding only worktrees has no repository of its own
    if os.path.realpath(cwd) != cwd or os.path.realpath(root) != root:
        raise HTTPException(409, "retirement requires canonical managed worktree paths")
    from .retirement_orphan import empty_merged
    if empty_merged(root, cwd, conv_id=conv["id"]):
        return None
    assigned = branch_name(cwd)
    from .orchestrator_store import task
    task_row = task(db, conv["id"])
    suite_branch = None
    suite_branches = {}
    if task_row and task_row.get("mode") == "suite":
        from .task_workspaces import workspaces
        suite_workspaces = workspaces(db, conv["id"])
        suite_branches = {os.path.realpath(item["path"]): item["branch"]
                          for item in suite_workspaces}
        suite_branch = suite_branches.get(os.path.realpath(cwd))
    symbolic = _try_git(cwd, "symbolic-ref", "-q", "HEAD")
    actual_ref = symbolic.stdout.strip() if symbolic.returncode == 0 else None
    actual = actual_ref.removeprefix("refs/heads/") if actual_ref else None
    if actual and actual not in {assigned, suite_branch}:
        raise HTTPException(409, "worktree is not on its assigned line branch")
    branch = actual or assigned
    head_result = _try_git(cwd, "rev-parse", "--verify", "HEAD")
    head = head_result.stdout.strip() if head_result.returncode == 0 else None
    branch_names = list(dict.fromkeys((branch, suite_branch, assigned)))
    branch_tips = {}
    mirror_tips = {}
    for name in branch_names:
        if not name:
            continue
        result = _try_git(root, "rev-parse", "--verify", f"refs/heads/{name}")
        if result.returncode == 0:
            branch_tips[name] = result.stdout.strip()
        tip = mirror_branch_ref(cwd, conv["id"], name)
        if tip:
            if git(cwd, "rev-parse", "--verify", "--end-of-options", f"{tip}^{{commit}}").strip() != tip:
                raise HTTPException(409, "cannot verify retirement mirror commit")
            mirror_tips[name] = tip
    host_tip = branch_tips.get(branch)
    mirror_tip = mirror_tips.get(branch)
    extra_tips = [(f"{kind}-{name}", tip) for kind, tips_by_kind in
                  (("host", branch_tips), ("mirror", mirror_tips))
                  for name, tip in tips_by_kind.items() if name != branch]
    tips = list(dict.fromkeys(t for t in (head, *branch_tips.values(),
                                           *mirror_tips.values()) if t))
    if not head and not tips:
        raise HTTPException(409, "cannot inspect retirement Git state")
    parent = line_cwd(db, conv["parent_id"]) if conv.get("parent_id") else None
    bases = [b for b in (_base_ref(parent), _default_branch(root)) if b]
    pending = [t for t in tips if not _in_history(cwd, t, bases, reconcile=True)]
    commits = (git(cwd, "log", "--format=%H %s", "-101", *pending, "--not", *bases).splitlines()
               if pending else [])
    diff_base = mirror_tip or head or tips[0]
    tracked = set(_paths(cwd, "diff", "--name-only", "-z", diff_base, "--"))
    tracked.update(_paths(cwd, "diff", "--cached", "--name-only", "-z", diff_base, "--"))
    untracked = _paths(cwd, "ls-files", "--others", "--exclude-standard", "-z")
    ignored = _paths(cwd, "ls-files", "--others", "--ignored", "--exclude-standard", "-z")
    modes = tracked_modes(cwd)
    files, size = file_evidence(cwd, tracked | set(untracked), tracked=modes,
                                conv_id=conv["id"], suite_branches=suite_branches)
    ignored_files, ignored_size = file_evidence(
        cwd, set(ignored), ignored=True, tracked=modes, conv_id=conv["id"],
        suite_branches=suite_branches)
    index_path = git(cwd, "rev-parse", "--path-format=absolute", "--git-path", "index").strip()
    index, _ = file_evidence(os.path.dirname(index_path), [os.path.basename(index_path)])
    return {"cwd": cwd, "root": root, "branch": branch, "head": head or tips[0],
            "branch_tip": host_tip, "mirror_tip": mirror_tip,
            "extra_tips": extra_tips,
            "unmerged_commits": commits[:DISPLAY], "commits_truncated": len(commits) > DISPLAY,
            "tracked": sorted(tracked), "untracked": untracked, "ignored": ignored,
            "files": files, "bytes": size, "index": index, "index_path": index_path,
            "ignored_files": ignored_files, "ignored_bytes": ignored_size}


def snapshot(state, audit_id):
    """Capture the real index and add -A state separately, using only private indexes."""
    cwd = state["cwd"]
    prefix = f"refs/partyline/discarded/{audit_id}"
    refs = {}
    with tempfile.TemporaryDirectory(prefix="partyline-discard-") as directory:
        env = {**server_child_env(), "GIT_INDEX_FILE": os.path.join(directory, "index"),
               "GIT_AUTHOR_NAME": "Partyline", "GIT_AUTHOR_EMAIL": "partyline@local",
               "GIT_COMMITTER_NAME": "Partyline", "GIT_COMMITTER_EMAIL": "partyline@local"}

        def run(*args, input=None, failure="retirement recovery snapshot failed; worktree retained"):
            try:
                done = subprocess.run(["git", *args], cwd=cwd, env=env,
                                      input=input, capture_output=True, text=True, timeout=30)
            except (OSError, subprocess.SubprocessError) as exc:
                raise HTTPException(409, f"{failure}: {operation_reason(exc)}") from exc
            if done.returncode:
                detail = safe_text(done.stderr)
                raise HTTPException(409, failure + (f": {detail}" if detail else ""))
            return done.stdout.rstrip('\n')

        if os.path.isfile(state["index_path"]):
            shutil.copyfile(state["index_path"], env["GIT_INDEX_FILE"])
        else:
            run("read-tree", "--empty")
        if run("ls-files", "--unmerged", "-z"):
            raise HTTPException(409, "resolve or commit conflicted index before force retirement")
        index_tree = run("write-tree")
        index_sha = run("commit-tree", index_tree, "-p", state["head"],
                        "-m", f"Partyline index recovery {audit_id}")
        env["GIT_INDEX_FILE"] = os.path.join(directory, "working-index")
        run("read-tree", state["mirror_tip"] or state["head"])
        from .storage_git_state import stage_working
        stage_working(run, cwd, state.get('excluded', ()))
        tree = run("write-tree")
        sha = run("commit-tree", tree, "-p", state["mirror_tip"] or state["head"],
                  "-m", f"Partyline retirement recovery {audit_id}")
        for name, tip in (("index", index_sha), ("snapshot", sha), ("head", state["head"]),
                          ("branch", state["branch_tip"]), ("mirror", state["mirror_tip"])):
            if tip:
                ref = f"{prefix}/{name}"
                refs[ref] = tip
        for name, tip in state.get("extra_tips", []):
            refs[f"{prefix}/extra-{hashlib.sha256(name.encode()).hexdigest()[:12]}"] = tip
        commands = "start\n" + "".join(f"create {ref} {tip}\n" for ref, tip in refs.items())
        run("update-ref", "--stdin", input=commands + "prepare\ncommit\n")
    return refs
