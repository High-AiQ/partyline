"""Index open workspace and live attachment paths for a single inventory pass."""

import json
import os
from collections import defaultdict

from .storage_survey import LIVE, planned_ids
from .worktree_paths import managed_root


def ancestors(path):
    while (parent := os.path.dirname(path)) != path:
        yield parent
        path = parent


class LiveAttachments:
    def __init__(self, db, canonical):
        planned = planned_ids(db)
        rows = db._exec(
            "SELECT id, cwd, conv_id, status FROM attachments "
            "WHERE status IN ('starting','running') AND cwd IS NOT NULL "
            "UNION ALL SELECT id, cwd, conv_id, status FROM attachments "
            "WHERE id IN (SELECT value FROM json_each(?)) AND cwd IS NOT NULL",
            (json.dumps(list(planned)),),
        ).fetchall()
        self.paths = {}
        self.lines = {}
        self.running_lines = set()
        for row in rows:
            reason = ("in the saved restart plan" if row['id'] in planned else "its process is running")
            self.lines[row['conv_id']] = reason
            if row['status'] in LIVE:
                self.running_lines.add(row['conv_id'])
            if row['cwd']:
                path = canonical(row['cwd'])
                for parent in (path, *ancestors(path)):
                    self.paths[parent] = reason

    def reason(self, path, owner):
        return (self.lines.get(owner['id']) if owner else None) or self.paths.get(path)


class ProtectionSnapshot:
    def __init__(self, db):
        canonical_paths = {}

        def canonical(path):
            if path not in canonical_paths:
                canonical_paths[path] = os.path.realpath(path)
            return canonical_paths[path]

        self.attachments = LiveAttachments(db, canonical)
        self.open_descendants = defaultdict(set)
        self.open_managed = defaultdict(set)
        rows = db._exec(
            "SELECT id, cwd AS path FROM conversations WHERE archived_at IS NULL AND cwd IS NOT NULL "
            "UNION ALL SELECT c.id, w.path FROM task_workspaces w "
            "JOIN conversations c ON c.id = w.conv_id WHERE c.archived_at IS NULL"
        ).fetchall()
        for row in rows:
            raw = row['path']
            if raw:
                path = canonical(raw)
                for parent in (path, *ancestors(path)):
                    self.open_descendants[parent].add(row['id'])
                if managed_root(raw):
                    self.open_managed[path].add(row['id'])

    def reason(self, path, owner, purging):
        path = os.path.realpath(path)
        ignored = owner['id'] if purging and owner else None
        for line_ids in (self.open_descendants.get(path),
                         *(self.open_managed.get(parent) for parent in ancestors(path))):
            if line_ids and (len(line_ids) > 1 or ignored not in line_ids):
                return 'belongs to an open line'
        return self.attachments.reason(path, owner)
