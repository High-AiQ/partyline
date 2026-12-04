"""Explicit root retirement: recover first, check again, retire leaves first."""

import asyncio
import hmac
import json
import logging
import os
import time
import uuid
from contextlib import contextmanager

from fastapi import HTTPException
from fastapi.responses import JSONResponse

from .contracts import ConversationsChangedEvent
from .attachment_tmp import reap_line_tmp
from .legacy_tmp import reap_legacy_temp
from .goal import set_goal
from .hierarchy import descendants
from .line_process_routes import detach_attachment, live_attachments
from .line_subtree import archive_line
from .line_worktree import rev
from .nested_repositories import keep_reason, nested_repositories
from .retirement_nested import linked_owner
from .retirement_git import git, snapshot
from .retirement_errors import operation_reason
from .retirement_worktree import remove_directory
from .task_teardown import teardown
from .retirement_preview import force_authorized, identity, plan, token
from .retirement_evidence import pack
from .retirement_auxiliary import auxiliary_heads, cleanup_auxiliary, recover_auxiliary
from .system_notice import post_system_notice

logger = logging.getLogger(__name__)


@contextmanager
def admission(db, target, include_children):
    """Refuse new Partyline mutations while a forced plan is being executed."""
    ids = {target, *(descendants(db, target) if include_children else [])}
    active = getattr(db, "retiring_lines", set())
    if active & ids:
        raise HTTPException(409, "retirement is already in progress")
    db.retiring_lines = active | ids
    try:
        yield
    finally:
        db.retiring_lines -= ids


async def _audit(db, audit_id, principal, target, decision, evidence, recovery, error=None):
    packed = await asyncio.to_thread(pack, evidence)  # megabytes of inventory: not on the loop
    db._exec(
        "INSERT OR REPLACE INTO retirement_audit "
        "(id,principal,target,decision,evidence,recovery,error,created_at) VALUES(?,?,?,?,?,?,?,?)",
        (audit_id, json.dumps(identity(principal)), target, decision, packed,
         json.dumps(recovery), error, time.time()),
    )


def _owned_ref(state):
    """The host branch this removal owns, or None once it is not the inspected tip.

    A task's own preservation can fast-forward the real branch to the line's tip
    before the worktree goes. That ref is no longer the unchanged one inspection
    found, so it stays — and the decision is made *before* anything is removed,
    because a compare-and-delete after the worktree is gone turns a finished
    removal into a 409 with the worktree already deleted.
    """
    if not state["branch_tip"]:
        return None
    tip = rev(state["root"], "rev-parse", "--verify", "--quiet", f"refs/heads/{state['branch']}")
    return state["branch_tip"] if tip == state["branch_tip"] else None


def _removable(state):
    """Check nested repository guards before task teardown changes anything."""
    if not state:
        return False
    nested = [row[0].rstrip("/") for key in ("files", "ignored_files")
              for row in state.get(key, []) if row[1] == "nested-worktree"]
    # Task teardown may already have removed and pruned a registered workspace.
    owners = {linked_owner(os.path.join(state["cwd"], path)) for path in nested
              if os.path.lexists(os.path.join(state["cwd"], path))}
    return None not in owners and not (set(nested_repositories(state["cwd"])) - set(nested))


def _remove(state):
    """Remove only the managed worktree and its owned, unchanged host ref."""
    if not _removable(state):
        return False  # a nested repository: kept with its branch, named in the result
    nested = [row[0].rstrip("/") for key in ("files", "ignored_files")
              for row in state.get(key, []) if row[1] == "nested-worktree"]
    owned = _owned_ref(state)  # a guard, decided before the worktree goes
    try:
        for path in sorted(nested, key=len, reverse=True):
            full = os.path.join(state["cwd"], path)
            if os.path.lexists(full):
                owner = linked_owner(full)
                if not owner:
                    raise OSError("nested worktree registration changed")
                remove_directory(full, owner)
                git(owner, "worktree", "remove", "--force", "--force", full)
        remove_directory(state["cwd"], state["root"])
    except OSError as exc:
        raise HTTPException(409, "worktree removal did not complete; registration retained: "
                            f"{operation_reason(exc)}") from exc
    git(state["root"], "worktree", "remove", "--force", "--force", state["cwd"])
    if owned:
        git(state["root"], "update-ref", "-d", f"refs/heads/{state['branch']}", owned)
    return True


