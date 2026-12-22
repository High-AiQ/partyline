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
                              "elements": [{"cx": 20, "cy": 30}], "elements_truncated": False})
                response = future.result(timeout=5)
            self.assertEqual(response.status_code, 200)
            body = response.json()
            self.assertEqual(body["elements"][0]["cx"], 20)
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
