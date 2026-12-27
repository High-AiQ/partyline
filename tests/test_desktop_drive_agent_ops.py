import asyncio
import base64
import io
import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from PIL import Image

from partyline import desktop_drive_agent_ops as ops
from partyline.desktop_drive_events import Owner
from partyline.desktop_drive_protocol import UserInput, decode_binary
from partyline.mcp import server as server_module, tools_desktop
from partyline.mcp.server import MCPServer
from tests.test_desktop_drive_engine import EngineTestCase, frame, packet
from tests.test_desktop_drive_routes import LINE, DesktopFixture
from tests.test_mcp import FakeClient


def jpeg(color="red", size=(100, 50)):
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, format="JPEG")
    return out.getvalue()


def act_body(*steps, **kwargs):
    return ops.ActIn(actions=[ops.ActionStep(name=n, args=a) for n, a in steps], **kwargs)


class AgentOpsCase(EngineTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.session.latest = decode_binary(frame(self.session.id, 1))[0], jpeg()

    def commands(self):
        return [(m["verb"], m["args"]) for m in self.sent if m["type"] == "drive_cmd"]

    def newer_frame(self, seq=2):
        async def next_frame(turn):
            if turn:
                self.session.frame(decode_binary(frame(self.session.id, seq))[0], jpeg("blue"))
            return self.session.latest
        self.session.frame_for_turn = next_frame


class LookTests(AgentOpsCase):
    async def test_full_frame_is_read_only_and_inline(self):
        before = self.session.owner
        out = await ops.look(self.session, None, ops.LookIn())
        self.assertEqual((out["width"], out["height"], out["seq"], out["status"]), (100, 50, 1, "idle"))
        self.assertEqual(base64.b64decode(out["image_b64"]), self.session.latest[1])
        self.assertEqual((out["held"], out["user_clicks"], out["conversation"]), ([], [], []))
        self.assertNotIn("file", out)
        self.assertNotIn("crop_region", out)
        self.assertIs(self.session.owner, before)
        self.assertEqual(self.sent, [])
        self.assertNotIn("image_b64", await ops.look(self.session, None, ops.LookIn(include_image=False)))

    async def test_crop_returns_region_and_invalid_crop_is_422(self):
        box = ops.CropBox(x=50, y=25, width=40, height=30)
        out = await ops.look(self.session, None, ops.LookIn(crop=box))
        self.assertIn("crop_region", out)
        self.assertNotEqual(base64.b64decode(out["image_b64"]), self.session.latest[1])
        self.session.frame(decode_binary(frame(self.session.id, 3))[0], b"not an image")
        with self.assertRaises(HTTPException) as caught:
            await ops.look(self.session, None, ops.LookIn(crop=ops.CropBox(x=1, y=1, width=40, height=30)))
        self.assertEqual(caught.exception.status_code, 422)

    async def test_missing_frame_is_504(self):
        self.session.frame_for_turn = AsyncMock(side_effect=TimeoutError)
        for call in (ops.look(self.session, None, ops.LookIn()), ops.act(self.session, None, act_body(
                ("wait", {"ms": 1})))):
            with self.assertRaises(HTTPException) as caught:
                await call
            self.assertEqual(caught.exception.status_code, 504)

    async def test_frame_is_stored_privately_and_capped(self):
        self.session.owner = self.session.owner.model_copy(update={"conv_id": "line"})
        ref = SimpleNamespace(model_dump=lambda mode: {"id": "m1", "mime": "image/jpeg"})
        with patch.object(ops, "store_frame", AsyncMock(return_value=ref)) as store:
            out = await ops.look(self.session, "store", ops.LookIn(include_image=False))
            store.assert_awaited_once_with("store", "line", self.session.latest[1], "image/jpeg",
                                           name="desktop-frame", title="Desktop frame")
            self.assertEqual(out["file"], {"id": "m1", "mime": "image/jpeg"})
            self.assertNotIn("image_b64", out)
            self.session.__dict__["agent_media_bytes"] = ops.SESSION_MEDIA_BYTES - 1
            with self.assertRaises(HTTPException) as caught:
                await ops.look(self.session, "store", ops.LookIn())
            self.assertEqual(caught.exception.status_code, 409)
            self.assertEqual(store.await_count, 1)
            # No line to own the frame: nothing is stored.
            self.session.owner = self.session.owner.model_copy(update={"conv_id": None})
            self.assertNotIn("file", await ops.look(self.session, "store", ops.LookIn()))

    async def test_overlapping_looks_cannot_overshoot_the_cap(self):
        self.session.owner = self.session.owner.model_copy(update={"conv_id": "line"})
        size = len(self.session.latest[1])
        self.session.__dict__["agent_media_bytes"] = ops.SESSION_MEDIA_BYTES - size
        gate = asyncio.Event()
        ref = SimpleNamespace(model_dump=lambda mode: {"id": "m"})

        async def slow_store(*args, **kwargs):
            await gate.wait()
            return ref

        with patch.object(ops, "store_frame", slow_store):
            first = asyncio.create_task(ops.look(self.session, "store", ops.LookIn(include_image=False)))
            await asyncio.sleep(0)
            with self.assertRaises(HTTPException) as caught:
                await ops.look(self.session, "store", ops.LookIn(include_image=False))
            self.assertEqual(caught.exception.status_code, 409)
            gate.set()
            self.assertEqual((await first)["file"], {"id": "m"})
        failing = AsyncMock(side_effect=ops.MediaError(415, "bad"))
        self.session.__dict__["agent_media_bytes"] = 0
        with patch.object(ops, "store_frame", failing), self.assertRaises(HTTPException):
            await ops.look(self.session, "store", ops.LookIn())
        self.assertEqual(self.session.__dict__["agent_media_bytes"], 0)  # a rejected frame is not counted

    async def test_oversized_jpeg_is_not_inlined(self):
        out = await ops.look(self.session, None, ops.LookIn(max_image_bytes=10))
        self.assertNotIn("image_b64", out)
        self.assertIn("image_omitted", out)
        # Without a caller budget (REST) the image is always inlined.
        self.session.latest = self.session.latest[0], jpeg(size=(1600, 900)) + b"\0" * 2_000_000
        self.assertIn("image_b64", await ops.look(self.session, None, ops.LookIn()))


class ActTests(AgentOpsCase):
    async def test_batch_executes_in_order_and_looks_after(self):
        self.newer_frame()
        out = await ops.act(self.session, None, act_body(
            ("click", {"x": 10, "y": 20}), ("type", {"text": "hi"}), ("overlay", {"text": "Working"}),
            ("say", {"text": "Done here"}), ("clear_overlay", {}), ("wait", {"ms": 1})))
        self.assertTrue(out["ok"])
        self.assertEqual(out["status"], "done")
        self.assertEqual([e["verb"] for e in out["executed"]],
                         ["click", "type", "overlay", "say", "clear", "wait"])
        self.assertEqual([v for v, _ in self.commands()], ["click", "type", "wait"])
        self.assertEqual(self.commands()[0][1], {"x": 10, "y": 20, "button": "left"})
        self.assertTrue(out["screen_changed"])
        self.assertEqual((out["seq"], out["width"]), (2, 100))
        self.assertTrue(out["image_b64"])
        self.assertEqual(out["paused_by_user"], False)
        self.assertEqual(self.session.status, "idle")
        self.assertEqual(self.sent[-1]["status"], "idle")
        self.assertEqual([m.text for m in self.session.recent_messages()], ["Done here"])
        self.assertFalse(self.session.busy)
        self.hub.drop.assert_not_called()

    async def test_unchanged_screen_and_no_look(self):
        async def same(turn):
            return self.session.latest
        self.session.frame_for_turn = same
        out = await ops.act(self.session, None, act_body(("move", {"x": 1, "y": 1}), include_image=False))
        self.assertFalse(out["screen_changed"])
        self.assertNotIn("image_b64", out)
        out = await ops.act(self.session, None, act_body(("press_key", {"key": "enter"}), look_after=False))
        self.assertTrue(out["ok"])
        self.assertNotIn("seq", out)

    async def test_whole_batch_is_validated_before_anything_is_sent(self):
        bad = [("done", {"text": "x"}), ("ask", {"text": "q"}), ("zoom", {"x": 1, "y": 1}),
               ("note", {"text": "n"}), ("realtime_mode", {"enabled": True}),
               ("exit_realtime_mode", {}), ("nonsense", {}), ("click", {"x": "a", "y": 1}),
               ("click", {"x": 1}), ("type_text", {"text": 5}), ("press_key", {"key": "not a key!!"}),
               ("overlay", {}), ("wait", {"ms": 9999})]
        for name, args in bad:
            with self.assertRaises(HTTPException, msg=name) as caught:
                await ops.act(self.session, None, act_body(("click", {"x": 1, "y": 1}), (name, args)))
            self.assertEqual(caught.exception.status_code, 422, name)
            self.assertIn("actions[1]", caught.exception.detail)
        self.assertEqual(self.sent, [])
        self.assertFalse(self.session.busy)
        with self.assertRaises(ValueError):
            ops.ActIn(actions=[])
        with self.assertRaises(ValueError):
            act_body(*[("wait", {"ms": 1})] * 13)

    async def test_overlay_updates_validate_against_the_batch(self):
        out = await ops.act(self.session, None, act_body(
            ("overlay", {"text": "Hello"}), ("overlay", {"color": "red"}), ("clear", {}),
            look_after=False))
        self.assertTrue(out["ok"])
        with self.assertRaises(HTTPException):
            await ops.act(self.session, None, act_body(("overlay", {"color": "red"})))

    async def test_busy_stopped_and_audio_are_409(self):
        for field, value in (("stopped", True), ("audio_meta", object())):
            setattr(self.session, field, value)
            with self.assertRaises(HTTPException) as caught:
                await ops.act(self.session, None, act_body(("wait", {"ms": 1})))
            self.assertEqual(caught.exception.status_code, 409)
            setattr(self.session, field, False if field == "stopped" else None)
        self.ack = None
        run = asyncio.create_task(ops.act(self.session, None, act_body(("click", {"x": 1, "y": 1}))))
        await asyncio.wait_for(self.command.wait(), 1)
        with self.assertRaises(HTTPException) as caught:
            await ops.act(self.session, None, act_body(("wait", {"ms": 1})))
        self.assertEqual(caught.exception.status_code, 409)
        with self.assertRaises(HTTPException):
            await self.session.run(text="undo")
        self.session.ack(SimpleNamespace(cmd_id=self.sent[-1]["cmd_id"], ok=True))
        self.assertTrue((await asyncio.wait_for(run, 1))["ok"])

    async def test_held_keys_are_released_so_the_session_survives(self):
        out = await ops.act(self.session, None, act_body(
            ("hold_key", {"key": "shift"}), ("press_key", {"key": "a"}), look_after=False))
        self.assertTrue(out["ok"])
        self.assertEqual(out["held"], [])
        self.assertEqual([v for v, _ in self.commands()], ["hold", "press", "release"])
        self.assertEqual(self.session.held, set())
        self.hub.drop.assert_not_called()

    async def test_user_takeover_pauses_and_releases(self):
        self.ack = None
        run = asyncio.create_task(ops.act(self.session, None, act_body(
            ("hold_key", {"key": "ctrl"}), ("click", {"x": 5, "y": 5}), ("press_key", {"key": "a"}))))
        await asyncio.wait_for(self.command.wait(), 1)
        first = self.sent[-1]
        await self.session.user_input(UserInput(kind="key", session_id=self.session.id))
        self.session.ack(SimpleNamespace(cmd_id=first["cmd_id"], ok=True))
        out = await asyncio.wait_for(run, 1)
        self.assertFalse(out["ok"])
        self.assertTrue(out["paused_by_user"])
        self.assertEqual(out["status"], "paused")
        self.assertEqual(out["held"], [])
        self.assertEqual(out["executed"], [])  # interrupted before the first ACK
        self.assertTrue(out["user_clicks"])
        self.assertNotIn("image_b64", out)
        self.assertEqual(self.session.held, set())
        self.assertEqual([v for v, _ in self.commands()], ["hold", "release"])
        self.hub.drop.assert_not_called()

    async def test_client_disconnect_aborts_the_batch(self):
        self.ack = None
        disconnect = asyncio.Event()

        async def receive():
            await disconnect.wait()
            return {"type": "http.disconnect"}

        run = asyncio.create_task(ops.act(self.session, None, act_body(
            ("hold_key", {"key": "alt"}), ("click", {"x": 5, "y": 5})), receive))
        await asyncio.wait_for(self.command.wait(), 1)
        disconnect.set()
        self.session.ack(SimpleNamespace(cmd_id=self.sent[-1]["cmd_id"], ok=True))
        out = await asyncio.wait_for(run, 1)
        self.assertEqual((out["ok"], out["status"]), (False, "aborted"))
        self.assertEqual(self.session.held, set())
        self.assertFalse(self.session.busy)
        self.assertEqual(self.session.status, "idle")
        self.assertEqual(self.sent[-1]["text"], "Request cancelled")
        self.assertNotIn("click", [v for v, _ in self.commands()])

    async def test_takeover_while_waiting_for_a_frame_is_409_and_sends_nothing(self):
        owned = Owner(owner_label="worker", device_id="d", user_id=1, conv_id="line", attachment_id="att")
        self.session.owner, self.session.latest = owned, None
        with patch.object(Owner, "valid", return_value=True):
            for call in (ops.act(self.session, None, act_body(("click", {"x": 1, "y": 1}))),
                         ops.look(self.session, None, ops.LookIn())):
                self.session.owner, self.session.latest = owned, None
                self.session.changed.clear()
                run = asyncio.create_task(call)
                await asyncio.sleep(0)
                await self.session.user_input(UserInput(kind="key", session_id=self.session.id))
                self.session.frame(decode_binary(frame(self.session.id, 1))[0], jpeg())
                with self.assertRaises(HTTPException) as caught:
                    await asyncio.wait_for(run, 1)
                self.assertEqual(caught.exception.status_code, 409)
                self.assertEqual(self.session.owner.owner_label, "Human")
                self.assertFalse(self.session.busy)
        self.assertEqual(self.commands(), [])

    async def test_hud_failure_never_reports_ok(self):
        real = self.session.hud

        async def failing(status, *args, **kwargs):
            if status == "idle":
                raise OSError("socket gone")
            return await real(status, *args, **kwargs)

        self.session.hud = failing
        out = await ops.act(self.session, None, act_body(("wait", {"ms": 1}), look_after=False))
        self.assertEqual((out["ok"], out["status"]), (False, "error"))
        self.assertEqual([e["verb"] for e in out["executed"]], ["wait"])

    async def test_helper_rejection_and_timeout_report_cleanly(self):
        self.ack = False
        out = await ops.act(self.session, None, act_body(("click", {"x": 1, "y": 1}), look_after=False))
        self.assertEqual((out["ok"], out["status"]), (False, "error"))
        self.assertEqual(out["executed"], [])
        self.ack = None
        out = await ops.act(self.session, None, act_body(
            ("click", {"x": 1, "y": 1}), timeout_s=0.01, look_after=False))
        self.assertEqual((out["ok"], out["status"]), (False, "timeout"))
        self.assertFalse(self.session.busy)
        self.assertEqual(self.session.status, "idle")

    async def test_grant_ending_during_the_follow_up_frame_keeps_the_result(self):
        self.session.owner = self.session.owner.model_copy(update={"conv_id": "line"})

        async def ending(turn):
            self.session.stopped = bool(turn)
            return self.session.latest
        self.session.frame_for_turn = ending
        with patch.object(ops, "store_frame", AsyncMock()) as store:
            out = await ops.act(self.session, "store", act_body(("wait", {"ms": 1})))
        store.assert_not_awaited()
        self.assertEqual(len(out["executed"]), 1)
        self.assertIn("look_error", out)
        self.assertNotIn("image_b64", out)
        self.assertNotIn("file", out)

    async def test_unconvertible_numbers_and_say_overlays_prevalidate(self):
        with self.assertRaises(HTTPException) as caught:
            await ops.act(self.session, None, act_body(
                ("click", {"x": 1, "y": 1}), ("wait", {"ms": 10 ** 400})))
        self.assertEqual(caught.exception.status_code, 422)
        self.assertIn("actions[1]", caught.exception.detail)
        self.assertEqual(self.sent, [])
        # say shows an overlay, which a following colour-only overlay then updates.
        out = await ops.act(self.session, None, act_body(
            ("say", {"text": "Hi"}), ("overlay", {"color": "red"}), look_after=False))
        self.assertTrue(out["ok"])
        self.assertEqual(self.session.active_overlay["text"], "Hi")
        self.assertEqual(self.session.active_overlay["color"], "red")

    async def test_look_failure_after_actions_is_reported_not_raised(self):
        self.session.owner = self.session.owner.model_copy(update={"conv_id": "line"})
        self.session.__dict__["agent_media_bytes"] = ops.SESSION_MEDIA_BYTES
        out = await ops.act(self.session, "store", act_body(("wait", {"ms": 1})))
        self.assertTrue(out["ok"])
        self.assertEqual(len(out["executed"]), 1)
        self.assertIn("cap", out["look_error"])

    async def test_successful_act_clears_stale_amber_overlay_only(self):
        await self.session.set_overlay(text="Old error", color="amber")
        out = await ops.act(self.session, None, act_body(("wait", {"ms": 1}), look_after=False))
        self.assertTrue(out["ok"])
        self.assertIsNone(self.session.active_overlay)

        # An explicit amber overlay set by the batch itself is preserved.
        out = await ops.act(self.session, None, act_body(
            ("overlay", {"text": "Heads up", "color": "amber"}), look_after=False))
        self.assertTrue(out["ok"])
        self.assertEqual(self.session.active_overlay["color"], "amber")
        self.assertEqual(self.session.active_overlay["text"], "Heads up")


class McpTests(unittest.TestCase):
    def test_image_moves_out_of_json_into_an_image_block(self):
        class Client(FakeClient):
            def request(self, method, path, payload=None, timeout=30):
                self.requests.append((method, path, payload, timeout))
                return {"width": 1, "image_b64": "QUJD", "file": {"id": "m"}}

        client, output = Client(), io.StringIO()
        server = MCPServer(client, output)
        recorded = []
        real_record = server_module.record
        patcher = patch.object(server_module, "record", lambda *a: recorded.append(a) or real_record(*a))
        patcher.start()
        self.addCleanup(patcher.stop)
        value = tools_desktop.call(client, "desktop_look", {})
        self.assertEqual(value["_mcp_image"], {"data": "QUJD", "mimeType": "image/jpeg"})
        self.assertNotIn("image_b64", value)
        self.assertEqual(client.requests[-1][:2], ("POST", "/api/conversations/home/desktop/look"))
        self.assertEqual(tools_desktop.call(client, "desktop_act", {"actions": [], "timeout_s": 100})
                         ["_mcp_image"]["data"], "QUJD")
        self.assertEqual(client.requests[-1][3], 115)
        for op, args in (("desktop_look", {}), ("desktop_act", {"actions": [{"name": "wait"}]})):
            server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": "extras", "arguments": {"op": op, "args": args}}})
            content = json.loads(output.getvalue().splitlines()[-1])["result"]["content"]
            self.assertEqual([c["type"] for c in content], ["text", "image"])
            self.assertEqual((content[1]["data"], content[1]["mimeType"]), ("QUJD", "image/jpeg"))
            self.assertEqual(json.loads(content[0]["text"]), {"width": 1, "file": {"id": "m"}})
            self.assertNotIn("QUJD", content[0]["text"])
            self.assertNotIn("QUJD", json.dumps(recorded[-1][3]))
            self.assertNotIn("QUJD", recorded[-1][2])
        self.assertEqual(len(recorded), 2)

    def test_responses_without_an_image_stay_text_only(self):
        self.assertEqual(tools_desktop.with_image({"image_b64": "", "x": 1}), {"x": 1})
        self.assertEqual(tools_desktop.with_image({"x": 1}), {"x": 1})
        self.assertEqual(tools_desktop.with_image([1]), [1])

    def test_tools_are_listed(self):
        names = {tool["name"] for tool in tools_desktop.tool_list()}
        self.assertTrue({"desktop_look", "desktop_act"} <= names)
        self.assertEqual(set(tools_desktop.OPERATIONS), names)


class RouteTests(DesktopFixture):
    def grant(self, ws):
        request = self.client.post(LINE + "/request", headers=self.agent, json={"reason": "Look around"})
        self.assertEqual(self.client.post(
            f"/api/desktop/requests/{request.json()['req_id']}/approve").status_code, 200)
        start = ws.receive_json()
        self.assertEqual(ws.receive_json()["status"], "idle")
        ws.send_bytes(packet(1, jpeg(), session_id=start["session_id"], seq=1, width=100, height=50,
                             monitor_left=0, monitor_top=0, monitor_width=100, monitor_height=50, ts=1.5))
        ws.send_json({"type": "ping"})
        self.assertEqual(ws.receive_json()["type"], "pong")
        return start["session_id"]

    def test_look_and_act_over_http(self):
        with self.helper() as (ws, _):
            sid = self.grant(ws)
            for path in ("/look", "/act"):
                payload = {"actions": [{"name": "wait", "args": {"ms": 1}}]}
                self.assertEqual(self.client.post(LINE + path, json=payload).status_code, 403)
                self.assertEqual(self.client.post(
                    LINE + path, headers=self.rival, json=payload).status_code, 409)
            look = self.client.post(LINE + "/look", headers=self.agent)
            self.assertEqual(look.status_code, 200, look.text)
            body = look.json()
            self.assertEqual((body["session_id"], body["seq"], body["width"]), (sid, 1, 100))
            self.assertTrue(base64.b64decode(body["image_b64"]))
            owner = self.db._exec("SELECT conv_id FROM images WHERE id=?", (body["file"]["id"],)).fetchone()
            self.assertEqual(owner["conv_id"], "line")  # private to the agent's own line
            self.assertIsNotNone(self.media.file_for(body["file"]["id"], "original"))
            cropped = self.client.post(LINE + "/look", headers=self.agent, json={
                "crop": {"x": 50, "y": 25, "width": 40, "height": 30}, "include_image": False})
            self.assertIn("crop_region", cropped.json())
            self.assertNotIn("image_b64", cropped.json())
            self.assertEqual(self.client.post(LINE + "/look", headers=self.agent, json={
                "crop": {"x": 1, "y": 1, "width": 0, "height": 5}}).status_code, 422)
            rejected = self.client.post(LINE + "/act", headers=self.agent, json={"actions": [
                {"name": "click", "args": {"x": 1, "y": 1}}, {"name": "done", "args": {"text": "x"}}]})
            self.assertEqual(rejected.status_code, 422)
            ws.send_json({"type": "ping"})
            self.assertEqual(ws.receive_json()["type"], "pong")  # nothing reached the helper
            with ThreadPoolExecutor(1) as executor:
                future = executor.submit(self.client.post, LINE + "/act", headers=self.agent, json={
                    "actions": [{"name": "hold_key", "args": {"key": "shift"}},
                                {"name": "click", "args": {"x": 10, "y": 10}}]})
                seen = []
                while len(seen) < 3:
                    message = ws.receive_json()
                    if message["type"] == "drive_cmd":
                        seen.append(message["verb"])
                        ws.send_json({"type": "drive_cmd_ack", "session_id": sid,
                                      "cmd_id": message["cmd_id"], "ok": True})
                self.assertEqual(seen, ["hold", "click", "release"])
                ws.send_bytes(packet(1, jpeg("blue"), session_id=sid, seq=2, width=100, height=50,
                                     monitor_left=0, monitor_top=0, monitor_width=100, monitor_height=50,
                                     ts=2.5))
                result = future.result()
            self.assertEqual(result.status_code, 200, result.text)
            done = result.json()
            self.assertTrue(done["ok"])
            self.assertEqual((done["held"], done["status"]), ([], "done"))
            self.assertEqual([e["verb"] for e in done["executed"]], ["hold", "click"])
            self.assertTrue(done["image_b64"])
            self.assertIn("file", done)
            self.assertEqual(self.client.get("/api/desktop/status").json()["active"]["status"], "idle")


if __name__ == "__main__":
    unittest.main()