def _recheck(db, principal, target, line, presence, audit_id, when="before its stop"):
    """Re-read one planned line and refuse every drift Git can see.

    Called once before any process is stopped — so a Git inspection that fails
    here leaves the worktree and every process exactly as they were — and again
    after the stop, before the worktree goes.
    """
    force_authorized(db, principal, target)
    current = plan(db, principal, line["id"], False, presence,
                   f"refs/partyline/discarded/{audit_id}/")["lines"][0]
    if (current["auxiliary_worktrees_preserved"] != line["auxiliary_worktrees_preserved"]
            or current["auxiliary_worktrees_pruned"] != line["auxiliary_worktrees_pruned"]
            or auxiliary_heads(current["auxiliary_worktrees"]) != auxiliary_heads(
                line["auxiliary_worktrees"])):
        raise HTTPException(409, "auxiliary worktree state changed; refresh retirement preview")
    if current["git"] != line["git"] or current["goal"] != line["goal"] \
            or current["parent_id"] != line["parent_id"]:
        raise HTTPException(409, f"retirement changed {when}; refresh preview")
    if current["children"]:
        raise HTTPException(409, "retirement gained a child or live process")
    return current


def _remove_line(db, line_id, current):
    """Destructive half: a line already re-checked with nothing left to refuse."""
    if live_attachments(db, line_id, False):
        raise HTTPException(409, "retirement gained a child or live process")
    if current["git"] and not _removable(current["git"]):
        return False
    conv = db.get_conversation(line_id) or {}
    from .retirement_orphan import remove_empty, remove_task
    from .worktree_paths import managed_root
    cwd = conv.get("cwd") or ""
    if remove_empty(managed_root(cwd), cwd, conv_id=line_id) or remove_task(db, conv):
        return True
    teardown(db, line_id, cwd)
    return _remove(current["git"])


