"""One authoritative preset file, including edits made outside this server."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import os
from pathlib import Path
import tempfile
import tomllib
import unittest
from unittest.mock import patch
import uuid

from partyline.db import Db
from partyline.fence_protect import database_paths
from partyline.preset_store import InvalidPresetFile


class StoreTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.db = Db(self.root / "room.db")
        self.addCleanup(self.db.close)
        self.path = Path(self.db.presets_path)

    def test_paths_and_override_precedence(self):
        self.assertEqual(self.path, self.root / "room.presets.toml")
        with closing(Db(self.root / "other")) as db:
            self.assertEqual(Path(db.presets_path), self.root / "other.presets.toml")
        custom = self.root / "config" / "custom.toml"
        with patch.dict(os.environ, PARTYLINE_PRESETS_FILE=str(custom)):
            with closing(Db(self.db.path)) as db:
                self.assertEqual(Path(db.presets_path), custom)
                self.assertTrue(custom.exists())
            with closing(Db(self.db.path, presets_path=self.path)) as db:
                self.assertEqual(Path(db.presets_path), self.path)

    def test_migrates_once_preserving_keys_and_making_unique_slugs(self):
        for key, title in [(str(uuid.uuid4()), "Z"), ("build-one", "Last"),
                           (str(uuid.uuid4()), "a"), ("status", "Third")]:
            self.db._exec("INSERT INTO presets(id,title,name,adapter,command,created_at,max_compactions)"
                          " VALUES(?,?,?, 'opencode', '', 12.5, 0)", (key, title, "Build.One"))
        self.path.unlink()
        with closing(Db(self.db.path)) as db:
            rows = db.list_presets()
            self.assertEqual([r["id"] for r in rows], ["build-one-2", "build-one", "build-one-3",
                                                      "build-one-4"])
            self.assertTrue(all(r["created_at"] == 12.5 and r["max_compactions"] == 0 for r in rows))
            self.assertNotIn("created_at", self.path.read_text())
            db.delete_preset("build-one")
        with closing(Db(self.db.path)) as db:
            self.assertEqual(len(db.list_presets()), 3)
            self.assertEqual(len(db._exec("SELECT * FROM presets").fetchall()), 4)
        self.path.write_text("")
        with closing(Db(self.db.path)) as db:
            self.assertEqual(db.list_presets(), [])
            self.assertEqual(self.path.read_text(), "")

    def test_reloads_replaced_inode_and_guards_bad_file_on_start(self):
        self.path.write_text("version = 2")
        with closing(Db(self.db.path)) as db:
            self.assertFalse(db.preset_store.status()["valid"])
            self.assertEqual(db.list_presets(), [])
            with self.assertRaises(InvalidPresetFile):
                db.delete_preset("one")
            stamp = self.path.stat().st_mtime_ns
            other = self.root / "replacement"
            other.write_text("version = 1")
            os.utime(other, ns=(stamp, stamp))
            os.replace(other, self.path)
            self.assertTrue(db.preset_store.status()["valid"])

    def test_explicit_id_command_quoting_and_metadata(self):
        for key in ("status", "import", "export"):
            with self.assertRaises(ValueError):
                self.db.save_preset(key, "Demo", "demo", "opencode", "")
        for command in ['run --mode "one"', """run 'one' "two" """, "run\n\t\\arg"]:
            row = self.db.save_preset("manual.id", "Demo", "demo", "opencode", command)
            self.assertIsInstance(row["created_at"], float)
            text = self.path.read_text()
            table = tomllib.loads(text)["presets"]["manual.id"]
            self.assertEqual(table["command"], command)
            self.assertNotIn("max_compactions", table)
            if command.startswith("run --"):
                self.assertIn(f"command = '{command}'", text)
        self.assertEqual(self.db.get_preset("manual.id"), row)

    def test_concurrent_writers_and_failed_replace_leave_complete_files(self):
        with closing(Db(self.db.path)) as second, ThreadPoolExecutor(max_workers=4) as pool:
            def save(n):
                db = second if n % 2 else self.db
                return db.save_preset(None, f"Test {n}", "test", "opencode", "")
            result = list(pool.map(save, range(8)))
            self.assertEqual(len({r["id"] for r in result}), 8)
            self.assertEqual([r["id"] for r in second.list_presets()],
                             [r["id"] for r in self.db.list_presets()])
            self.assertEqual(len(self.db.list_presets()), 8)
        before = self.path.read_bytes()
        files = set(self.root.iterdir())
        with patch("partyline.preset_store.os.replace", side_effect=OSError), self.assertRaises(OSError):
            self.db.delete_preset("test")
        self.assertEqual(set(self.root.iterdir()), files)
        self.assertEqual(before, self.path.read_bytes())
        self.assertIsNotNone(self.db.get_preset("test"))

    def test_editor_save_during_fsync_wins(self):
        self.db.save_preset("one", "One", "one", "opencode", "")
        edit = self.path.read_text().replace('"One"', '"Revised"')
        with patch("partyline.preset_store.os.fsync", side_effect=lambda _: self.path.write_text(edit)):
            with self.assertRaises(InvalidPresetFile):
                self.db.delete_preset("one")
        self.assertEqual(self.db.get_preset("one")["title"], "Revised")

    def test_bad_legacy_rows_do_not_block_migration_of_valid_presets(self):
        for key, title, name in [
            ("valid", "Valid", "worker"), ("blank", "", "blank"), ("reserved", "Old", "all"),
            ("spaces", "Old", "two words"), ("newline", "Old", "trailing\n"),
        ]:
            self.db._exec("INSERT INTO presets(id,title,name,adapter,command,created_at)"
                          " VALUES(?,?,?, 'opencode', '', 1)", (key, title, name))
        self.path.unlink()
        with (self.assertLogs("partyline.preset_store", level="WARNING") as logs,
              closing(Db(self.db.path)) as db):
            self.assertEqual([row["id"] for row in db.list_presets()], ["valid"])
            self.assertTrue(db.preset_store.status()["valid"])
            self.assertEqual(len(db._exec("SELECT * FROM presets").fetchall()), 5)
        for key in ("blank", "reserved", "spaces", "newline"):
            self.assertIn(key, "\n".join(logs.output))
        with closing(Db(self.db.path)) as db:
            self.assertEqual(db.get_preset("valid")["name"], "worker")

    def test_fence_restores_deleted_file_with_comments_and_presets(self):
        self.db.save_preset("one", "One", "one", "opencode", "")
        good = "# keep this note\n" + self.path.read_text()
        self.path.write_text(good)
        original = self.db.list_presets()
        self.path.unlink()
        Path(self.db.presets_lock_path).unlink()
        self.assertTrue(self.db.preset_store.status()["using_fallback"])
        paths = database_paths(self.db)
        self.assertIn(str(self.path), paths)
        self.assertIn(self.db.presets_lock_path, paths)
        self.assertEqual(self.path.read_text(), good)
        self.assertEqual(self.db.list_presets(), original)
        self.assertTrue(self.db.preset_store.status()["valid"])
        self.db.save_preset("two", "Two", "two", "opencode", "")
        with closing(Db(self.db.path)) as db:
            self.assertEqual([row["id"] for row in db.list_presets()], ["one", "two"])
        self.path.write_text("")
        Path(self.db.presets_lock_path).unlink()
        database_paths(self.db)
        self.assertTrue(Path(self.db.presets_lock_path).is_file())
        self.assertEqual(self.db.list_presets(), [])
