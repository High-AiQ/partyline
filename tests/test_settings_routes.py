"""Round trips and empty-value behavior for instance settings."""

import tempfile
import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from partyline.auth_guard import install_auth_guard
from partyline.auth_store import create_user, ensure_api_token
from partyline.auth_tokens import create_access_token, hash_password, signing_secret
from partyline.db import Db
from partyline.global_prose_delivery import push_global_prose
from partyline.runtime import ChatRuntime
from partyline.settings_routes import settings_router
from tests.test_server import FakeAdapter


class SettingsRoutesTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.db = Db(f"{self.directory.name}/partyline.db")
        self.runtime = ChatRuntime(self.db)
        app = FastAPI()
        install_auth_guard(app, self.db)
        app.include_router(settings_router(self.runtime))
        self.client = TestClient(app)
        user = create_user(self.db, "test@example.com", "tester", hash_password("hunter2222"))
        self.headers = {
            "Authorization": "Bearer "
            + create_access_token(signing_secret(self.db), user["id"])
        }
        self.db.create_conversation("line", "Line")
        self.db.add_attachment("machine", "line", "worker", "fake", ["run"], "/tmp")
        self.machine_headers = {
            "Authorization": "Bearer " + ensure_api_token(self.db, "machine")
        }

    def tearDown(self):
        self.client.close()
        self.db.close()
        self.directory.cleanup()

    def test_get_put_and_whitespace_reset(self):
        path = "/api/settings/global_prose"
        self.assertEqual(401, self.client.get(path).status_code)
        self.assertEqual(403, self.client.get(path, headers=self.machine_headers).status_code)
        self.assertEqual(
            403,
            self.client.put(path, json={"value": "no"}, headers=self.machine_headers).status_code,
        )
        self.assertEqual({"value": None}, self.client.get(path, headers=self.headers).json())
        prose = "Keep {id}, {{braces}}, and %s intact."
        saved = self.client.put(path, json={"value": prose}, headers=self.headers)
        self.assertEqual({"value": prose}, saved.json())
        self.assertEqual(prose, self.client.get(path, headers=self.headers).json()["value"])
        for value in ("", "  \n \t", None):
            cleared = self.client.put(path, json={"value": value}, headers=self.headers)
            self.assertEqual({"value": None}, cleared.json())
            self.assertIsNone(self.db.get_setting("global_prose"))

    def test_value_length_is_bounded(self):
        response = self.client.put(
            "/api/settings/global_prose", json={"value": "x" * 10001}, headers=self.headers,
        )
        self.assertEqual(422, response.status_code)

    def test_review_environments_are_people_only_and_audited(self):
        path = '/api/settings/review-environments'
        entry = {'repository': '/tmp/example', 'test_command': 'run tests'}
        self.assertEqual(403, self.client.get(path, headers=self.machine_headers).status_code)
        self.assertEqual(403, self.client.put(path, json={'entries': [entry]},
                                              headers=self.machine_headers).status_code)
        response = self.client.put(path, json={'entries': [entry]}, headers=self.headers)
        self.assertEqual(200, response.status_code)
        saved = response.json()['entries'][0]
        self.assertEqual(saved['set_by'], 'tester')
        self.assertGreater(saved['set_at'], 0)
        self.assertEqual(saved['subpath'], '.')
        self.assertEqual(self.client.get(path, headers=self.headers).json()['entries'], [saved])

    def _attach(self, att_id, conv_id, name, *, adapter="fake", status="running",
                owner=None, traits=None, live=True):
        att = self.db.add_attachment(
            att_id, conv_id, name, adapter, [adapter], self.directory.name, owner,
            process_traits=traits,
        )
        if status != "starting":
            self.db.set_attachment_status(att_id, status, owner)
            att = self.db.get_attachment(att_id)
        fake = None
        if live:
            fake = FakeAdapter(att=dict(att))
            self.runtime.live[att_id] = fake
        return att, fake

    def _private_notices(self, conv_id, att_id):
        rows = self.db._exec(
            "SELECT * FROM messages WHERE conv_id=? AND audience_attachment_id=? ORDER BY id",
            (conv_id, att_id),
        ).fetchall()
        return [dict(row) for row in rows]

    def test_global_prose_update_pushes_to_active_non_emitters_across_lines(self):
        self.db.set_attachment_status("machine", "detached", None)
        self.db.create_conversation("line-b", "Line B")
        self.db.create_conversation("archived", "Archived")
        self.db.archive_conversation("archived")

        _, run_a = self._attach("run-a", "line", "alpha", status="running", owner="o1")
        _, start_a = self._attach("start-a", "line", "beta", status="starting", owner="o2")
        _, raw_a = self._attach("raw-a", "line", "tailer", adapter="raw", status="running", owner="o3")
        _, emit_a = self._attach("emit-a", "line", "helper", status="running", owner="o4",
                                 traits={"emitter": True})
        self._attach("exit-a", "line", "gone", status="exited", owner="o5", live=False)
        self._attach("det-a", "line", "old", status="detached", owner="o6", live=False)
        _, run_b = self._attach("run-b", "line-b", "gamma", status="running", owner="o7")
        _, arch = self._attach("arch-1", "archived", "ghost", status="running", owner="o8")

        prose = "Prefer concise diffs and keep outputs generic."
        response = self.client.put(
            "/api/settings/global_prose", json={"value": prose}, headers=self.headers,
        )
        self.assertEqual(200, response.status_code)
        self.assertEqual({"value": prose}, response.json())

        for adapter, att_id in ((run_a, "run-a"), (run_b, "run-b")):
            self.assertEqual(adapter.att["global_prose"], prose)
            self.assertEqual(len(adapter.deliveries), 1)
            msg = adapter.deliveries[0][0]
            self.assertEqual(msg["audience_attachment_id"], att_id)
            self.assertIn(prose, msg["body"])
            self.assertIn("standing global guidance", msg["body"].lower())

        self.assertEqual(start_a.att["global_prose"], prose)
        start_notices = self._private_notices("line", "start-a")
        self.assertEqual(len(start_notices), 1)
        self.assertIn(prose, start_notices[0]["body"])

        for adapter in (raw_a, emit_a, arch):
            self.assertEqual(adapter.deliveries, [])
            self.assertNotIn("global_prose", adapter.att)
        for conv_id, att_id in (
            ("line", "raw-a"),
            ("line", "emit-a"),
            ("line", "exit-a"),
            ("line", "det-a"),
            ("archived", "arch-1"),
        ):
            self.assertEqual(self._private_notices(conv_id, att_id), [])

        # Private pushes stay out of human transcripts and never emit "not attached" errors.
        self.assertEqual(self.db.list_messages("line"), [])
        self.assertEqual(self.db.list_messages("line-b"), [])

    def test_global_prose_unchanged_and_whitespace_noop_send_no_notices(self):
        self.db.set_attachment_status("machine", "detached", None)
        _, run_a = self._attach("run-a", "line", "alpha", status="running", owner="o1")

        for value in ("", "   \n\t ", None):
            resp = self.client.put(
                "/api/settings/global_prose", json={"value": value}, headers=self.headers,
            )
            self.assertEqual(200, resp.status_code)
        self.assertEqual(run_a.deliveries, [])
        self.assertEqual(self._private_notices("line", "run-a"), [])

        prose = "Keep answers crisp."
        self.client.put("/api/settings/global_prose", json={"value": prose}, headers=self.headers)
        self.assertEqual(len(run_a.deliveries), 1)

        self.client.put("/api/settings/global_prose", json={"value": prose}, headers=self.headers)
        self.assertEqual(len(run_a.deliveries), 1)
        self.assertEqual(len(self._private_notices("line", "run-a")), 1)

    def test_global_prose_clear_pushes_clear_notice_and_resets_adapter_att(self):
        self.db.set_attachment_status("machine", "detached", None)
        _, run_a = self._attach("run-a", "line", "alpha", status="running", owner="o1")

        self.client.put(
            "/api/settings/global_prose", json={"value": "Old standing note."}, headers=self.headers,
        )
        self.assertEqual(run_a.att["global_prose"], "Old standing note.")
        self.assertEqual(len(run_a.deliveries), 1)

        cleared = self.client.put(
            "/api/settings/global_prose", json={"value": "  \n\t "}, headers=self.headers,
        )
        self.assertEqual({"value": None}, cleared.json())
        self.assertIsNone(run_a.att["global_prose"])
        self.assertEqual(len(run_a.deliveries), 2)
        clear_body = run_a.deliveries[1][0]["body"]
        self.assertIn("cleared", clear_body.lower())
        self.assertNotIn("Old standing note.", clear_body)

        # Clearing again when already cleared is a no-op.
        self.client.put("/api/settings/global_prose", json={"value": ""}, headers=self.headers)
        self.assertEqual(len(run_a.deliveries), 2)

    def test_global_prose_failure_on_one_attachment_still_delivers_to_others(self):
        self.db.set_attachment_status("machine", "detached", None)
        _, failing = self._attach("fail-a", "line", "broken", status="running", owner="o1")
        failing.fail_delivery = True
        _, healthy = self._attach("ok-a", "line", "healthy", status="running", owner="o2")

        prose = "Updated standing guidance."
        with self.assertLogs("partyline.global_prose_delivery", level="ERROR"):
            resp = self.client.put(
                "/api/settings/global_prose", json={"value": prose}, headers=self.headers,
            )
        self.assertEqual(200, resp.status_code)
        self.assertEqual(healthy.att["global_prose"], prose)
        self.assertEqual(len(healthy.deliveries), 1)
        self.assertIn(prose, healthy.deliveries[0][0]["body"])

    def test_push_global_prose_handles_minimal_runtime_without_live_dict(self):
        import asyncio

        class MinimalRuntime:
            def __init__(self, db):
                self.db = db

        minimal = MinimalRuntime(self.db)
        pushed = asyncio.run(push_global_prose(minimal, None, "Minimal runtime rule."))
        self.assertEqual(pushed, 1)
        notices = self._private_notices("line", "machine")
        self.assertEqual(len(notices), 1)
        self.assertIn("Minimal runtime rule.", notices[0]["body"])

    def test_startup_dialog_does_not_stall_put_or_let_older_save_overtake_clear(self):
        import asyncio
        from contextlib import asynccontextmanager

        self.db.set_attachment_status("machine", "detached", None)
        self.db.create_conversation("line-b", "Line B")

        class StartupBlockedAdapter(FakeAdapter):
            def __init__(self, att):
                super().__init__(att=att)
                self._startup_prompt_delivery = asyncio.Event()
                self._ready = True

            def abort(self):
                self._ready = False
                self._startup_prompt_delivery.set()

            @asynccontextmanager
            async def reserve_startup_delivery(self):
                await self._startup_prompt_delivery.wait()
                yield self._ready

        self.db.add_attachment(
            "blocked", "line", "blocked", "fake", ["fake"], self.directory.name, "o1",
        )
        self.db.set_attachment_status("blocked", "running", "o1")
        att_a = self.db.get_attachment("blocked")
        blocked = StartupBlockedAdapter(dict(att_a))
        self.runtime.live["blocked"] = blocked

        _, healthy = self._attach("healthy", "line-b", "healthy", status="running", owner="o2")

        async def scenario():
            prev1 = self.db.get_setting("global_prose")
            upd1 = self.db.set_setting("global_prose", "Obsolete guidance.")
            await asyncio.wait_for(push_global_prose(self.runtime, prev1, upd1), timeout=0.2)
            self.assertEqual(len(healthy.deliveries), 1)
            self.assertIn("Obsolete guidance.", healthy.deliveries[0][0]["body"])
            self.assertEqual(healthy.att["global_prose"], "Obsolete guidance.")

            prev2 = self.db.get_setting("global_prose")
            upd2 = self.db.set_setting("global_prose", None)
            await asyncio.wait_for(push_global_prose(self.runtime, prev2, upd2), timeout=0.2)

            blocked.abort()
            self.db.set_attachment_status("blocked", "exited", "o1")
            pending = list(getattr(self.runtime, "_global_prose_tasks", ()))
            if pending:
                await asyncio.wait_for(asyncio.gather(*pending), timeout=0.5)

        asyncio.run(scenario())
        self.assertIsNone(self.db.get_setting("global_prose"))
        self.assertIsNone(healthy.att["global_prose"])
        self.assertEqual(len(healthy.deliveries), 2)
        self.assertIn("cleared", healthy.deliveries[-1][0]["body"].lower())
        self.assertNotIn("Obsolete guidance.", healthy.deliveries[-1][0]["body"])

    def test_custom_blocking_adapter_does_not_delay_healthy_adapter_or_break_order(self):
        import asyncio
        from contextlib import asynccontextmanager

        self.db.set_attachment_status("machine", "detached", None)
        self.db.create_conversation("line-b", "Line B")

        class CustomBlockedAdapter(FakeAdapter):
            def __init__(self, att):
                super().__init__(att=att)
                self.gate = asyncio.Event()
                self.ready = True

            @asynccontextmanager
            async def reserve_startup_delivery(self):
                await self.gate.wait()
                yield self.ready

        self.db.add_attachment(
            "slow", "line", "slow", "fake", ["fake"], self.directory.name, "o1",
        )
        self.db.set_attachment_status("slow", "running", "o1")
        slow = CustomBlockedAdapter(dict(self.db.get_attachment("slow")))
        self.runtime.live["slow"] = slow
        _, healthy = self._attach("healthy", "line-b", "healthy", status="running", owner="o2")

        async def scenario():
            prev1 = self.db.get_setting("global_prose")
            upd1 = self.db.set_setting("global_prose", "First rule.")
            await asyncio.wait_for(push_global_prose(self.runtime, prev1, upd1), timeout=0.3)
            self.assertEqual(len(healthy.deliveries), 1)
            self.assertIn("First rule.", healthy.deliveries[0][0]["body"])

            prev2 = self.db.get_setting("global_prose")
            upd2 = self.db.set_setting("global_prose", None)
            await asyncio.wait_for(push_global_prose(self.runtime, prev2, upd2), timeout=0.3)

            slow.gate.set()
            pending = list(getattr(self.runtime, "_global_prose_tasks", ()))
            if pending:
                await asyncio.wait_for(asyncio.gather(*pending), timeout=0.5)

        asyncio.run(scenario())
        self.assertIsNone(healthy.att["global_prose"])
        self.assertEqual(len(healthy.deliveries), 2)
        self.assertIn("cleared", healthy.deliveries[-1][0]["body"].lower())
        # Once unblocked after the clear, the slow adapter gets only the clear, not obsolete First rule.
        self.assertEqual(len(slow.deliveries), 1)
        self.assertIn("cleared", slow.deliveries[0][0]["body"].lower())
        self.assertNotIn("First rule.", slow.deliveries[0][0]["body"])

    def test_global_prose_quoting_approval_prompt_is_delivered_opaque(self):
        from partyline.resolved_notices import drop_resolved

        self.db.set_attachment_status("machine", "detached", None)
        att, run_a = self._attach("run-a", "line", "alpha", status="running", owner="o1")
        prose = (
            "Example approval prompt to document: ⚑ approval pending "
            "(approve: POST /api/memory-requests/example-1/approve)"
        )
        response = self.client.put(
            "/api/settings/global_prose", json={"value": prose}, headers=self.headers,
        )
        self.assertEqual(200, response.status_code)
        self.assertEqual(len(run_a.deliveries), 1)
        delivered = run_a.deliveries[0][0]
        self.assertIn(prose, delivered["body"])

        # Once cleared, the obsolete notice is still dropped by resolved-notice filtering.
        self.db.set_setting("global_prose", None)
        self.assertEqual(drop_resolved(self.runtime, att, [delivered]), [])

    def test_settled_and_reopened_task_preserves_current_global_prose_delivery(self):
        import asyncio
        from contextlib import asynccontextmanager
        from partyline.settled_mail import drop_settled

        self.db.set_attachment_status("machine", "detached", None)
        self.db.create_conversation("task-line", "Task Line")

        class StartupGatedAdapter(FakeAdapter):
            def __init__(self, att):
                super().__init__(att=att)
                self._startup_prompt_delivery = asyncio.Event()

            @asynccontextmanager
            async def reserve_startup_delivery(self):
                await self._startup_prompt_delivery.wait()
                yield True

        self.db.add_attachment(
            "worker-1", "task-line", "impl-1", "fake", ["fake"], self.directory.name, "o1",
        )
        self.db.set_attachment_status("worker-1", "running", "o1")
        att = self.db.get_attachment("worker-1")
        adapter = StartupGatedAdapter(dict(att))
        self.runtime.live["worker-1"] = adapter

        self.db._exec(
            "INSERT INTO task_reviews("
            "conv_id, root_id, implementer_id, implementer_preset, policy, status, created_at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?)",
            ("task-line", "line", "worker-1", "fake", "none", "implementing", 1.0),
        )

        async def scenario():
            prev = self.db.get_setting("global_prose")
            upd = self.db.set_setting("global_prose", "Standing rule across task approval.")
            await push_global_prose(self.runtime, prev, upd)
            self.assertEqual(adapter.att["global_prose"], upd)
            self.assertEqual(adapter.deliveries, [])

            # Approve the task while delivery is still paused at the startup gate.
            self.db._exec(
                "UPDATE task_reviews SET status='approved', settled_at=? WHERE conv_id=?",
                (9999999999.0, "task-line"),
            )
            adapter._startup_prompt_delivery.set()
            pending = list(getattr(self.runtime, "_global_prose_tasks", ()))
            if pending:
                await asyncio.wait_for(asyncio.gather(*pending), timeout=0.5)

        asyncio.run(scenario())
        self.assertEqual(len(adapter.deliveries), 1)
        delivered = adapter.deliveries[0][0]
        self.assertIn("Standing rule across task approval.", delivered["body"])

        # Reopening sets consumed_through past prior task mail; current global_prose still survives,
        # while a superseded global_prose notice is dropped by the prose filter.
        self.db._exec(
            "UPDATE task_reviews SET status='implementing', consumed_through=? WHERE conv_id=?",
            (delivered["id"] + 10, "task-line"),
        )
        self.assertEqual(drop_settled(self.db, att, [delivered], self.runtime), [delivered])
        self.db.set_setting("global_prose", None)
        self.assertEqual(drop_settled(self.db, att, [delivered], self.runtime), [])