async def retire(runtime, principal, target, *, include_children, stop_processes,
                 clear_goal, preview_token, presence):
    db = runtime.db
    force_authorized(db, principal, target)
    if not preview_token:
        raise HTTPException(409, "force_discard requires a retirement preview_token")
    # Serialize force executions within this server. Other lifecycle operations
    # are detected by the repeated state checks, including generation changes.
    if not hasattr(runtime, "retirement_lock"):
        runtime.retirement_lock = asyncio.Lock()
    async with runtime.retirement_lock:
        evidence = await asyncio.to_thread(plan, db, principal, target, include_children, presence)
        if not hmac.compare_digest(preview_token, token(db, evidence)):
            raise HTTPException(409, "retirement preview is stale or belongs to another principal")
        blockers = [(line["id"], blocker) for line in evidence["lines"]
                    for blocker in line.get("blockers", [])]
        if blockers:
            line_id, blocker = blockers[0]
            raise HTTPException(409, f"retirement preflight blocked line {line_id} during workspace "
                                f"registration check: {blocker['message']}")
        # Every missing flag in one refusal, before anything is snapshotted,
        # stopped or removed: one round trip, and a refused call leaves no trace.
        missing = set()
        for line in evidence["lines"]:
            if line["goal"] and not clear_goal:
                missing.add("clear_goal")
            if line["children"] and not include_children:
                missing.add("include_children")
            if any(att["status"] in ("starting", "running") for att in line["attachments"]) \
                    and not stop_processes:
                missing.add("stop_processes")
        if missing:
            raise HTTPException(409, "force retirement requires " + ", ".join(
                f"{flag}=true" for flag in sorted(missing)) + " together for this plan")
        audit_id = uuid.uuid4().hex
        recovery, completed, stopped, preserved_paths, kept = {}, [], [], [], []
        recovery_attempted = False
        roots_by_line = {}

        async def heal_completed():
            from .worktree_recovery import heal_repositories
            roots = set().union(*(roots_by_line.get(line_id, set()) for line_id in completed))
            if roots:
                await asyncio.to_thread(heal_repositories, db, roots)

        decision = {"force_discard": True, "include_children": include_children,
                    "clear_goal": clear_goal, "stop_processes": stop_processes,
                    "preview_token": preview_token, "plan": evidence}
        await _audit(db, audit_id, principal, target, "attempted", decision, recovery)
        failed_line, step = target, "recovery-ref capture"
        try:
            # Every snapshot succeeds before any process or line is retired.
            for line in evidence["lines"]:
                failed_line, step = line["id"], "recovery-ref capture"
                recovery[line["id"]] = {}
                if line["git"]:
                    recovery[line["id"]] = await asyncio.to_thread(
                        snapshot, line["git"], audit_id + "/" + line["id"])
                step = "auxiliary recovery-ref capture"
                recovery[line["id"]].update(await asyncio.to_thread(
                    recover_auxiliary, line, audit_id + "/" + line["id"]))
                await _audit(db, audit_id, principal, target, "snapshotted", decision, recovery)
            step = "post-snapshot state check"
            fresh = await asyncio.to_thread(plan, db, principal, target, include_children, presence,
                                            f"refs/partyline/discarded/{audit_id}/")
            if evidence != fresh:
                raise HTTPException(409, "retirement changed during snapshot; refresh preview")
            force_authorized(db, principal, target)
            from .worktree_recovery import repositories_by_line
            roots_by_line = await asyncio.to_thread(
                repositories_by_line, db, [line["id"] for line in evidence["lines"]])
            for line in evidence["lines"]:
                line_id = failed_line = line["id"]
                # Git inspection and drift checks come first: a refusal here
                # finds the worktree and every process exactly as it was.
                step = "pre-stop state check"
                current = await asyncio.to_thread(
                    _recheck, db, principal, target, line, presence, audit_id)
                force_authorized(db, principal, target)
                step = "process stop"
                for att in live_attachments(db, line_id, False):
                    await detach_attachment(runtime, att["id"])
                    stopped.append(att["name"])
                force_authorized(db, principal, target)
                step = "post-stop state check"
                current = await asyncio.to_thread(
                    _recheck, db, principal, target, line, presence, audit_id,
                    "after process stop")
                conv = db.get_conversation(line_id)
                step = "worktree removal or registration"
                removed = await asyncio.to_thread(_remove_line, db, line_id, current)
                if not removed and (reason := keep_reason(conv.get("cwd") or "")):
                    kept.append(reason)
                step = "auxiliary worktree prune"
                preserved_paths.extend(await asyncio.to_thread(cleanup_auxiliary, db, line, audit_id))
                step = "write-fence temporary-directory cleanup"
                await asyncio.to_thread(reap_line_tmp, db, line_id)
                if clear_goal and conv.get("goal"):
                    step = "goal clear"
                    set_goal(db, line_id, "")
                step = "archive"
                await archive_line(runtime, line_id, recover=False)
                completed.append(line_id)
                await _audit(db, audit_id, principal, target, "in_progress",
                       {**decision, "completed": completed}, recovery)
            if completed:
                recovery_attempted = True
                await heal_completed()
        except Exception as exc:
            if completed and not recovery_attempted:
                recovery_attempted = True
                try:
                    await heal_completed()
                except Exception:
                    logger.exception("worktree recovery failed after partial forced retirement")
            reason = exc.detail if isinstance(exc, HTTPException) else operation_reason(exc)
            detail = (f"retirement failed for line {failed_line} during {step}: {reason}; "
                      "remaining lines retained")
            preserved_paths = [row["path"] for row in db._exec(
                "SELECT path FROM retirement_preserved_paths WHERE audit_id=? ORDER BY path",
                (audit_id,)).fetchall()]
            await _audit(db, audit_id, principal, target, "failed",
                   {**decision, "completed": completed}, recovery, str(detail))
            await runtime.broadcast_all(ConversationsChangedEvent())
            return JSONResponse(status_code=409, content={"detail": detail, "audit_id": audit_id,
                "archived_ids": completed, "pending_ids": [line["id"] for line in evidence["lines"]
                                                          if line["id"] not in completed],
                "recovery_refs": recovery, "preserved_paths": preserved_paths})
        await asyncio.to_thread(reap_legacy_temp, db)
        from .storage_cleanup import automatic
        for line_id in completed:
            await automatic(db, line=db.get_conversation(line_id))
        await _audit(db, audit_id, principal, target, "completed", decision, recovery)
        notice_line = principal.conv_id or target
        await post_system_notice(runtime, notice_line,
            f"☏ forced retirement by {principal.name}: {target}; audit {audit_id}; "
            f"recovery refs recorded, {len(preserved_paths)} dirty auxiliary paths retained; "
            "clean auxiliary worktrees and temporary directories removed", actor=principal)
        await runtime.broadcast_all(ConversationsChangedEvent())
        return {"ok": True, "archived": True, "stopped": stopped, "archived_ids": completed,
                "worktree_removed": removed, "worktree_kept_reason": "; ".join(kept) or None,
                "audit_id": audit_id, "recovery_refs": recovery, "preserved_paths": preserved_paths,
                "conversation": db.get_conversation(target)}
