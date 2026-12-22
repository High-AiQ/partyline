import asyncio
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from partyline import desktop_drive_agent_ops as ops
from partyline.desktop_drive_uia import cancel_uia, request_uia, resolve_uia
from tests.test_desktop_drive_agent_ops import AgentOpsCase, RouteTests, act_body


class UIATests(AgentOpsCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.session.device["capabilities"] = ["drive", "drive_uia"]

    async def test_look_and_crop(self):
        async def send(wire):
            self.assertEqual(wire["crop"], {"x": 50, "y": 25, "width": 40, "height": 30})
            resolve_uia(self.session, {"req_id": wire["req_id"], "ok": True,
                                       "window": {"title": "Example"},
                                       "elements": [{"cx": 20, "cy": 30}], "elements_truncated": False})
        with patch.object(self.session, "_send_raw", side_effect=send):
            out = await ops.look(self.session, None, ops.LookIn(crop=ops.CropBox(
                x=50, y=25, width=40, height=30)))
        self.assertEqual(out["elements"][0]["cx"], 20)
        self.assertIn("image_b64", out)
        self.assertEqual(out["window"]["title"], "Example")

    async def test_helper_truncated_flag_propagates(self):
        async def send(wire):
            resolve_uia(self.session, {"req_id": wire["req_id"], "ok": True,
                                       "elements": [{"cx": 1, "cy": 2}], "truncated": True})
        with patch.object(self.session, "_send_raw", side_effect=send):
            out = await request_uia(self.session, max_elements=1)
        self.assertIs(out["elements_truncated"], True)

    async def test_helper_truncated_flag_reaches_mcp_look_and_act(self):
        import json
        import threading

        from partyline.mcp.client import PartylineClient
        from partyline.mcp.desktop_format import reset_tracker
        from partyline.mcp.tools_desktop import call
        from tests.test_mcp import Connection, Response

        self.newer_frame()
        original = self.session._send_raw

        async def send(wire):
            if wire["type"] == "drive_uia_request":
                resolve_uia(self.session, {"req_id": wire["req_id"], "ok": True,
                                           "elements": [{"cx": 1, "cy": 2}], "truncated": True})
            else:
                await original(wire)
        with patch.object(self.session, "_send_raw", side_effect=send):
            looked = await ops.look(self.session, None, ops.LookIn(max_elements=1))
            acted = await ops.act(self.session, None, act_body(("wait", {"ms": 1})))
        for op, snapshot, args in (("desktop_look", looked, {}),
                                   ("desktop_act", acted, {"actions": [{"name": "wait"}]})):
            reset_tracker()
            self.assertIs(snapshot["elements_truncated"], True)
            client = PartylineClient.__new__(PartylineClient)
            client.connection = {"conversation_id": "home", "token": "test"}
            client._active_lock = threading.Lock()
            client._active_connections = set()
            client._interrupted = False
            snapshot = {k: v for k, v in snapshot.items() if k != "image_b64"}
            connection = Connection(Response(json.dumps(snapshot).encode()))
            with patch.object(client, "_origin", return_value=connection):
                result = call(client, op, args)
            self.assertIs(result["elements_truncated"], True)
            self.assertEqual(len(result["elements"]), 1)

    async def test_timeout_error_and_takeover(self):
        with patch.object(self.session, "_send_raw", AsyncMock()):
            self.assertIn("elements_error", await request_uia(self.session, timeout=0.001))
            task = asyncio.create_task(request_uia(self.session))
            await asyncio.sleep(0)
            self.session.owner = self.session.owner.model_copy()
            resolve_uia(self.session, {"req_id": next(iter(self.session._uia_pending)), "ok": True})
            with self.assertRaises(HTTPException) as caught:
                await task
            self.assertEqual(caught.exception.status_code, 409)
            task = asyncio.create_task(request_uia(self.session))
            await asyncio.sleep(0)
            cancel_uia(self.session)
            with self.assertRaises(HTTPException):
                await task

    async def test_compact_fits_controls_that_overflow_verbose_budget(self):
        verbose = [{"role": "Button", "name": f"Control {i}", "automation_id": f"view_{i}", "cx": i, "cy": 1,
                    "x": i, "y": 1, "w": 90, "h": 30, "enabled": True, "focused": False,
                    "selected": False, "password": False, "id": f"0.{i}"} for i in range(250)]

        original = self.session._send_raw

        async def send(wire):
            if wire["type"] == "drive_uia_request":
                resolve_uia(self.session, {"req_id": wire["req_id"], "ok": True, "elements": verbose})
            else:
                await original(wire)

        async def look(compact):
            return await ops.look(self.session, None, ops.LookIn(max_image_bytes=1_300_000, compact=compact))

        async def act(compact):
            return await ops.act(self.session, None, act_body(("wait", {"ms": 1}), max_image_bytes=1_300_000,
                                                              compact=compact))
        with patch.object(self.session, "_send_raw", side_effect=send):
            for run in (look, act):
                if run is act:
                    self.newer_frame()
                plain = await run(False)
                self.assertTrue(plain["elements_truncated"])
                self.assertLess(len(plain["elements"]), 250)
                self.assertIsInstance(plain["elements"][0], dict)
                if run is act:
                    self.newer_frame()
                compact = await run(True)
                self.assertEqual(len(compact["elements"]), 250)
                self.assertNotIn("elements_truncated", compact)
                self.assertEqual(compact["elements"][0], 'Button "Control 0" (0,1)')
                self.assertNotIn("conversation", compact)

    async def test_action_success(self):
        self.newer_frame()
        original = self.session._send_raw

        async def send(wire):
            if wire["type"] == "drive_uia_request":
                resolve_uia(self.session, {"req_id": wire["req_id"], "ok": True,
                                           "elements": [{"cx": 12, "cy": 34}]})
            else:
                await original(wire)
        with patch.object(self.session, "_send_raw", side_effect=send):
            out = await ops.act(self.session, None, act_body(("wait", {"ms": 1})))
        self.assertEqual((out["seq"], out["elements"][0]["cx"]), (2, 12))
        self.assertIn("image_b64", out)

    async def test_real_mcp_client_accepts_bounded_server_snapshots(self):
        import json
        import threading

        from partyline.desktop_drive_protocol import decode_binary
        from partyline.mcp.client import PartylineClient
        from partyline.mcp.desktop_format import reset_tracker
        from partyline.mcp.tools_desktop import call
        from tests.test_desktop_drive_engine import frame
        from tests.test_mcp import Connection, Response

        image = b"a" * 1_300_000
        self.session.latest = decode_binary(frame(self.session.id, 1))[0], image

        async def next_frame(turn):
            return decode_binary(frame(self.session.id, 2 if turn else 1))[0], image

        self.session.frame_for_turn = next_frame
        original = self.session._send_raw

        async def send(wire):
            if wire["type"] == "drive_uia_request":
                resolve_uia(self.session, {"req_id": wire["req_id"], "ok": True,
                            "elements": [{"cx": i, "cy": 1, "name": "x" * 2000} for i in range(250)]})
            else:
                await original(wire)

        with patch.object(self.session, "_send_raw", side_effect=send), patch.object(
                ops, "_persist", AsyncMock(return_value={"id": "m"})):
            for op in ("desktop_look", "desktop_act"):
                reset_tracker()
                if op == "desktop_look":
                    snapshot = await ops.look(self.session, "store", ops.LookIn(max_image_bytes=1_300_000))
                    args = {}
                else:
                    snapshot = await ops.act(self.session, "store", act_body(
                        ("wait", {"ms": 1}), max_image_bytes=1_300_000))
                    args = {"actions": [{"name": "wait"}], "include_image": True, "include_elements": True}
                raw = json.dumps(snapshot).encode()
                self.assertLess(len(raw), 2_097_152)
                client = PartylineClient.__new__(PartylineClient)
                client.connection = {"conversation_id": "home", "token": "test"}
                client._active_lock = threading.Lock()
                client._active_connections = set()
                client._interrupted = False
                connection = Connection(Response(raw))
                with patch.object(client, "_origin", return_value=connection):
                    result = call(client, op, args)
                self.assertTrue(result["elements"])
                self.assertTrue(result["elements_truncated"])
                self.assertEqual(result["file"]["id"], "m")
                self.assertEqual(len(result["_mcp_image"]["data"]), 1_733_336)

    async def test_action_and_failure(self):
        self.newer_frame()
        original = self.session._send_raw

        async def send(wire):
            if wire["type"] == "drive_uia_request":
                resolve_uia(self.session, {"req_id": wire["req_id"], "ok": False, "error": "unavailable"})
            else:
                await original(wire)
        with patch.object(self.session, "_send_raw", side_effect=send):
            out = await ops.act(self.session, None, act_body(("wait", {"ms": 1})))
        self.assertEqual(out["elements_error"], "unavailable")

    async def test_failed_batch_with_five_4096_char_type_steps_keeps_bounded_executed_over_mcp(self):
        import json
        import threading

        from partyline.mcp.client import PartylineClient
        from partyline.mcp.desktop_format import reset_tracker
        from partyline.mcp.tools_desktop import call
        from tests.test_mcp import Connection, Response

        reset_tracker()
        calls = 0

        async def fake_command(verb, args):
            nonlocal calls
            calls += 1
            if calls == 6:
                raise RuntimeError("step 6 failed")

        steps = [("type_text", {"text": f"p{i}-" + "z" * 4093}) for i in range(6)]
        with patch.object(self.session, "command", side_effect=fake_command):
            snapshot = await ops.act(
                self.session, None, act_body(*steps, max_image_bytes=1_300_000, compact=True))
        self.assertIs(snapshot["ok"], False)
        self.assertIs(snapshot["response_truncated"], True)
        self.assertEqual(len(snapshot["executed"]), 5)

        client = PartylineClient.__new__(PartylineClient)
        client.connection = {"conversation_id": "home", "token": "test"}
        client._active_lock = threading.Lock()
        client._active_connections = set()
        client._interrupted = False
        raw = json.dumps(snapshot).encode()
        self.assertLess(len(raw), 19_000)
        connection = Connection(Response(raw))
        with patch.object(client, "_origin", return_value=connection):
            result = call(client, "desktop_act", {"actions": [{"name": n, "args": a} for n, a in steps]})
        self.assertIs(result["ok"], False)
        self.assertIs(result["response_truncated"], True)
        self.assertEqual(len(result["executed"]), 5)
        for idx, entry in enumerate(result["executed"]):
            self.assertEqual(entry["verb"], "type")
            self.assertIs(entry["args_truncated"], True)
            self.assertTrue(entry["args"]["text"].startswith(f"p{idx}-"))
            self.assertLessEqual(len(entry["args"]["text"]), 60)


class UIARouteTests(RouteTests):
    def test_uia_over_rest(self):
        from concurrent.futures import ThreadPoolExecutor

        from tests.test_desktop_drive_agent_ops import LINE

        with self.helper() as (ws, _):
            sid = self.grant(ws)
            self.hub.drive.active.device["capabilities"].append("drive_uia")
            with ThreadPoolExecutor(1) as pool:
                future = pool.submit(self.client.post, LINE + "/look", headers=self.agent, json={
                    "crop": {"x": 50, "y": 25, "width": 40, "height": 30}, "max_elements": 4})
                request = ws.receive_json()
                self.assertEqual((request["type"], request["max_elements"]), ("drive_uia_request", 4))
                self.assertEqual(request["crop"]["width"], 40)
                ws.send_json({"type": "drive_uia_result", "session_id": sid, "req_id": request["req_id"],
                              "ok": True, "window": {"title": "Example"},
                              "elements": [{"role": "Button", "name": "OK", "cx": 20, "cy": 30}],
                              "elements_truncated": False})
                response = future.result(timeout=5)
            self.assertEqual(response.status_code, 200)
            body = response.json()
            self.assertEqual(body["elements"], [{"role": "Button", "name": "OK", "cx": 20, "cy": 30}])
            self.assertEqual(body["window"]["title"], "Example")
            self.assertIn("file", body)
            self.assertIn("image_b64", body)
            with ThreadPoolExecutor(1) as pool:
                future = pool.submit(self.client.post, LINE + "/look", headers=self.agent)
                request = ws.receive_json()
                ws.send_json({"type": "drive_uia_result", "session_id": sid, "req_id": request["req_id"],
                              "ok": False, "error": "unavailable"})
                body = future.result(timeout=5).json()
            self.assertEqual(body["elements_error"], "unavailable")
            self.assertIn("image_b64", body)

    def test_helper_truncated_flag_over_rest(self):
        from concurrent.futures import ThreadPoolExecutor

        from tests.test_desktop_drive_agent_ops import LINE

        with self.helper() as (ws, _):
            sid = self.grant(ws)
            self.hub.drive.active.device["capabilities"].append("drive_uia")
            with ThreadPoolExecutor(1) as pool:
                future = pool.submit(self.client.post, LINE + "/look", headers=self.agent,
                                     json={"max_elements": 1})
                request = ws.receive_json()
                ws.send_json({"type": "drive_uia_result", "session_id": sid, "req_id": request["req_id"],
                              "ok": True, "elements": [{"cx": 20, "cy": 30}], "truncated": True})
                body = future.result(timeout=5).json()
            self.assertIs(body["elements_truncated"], True)
            self.assertEqual(len(body["elements"]), 1)

    def test_stop_during_uia_does_not_store(self):
        from concurrent.futures import ThreadPoolExecutor

        from tests.test_desktop_drive_agent_ops import LINE

        with self.helper() as (ws, _):
            sid = self.grant(ws)
            self.hub.drive.active.device["capabilities"].append("drive_uia")
            with ThreadPoolExecutor(1) as pool:
                future = pool.submit(self.client.post, LINE + "/look", headers=self.agent)
                self.assertEqual(ws.receive_json()["type"], "drive_uia_request")
                ws.send_json({"type": "drive_disconnect", "session_id": sid})
                self.assertEqual(future.result(timeout=5).status_code, 409)
            self.assertEqual(self.db._exec("SELECT count(*) FROM images").fetchone()[0], 0)


    def test_takeover_during_uia_does_not_store(self):
        from concurrent.futures import ThreadPoolExecutor

        from tests.test_desktop_drive_agent_ops import LINE

        with self.helper() as (ws, _):
            sid = self.grant(ws)
            self.hub.drive.active.device["capabilities"].append("drive_uia")
            with ThreadPoolExecutor(1) as pool:
                future = pool.submit(self.client.post, LINE + "/look", headers=self.agent)
                request = ws.receive_json()
                ws.send_json({"type": "drive_user_input", "session_id": sid, "kind": "click", "x": 1, "y": 1})
                self.assertEqual(ws.receive_json()["status"], "paused")
                ws.send_json({"type": "drive_uia_result", "session_id": sid, "req_id": request["req_id"],
                              "ok": True, "elements": [{"cx": 12, "cy": 34}]})
                self.assertEqual(future.result(timeout=5).status_code, 409)
            self.assertEqual(self.db._exec("SELECT count(*) FROM images").fetchone()[0], 0)


class UIAMcpTests(__import__("unittest").TestCase):
    def test_options_controls_and_combined_size(self):
        import io
        import json

        from partyline.mcp.server import MCPServer
        from tests.test_mcp import FakeClient

        class Client(FakeClient):
            def request(self, method, path, payload=None, timeout=30):
                self.requests.append((method, path, payload, timeout))
                return {"file": {"id": "m"}, "image_b64": "A" * 1_733_336,
                        "elements": [{"cx": i, "cy": 1, "name": '"' * 2000} for i in range(250)]}

        client, output = Client(), io.StringIO()
        server = MCPServer(client, output)
        for op in ("desktop_look", "desktop_act"):
            args = {"include_elements": True, "max_elements": 250}
            if op == "desktop_act":
                args["actions"] = [{"name": "wait"}]
                args["include_image"] = True
            server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                "name": "extras", "arguments": {"op": op, "args": args}}})
            line = output.getvalue().splitlines()[-1]
            self.assertLess(len(line.encode()), 2_097_152)
            content = json.loads(line)["result"]["content"]
            body = json.loads(content[0]["text"])
            self.assertTrue(body["elements"])
            self.assertTrue(body["elements_truncated"])
            self.assertEqual(content[1]["type"], "image")
            self.assertEqual(body["file"]["id"], "m")
            self.assertEqual(client.requests[-1][2]["max_elements"], 250)
            self.assertTrue(client.requests[-1][2]["include_elements"])
