"""One file per preset catalog, with last-known-good reads and serialized edits."""

from contextlib import contextmanager
import logging
import math
import os
from pathlib import Path
import tempfile
import threading
import time

from . import preset_toml as document, runtime_lock
from .preset_contracts import PresetIn
from .preset_traits import coerce_traits

logger = logging.getLogger(__name__)


class InvalidPresetFile(Exception):
    """The file needs manual repair before another edit can be saved."""


def preset_path(db_path, override):
    path = override or os.getenv("PARTYLINE_PRESETS_FILE") or db_path.removesuffix(".db") + ".presets.toml"
    return os.path.abspath(os.path.expanduser(path))


def _stamp(stat):
    return stat.st_mtime_ns, stat.st_size, stat.st_ino


def _atomic_write(path, source, expected=None):
    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(source.encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
            stamp = _stamp(os.fstat(stream.fileno()))
        # Cooperative writers hold the lock. Catch editor saves during
        # serialization and fsync as close to the replace as possible.
        try:
            current = _stamp(path.stat())
        except FileNotFoundError:
            current = None
        if current != expected:
            raise InvalidPresetFile("Preset file changed while saving. Reload and try again.")
        os.replace(temp, path)
        return stamp
    finally:
        temp.unlink(missing_ok=True)


def _migrate(db):
    legacy = [dict(row) for row in db._exec("SELECT * FROM presets ORDER BY title COLLATE NOCASE").fetchall()]
    taken = {document.legacy_id(row["id"]) for row in legacy}
    rows = {}
    for row in legacy:
        try:
            key = document.legacy_id(row["id"]) or document.slug(str(row["name"]), taken)
            fields = {field: row[field] for field in document.FIELDS}
            fields.update(coerce_traits(row))
            # Migrate even temporarily unavailable adapters. The live file
            # validator reports them once the document is on disk.
            entry = document.parse_entry(key, fields, (row["adapter"],))
            created = float(row["created_at"])
            if not math.isfinite(created):
                raise ValueError("invalid timestamp")
        except (TypeError, ValueError, OverflowError):
            logger.warning("Skipped invalid legacy preset %r. Original retained in SQLite.", row["id"])
            continue
        taken.add(key)
        rows[key] = {**entry, "created_at": created}
    return rows


def ordered(rows):
    return sorted((row.copy() for row in rows.values()), key=lambda row: row["title"].lower())


class PresetStore:
    def __init__(self, db):
        from .adapters import ADAPTERS

        self.adapters = ADAPTERS
        self.path = Path(db.presets_path)
        self.presets_lock_path = db.presets_lock_path
        self._lock = threading.Lock()
        self._stamp = self._error = None
        self._rows = {}
        self._source = None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with runtime_lock.exclusive(self.presets_lock_path):
            if not self.path.exists():
                rows = _migrate(db)
                _atomic_write(self.path, document.render(rows))
                self._rows = rows
            self._refresh()

    def ensure_file(self):
        """Keep the fence bindable without replacing a deleted catalog with an empty one."""
        if self.path.exists():
            return
        with self._lock, runtime_lock.exclusive(self.presets_lock_path):
            if not self.path.exists():
                source = self._source if self._source is not None else document.render(self._rows)
                _atomic_write(self.path, source)
                self._refresh(force=True)

    def _refresh(self, *, force=False):
        try:
            if not force and _stamp(self.path.stat()) == self._stamp:
                return
            with self.path.open("rb") as stream:
                self._stamp = _stamp(os.fstat(stream.fileno()))
                source = stream.read().decode("utf-8")
            if source != self._source:
                rows = document.parse(source, self.adapters) if source.strip() else {}
                for key, row in rows.items():
                    row["created_at"] = self._rows.get(key, {}).get("created_at", self.mtime)
                self._rows = rows
                self._source = source
            self._error = None
        except (OSError, ValueError) as exc:
            if isinstance(exc, OSError):
                self._stamp = None
            self._error = str(exc)

    @property
    def mtime(self):
        return self._stamp[0] / 1e9 if self._stamp else None

    def status(self):
        with self._lock:
            self._refresh()
            return dict(path=str(self.path), valid=self._error is None, error=self._error,
                        using_fallback=self._error is not None, count=len(self._rows), mtime=self.mtime)

    def list(self):
        with self._lock:
            self._refresh()
            return ordered(self._rows)

    def get(self, key):
        with self._lock:
            self._refresh()
            if key in self._rows:
                return self._rows[key].copy()

    def export(self, ids):
        with self._lock:
            self._refresh()
            rows = {k: v for k, v in self._rows.items() if ids is None or k in ids}
            source = document.render(rows, source=self._source or "", previous=self._rows)
            return dict(toml=source, count=len(rows), filename="partyline-presets.toml")

    @contextmanager
    def edit(self, *, imported=""):
        with self._lock, runtime_lock.exclusive(self.presets_lock_path):
            self._refresh(force=True)
            if self._error:
                raise InvalidPresetFile(f"Fix {self.path} before saving: {self._error}")
            rows = {key: row.copy() for key, row in self._rows.items()}
            yield rows
            if rows != self._rows:
                source = document.render(rows, source=self._source, previous=self._rows, imported=imported)
                self._stamp = _atomic_write(self.path, source, self._stamp)
                self._source, self._rows = source, rows

    @staticmethod
    def put(rows, key, values):
        if key is None:
            key = document.slug(values["name"], rows)
        document.check_id(key)
        created = rows.get(key, {}).get("created_at", time.time())
        rows[key] = {"id": key, **values, "created_at": created}
        return rows[key].copy()

    def save(self, key, title, name, adapter, command, **traits):
        values = PresetIn(title=title, name=name, adapter=adapter, command=command,
                          **traits).model_dump()
        values.update(coerce_traits(values))
        with self.edit() as rows:
            return self.put(rows, key, values)

    def delete(self, key):
        with self.edit() as rows:
            document.check_id(key)
            rows.pop(key, None)
