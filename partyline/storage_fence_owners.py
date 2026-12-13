"""Find the repository that owns each fence mirror without spawning Git per mirror.

A mirror folder is named ``git-<sha256(common)[:16]>``, so its owner is only known when
some current row still leads to that repository. Rows come from conversations,
attachments and task workspaces; plain parent folders can also hold nested clones that
no row names, and a mirror records its own ``common`` path (``OWNER_FILE``) so a purged
line's repository stays findable while it exists on disk.
"""

import hashlib
import os
import stat

from .git_fence_root import OWNER_FILE
from .nested_repositories import SKIP
from .line_worktree import repo_root, rev
from .worktree_paths import managed_root

NESTED_DEPTH = 3
NESTED_SKIP = SKIP | {'.partyline-worktrees', '.review', '.scratch'}


def mirror_key(common):
    return 'git-' + hashlib.sha256(common.encode()).hexdigest()[:16]


def nested_roots(cwds):
    """Repositories up to ``NESTED_DEPTH`` levels below known folders, even beneath another repository."""
    found = set()

    def walk(directory, depth):
        try:
            entries = list(os.scandir(directory))
        except OSError:
            return
        for entry in entries:
            if entry.name in NESTED_SKIP or entry.name == '.git' or not entry.is_dir(follow_symlinks=False):
                continue
            if os.path.lexists(os.path.join(entry.path, '.git')):
                found.add(entry.path)
            if depth < NESTED_DEPTH:
                walk(entry.path, depth + 1)

    for cwd in sorted(cwds):
        if os.path.isdir(cwd):
            walk(cwd, 1)
    return found


def owners(db, line=None):
    if line:
        from .task_workspaces import workspaces
        roots = {item['repository'] for item in workspaces(db, line['id'])}
        cwds = {line.get('cwd') or ''}
        if root := managed_root(line.get('cwd') or ''):
            roots.add(root)
        for att in db.list_attachments(line['id']):
            cwds.add(att.get('cwd') or '')
            if root := repo_root(att.get('cwd')):
                roots.add(root)
        roots.update(nested_roots({cwd for cwd in cwds if cwd}))
    else:
        # Metadata is enough to coalesce thousands of attachments before Git.
        cwds = {row['cwd'] for row in db._exec(
            'SELECT cwd FROM conversations UNION SELECT cwd FROM attachments').fetchall() if row['cwd']}
        scanned = cwds | {root for cwd in cwds if (root := managed_root(cwd))}
        cwds = {managed_root(cwd) or cwd for cwd in cwds}
        roots = {root for cwd in cwds if (root := repo_root(cwd))}
        roots.update(row['repository'] for row in
                     db._exec('SELECT repository FROM task_workspaces').fetchall())
        roots.update(nested_roots(scanned))
    result = {}
    for root in roots:
        common = rev(root, 'rev-parse', '--path-format=absolute', '--git-common-dir')
        if common:
            result[mirror_key(common)] = (root, common)
    return result


def recorded_owner(mirror):
    """``(root, common)`` a mirror recorded for itself, or ``None`` unless it still checks out.

    The file is a hint, never trusted: it is read without following links, and the path it
    names must hash to this mirror's own folder name and still be a Git directory.
    """
    path = os.path.join(mirror, OWNER_FILE)
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return None
        fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0))
        with os.fdopen(fd, encoding='utf-8') as file:
            common = file.read(4097).strip()
    except (OSError, UnicodeError):
        return None
    if (not os.path.isabs(common) or len(common) > 4096 or mirror_key(common) != os.path.basename(mirror)
            or os.path.islink(common) or not os.path.isfile(os.path.join(common, 'HEAD'))
            or not os.path.isdir(os.path.join(common, 'objects'))):
        return None
    root = os.path.dirname(common) if os.path.basename(common) == '.git' else common
    return root, common
