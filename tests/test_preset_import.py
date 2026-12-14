"""Preset REST contracts with real TOML edits."""

from pathlib import Path
import tempfile
import tomllib
import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from partyline.db import Db
from partyline.preset_routes import presets_router
from partyline.runtime import ChatRuntime

URL = "/api/presets"
IMPORT = URL + "/import"
PREVIEW = IMPORT + "/preview"
PAYLOAD = {"title": "Builder", "name": "Build.One", "adapter": "opencode"}
SOURCE = """# Local notes
version = 1

[presets.one]
title = "One"  # keep me
name = "one"

# Maintainer notes for two
[presets.two]
title = "Two"
name = "two"
"""


class ImportTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Db(Path(folder.name) / "test.db")
        self.addCleanup(self.db.close)
        self.path = Path(self.db.presets_path)
        app = FastAPI()
        app.include_router(presets_router(ChatRuntime(self.db), {"opencode", "raw"}))
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def test_slugs_and_export_filters(self):
        for expected in ("build-one", "build-one-2", "build-one-3"):
            row = self.client.post(URL, json=PAYLOAD).json()
            self.assertEqual(row["id"], expected)
            self.assertIsInstance(row["created_at"], float)
        for suffix, count in [("", 3), ("?ids=build-one,build-one-3", 2),
                              ("?ids=build-one&ids=build-one-3", 2), ("?ids=missing", 0)]:
            export = self.client.get(URL + "/export" + suffix).json()
            self.assertEqual(export["filename"], "partyline-presets.toml")
            self.assertEqual(export["count"], count)
            self.assertNotIn("created_at", export["toml"])
            tables = tomllib.loads(export["toml"]).get("presets", {})
            self.assertEqual(len(tables), count)
            if count == 2:
                self.assertEqual(set(tables), {"build-one", "build-one-3"})
        self.assertEqual(self.client.post(URL, json={**PAYLOAD, "name": "status"}).json()["id"], "status-2")

    def test_merge_replace_and_comments(self):
        self.path.write_text(SOURCE)
        same = self.client.get(URL).json()[0]
        self.db.save_preset("other", "Other", "other", "opencode", "")
        incoming = SOURCE.replace('"One"', '"New"') + '\n[presets.three]\nname="three"\ntitle="Third"\n'
        before = self.path.read_text()
        payload = {"toml": incoming, "mode": "replace"}
        plan = self.client.post(PREVIEW, json=payload).json()
        self.assertTrue(plan["valid"])
        self.assertEqual(self.path.read_text(), before)
        self.assertEqual(plan["summary"], dict(add=1, update=1, remove=1, unchanged=1))
        self.assertEqual(plan["items"][0]["changed_fields"], ["title"])
        self.assertEqual(plan["items"][-1]["id"], "other")
        merged = self.client.post(IMPORT, json={"toml": incoming}).json()
        self.assertEqual(merged["summary"], dict(add=1, update=1, remove=0, unchanged=1))
        self.assertEqual(len(merged["presets"]), 4)
        self.assertEqual(self.db.get_preset("one")["created_at"], same["created_at"])
        result = self.client.post(IMPORT, json=payload).json()
        self.assertEqual(result["summary"], dict(add=0, update=0, remove=1, unchanged=3))
        self.assertEqual(result["presets"], self.client.get(URL).json())
        self.assertIsNone(self.db.get_preset("other"))
        self.assertIn('title = "New"  # keep me', self.path.read_text())
        self.assertIn('# Maintainer notes for two\n[presets.two]', self.path.read_text())
        self.client.put(URL + "/one", json=PAYLOAD).raise_for_status()
        text = self.path.read_text()
        self.assertTrue(text.startswith('# Local notes\nversion = 1\n\n[presets.one]'))
        self.assertIn('title = "Builder"  # keep me', text)

    def test_invalid_import_is_all_or_nothing(self):
        self.path.write_text(SOURCE)
        for source in ["", "version = true", "version = 1\n[", "version = 1\npresets = []",
                       SOURCE + "max_instances = -1", SOURCE + "implements = 1", SOURCE + "typo = 2",
                       SOURCE + 'adapter = "absent"', SOURCE + "emitter = true\nimplements = true",
                       SOURCE.replace("presets.one", "presets.import"), SOURCE.replace('"one"', '"all"')]:
            with self.subTest(source=source):
                body = dict(toml=source, mode="replace")
                preview = self.client.post(PREVIEW, json=body).json()
                self.assertFalse(preview["valid"])
                self.assertTrue(preview["errors"])
                self.assertEqual(self.client.post(IMPORT, json=body).status_code, 422)
                self.assertEqual(self.path.read_text(), SOURCE)

    def test_bad_edit_pauses_all_writes_recovers_on_read(self):
        self.path.write_text(SOURCE)
        rows = self.client.get(URL).json()
        for error in ["[bad", "can_manage = 1", 'adapter = "unknown"', "emitter = true\ncan_manage = true"]:
            self.path.write_text(SOURCE + error)
            status = self.client.get(URL + "/status").json()
            self.assertEqual(status["path"], str(self.path))
            self.assertFalse(status["valid"])
            self.assertTrue(status["using_fallback"])
            self.assertEqual(status["count"], 2)
            self.assertEqual(self.client.get(URL).json(), rows)
            for method, path, data in [("POST", URL, PAYLOAD), ("PUT", URL + "/one", PAYLOAD),
                                       ("DELETE", URL + "/one", None), ("POST", IMPORT, {"toml": SOURCE})]:
                response = self.client.request(method, path, json=data)
                self.assertEqual(response.status_code, 409)
                self.assertIn(status["error"], response.json()["detail"])
            self.assertEqual(self.path.read_text(), SOURCE + error)
        self.path.write_text(SOURCE.replace("One", "Edited"))
        self.assertEqual(self.db.get_preset("one")["title"], "Edited")
        self.assertTrue(self.client.get(URL + "/status").json()["valid"])
        self.client.delete(URL + "/two").raise_for_status()

    def test_import_into_new_catalog_and_edit_after_external_change(self):
        self.client.post(IMPORT, json={"toml": SOURCE}).raise_for_status()
        self.assertTrue(self.path.read_text().startswith("# Local notes"))
        # A concurrent editor adds a knob the UI doesn't send.
        self.path.write_text(SOURCE + "max_instances = 6\n")
        edited = self.client.put(URL + "/two", json=PAYLOAD).json()
        self.assertEqual(edited["max_instances"], 6)
        self.assertIn("max_instances = 6", self.path.read_text())

    def test_parse_error_at_eof_names_the_location(self):
        detail = self.client.post(PREVIEW, json={"toml": "version = 1\n[bad"}).json()["errors"][0]
        self.assertIn("line 2", detail)
        self.assertIn("column", detail)

    def test_dotted_keys_survive_create_put_export_import_and_delete(self):
        self.path.write_text('version=1\npresets.a.title="A" # keep\npresets.a.name="a"\n'
                             'presets.b.title="B"\npresets.b.name="b"\n')
        self.client.post(URL, json=PAYLOAD).raise_for_status()
        self.client.put(URL + "/a", json={"title": "Updated", "name": "a"}).raise_for_status()
        self.assertIn('# keep', self.path.read_text())
        export = self.client.get(URL + "/export?ids=a").json()
        self.assertEqual(tomllib.loads(export["toml"])["presets"]["a"]["title"], "Updated")
        self.client.post(IMPORT, json={"toml": SOURCE}).raise_for_status()
        self.client.delete(URL + "/b").raise_for_status()
        self.assertEqual(set(tomllib.loads(self.path.read_text())["presets"]),
                         {"a", "one", "two", "build-one"})
        self.client.post(IMPORT, json={"mode": "replace", "toml": export["toml"]}).raise_for_status()
        self.assertEqual(self.db.list_presets(), [self.db.get_preset("a")])
