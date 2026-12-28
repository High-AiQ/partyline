import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from partyline import auth_store, auth_tokens
from partyline.auth_guard import install_auth_guard
from partyline.db import Db
from partyline.desktop_drive_routes import Result, desktop_router
from partyline.mcp import catalog
from partyline.media import MediaStore
from partyline.runtime import ChatRuntime
from partyline.screen_routes import register_screen_routes
from partyline.settings_routes import settings_router
from tests.test_desktop_drive_engine import frame, packet

BASE = "/api/desktop"
LINE = "/api/conversations/line/desktop"


class DesktopFixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Db(f"{tmp.name}/test.db")
        self.addCleanup(self.db.close)
        self.db.create_conversation("line", "Line")
        self.runtime = ChatRuntime(self.db)
        app = FastAPI()
        install_auth_guard(app, self.db)
        self.media = MediaStore(self.db, Path(tmp.name))
        self.hub = register_screen_routes(app, self.runtime, self.media)
        app.include_router(desktop_router(self.hub.drive, store=self.media))
        app.include_router(settings_router(self.runtime))
        self.client = self.enterContext(TestClient(app))
        self.client.headers.update(self.person("owner"))
        self.other = self.person("other")
        self.agent = self.machine("worker")
        self.rival = self.machine("rival")

    def person(self, name):
        user = auth_store.create_user(self.db, name + "@example.test", name, "unused")
        token = auth_tokens.create_access_token(auth_tokens.signing_secret(self.db), user["id"])
        return {"Authorization": "Bearer " + token}

    def machine(self, name):
        self.db.add_attachment(name, "line", name, "fake", ["run"], "/tmp", runtime_owner="activation")
        return {"Authorization": "Bearer " + auth_store.ensure_api_token(self.db, name)}

    @contextmanager
    def helper(self, capable=True):
        code = self.client.post("/api/screen/pair").json()["code"]
        pair = self.client.post("/api/screen/pair/claim", json={
            "code": code, "device_name": "desk", "os": "test"}).json()
        headers = {"Authorization": "Bearer " + pair["token"]}
        self.helper_headers = headers
        with self.client.websocket_connect("/api/screen/helper", headers=headers) as ws:
            ws.send_json({"type": "hello", "protocol": 1, "device_name": "desk", "os": "test",
                          "helper_version": "1",
                          **({"capabilities": ["drive"]} if capable else {})})
            ws.send_json({"type": "ping"})
            self.assertEqual(ws.receive_json()["type"], "pong")
            yield ws, pair["device_id"]


