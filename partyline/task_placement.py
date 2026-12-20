"""Repair missing task workspaces without switching or writing a shared checkout."""

import asyncio
import os
import subprocess

from anyio import CancelScope

from .line_worktree import WORKTREES_DIR, _git, line_cwd, repo_root, rev
from .suite_workspaces import workspace_for
from .system_notice import post_system_notice
from .task_workspaces import (
    WorkspaceUnavailable, _add, describe, place_task, prepare_task, register_workspaces,
    repositories_under, workspaces)
from .workspace_bases import InvalidSelector, UpstreamUnavailable
from .worktree_paths import branch_name
from .worktree_recovery import add_worktree, registrations, remove_registration


async def run_placement(function, *args):
    """Keep the creation lock until the worker finishes writing worktrees and registrations."""
    worker = asyncio.create_task(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        # Cancelling to_thread cannot stop a running Git command. A retry
        # must see either the completed placement or its rollback.
        finished = asyncio.gather(worker, return_exceptions=True)
        # AnyIO retries cancellation at every await until shielded. Direct
        # asyncio Task.cancel() calls can still interrupt this cleanup.
        with CancelScope(shield=True):
            while not finished.done():
                try:
                    await asyncio.shield(finished)
                except asyncio.CancelledError:
                    continue
        raise


async def replay_notices(runtime, actor, row, goal):
    """Restore birth notices skipped by an interrupted or failed placement."""
    db, conv_id = runtime.db, row['conv_id']
    saved = row['workspace_plan']
    spaces = workspaces(db, conv_id)
    if not spaces or 'notices' not in saved:
        return
    placed = dict(cwd=db.get_conversation(conv_id)['cwd'], branch=spaces[0]['branch'],
                  plain=saved['plain'], starts={s['repository']: s['base_sha'] for s in spaces})
    notices = [describe(placed), *saved['notices'], f"☏ goal set by @{actor.name}: {goal}"]
    # A cancellation during broadcast can leave the message already committed.
    for notice in notices:
        if not db._exec("SELECT 1 FROM messages WHERE conv_id=? AND sender_type='system' AND body=?",
                        (conv_id, notice)).fetchone():
            await post_system_notice(runtime, conv_id, notice, actor=actor)


async def finish_placement(runtime, actor, row, goal, retry):
    """Restore a reservation before deriving the brief from its final workspace paths."""
    from .goal import set_goal
    from .orchestrator_store import task
    from .orchestrator_suite import suite_goal

    db, conv_id = runtime.db, row['conv_id']
    suite = row['suite_repositories']
    if goal is None and 'starts' not in row['workspace_plan']:
        # A legacy restart has no pins for rebuilding an absent workspace.
        await run_placement(verify_legacy_workspace, db, row)
        repaired = False
    else:
        repaired = await run_placement(ensure_creation, db, row, suite)
    updated = task(db, conv_id) if suite else row
    if goal is None:
        goal = row['goal']
        if suite:
            # A saved goal may predate a lost registration or have been set while it was missing.
            for snapshot in (updated, row):
                suffix = suite_goal('', snapshot)
                if goal.endswith(suffix):
                    goal = goal.removesuffix(suffix)
                    break
    if retry and not db.get_attachment(row['implementer_id']):
        await replay_notices(runtime, actor, row, goal.strip())
    if suite:
        set_goal(db, conv_id, suite_goal(goal, updated))
    return repaired, goal


def verify_legacy_workspace(db, row):
    """Reuse only a registered, managed checkout at its original base. Never guess from parent HEAD."""
    spaces = workspaces(db, row['conv_id'])
    folder = line_cwd(db, row['root_id'])
    cwd = (db.get_conversation(row['conv_id']) or {}).get('cwd')
    if not folder or not cwd or not spaces:
        raise WorkspaceUnavailable('legacy task has no registered workspace')
    folder = os.path.realpath(repo_root(folder) or folder)
    cwd = os.path.realpath(cwd)
    if os.path.dirname(cwd) != os.path.join(folder, WORKTREES_DIR):
        raise WorkspaceUnavailable('legacy task has no managed working directory')
    if len(repositories_under(cwd)) != len(spaces):
        raise WorkspaceUnavailable('incomplete legacy task workspace registrations')
    for item in row['suite_repositories']:
        if not workspace_for(spaces, item['repository']):
            raise WorkspaceUnavailable(f"missing legacy suite workspace for {item['repository']}")
    for space in spaces:
        repo, path = (os.path.realpath(space[key]) for key in ('repository', 'path'))
        if repo != folder and not repo.startswith(folder + os.sep):
            raise WorkspaceUnavailable(f'legacy task repository outside the parent workspace: {repo}')
        expected = os.path.normpath(os.path.join(cwd, os.path.relpath(repo, folder)))
        if (path != expected or not os.path.isfile(os.path.join(path, '.git'))
                or repo_root(path) != repo or space['branch'] != branch_name(cwd)):
            raise WorkspaceUnavailable(f'invalid legacy task workspace for {repo}')
        try:
            registered = any(os.path.realpath(entry['worktree']) == path
                             and entry.get('branch') == f"refs/heads/{space['branch']}"
                             and entry.get('HEAD') == space['base_sha'] for entry in registrations(repo))
        except (OSError, subprocess.SubprocessError) as exc:
            raise WorkspaceUnavailable(str(exc)) from exc
        if not registered or rev(path, 'rev-parse', '--verify', 'HEAD^{commit}') != space['base_sha']:
            raise WorkspaceUnavailable(f'legacy task workspace does not match its recorded base for {repo}')


def ensure_creation(db, row, selected=None):
    """Never staff a retry on a partial or shared checkout, including legacy partial writes."""
    repaired = ensure_placement(db, row, selected)
    starts = row.get('workspace_plan', {}).get('starts', {})
    if not starts:
        return repaired
    cwd = (db.get_conversation(row['conv_id']) or {}).get('cwd')
    folder = line_cwd(db, row['root_id']) or ''
    folder = os.path.realpath(repo_root(folder) or folder)
    managed = os.path.join(folder, WORKTREES_DIR)
    if not cwd or os.path.dirname(os.path.realpath(cwd)) != managed:
        raise WorkspaceUnavailable('task has no managed working directory')
    spaces = workspaces(db, row['conv_id'])
    for repo, sha in starts.items():
        space = workspace_for(spaces, repo)
        expected = os.path.join(cwd, os.path.relpath(os.path.realpath(repo), folder))
        if (not space or (sha and space['base_sha'] != sha)
                or os.path.realpath(space['path']) != os.path.realpath(expected)
                or not os.path.isfile(os.path.join(space['path'], '.git'))):
            raise WorkspaceUnavailable(f'incomplete task workspace registration for {repo}')
    return repaired


def ensure_placement(db, row, selected=None):
    conv_id = row['conv_id']
    spaces = workspaces(db, conv_id)
    cwd = (db.get_conversation(conv_id) or {}).get('cwd')
    placed = False
    saved = row.get('workspace_plan', {})
    starts = saved.get('starts', {})
    if not cwd and not spaces:
        # A failed first placement reserved its start commits. A retry must
        # neither follow moving refs nor silently fall back to local HEAD.
        pins = {repo: sha for repo, sha in starts.items() if sha}
        try:
            plan = prepare_task(db, row['root_id'], saved.get('base', 'head'), pins, False)
        except (InvalidSelector, UpstreamUnavailable) as exc:
            raise WorkspaceUnavailable(str(exc)) from exc
        if starts and starts.keys() != plan.starts.keys():
            raise WorkspaceUnavailable('repositories changed since workspace reservation')
        placed = bool(place_task(db, row['root_id'], conv_id, plan=plan))
        spaces = workspaces(db, conv_id)
        cwd = (db.get_conversation(conv_id) or {}).get('cwd')
    if (starts or spaces) and not cwd:
        raise WorkspaceUnavailable('incomplete task workspace registration: missing working directory')
    missing = [entry['repository'] for entry in selected or []
               if not (space := workspace_for(spaces, entry['repository']))
               or not os.path.isfile(os.path.join(space['path'], '.git'))]
    if not missing:
        return placed
    folder = line_cwd(db, row['root_id']) or ''
    folder = os.path.realpath(repo_root(folder) or folder)
    managed = os.path.join(folder, WORKTREES_DIR)
    if not cwd or os.path.dirname(os.path.realpath(cwd)) != managed:
        raise WorkspaceUnavailable(f'workspace for {missing[0]}: task has no managed workspace; '
                                   'ask the root captain to recreate it')
    made = []
    try:
        for repository in missing:
            previous = workspace_for(spaces, repository)
            path = previous['path'] if previous else os.path.normpath(
                os.path.join(cwd, os.path.relpath(repository, folder)))
            if os.path.commonpath((os.path.realpath(path), os.path.realpath(cwd))) != os.path.realpath(cwd):
                raise WorkspaceUnavailable(f'workspace for {repository}: path is outside the task workspace')
            branch = previous['branch'] if previous else branch_name(cwd)
            head = (previous['base_sha'] if previous else
                    starts.get(repository) or rev(repository, 'rev-parse', 'HEAD'))
            if not head:
                raise WorkspaceUnavailable(f'workspace for {repository}: repository has no HEAD commit')
            if os.path.exists(path):
                top = rev(path, 'rev-parse', '--show-toplevel')
                if (os.path.realpath(top or '') != os.path.realpath(path)
                        or not workspace_for([{'repository': repo_root(path)}], repository)):
                    raise WorkspaceUnavailable(f'workspace for {repository}: {path} already exists; '
                                               'preserve its contents before repairing placement')
                branch = rev(path, 'symbolic-ref', '--short', 'HEAD')
                if not branch:
                    raise WorkspaceUnavailable(f'workspace for {repository}: {path} has detached HEAD')
                made.append((repository, path, branch, head, False, False))
                continue
            # A legacy registration may spell the managed directory through an alias.
            path = os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))
            existing = rev(repository, 'rev-parse', '--verify', f'refs/heads/{branch}')
            if existing:
                try:
                    result = add_worktree(repository, path, path, branch, git=_git)
                except (OSError, subprocess.SubprocessError) as exc:
                    raise WorkspaceUnavailable(f'workspace for {repository}: {exc}') from exc
                if result.returncode:
                    raise WorkspaceUnavailable(f'workspace for {repository}: {result.stderr.strip()}')
            else:
                _add(repository, path, branch, head)
            made.append((repository, path, branch, head, True, not existing))
        entries = [item[:4] for item in made if not workspace_for(spaces, item[0])]
        register_workspaces(db, conv_id, entries)
    except WorkspaceUnavailable:
        for repository, path, branch, _, added, new_branch in reversed(made):
            if added:
                remove_registration(repository, path)
            if new_branch:
                _git('branch', '-D', branch, cwd=repository)
        raise
    return True
