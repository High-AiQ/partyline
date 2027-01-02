"""Reuse forced-retirement recovery refs before automatic worktree removal."""

import os
import subprocess
import uuid

from .line_worktree import _git, rev
from .task_workspaces import checkout
from .worktree_paths import branch_name
from .retirement_git import snapshot
from .storage_git_state import index_identity, stage_working, working_tree
from .retirement_worktree import refuse_orphan
from .storage_recovery_space import require_space
from .secret_env import server_child_env


def state(root, path, conv_id=None, *, excluded=()):
    refuse_orphan(root, path)

    def git(*args):
        done = _git(*args, cwd=path)
        if done.returncode:
            raise ValueError('cannot inspect Git state')
        return done.stdout.rstrip('\n') if '-z' not in args else done.stdout

    branch, head, mirror = checkout(path, conv_id, branch_name(path))
    base = mirror or head
    if not base or git('rev-parse', '--verify', '--end-of-options', f'{base}^{{commit}}') != base:
        raise ValueError('cannot inspect Git state')
    common = git('rev-parse', '--path-format=absolute', '--git-common-dir')
    require_space(common, path, excluded=excluded)
    tree = working_tree(path, base, excluded)
    staged = _git('diff', '--cached', '--quiet', base, '--', cwd=path)
    if staged.returncode not in (0, 1):
        raise ValueError('cannot inspect cleanup index')
    index = git('rev-parse', '--path-format=absolute', '--git-path', 'index')
    return {'root': root, 'cwd': path, 'head': head or base,
            'branch_tip': rev(root, 'rev-parse', '--verify', f'refs/heads/{branch}') if branch else None,
            'mirror_tip': mirror, 'index_path': index,
            'files': tree != git('rev-parse', f'{base}^{{tree}}') or bool(staged.returncode),
            'excluded': tuple(excluded),
            'tree': tree, 'index': index_identity(index)}


def merged_tips(root, tips):
    from .worktree_lifecycle import _default_branch

    base = _default_branch(root)
    tips = list(dict.fromkeys(tip for tip in tips if tip))
    if not base or not tips:
        return False
    done = _git('rev-list', *tips, '--not', base, cwd=root)
    return done.returncode == 0 and not done.stdout.strip()


def recover(root, path, conv_id=None, *, merged=None, excluded=(), discard=False, before=None):
    """Anchor unsaved and unmerged work in recovery refs, unless the person chose to delete it for good."""
    if before is None:
        before = state(root, path, conv_id, excluded=excluded)
    if discard:
        return before
    clean_merged = merged if merged is not None else merged_tips(
        root, [before['head'], before['branch_tip'], before['mirror_tip']])
    if not before['files'] and clean_merged:
        return before
    # The line id in the ref path is the ownership evidence a later permanent delete needs.
    refs = snapshot(before, 'storage-' + uuid.uuid4().hex + (f'/{conv_id}' if conv_id else ''))
    if before != state(root, path, conv_id, excluded=excluded):
        raise ValueError('worktree changed while saving recovery refs; retained')
    # Recovery must reside in the real repository, never solely in a private mirror.
    for ref, tip in refs.items():
        if _git('rev-parse', '--verify', ref, cwd=root).stdout.strip() != tip:
            raise ValueError('recovery ref verification failed; retained')
    return before


def recover_plain(root, path, *, excluded=()):
    """An unregistered orphan folder has no index: preserve all files as a new tree."""
    from .worktree_storage import repositories

    errors = []
    nested = repositories(path, check_files=True, errors=errors)
    if any(os.path.relpath(error.filename, path) not in excluded for error in errors):
        raise ValueError('orphan folder became unreadable; retained')
    if nested or os.path.lexists(os.path.join(path, '.git')):
        raise ValueError('unregistered repository; cannot prove recovery')
    import tempfile

    with tempfile.TemporaryDirectory(prefix='partyline-orphan-') as directory:
        common = rev(root, 'rev-parse', '--path-format=absolute', '--git-common-dir')
        if not common:
            raise ValueError('no repository for orphan recovery')
        require_space(common, path, registered=False, excluded=excluded)
        env = {**server_child_env(), 'GIT_DIR': common, 'GIT_WORK_TREE': path,
               'GIT_INDEX_FILE': os.path.join(directory, 'index'),
               'GIT_AUTHOR_NAME': 'Partyline', 'GIT_AUTHOR_EMAIL': 'partyline@local',
               'GIT_COMMITTER_NAME': 'Partyline', 'GIT_COMMITTER_EMAIL': 'partyline@local'}

        def git(*args):
            done = subprocess.run(['git', *args], cwd=path, env=env, capture_output=True,
                                  text=True, timeout=30)
            if done.returncode:
                raise ValueError('cannot snapshot orphan folder')
            return done.stdout.rstrip('\n')

        git('read-tree', '--empty')
        stage_working(git, path, excluded, force=True)
        tree = git('write-tree')
        if not git('ls-files', '-z'):
            return
        tip = git('commit-tree', tree, '-m', 'Partyline orphan recovery')
        git('update-ref', 'refs/partyline/discarded/storage-' + uuid.uuid4().hex + '/snapshot', tip)
        stage_working(git, path, excluded, force=True)
        if git('write-tree') != tree:
            raise ValueError('orphan folder changed during recovery; retained')