class Routes(DesktopFixture):
    def ask(self, headers):
        request = self.client.post(LINE + "/request", headers=headers, json={"reason": "Select a row"})
        self.assertEqual(request.status_code, 200, request.text)
        return BASE + "/requests/" + request.json()["req_id"]

    def start(self, ws):
        start = ws.receive_json()
        self.assertEqual(start["type"], "drive_start")
        self.assertIs(start["audio_cancel"], True)
        self.assertEqual(ws.receive_json()["status"], "idle")
        return start["session_id"]

    def stop(self, ws):
        overlay = ws.receive_json()
        self.assertEqual(overlay["type"], "drive_overlay")
        self.assertEqual(overlay["action"], "clear")
        self.assertEqual(ws.receive_json()["type"], "drive_stop")
        self.assertEqual(ws.receive_json()["status"], "disconnected")

    def test_human_and_legacy(self):
        with self.helper(False), self.helper() as (ws, ident):
            status = self.client.get(BASE + "/status").json()
            self.assertEqual([d["device_id"] for d in status["devices"]], [ident])
            self.assertFalse(self.client.get(BASE + "/status", headers=self.other).json()["devices"])
            for path in ("/connect", "/utterance"):
                self.assertEqual(self.client.post(BASE + path, headers=self.agent).status_code, 403)
            self.assertEqual(self.client.post(BASE + "/connect", headers=self.other).status_code, 404)
            self.assertEqual(self.client.post(BASE + "/connect", json={"conv_id": "line"}).status_code, 200)
            sid = self.start(ws)
            with self.helper() as (_, second):
                conflict = self.client.post(BASE + "/connect", json={"device_id": second})
                self.assertEqual(conflict.status_code, 409)
                self.assertIn("owner", conflict.text)
            self.assertEqual(self.client.post(BASE + "/disconnect", headers=self.agent).status_code, 409)
            self.client.put("/api/settings/desktop-drive", json={"planner_model": "fake:test"})
            ws.send_bytes(frame(sid))
            ws.send_json({"type": "ping"})
            self.assertEqual(ws.receive_json()["type"], "pong")
            result = self.client.post(BASE + "/utterance", json={"text": "describe the view"})
            self.assertTrue(result.json()["ok"])
            events = [ws.receive_json() for _ in range(5)]
            huds = [e for e in events if e["type"] == "drive_hud"]
            overlays = [e for e in events if e["type"] == "drive_overlay"]
            self.assertEqual([h["text"] for h in huds], ["Thinking", "Ready", "Complete"])
            self.assertEqual([(o["action"], o["text"]) for o in overlays],
                             [("set", "Ready"), ("set", "Complete")])
            self.assertEqual([(m["role"], m["kind"], m["text"]) for m in huds[-1]["messages"]], [
                ("user", "message", "describe the view"),
                ("assistant", "reply", "Ready"),
                ("assistant", "reply", "Complete"),
            ])
            active = self.client.get(BASE + "/status").json()["active"]
            self.assertEqual(len(active["messages"]), 3)
            self.assertTrue(self.client.post(BASE + "/disconnect").json()["ok"])
            self.stop(ws)

    def test_ask_and_messages_broadcast_on_desktop_status(self):
        browser = SimpleNamespace(screen_owner_id=1, send_json=AsyncMock())
        self.runtime.sockets["line"] = [browser]

        async def ask_plan(*args):
            yield 'ask "Which account should I use?"\n'

        with self.helper() as (ws, _), patch("partyline.desktop_drive_loop.stream_plan", ask_plan):
            self.assertEqual(self.client.post(BASE + "/connect", json={"conv_id": "line"}).status_code, 200)
            sid = self.start(ws)
            ws.send_bytes(frame(sid))
            ws.send_json({"type": "ping"})
            self.assertEqual(ws.receive_json()["type"], "pong")
            res = self.client.post(BASE + "/utterance", json={"text": "sign me in"}).json()
            self.assertTrue(res["ok"])
            self.assertTrue(res["needs_input"])
            self.assertEqual(res["status"], "needs_input")
            self.assertEqual(ws.receive_json()["status"], "thinking")
            overlay = ws.receive_json()
            self.assertEqual(overlay["type"], "drive_overlay")
            self.assertEqual((overlay["action"], overlay["text"]), ("set", "Which account should I use?"))
            final_hud = ws.receive_json()
            self.assertEqual(final_hud["status"], "idle")
            self.assertEqual(final_hud["text"], "Which account should I use?")
            self.assertEqual([(m["role"], m["kind"], m["text"]) for m in final_hud["messages"]], [
                ("user", "message", "sign me in"),
                ("assistant", "question", "Which account should I use?"),
            ])
            active = self.client.get(BASE + "/status").json()["active"]
            self.assertEqual(active["status"], "needs_input")
            self.assertEqual(active["messages"][-1]["kind"], "question")
            statuses = [call.args[0] for call in browser.send_json.await_args_list
                        if call.args[0].get("type") == "desktop_status"]
            self.assertTrue(any(
                ev["active"] and ev["active"]["status"] == "needs_input"
                and ev["active"]["messages"][-1]["text"] == "Which account should I use?"
                for ev in statuses
            ))
            self.assertTrue(self.client.post(BASE + "/disconnect").json()["ok"])
            self.stop(ws)

    def test_approval_ownership_release_and_private_notices(self):
        browser = SimpleNamespace(screen_owner_id=1, send_json=AsyncMock())
        self.runtime.sockets["line"] = [browser]
        body = {"instruction": "next tab"}
        with self.helper() as (ws, _):
            req = self.ask(self.agent)
            other = self.ask(self.rival)
            self.assertEqual(self.client.post(LINE + "/drive", headers=self.agent, json=body).status_code,
                             403)
            self.assertEqual(self.client.post(req + "/approve", headers=self.agent).status_code, 403)
            self.assertEqual(self.client.post(req + "/approve", headers=self.other).status_code, 404)
            self.assertEqual(self.client.post(req + "/approve").status_code, 200)
            sid = self.start(ws)
            for path, data in ((other + "/approve", {}), (BASE + "/connect", {})):
                self.assertEqual(self.client.post(path, json=data).status_code, 409)
            for op, args in (("request", {"reason": "need it"}), ("drive", body), ("release", {})):
                res = self.client.post(LINE + "/" + op, headers=self.rival, json=args)
                self.assertEqual(res.status_code, 409)
                self.assertIn("worker", res.text)
            self.assertEqual(self.client.delete(other).status_code, 200)
            with ThreadPoolExecutor(1) as executor:
                future = executor.submit(self.client.post, LINE + "/drive", headers=self.agent, json=body)
                self.assertEqual(ws.receive_json()["status"], "driving")
                cmd = ws.receive_json()
                self.assertEqual(cmd["args"], {"key": "ctrl+tab"})
                ws.send_json({"type": "drive_cmd_ack", "session_id": sid, "cmd_id": cmd["cmd_id"],
                              "ok": True})
                self.assertTrue(future.result().json()["ok"])
                overlay = ws.receive_json()
                self.assertEqual((overlay["type"], overlay["action"], overlay["text"]),
                                 ("drive_overlay", "set", "Done"))
                self.assertEqual(ws.receive_json()["status"], "idle")
            self.assertTrue(self.client.post(LINE + "/release", headers=self.agent).json()["ok"])
            self.stop(ws)
            self.assertIsNone(self.client.get(BASE + "/status").json()["active"])
            decisions = self.db._exec("SELECT audience_attachment_id,body FROM messages "
                                      "WHERE audience_attachment_id IS NOT NULL ORDER BY id").fetchall()
            self.assertEqual([tuple(row) for row in decisions],
                             [("worker", "Desktop control approved."),
                              ("rival", "Desktop control declined.")])
            types = {call.args[0]["type"] for call in browser.send_json.await_args_list}
            self.assertTrue({"desktop_status", "desktop_approval"} <= types)

    def test_drive_options_reach_the_sub_goal(self):
        run = AsyncMock(return_value=Result(ok=True))
        with patch.object(self.hub.drive, "session", return_value=SimpleNamespace(run=run)):
            cases = (
                ({}, (6, False, False, True)),
                ({"max_turns": None}, (6, False, False, True)),
                ({"mid_batch_replan": False}, (6, False, False, False)),
                ({"read_only": True}, (6, True, True, True)),
                ({"read_only": True, "skip_step_eval": False}, (6, True, False, True)),
                ({"skip_step_eval": True, "max_turns": 12}, (12, False, True, True)),
            )
            for options, expected in cases:
                response = self.client.post(LINE + "/drive", headers=self.agent,
                                            json={"instruction": "open the table", **options})
                self.assertEqual(response.status_code, 200)
                goal = run.await_args.kwargs["goal"]
                self.assertEqual((goal.controls, goal.max_turns, goal.read_only,
                                  goal.skip_step_eval, goal.mid_batch_replan),
                                 (True, *expected))

        for bad_json, snippet in (
            ({"instruction": "step 1\nstep 2"}, "single-line step"),
            ({"instruction": "step 1\rstep 2"}, "single-line step"),
            ({"instruction": "x" * 281}, "280"),
            ({"instruction": "click save", "max_turns": 13}, "12"),
        ):
            res = self.client.post(LINE + "/drive", headers=self.agent, json=bad_json)
            self.assertEqual(res.status_code, 422, bad_json)
            self.assertIn(snippet, res.text)

    def test_takeover_prevents_machine_retry_and_preserves_human_context(self):
        seen = []

        async def plan(client, settings, prompt, jpeg):
            seen.append((json.loads(prompt)["human_input"], jpeg))
            yield 'done "Here"\n'

        body = {"instruction": "click", "timeout_s": 1}
        with self.helper() as (ws, _), patch("partyline.desktop_drive_loop.stream_plan", plan):
            self.client.post(self.ask(self.agent) + "/approve")
            sid = self.start(ws)
            ws.send_bytes(frame(sid))
            with ThreadPoolExecutor(1) as executor:
                future = executor.submit(self.client.post, LINE + "/drive", headers=self.agent, json=body)
                self.assertEqual(ws.receive_json()["status"], "driving")
                self.assertEqual(ws.receive_json()["verb"], "click")
                ws.send_json({"type": "drive_user_input", "session_id": sid, "kind": "key"})
                self.assertEqual(ws.receive_json()["status"], "paused")
                self.assertTrue(future.result().json()["paused_by_user"])
            self.assertEqual(self.client.post(LINE + "/drive", headers=self.agent, json=body).status_code,
                             409)
            ws.send_json({"type": "drive_user_input", "session_id": sid, "kind": "click", "x": 5, "y": 8})
            ws.send_json({"type": "ping"})
            self.assertEqual(ws.receive_json()["type"], "pong")
            self.assertTrue(self.client.post(BASE + "/utterance", json={"text": "describe it"}).json()["ok"])
            self.assertEqual(ws.receive_json()["status"], "thinking")
            overlay = ws.receive_json()
            self.assertEqual((overlay["type"], overlay["action"], overlay["text"]),
                             ("drive_overlay", "set", "Here"))
            self.assertEqual(ws.receive_json()["text"], "Here")
            points, jpeg = seen[0]
            self.assertEqual(jpeg, b"jpeg")
            self.assertEqual([p["kind"] for p in points], ["key", "click"])
            self.assertEqual(self.client.post(LINE + "/drive", headers=self.agent, json=body).status_code,
                             409)
            self.assertEqual(self.client.post(LINE + "/release", headers=self.agent).status_code, 409)
            self.client.post(BASE + "/disconnect")
            self.stop(ws)
            self.assertEqual(self.client.post(self.ask(self.agent) + "/approve").status_code, 200)
            self.assertNotEqual(self.start(ws), sid)

    def test_hud_audio_pause_and_escape(self):
        with self.helper() as (ws, _), patch("partyline.desktop_drive_loop.transcribe",
                                              return_value="click") as stt:
            ws.send_json({"type": "drive_connect"})
            sid = self.start(ws)
            for cancel in (False, True):
                ws.send_bytes(packet(2, b"" if cancel else b"noise!", session_id=sid, sample_rate=16000,
                                     channels=1, format="pcm16", final=False, cancel=cancel))
            self.assertEqual(ws.receive_json()["status"], "listening")
            self.assertEqual(ws.receive_json()["status"], "idle")
            stt.assert_not_awaited()
            for final in (False, True):
                ws.send_bytes(packet(2, b"12", session_id=sid, sample_rate=16000,
                                     channels=1, format="pcm16", final=final))
            for status in ("listening", "listening", "driving"):
                self.assertEqual(ws.receive_json()["status"], status)
            self.assertEqual(ws.receive_json()["verb"], "click")
            self.assertTrue(stt.await_args.args[-1].endswith(b"1212"))
            self.assertNotIn(b"noise!", stt.await_args.args[-1])
            self.assertEqual(stt.await_args.kwargs["mime"], "audio/wav")
            ws.send_json({"type": "drive_user_input", "session_id": sid, "kind": "key"})
            self.assertEqual(ws.receive_json()["status"], "paused")
            ws.send_json({"type": "drive_utterance", "session_id": sid, "text": "undo"})
            self.assertEqual(ws.receive_json()["status"], "driving")
            self.assertEqual(ws.receive_json()["verb"], "press")
            ws.send_json({"type": "drive_user_input", "session_id": sid, "kind": "escape_double"})
            self.stop(ws)
            self.assertIsNone(self.client.get(BASE + "/status").json()["active"])

    def test_replaced_grant_rejects_old_browser_utterances(self):
        with self.helper() as (ws, _), patch("partyline.desktop_drive_loop.transcribe") as stt:
            ws.send_json({"type": "drive_connect"})
            old = self.start(ws)
            self.client.post(BASE + "/disconnect")
            self.stop(ws)
            ws.send_json({"type": "drive_connect"})
            self.assertNotEqual(self.start(ws), old)
            path = BASE + "/utterance?session_id=" + old
            audio = self.client.post(path, content=b"old", headers={"Content-Type": "audio/ogg"})
            self.assertEqual(audio.status_code, 409)
            self.assertEqual(self.client.post(path, json={"text": "click"}).status_code, 409)
            stt.assert_not_awaited()
            self.assertIsNone(self.hub.drive.active.task)

    def test_direct_audio_and_abort_in_flight(self):
        with self.helper() as (ws, _), patch("partyline.desktop_drive_loop.transcribe",
                                              return_value="right click") as stt:
            ws.send_json({"type": "drive_connect"})
            sid = self.start(ws)
            with ThreadPoolExecutor(1) as executor:
                future = executor.submit(self.client.post, BASE + "/utterance?session_id=" + sid,
                                         content=b"audio",
                                         headers={"Content-Type": "audio/webm;codecs=opus"})
                self.assertEqual(ws.receive_json()["status"], "listening")
                self.assertEqual(ws.receive_json()["status"], "driving")
                cmd = ws.receive_json()
                self.assertEqual(cmd["args"], {"button": "right"})
                self.assertEqual(stt.await_args.args[-1], b"audio")
                self.assertEqual(stt.await_args.kwargs["mime"], "audio/webm;codecs=opus")
                self.assertEqual(self.client.post(BASE + "/utterance",
                                                  json={"text": "click"}).status_code, 409)
                ws.send_json({"type": "drive_cmd_ack", "session_id": "stale", "cmd_id": cmd["cmd_id"],
                              "ok": True})
                ws.send_json({"type": "drive_user_input", "session_id": sid, "kind": "escape_double"})
                self.stop(ws)
                self.assertEqual(future.result().json()["status"], "aborted")

    def test_grant_bound_to_attachment_activation(self):
        with self.helper() as (ws, _):
            req = self.ask(self.agent)
            self.db._exec("UPDATE attachments SET runtime_owner='new' WHERE id='worker'")
            self.assertEqual(self.client.post(req + "/approve").status_code, 409)
            req = self.ask(self.agent)
            self.assertEqual(self.client.post(req + "/approve").status_code, 200)
            self.start(ws)
            self.db._exec("UPDATE attachments SET status='exited' WHERE id='worker'")
            self.client.portal.call(self.runtime.broadcast_attachment, "line", "worker")
            self.stop(ws)
            self.assertIsNone(self.client.get(BASE + "/status").json()["active"])

    def test_disconnect_releases_grant_and_ignores_wrong_device(self):
        with self.helper() as (ws, _), self.helper() as (second, _):
            ws.send_json({"type": "drive_connect"})
            sid = self.start(ws)
            second.send_json({"type": "drive_connect"})
            self.assertEqual(second.receive_json()["status"], "disconnected")
            second.send_json({"type": "drive_disconnect", "session_id": sid})
            second.send_json({"type": "ping"})
            self.assertEqual(second.receive_json()["type"], "pong")
            self.assertEqual(self.client.get(BASE + "/status").json()["active"]["session_id"], sid)
        self.assertIsNone(self.client.get(BASE + "/status").json()["active"])

    def test_replacement_socket_needs_a_new_grant(self):
        with self.helper() as (ws, _):
            self.client.post(self.ask(self.agent) + "/approve")
            self.start(ws)
            with self.client.websocket_connect("/api/screen/helper", headers=self.helper_headers) as fresh:
                fresh.send_json({"type": "hello", "protocol": 1, "device_name": "desk", "os": "test",
                                 "helper_version": "1", "capabilities": ["drive"]})
                fresh.send_json({"type": "ping"})
                self.assertEqual(fresh.receive_json()["type"], "pong")
                self.stop(ws)
                response = self.client.post(LINE + "/drive", headers=self.agent, json={"instruction": "undo"})
                self.assertEqual(response.status_code, 403)

    def test_revoke_and_disconnect(self):
        with self.helper() as (ws, ident):
            ws.send_json({"type": "drive_connect"})
            sid = self.start(ws)
            ws.send_json({"type": "drive_disconnect", "session_id": sid})
            self.stop(ws)
            self.assertEqual(self.client.post(BASE + "/connect").status_code, 200)
            self.start(ws)
            self.client.delete("/api/screen/devices/" + ident)
            self.assertIsNone(self.client.get(BASE + "/status").json()["active"])


class Tools(unittest.TestCase):
    def test_desktop_tools(self):
        client = Mock(home="line")
        for name, args in (("request", {"reason": "why"}), ("drive", {"instruction": "undo"}),
                           ("release", {})):
            op = "desktop_" + name
            with self.assertRaises(ValueError):
                catalog.dispatch(client, op, args, {"actions": ["read"]})
            state = {"actions": ["write"]}
            self.assertIn(op, json.dumps(catalog.listed(state)))
            catalog.dispatch(client, "extras", {"op": op, "args": args}, state)
            sent = {"max_turns": 6, "include_final_elements": True, **args} if name == "drive" else args
            self.assertEqual(client.request.call_args.args, ("POST", LINE + "/" + name, sent))
            with self.assertRaises(ValueError):
                catalog.dispatch(client, op, {**args, "conv_id": "other"}, state)
