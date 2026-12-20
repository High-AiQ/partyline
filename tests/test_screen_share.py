"""Native screen helper integration and bounded frame behavior."""
import asyncio
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from partyline import auth_store, auth_tokens
from partyline.auth_guard import install_auth_guard
from partyline.db import Db
from partyline.helper_release import installer_info
from partyline.media import MediaStore
from partyline.media_routes import media_router
from partyline.runtime import ChatRuntime
from partyline.screen_frames import ShareBuffer
from partyline.screen_routes import register_screen_routes
from partyline_helper.version import helper_version
from tests.screen_helper_fakes import FakeDesktop


def png(color="red"):
    data = io.BytesIO()
    Image.new("RGB", (32, 24), color).save(data, "PNG")
    return data.getvalue()


class ScreenTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Db(f"{self.tmp.name}/test.db")
        self.db.create_conversation("line", "Line")
        self.runtime = ChatRuntime(self.db)
        self.store = MediaStore(self.db, Path(self.tmp.name) / "media")
        app = FastAPI()
        install_auth_guard(app, self.db)
        self.hub = register_screen_routes(app, self.runtime, self.store)
        app.include_router(media_router(self.runtime, self.store))
        self.client = TestClient(app)
        self.client.__enter__()
        user = auth_store.create_user(
            self.db, "a@example.com", "alice", auth_tokens.hash_password("password1"))
        self.client.headers["Authorization"] = "Bearer " + auth_tokens.create_access_token(
            auth_tokens.signing_secret(self.db), user["id"])

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.db.close()
        self.tmp.cleanup()

    def pair(self):
        code = self.client.post("/api/screen/pair?conv_id=line").json()["code"]
        response = self.client.post("/api/screen/pair/claim", json={
            "code": code, "device_name": "desk", "os": "test"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.client.post("/api/screen/pair/claim", json={
            "code": code, "device_name": "desk", "os": "test"}).status_code, 400)
        return response.json()

    def sync(self, ws):
        # The response follows all preceding helper messages on this socket.
        ws.send_json({"type": "ping"})
        self.assertEqual(ws.receive_json()["type"], "pong")

    def hello(self, ws, **extra):
        ws.send_json({"type": "hello", "protocol": 1, "device_name": "desk", "os": "test",
                      "helper_version": "1", "monitors": FakeDesktop().monitors(), **extra})
        self.sync(ws)

    def test_account_computer_is_available_for_local_tools_on_accessible_lines(self):
        self.db.create_conversation("other", "Other")
        device = self.pair()
        result = self.db._exec("SELECT * FROM screen_devices WHERE id=?", (device["device_id"],)).fetchone()
        row = dict(result)
        row.update(socket=SimpleNamespace(send_json=AsyncMock()), tools=1)
        self.hub.devices[row["id"]] = row
        for line in ("line", "other"):
            result = asyncio.run(self.hub.tools.request(line, "worker", line.title(), "blender"))
            self.assertEqual(result["status"], "pending")
            self.assertEqual(self.hub.tools.sessions[line].device_id, row["id"])
            command = row["socket"].send_json.await_args.args[0]
            self.assertEqual((command["line_name"], command["requested_by"]), (line.title(), "worker"))
        with patch("partyline.screen_device_access.allows", return_value=False):
            with self.assertRaisesRegex(ValueError, "no paired computer of this line's people is online"):
                self.hub.tools.device("other")
        second = {**row, "id": "second", "name": "laptop"}
        self.hub.devices["second"] = second
        with self.assertRaisesRegex(ValueError, "several computers are online"):
            self.hub.tools.device("line")
        self.assertEqual(self.hub.tools.device("line", "laptop")["id"], "second")

    def test_device_change_reaches_only_the_owners_sockets_across_lines(self):
        own = SimpleNamespace(screen_owner_id=1, send_json=AsyncMock())
        other = SimpleNamespace(screen_owner_id=2, send_json=AsyncMock())
        self.runtime.sockets = {"line": [own], "other": [other]}
        asyncio.run(self.hub._device_event({"id": "pc", "owner_id": 1}, True))
        self.assertEqual(own.send_json.await_args_list[0].args[0],
                         {"type": "screen_devices_changed", "device_id": "pc", "online": True})
        self.assertEqual(own.send_json.await_args_list[1].args[0]["type"], "screen_snapshot")
        other.send_json.assert_not_awaited()

    def test_reopening_database_preserves_history_and_excludes_old_audit_copies(self):
        audit = self.db.add_message("line", "system", "system", "audit copy")
        regular = self.db.add_message("line", "system", "system", "line created")
        self.db._exec("INSERT INTO screen_control_audit(share_id,conv_id,agent,entry,"
                      "previous_hash,entry_hash,message_id) VALUES('s','line','a','entry','','hash',?)",
                      (audit["id"],))
        reopened = Db(self.db.path)
        try:
            self.assertEqual([m["id"] for m in reopened.list_messages("line")], [regular["id"]])
            self.assertIsNone(reopened.message_by_id("line", audit["id"]))
            self.assertEqual(reopened._exec("SELECT count(*) FROM screen_control_audit").fetchone()[0], 1)
        finally:
            reopened.close()

    def test_pairing_survives_line_removal_and_database_reopen(self):
        device = self.pair()
        ident = device["device_id"]
        self.db._exec("UPDATE screen_devices SET conv_id='line' WHERE id=?", (ident,))
        self.db._exec("""CREATE TABLE screen_devices_legacy(
            id TEXT PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            conv_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE, name TEXT NOT NULL,
            os TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE, created_at REAL NOT NULL, revoked_at REAL)""")
        self.db._exec("INSERT INTO screen_devices_legacy SELECT * FROM screen_devices")
        self.db._exec("DROP TABLE screen_devices")
        self.db._exec("ALTER TABLE screen_devices_legacy RENAME TO screen_devices")
        reopened = Db(self.db.path)
        try:
            reopened._exec("PRAGMA foreign_keys=ON")
            reopened._exec("DELETE FROM conversations WHERE id='line'")
            row = reopened._exec("SELECT id FROM screen_devices WHERE id=?", (ident,)).fetchone()
            self.assertIsNotNone(row)
        finally:
            reopened.close()
        reopened = Db(self.db.path)
        try:
            row = reopened._exec("SELECT id FROM screen_devices WHERE id=?", (ident,)).fetchone()
            self.assertIsNotNone(row)
        finally:
            reopened.close()

    def test_pair_expiry_and_no_share(self):
        with patch("partyline.screen_hub.time.time", return_value=100):
            code = self.client.post("/api/screen/pair?conv_id=line").json()["code"]
        with patch("partyline.screen_hub.time.time", return_value=401):
            self.assertEqual(self.client.post("/api/screen/pair/claim", json={"code": code,
                "device_name": "desk", "os": "test"}).status_code, 400)

    def test_devices_report_the_helper_version_and_flag_an_outdated_helper(self):
        from partyline_helper import __version__

        device = self.pair()
        url = "/api/screen/devices?conv_id=line"
        offline = self.client.get(url).json()["devices"][0]
        self.assertEqual((offline["helper_version"], offline["update_available"]), (None, False))
        headers = {"Authorization": "Bearer " + device["token"]}
        for reported, outdated in (("0.9", True), (__version__, False), ("unknown", False),
                                   ("9" * 5000, False)):
            with self.client.websocket_connect("/api/screen/helper", headers=headers) as ws:
                ws.send_json({"type": "hello", "protocol": 1, "device_name": "desk", "os": "Windows",
                              "helper_version": reported, "monitors": FakeDesktop().monitors()})
                self.sync(ws)
                online = self.client.get(url).json()["devices"][0]
            self.assertEqual((online["helper_version"], online["update_available"]), (reported, outdated))

    def test_hello_receives_update_information(self):
        device = self.pair()
        headers = {"Authorization": "Bearer " + device["token"]}
        with self.client.websocket_connect("/api/screen/helper", headers=headers) as ws:
            ws.send_json({"type": "hello", "protocol": 1, "device_name": "desk", "os": "Windows",
                          "helper_version": "2.117.0", "monitors": [], "update_check": True})
            message = ws.receive_json()
            self.assertEqual(message["type"], "ping")
            self.assertTrue(message["helper_update"]["available"])
            self.assertEqual(message["helper_update"]["version"], helper_version())
            self.assertEqual(message["helper_update"]["url"], installer_info(helper_version())["url"])
            self.assertIn(f"/helper-v{helper_version()}/PartylineHelper-Setup-{helper_version()}.exe",
                          message["helper_update"]["url"])

    def test_the_installer_endpoint_gives_the_web_ui_the_same_link(self):
        body = self.client.get("/api/screen/helper-installer").json()
        self.assertEqual(body, installer_info())
        self.assertEqual(body["version"], helper_version())
        self.assertEqual(self.client.get("/api/screen/helper-installer",
                                         headers={"Authorization": "Bearer nope"}).status_code, 401)

    def test_socket_auth_decline_disconnect_and_size_cap(self):
        from unittest.mock import AsyncMock
        from starlette.websockets import WebSocketDisconnect

        browser = AsyncMock()
        self.runtime.sockets["line"] = {browser}
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect("/api/screen/helper?token=bad") as invalid:
                invalid.receive_json()
        device = self.pair()
        with self.client.websocket_connect("/api/screen/helper?token=" + device["token"], headers={
                "Authorization": ""}) as ws:
            self.hello(ws, tools=1, windows=5)
            self.assertEqual(self.hub.devices[device["device_id"]]["tools"], 1)
            region = {"x": -100, "y": 0, "width": 100, "height": 100}
            payload = {"device_id": device["device_id"], "region": region, "walkthrough": True}
            response = self.client.post("/api/screen/shares?conv_id=line", json=payload)
            self.assertEqual(response.status_code, 200)
            command = ws.receive_json()
            ws.send_json({"type": "share_declined", "share_id": command["share_id"],
                          "reason": "prompt pending"})
            self.assertEqual(ws.receive_json()["type"], "stop_share")
            self.sync(ws)
            events = [call.args[0] for call in browser.send_json.await_args_list]
            self.assertTrue(any(event.get("share", {}).get("reason") == "prompt pending"
                                for event in events if isinstance(event.get("share"), dict)))
            response = self.client.post("/api/screen/shares?conv_id=line", json=payload)
            self.assertEqual(response.status_code, 200)
            command = ws.receive_json()
            ws.send_json({"type": "share_accepted", "share_id": command["share_id"]})
            ws.send_json({"type": "frame", "share_id": command["share_id"], "request_id": None,
                          "ts_ms": 1, "region": region, "out_width": 1, "out_height": 1,
                          "pointer": None, "mime": "image/png"})
            ws.send_bytes(b"x" * (4 * 1024 * 1024 + 1))
            self.assertEqual(ws.receive_json()["message"], "frame exceeds 4 MB")
            self.assertEqual(len(self.hub.shares["line"].frames), 0)
        self.assertFalse(self.hub.shares)
        self.assertEqual(self.client.delete("/api/screen/devices/" + device["device_id"]).status_code, 200)
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect("/api/screen/helper", headers={
                "Authorization": "Bearer " + device["token"]}) as invalid:
                invalid.receive_json()

    def test_live_revoke_and_invalid_region(self):
        from starlette.websockets import WebSocketDisconnect

        device = self.pair()
        with self.client.websocket_connect("/api/screen/helper", headers={
                "Authorization": "Bearer " + device["token"]}) as ws:
            self.hello(ws)
            devices = self.client.get("/api/screen/devices?conv_id=line").json()["devices"]
            self.assertTrue(devices[0]["online"])
            bad_region = {"x": -101, "y": 0, "width": 100, "height": 100}
            response = self.client.post("/api/screen/shares?conv_id=line", json={
                "device_id": device["device_id"], "region": bad_region, "walkthrough": True})
            self.assertEqual(response.status_code, 409)
            region = {"x": -100, "y": 0, "width": 100, "height": 100}
            payload = {"device_id": device["device_id"], "region": region, "walkthrough": True}
            url = "/api/screen/shares?conv_id=line"
            self.assertEqual(self.client.post(url, json={
                "device_id": device["device_id"], "region": region}).status_code, 422)
            self.assertEqual(self.client.post(url, json=payload).status_code, 200)
            ws.receive_json()
            self.assertEqual(self.client.post(url, json=payload).status_code, 409)
            revoke = "/api/screen/devices/" + device["device_id"]
            self.assertEqual(self.client.delete(revoke).status_code, 200)
            with self.assertRaises(WebSocketDisconnect):
                ws.receive_json()
            self.assertFalse(self.hub.shares)
            self.assertEqual(self.client.delete(revoke).status_code, 404)

    def test_pair_code_failures_lock_and_issuance_is_limited(self):
        code = self.client.post("/api/screen/pair?conv_id=line").json()["code"]
        body = {"code": code, "device_name": "", "os": "test"}
        for _ in range(3):
            self.assertEqual(self.client.post("/api/screen/pair/claim", json=body).status_code, 400)
        body["device_name"] = "desk"
        self.assertEqual(self.client.post("/api/screen/pair/claim", json=body).status_code, 429)
        for _ in range(4):
            self.assertEqual(self.client.post("/api/screen/pair?conv_id=line").status_code, 200)
        self.assertEqual(self.client.post("/api/screen/pair?conv_id=line").status_code, 429)

    def test_revoke_pending_connection_before_hello(self):
        from starlette.websockets import WebSocketDisconnect

        device = self.pair()
        with self.client.websocket_connect("/api/screen/helper", headers={
                "Authorization": "Bearer " + device["token"]}) as ws:
            self.assertIn(device["device_id"], self.hub.pending_sockets)
            response = self.client.delete("/api/screen/devices/" + device["device_id"])
            self.assertEqual(response.status_code, 200)
            with self.assertRaises(WebSocketDisconnect):
                ws.receive_json()
            self.assertNotIn(device["device_id"], self.hub.devices)

    def test_revocation_rechecked_after_hello(self):
        from starlette.websockets import WebSocketDisconnect

        device = self.pair()
        with self.client.websocket_connect("/api/screen/helper", headers={
                "Authorization": "Bearer " + device["token"]}) as ws:
            self.db._exec("UPDATE screen_devices SET revoked_at=1 WHERE id=?", (device["device_id"],))
            ws.send_json({"type": "hello", "protocol": 1, "device_name": "desk", "os": "test",
                          "helper_version": "1", "monitors": []})
            with self.assertRaises(WebSocketDisconnect):
                ws.receive_json()
            self.assertNotIn(device["device_id"], self.hub.devices)

    def test_revoke_cleans_up_when_one_socket_is_already_disconnected(self):
        from unittest.mock import AsyncMock
        from partyline.screen_connections import revoke

        class Socket:
            pass
        bad, good = Socket(), Socket()
        bad.close = AsyncMock(side_effect=OSError("disconnected"))
        good.close = AsyncMock()
        self.hub.pending_sockets["d"] = {bad, good}
        share = ShareBuffer("s", "line", "d", 1, "alice", {})
        self.hub.shares["line"] = share
        self.client.portal.call(revoke, self.hub, "d")
        bad.close.assert_awaited_once()
        good.close.assert_awaited_once()
        self.assertNotIn("line", self.hub.shares)

    def test_revocation_between_hello_and_registration(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from starlette.websockets import WebSocketDisconnect

        device = self.pair()
        ident = device["device_id"]
        async def revoke_during_replacement(*args, **kwargs):
            self.db._exec("UPDATE screen_devices SET revoked_at=1 WHERE id=?", (ident,))
        old_socket = SimpleNamespace(close=AsyncMock(side_effect=revoke_during_replacement))
        self.hub.devices[ident] = {"socket": old_socket}
        with self.client.websocket_connect("/api/screen/helper", headers={
                "Authorization": "Bearer " + device["token"]}) as ws:
            ws.send_json({"type": "hello", "protocol": 1, "device_name": "desk", "os": "test",
                          "helper_version": "1", "monitors": []})
            with self.assertRaises(WebSocketDisconnect):
                ws.receive_json()
            self.assertIs(self.hub.devices[ident]["socket"], old_socket)
            old_socket.close.assert_awaited_once()

    def test_walkthrough_frames_are_not_saved_as_share_media(self):
        device = self.pair()
        region = {"x": -100, "y": 0, "width": 100, "height": 100}
        with self.client.websocket_connect("/api/screen/helper", headers={
                "Authorization": "Bearer " + device["token"]}) as ws:
            self.hello(ws)
            self.client.post("/api/screen/shares?conv_id=line", json={
                "device_id": device["device_id"], "region": region, "walkthrough": True})
            share_id = ws.receive_json()["share_id"]
            ws.send_json({"type": "share_accepted", "share_id": share_id})
            self.sync(ws)
            ws.send_json({"type": "frame", "share_id": share_id, "request_id": None,
                          "ts_ms": 1, "region": region, "out_width": 32, "out_height": 24,
                          "pointer": None, "mime": "image/png"})
            ws.send_bytes(png())
            self.sync(ws)
            count = self.db._exec("SELECT count(*) FROM images WHERE conv_id='line'").fetchone()[0]
            self.assertEqual(count, 0)
            self.client.delete("/api/screen/shares/" + share_id)
            count = self.db._exec("SELECT count(*) FROM images WHERE conv_id='line'").fetchone()[0]
            self.assertEqual(count, 0)

    def test_invalid_requests_consume_the_ip_limit(self):
        limits = self.hub.limits
        for _ in range(20):
            result = self.client.post("/api/screen/pair/claim", content="not json",
                                      headers={"Content-Type": "application/json"})
            self.assertEqual(result.status_code, 400)
        result = self.client.post("/api/screen/pair/claim", json={})
        self.assertEqual(result.status_code, 429)
        self.assertEqual(len(limits.global_claims), 20)

class PairLimitTest(unittest.TestCase):
    def test_ip_global_code_and_expiry_limits(self):
        from partyline.screen_pair_limits import (
            CODE_FAILURE_LIMIT, GLOBAL_CLAIM_LIMIT, IP_CLAIM_LIMIT, ISSUE_LIMIT, PairLimits,
        )

        limits = PairLimits()
        with patch("partyline.screen_pair_limits.time.monotonic", return_value=100):
            for _ in range(ISSUE_LIMIT):
                self.assertTrue(limits.issue(1))
            self.assertFalse(limits.issue(1))
            for _ in range(IP_CLAIM_LIMIT):
                self.assertTrue(limits.claim("one", "A"))
            self.assertFalse(limits.claim("one", "A"))
            for i in range(GLOBAL_CLAIM_LIMIT - IP_CLAIM_LIMIT):
                self.assertTrue(limits.claim(f"ip-{i}", "B"))
            self.assertFalse(limits.claim("new", "C"))
            for _ in range(CODE_FAILURE_LIMIT):
                limits.failed("BAD")
        with patch("partyline.screen_pair_limits.time.monotonic", return_value=401):
            self.assertTrue(limits.issue(1))
            self.assertTrue(limits.claim("one", "BAD"))
