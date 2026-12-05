"""Targeted recovery of failed adds and Git's abandoned initializing locks."""

import logging
import os
import re
import shutil
import subprocess
import threading

logger = logging.getLogger(__name__)
_ADDING = {}
_ADDING_LOCK = threading.RLock()
_WARNED_ROOTS = set()
_WARNING_LOCK = threading.Lock()
_AUX_NAME = re.compile(r'(?:[0-9a-f]{40}(?:-onto-[0-9a-f]{40})?|task-[\w-]+)')


def registrations(root):
    from .line_worktree import _git
    done = _git('worktree', 'list', '--porcelain', '-z', cwd=root)
    if done.returncode:
        reason = ' '.join(done.stderr.split()) or 'git exited without an error message'
        raise OSError(f'cannot inspect worktree registrations: {reason}')
    rows = []
    for record in done.stdout.split('\0\0'):
        row = dict(field.partition(' ')[::2] for field in record.split('\0') if field)
        if 'worktree' in row:
            row['worktree'] = os.path.normpath(row['worktree'])
            rows.append(row)
    return rows


def locked_paths(root):
    """Startup directory sweeps must preserve locks the recovery pass left alone."""
    return {row['worktree'] for row in registrations(root) if 'locked' in row}


def owned_path(path):
    """Canonical managed checkout paths only, including nested task repositories."""
    if not os.path.isabs(path) or os.path.realpath(path) != path:
        return False
    return any(f'/{name}/' in path.replace(os.sep, '/')
               for name in ('.partyline-worktrees', '.review', '.scratch'))


def remove_registration(root, path):
    """Double force only the caller's managed path, never a repository-wide prune."""
    from .line_worktree import _git
    if not owned_path(path):
        return False
    try:
        return _git('worktree', 'remove', '-f', '-f', path, cwd=root).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def add_worktree(root, path, *args, git, branch=None):
    """Run one add; on failure undo only state absent before this attempt."""
    with _ADDING_LOCK:
        _ADDING[path] = _ADDING.get(path, 0) + 1
    try:
        return _add_worktree(root, path, *args, git=git, branch=branch)
    finally:
        with _ADDING_LOCK:
            _ADDING[path] -= 1
            if not _ADDING[path]:
                del _ADDING[path]


def _add_worktree(root, path, *args, git, branch):
    before = {row['worktree'] for row in registrations(root)}
    existed = os.path.lexists(path)
    had_branch = branch and git('show-ref', '--verify', '--quiet',
                                f'refs/heads/{branch}', cwd=root).returncode == 0

    def rollback():
        created_registration = path not in before and any(
            row['worktree'] == path for row in registrations(root))
        if path not in before and (not existed or created_registration) and owned_path(path):
            remove_registration(root, path)
            if os.path.isdir(path):
                shutil.rmtree(path)
            elif os.path.lexists(path):
                os.unlink(path)
            if existed:
                os.makedirs(path, exist_ok=True)
        if branch and not had_branch:
            git('branch', '-D', branch, cwd=root)

    try:
        done = git('worktree', 'add', *args, cwd=root)
    except (OSError, subprocess.SubprocessError):
        rollback()
        raise
    if done.returncode:
        rollback()
    return done


def _owns(cwd, path):
    return bool(cwd and (path == cwd or (owned_path(cwd)
                         and path.startswith(cwd.rstrip(os.sep) + os.sep))))


def _owners(db, path, conversations):
    owners = set()
    for table in ('task_workspaces', 'review_worktrees', 'scratch_worktrees'):
        owners.update(row['conv_id'] for row in db._exec(
            f'SELECT conv_id FROM {table} WHERE path=?', (path,)).fetchall())
    for conv in conversations:
        cwd = conv.get('cwd')
        if _owns(cwd, path):
            owners.add(conv['id'])
        # Root/plain lines may have their only cwd on a person-attached process.
        for att in db.list_attachments(conv['id']):
            if _owns(att.get('cwd'), path):
                owners.add(conv['id'])
    for marker in ('/.review/task-', '/.scratch/task-'):
        if marker in path.replace(os.sep, '/'):
            owners.add(path.replace(os.sep, '/').split(marker, 1)[1].split('/', 1)[0])
    return owners


def _warn_once(root, error):
    with _WARNING_LOCK:
        if root in _WARNED_ROOTS:
            return
        _WARNED_ROOTS.add(root)
    logger.warning('worktree recovery failed in %s: %s', root, error)


def heal_repository(db, root, conversations):
    """Remove only missing, initializing, managed registrations without a live owner."""
    try:
        rows = registrations(root)
        for row in rows:
            path = row['worktree']
            if row.get('locked') != 'initializing' or os.path.lexists(path) or not owned_path(path):
                continue
            # Without a database record, only recognized auxiliary names are ours.
            if '/.partyline-worktrees/' not in path.replace(os.sep, '/'):
                if not _AUX_NAME.fullmatch(os.path.basename(path)):
                    continue
            owners = _owners(db, path, conversations)
            if any((conv := db.get_conversation(ident)) and not conv.get('archived_at')
                   for ident in owners):
                continue
            with _ADDING_LOCK:
                if path in _ADDING or os.path.lexists(path):
                    continue  # a concurrent add has not recorded its line ownership yet
                if remove_registration(root, path):
                    logger.info('worktree recovery: removed initializing registration %s in %s', path, root)
    except (OSError, subprocess.SubprocessError) as error:
        _warn_once(root, error)


