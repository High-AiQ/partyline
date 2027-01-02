"""Event-driven capability revisions for MCP tool-list refresh."""

import asyncio
import re
import secrets
import threading

from .capability_sql import insert_value, literal
from .capability_fingerprints import DELETED as _DELETED, state_fingerprint, target_token

WINDOW_PRESS_VERSION = 1  # helper hello: element-scoped enter/tab/escape via window messages


def bump_runtime(runtime):
    if versions := getattr(runtime, "capability_versions", None):
        versions.bump_all()


class CapabilityVersions:
    def __init__(self, db=None):
        self.epoch = secrets.token_hex(8)
        self._lock = threading.Lock()
        self._versions = {}
        self._published = {}
        self._observed_states = {}
        self._fetched_states = {}
        self._fetch_serials = {}
        self._target_revisions = {}
        self._waiters = {}
        self._attachment_to_line = {}
        self._line_ancestors = {}
        self._closed = False
        self._db = db
        self._tables = {"attachments", "conversations", "conversation_write_grants",
                        "task_reviews", "line_bridges", "cron_jobs"}
        if db is not None:
            db.events.callbacks.add(self.changed_by_sql)

    def current(self, attachment_id):
        with self._lock:
            if self._db is None:
                return f"{self.epoch}:{self._versions.setdefault(attachment_id, 0)}"
            return self._published.setdefault(attachment_id, f"{self.epoch}:0")

    def generation(self, attachment_id):
        """Internal mutation generation. This accessor never touches SQLite."""
        with self._lock:
            return f"{self.epoch}:{self._versions.setdefault(attachment_id, 0)}"

    def _remember_attachment(self, attachment_id):
        if self._db is None:
            return
        row = self._db.get_attachment(attachment_id)
        if row is None:
            return
        conv_id = row["conv_id"]
        from .hierarchy import ancestors
        line_ancestors = set(ancestors(self._db, conv_id))
        with self._lock:
            self._attachment_to_line[attachment_id] = conv_id
            self._line_ancestors[conv_id] = line_ancestors

    def observe_state(self, attachment_id, target_id, state, generation):
        """Record one fetched target state, advancing only its public cache token."""
        fingerprint = state_fingerprint(state)
        with self._lock:
            if generation != f"{self.epoch}:{self._versions.setdefault(attachment_id, 0)}":
                return None
            observed = self._observed_states.get(attachment_id, {})
            fetched = self._fetched_states.get(attachment_id, {})
            previous = {**observed, **fetched}.get(target_id)
            if previous is not None and previous != fingerprint:
                revisions = self._target_revisions.setdefault(attachment_id, {})
                revisions[target_id] = revisions.get(target_id, 0) + 1
            self._fetched_states.setdefault(attachment_id, {})[target_id] = fingerprint
            serials = self._fetch_serials.setdefault(attachment_id, {})
            serials[target_id] = serials.get(target_id, 0) + 1
            version = target_token(self.epoch, target_id, fingerprint)
            if target_id == self._attachment_to_line.get(attachment_id):
                self._published[attachment_id] = version
            return version

    def targets_for_attachment(self, attachment_id, home):
        """The home plus target lines this bridge has actually fetched or observed."""
        with self._lock:
            observed = self._observed_states.get(attachment_id, {})
            fetched = self._fetched_states.get(attachment_id, {})
            return {home, *observed, *fetched} - {None}

    def fetch_marks(self, attachment_id, targets):
        with self._lock:
            serials = self._fetch_serials.get(attachment_id, {})
            return {target: serials.get(target, 0) for target in targets}

    def observe_snapshot(self, attachment_id, states, generation, targets, home, fetch_marks=None):
        """Reconcile all canonical target capabilities after a stream wake."""
        with self._lock:
            if generation != f"{self.epoch}:{self._versions.setdefault(attachment_id, 0)}":
                return None, {}, set()
            observed = self._observed_states.get(attachment_id, {})
            fetched = self._fetched_states.get(attachment_id, {})
            known = {**observed, **fetched}
            marks = fetch_marks or {}
            serials = self._fetch_serials.get(attachment_id, {})
            revisions = self._target_revisions.setdefault(attachment_id, {})
            for target in known.keys() & targets:
                if (serials.get(target, 0) == marks.get(target, 0)
                        and states.get(target, _DELETED) != known[target]):
                    revisions[target] = revisions.get(target, 0) + 1
            self._observed_states[attachment_id] = {
                **{target: fingerprint for target, fingerprint in observed.items() if target not in targets},
                **states,
                **{target: _DELETED for target in targets - states.keys() if target in known},
            }
            self._fetched_states[attachment_id] = {
                **{target: fingerprint for target, fingerprint in fetched.items() if target not in targets},
                **{target: fetched[target] if serials.get(target, 0) != marks.get(target, 0)
                   else states[target] for target in states},
            }
            current = {**self._observed_states[attachment_id], **self._fetched_states[attachment_id]}
            home_version = target_token(self.epoch, home, current.get(home, _DELETED))
            self._published[attachment_id] = home_version
            target_versions = {target: target_token(self.epoch, target, current.get(target, _DELETED))
                               for target in targets if target != home}
            target_revisions = {target: revisions.get(target, 0) for target in target_versions}
            return home_version, target_versions, target_revisions

    def changed_by_sql(self, statement):
        words = statement.strip().lower().split()
        if len(words) < 3:
            return
        operation = words[0]
        if operation in ("insert", "replace") and "into" in words:
            table = words[words.index("into") + 1]
        elif operation == "update":
            table = words[1]
        elif operation == "delete" and len(words) > 2 and words[1] == "from":
            table = words[2]
        else:
            return
        # "INSERT INTO attachments(id, ...)": the column list is not part of the name.
        table = table.split("(")[0].strip('"`[]').split(".")[-1]
        if table not in self._tables:
            return
        if re.search(r"\bon\s+conflict\b|\bdo\s+update\b", statement, re.I):
            self.bump_all()
            return
        if operation == "update":
            assignments = statement.lower().split(" set ", 1)
            if len(assignments) != 2:
                return
            columns = {"attachments": ("is_lead", "is_successor", "status", "conv_id", "adapter"),
                       "conversation_write_grants": ("path",),
                       "conversations": ("parent_id", "archived_at"),
                       "task_reviews": ("status", "reviewer_id"),
                       "cron_jobs": ("desktop_enabled",),
                       "line_bridges": ("closed_at",)}.get(table, ())
            clause = assignments[1].split(" where ", 1)[0]
            if not any(re.search(rf"\b{column}\s*=", clause) for column in columns):
                return
        if table == "attachments":
            lines = self._attachment_mutation_lines(operation, statement)
            if lines is not None:
                return self.bump_lines(self._line_and_ancestors(lines), known_only=True)
        if table == "conversation_write_grants":
            conv_id = insert_value(statement, table, "conv_id") if operation == "insert" else None
            if conv_id:
                return self.bump_lines({conv_id}, known_only=True)
        if table == "conversations" and operation == "insert":
            parent = insert_value(statement, "conversations", "parent_id")
            if parent:
                with self._lock:
                    affected = {line for line, ancestors in self._line_ancestors.items()
                                if line == parent or parent in ancestors}
                return self.bump_lines(affected, known_only=True)
        self.bump_all()

    def _attachment_mutation_lines(self, operation, statement):
        """Resolve only row-addressed attachment writes; ambiguity stays global."""
        if self._db is None:
            return None
        if operation == "insert":
            if re.match(r"\s*insert\s+or\s+replace\b", statement, re.I):
                return None
            conv_id = insert_value(statement, "attachments", "conv_id")
            return {conv_id} if conv_id else None
        if operation not in ("update", "delete"):
            return None
        where = re.split(r"\bwhere\b", statement, maxsplit=1, flags=re.I)
        if len(where) != 2 or re.search(r"\bor\b", where[1], re.I):
            return None
        if operation == "update" and re.search(r"\bset\s+[^;]*\bconv_id\s*=", statement, re.I):
            return None  # both old and new trees matter
        match = re.search(r"\bwhere\s+id\s*=\s*('(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|[^\s;,]+)",
                          statement, re.I)
        if not match:
            return None
        attachment_id = literal(match.group(1))
        if attachment_id is None:
            return None
        with self._lock:
            conv_id = self._attachment_to_line.get(attachment_id)
        return {conv_id} if conv_id else None

    def _line_and_ancestors(self, lines):
        result = set(lines)
        with self._lock:
            for conv_id in lines:
                result.update(self._line_ancestors.get(conv_id, ()))
        return result

    def _bump_known_lines(self, conv_ids):
        with self._lock:
            attachment_ids = {ident for ident, line in self._attachment_to_line.items()
                              if line in conv_ids}
        self._bump(attachment_ids)

    def bump_all(self):
        self._bump(None)

    def bump_lines(self, conv_ids, *, known_only=False):
        """Advance only the attachments on these lines (all of them without a database)."""
        if known_only:
            return self._bump_known_lines(conv_ids)
        conv_ids = sorted({ident for ident in conv_ids if ident})
        if self._db is None:
            return self.bump_all()
        if not conv_ids:
            return
        marks = ",".join("?" * len(conv_ids))
        rows = self._db._exec(f"SELECT id FROM attachments WHERE conv_id IN ({marks})", conv_ids).fetchall()
        self._bump({row["id"] for row in rows})

    def _bump(self, attachment_ids):
        """Advance the given attachments' revisions (None: every one) and wake their streams."""
        with self._lock:
            chosen = self._versions if attachment_ids is None else [ident for ident in attachment_ids
                                                                     if ident in self._versions]
            for attachment_id in chosen:
                self._versions[attachment_id] += 1
            waiters = [waiter for ident in chosen for waiter in self._waiters.get(ident, ())]
        self._wake(waiters)

    @staticmethod
    def _wake(waiters):
        for loop, event in waiters:
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:
                pass  # The request's event loop has already closed.

    def close(self):
        """Shutdown: end every open stream, so no request outlives the listener."""
        with self._lock:
            self._closed = True
            waiters = [waiter for entries in self._waiters.values() for waiter in entries]
        self._wake(waiters)

    async def wait_for_change(self, attachment_id, since):
        """The revision once it differs from ``since``; None once the server is stopping.

        Nothing bounds the wait: a change or shutdown is the only thing that ends it.
        """
        loop = asyncio.get_running_loop()
        event = asyncio.Event()
        waiter = (loop, event)
        with self._lock:
            if self._closed:
                return None
            current = f"{self.epoch}:{self._versions.setdefault(attachment_id, 0)}"
            if since != current:
                return current
            self._waiters.setdefault(attachment_id, set()).add(waiter)
        try:
            await event.wait()
        finally:
            with self._lock:
                entries = self._waiters.get(attachment_id)
                if entries:
                    entries.discard(waiter)
                    if not entries:
                        self._waiters.pop(attachment_id, None)
        if self._closed:
            return None
        # The waiter is armed on the event loop; it must never issue a SQLite read here.
        with self._lock:
            return f"{self.epoch}:{self._versions.setdefault(attachment_id, 0)}"

    async def changes(self, attachment_id):
        """The current revision at once, then each later one, until shutdown."""
        since = None
        while (since := await self.wait_for_change(attachment_id, since)) is not None:
            yield since