def _git_marker_root(path):
    """Find a repository Git cannot resolve, including a cwd below its root."""
    path = os.path.abspath(path)
    while os.path.isdir(path):
        if os.path.lexists(os.path.join(path, '.git')):
            return path
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return None


def heal_initializing(db):
    """Discover repositories from lines, attachments and durable workspace records."""
    from .line_worktree import repo_root
    from .task_workspaces import repositories_under
    from .worktree_paths import managed_root

    conversations = db.list_conversations(archived=False) + db.list_conversations(archived=True)
    archived = {conv['id'] for conv in conversations if conv.get('archived_at')}
    conversation_by_id = {conv['id']: conv for conv in conversations}
    missing_managed_roots = set()
    for conv in conversations:
        cwd = conv.get('cwd')
        if conv.get('archived_at') and cwd and not os.path.isdir(cwd):
            if root := managed_root(cwd):
                missing_managed_roots.add(root)
    paths = {conv['cwd'] for conv in conversations if conv.get('cwd')
             and (conv['id'] not in archived or os.path.isdir(conv['cwd']))}
    for row in db._exec(
        "SELECT conv_id,cwd FROM attachments WHERE cwd IS NOT NULL AND cwd != ''"
    ).fetchall():
        conv = conversation_by_id.get(row['conv_id'])
        if not conv or not conv.get('archived_at') or os.path.isdir(row['cwd']):
            paths.add(row['cwd'])
        elif root := managed_root(row['cwd']):
            missing_managed_roots.add(root)
    roots = {row['repository'] for row in db._exec('SELECT repository FROM task_workspaces').fetchall()}
    roots.update(missing_managed_roots)
    bases = {os.path.normpath(managed_root(path) or path) for path in paths}
    for base in sorted(bases):
        roots.add(base)
        if os.path.isdir(base):
            roots.update(repositories_under(base))
        if root := repo_root(base):
            roots.add(root)
    for table, marker in (('review_worktrees', '/.review/'), ('scratch_worktrees', '/.scratch/')):
        roots.update(os.path.normpath(row['path'].replace(os.sep, '/').split(marker, 1)[0])
                     for row in db._exec(f'SELECT path FROM {table}').fetchall()
                     if marker in row['path'].replace(os.sep, '/'))
    resolved = set()
    for candidate in sorted(roots):
        root = repo_root(candidate)
        if root:
            resolved.add(root)
        elif os.path.isdir(candidate) and (marker_root := _git_marker_root(candidate)):
            # Git may refuse even rev-parse (for example, dubious ownership).
            try:
                registrations(marker_root)
            except (OSError, subprocess.SubprocessError) as error:
                _warn_once(marker_root, error)
    for root in sorted(resolved):
        heal_repository(db, root, conversations)


def repositories_by_line(db, conv_ids):
    """Resolve known repositories per line without walking checkout folders."""
    from .line_worktree import repo_root
    from .worktree_paths import managed_root

    conversations = db.list_conversations(archived=False) + db.list_conversations(archived=True)
    requested = set(conv_ids)
    selected = {row['id']: row for row in conversations if row['id'] in requested}
    paths = {ident: {row['cwd']} if row.get('cwd') else set()
             for ident, row in selected.items()}
    if selected:
        placeholders = ','.join('?' for _ in selected)
        for row in db._exec(
            f"SELECT conv_id,cwd FROM attachments WHERE conv_id IN ({placeholders}) "
            "AND cwd IS NOT NULL AND cwd != ''", tuple(selected)).fetchall():
            paths[row['conv_id']].add(row['cwd'])

    roots = {ident: set() for ident in selected}
    root_cache = {}

    def resolve(path):
        if path not in root_cache:
            root = repo_root(path) if os.path.isdir(path) else None
            if not root and (managed := managed_root(path)):
                root = repo_root(managed)
            root_cache[path] = root
        return root_cache[path]

    for ident, line_paths in paths.items():
        for path in line_paths:
            if root := resolve(path):
                roots[ident].add(root)

    if selected:
        placeholders = ','.join('?' for _ in selected)
        for row in db._exec(
            f'SELECT conv_id,repository FROM task_workspaces WHERE conv_id IN ({placeholders})',
            tuple(selected),
        ).fetchall():
            if root := resolve(row['repository']):
                roots[row['conv_id']].add(root)
        for table, marker in (('review_worktrees', '/.review/'),
                              ('scratch_worktrees', '/.scratch/')):
            for row in db._exec(
                f'SELECT conv_id,path FROM {table} WHERE conv_id IN ({placeholders})',
                tuple(selected),
            ).fetchall():
                path = row['path'].replace(os.sep, '/')
                if marker in path:
                    candidate = os.path.normpath(path.split(marker, 1)[0])
                    if root := resolve(candidate):
                        roots[row['conv_id']].add(root)
    return roots


def repositories_for_lines(db, conv_ids):
    """Return the deduplicated repository roots used by selected lines."""
    return set().union(*repositories_by_line(db, conv_ids).values())


def heal_repositories(db, roots):
    """Heal already-resolved roots while checking ownership against all lines."""
    conversations = db.list_conversations(archived=False) + db.list_conversations(archived=True)
    for root in sorted(set(roots)):
        heal_repository(db, root, conversations)


def heal_lines(db, conv_ids):
    """Heal registrations only in repositories used by the selected lines."""
    heal_repositories(db, repositories_for_lines(db, conv_ids))
