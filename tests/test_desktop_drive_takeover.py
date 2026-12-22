import asyncio
import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException

from partyline import desktop_drive_agent_ops as ops
from partyline.desktop_drive_events import Owner
from partyline.desktop_drive_protocol import UserInput, decode_binary
from partyline.desktop_drive_session import DriveSession
from partyline.desktop_drive_takeover import in_flight
from tests.test_desktop_drive_agent_ops import act_body, jpeg
from tests.test_desktop_drive_engine import EngineTestCase, frame, packet
from tests.test_desktop_drive_routes import BASE, LINE, DesktopFixture

AGENT = Owner(owner_label="worker", device_id="d", user_id=1, conv_id="line", attachment_id="att")


def key(session, kind="key"):
    return UserInput(kind=kind, session_id=session.id, x=3, y=4)


class AgentOwnedCase(EngineTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        patcher = patch.object(Owner, "valid", return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.session.owner = AGENT
        self.session.latest = decode_binary(frame(self.session.id, 1))[0], jpeg()

    def ack_last_command(self):
        command = [m for m in self.sent if m["type"] == "drive_cmd"][-1]
        self.session.ack(SimpleNamespace(cmd_id=command["cmd_id"], ok=True))

    def assert_taken_over(self):
        self.assertEqual(self.session.owner.owner_label, "Human")
        self.assertIsNone(self.session.owner.attachment_id)
        self.assertIs(self.session.previous_owner, AGENT)
        self.assertEqual(self.session.view()["paused_owner_label"], "worker")
        self.assertEqual(self.session.status, "paused")


class IdleGrantTests(AgentOwnedCase):
    async def test_physical_input_keeps_an_idle_grant_and_leaves_breadcrumbs(self):
        for kind in ("click", "key", "move"):
            await self.session.user_input(key(self.session, kind))
        self.assertIs(self.session.owner, AGENT)
        self.assertIsNone(self.session.previous_owner)
        self.assertEqual(self.session.status, "idle")
        self.assertIsNone(self.session.view()["paused_owner_label"])
        self.assertEqual(self.sent, [])
        look = await ops.look(self.session, None, ops.LookIn(include_image=False))
        self.assertEqual([p["kind"] for p in look["user_clicks"]], ["click", "key", "move"])
        out = await ops.act(self.session, None, act_body(("click", {"x": 5, "y": 5}), look_after=False))
        self.assertTrue(out["ok"])
        self.assertEqual(out["user_clicks"][0]["kind"], "click")
        self.assertIs(self.session.owner, AGENT)

    async def test_input_from_a_person_without_a_grant_changes_nothing(self):
        self.session.owner = Owner(owner_label="Human", device_id="d", user_id=1)
        await self.session.user_input(key(self.session))
        self.assertIsNone(self.session.previous_owner)
        self.assertEqual(self.session.status, "idle")
        self.assertEqual(self.session.owner.owner_label, "Human")

    async def test_in_flight_counter_unwinds_on_errors(self):
        self.session.frame_for_turn = self.failing_frame
        for call in (ops.look(self.session, None, ops.LookIn()),
                     ops.act(self.session, None, act_body(("wait", {"ms": 1})))):
            with self.assertRaises(HTTPException):
                await call
            self.assertEqual(self.session.in_flight, 0)
        with self.assertRaises(RuntimeError), in_flight(self.session):
            self.assertEqual(self.session.in_flight, 1)
            raise RuntimeError
        self.assertEqual(self.session.in_flight, 0)

    @staticmethod
    async def failing_frame(turn):
        raise TimeoutError


class ActiveTakeoverTests(AgentOwnedCase):
    async def test_act_waiting_for_its_frame_is_taken_over(self):
        for call in (ops.act, ops.look):
            self.session.owner, self.session.previous_owner = AGENT, None
            self.session.latest, self.session.status = None, "idle"
            self.session.changed.clear()
            body = act_body(("click", {"x": 1, "y": 1})) if call is ops.act else ops.LookIn()
            run = asyncio.create_task(call(self.session, None, body))
            await asyncio.sleep(0)
            self.assertEqual(self.session.in_flight, 1)
            await self.session.user_input(key(self.session))
            self.session.frame(decode_binary(frame(self.session.id, 1))[0], jpeg())
            with self.assertRaises(HTTPException) as caught:
                await asyncio.wait_for(run, 1)
            self.assertEqual(caught.exception.status_code, 409)
            self.assert_taken_over()
            self.assertEqual(self.session.in_flight, 0)
        self.assertEqual([m for m in self.sent if m["type"] == "drive_cmd"], [])

    async def test_look_waiting_for_the_uia_tree_is_taken_over(self):
        gate = asyncio.Event()

        async def slow_uia(session, **kwargs):
            await gate.wait()
            return {"elements": []}

        self.session.device["capabilities"] = ["drive_uia"]
        with (patch.object(ops, "uia_supported", return_value=True),
              patch.object(ops, "request_uia", slow_uia)):
            run = asyncio.create_task(ops.look(self.session, None, ops.LookIn()))
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            await self.session.user_input(key(self.session, "click"))
            gate.set()
            await asyncio.wait_for(run, 1)
        self.assert_taken_over()

    async def test_act_running_commands_is_interrupted_and_taken_over(self):
        self.ack = None
        run = asyncio.create_task(ops.act(self.session, None, act_body(
            ("click", {"x": 5, "y": 5}), ("press_key", {"key": "a"}))))
        await asyncio.wait_for(self.command.wait(), 1)
        self.assertTrue(self.session.busy)
        await self.session.user_input(key(self.session, "click"))
        self.ack_last_command()
        out = await asyncio.wait_for(run, 1)
        self.assertTrue(out["paused_by_user"])
        self.assertEqual(out["status"], "paused")
        self.assert_taken_over()
        self.assertEqual(self.session.in_flight, 0)

    async def test_drive_directive_is_interrupted_and_taken_over(self):
        async def plan(client, settings, prompt, jpeg):
            yield "click 5 6\n"

        self.ack = None
        with patch("partyline.desktop_drive_loop.stream_plan", plan):
            run = asyncio.create_task(self.session.run(text="select a row"))
            await asyncio.wait_for(self.command.wait(), 1)
            await self.session.user_input(key(self.session))
            self.ack_last_command()
            result = await asyncio.wait_for(run, 1)
        self.assertTrue(result.paused_by_user)
        self.assertEqual(self.session.in_flight, 0)
        self.assert_taken_over()

    async def test_held_keys_make_an_idle_grant_active(self):
        self.session.held.add("shift")
        await self.session.user_input(key(self.session, "click"))
        self.assert_taken_over()

    async def test_second_takeover_keeps_the_remembered_agent(self):
        self.session.held.add("shift")
        await self.session.user_input(key(self.session))
        await self.session.user_input(key(self.session, "click"))
        self.assertIs(self.session.previous_owner, AGENT)

    async def test_label_hidden_when_the_agent_detached_or_regained_control(self):
        self.session.held.add("shift")
        await self.session.user_input(key(self.session))
        with patch.object(Owner, "valid", return_value=False):
            self.assertIsNone(self.session.view()["paused_owner_label"])
        self.session.owner = AGENT
        self.assertIsNone(self.session.view()["paused_owner_label"])


class TakeoverRoutes(DesktopFixture):
    def grant(self, ws):
        request = self.client.post(LINE + "/request", headers=self.agent, json={"reason": "Look around"})
        self.assertEqual(self.client.post(
            f"{BASE}/requests/{request.json()['req_id']}/approve").status_code, 200)
        start = ws.receive_json()
        self.assertEqual(ws.receive_json()["status"], "idle")
        self.send_frame(ws, start["session_id"], 1)
        return start["session_id"]

    def send_frame(self, ws, sid, seq):
        ws.send_bytes(packet(1, jpeg(), session_id=sid, seq=seq, width=100, height=50, monitor_left=0,
                             monitor_top=0, monitor_width=100, monitor_height=50, ts=1.5 + seq))
        self.sync(ws)

    def sync(self, ws):
        ws.send_json({"type": "ping"})
        self.assertEqual(ws.receive_json()["type"], "pong")

    def active(self):
        return self.client.get(BASE + "/status").json()["active"]

    def take_over(self, ws, sid):
        """A person clicks while the agent's look waits for the UIA tree."""
        self.hub.drive.active.device["capabilities"].append("drive_uia")
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.client.post, LINE + "/look", headers=self.agent)
            request = ws.receive_json()
            self.assertEqual(request["type"], "drive_uia_request")
            ws.send_json({"type": "drive_user_input", "session_id": sid, "kind": "click", "x": 1, "y": 1})
            self.assertEqual(ws.receive_json()["status"], "paused")
            ws.send_json({"type": "drive_uia_result", "session_id": sid, "req_id": request["req_id"],
                          "ok": True, "elements": []})
            self.assertEqual(future.result(timeout=5).status_code, 409)

    def agent_look(self):
        return self.client.post(LINE + "/look", headers=self.agent, json={"include_elements": False})

    def messages_for(self, attachment):
        rows = self.db._exec("SELECT body FROM messages WHERE audience_attachment_id=? ORDER BY id",
                             (attachment,)).fetchall()
        return [row["body"] for row in rows]

    def test_idle_grant_survives_input_then_look_and_act_still_work(self):
        with self.helper() as (ws, _):
            sid = self.grant(ws)
            for kind in ("key", "click"):
                ws.send_json({"type": "drive_user_input", "session_id": sid, "kind": kind, "x": 2, "y": 3})
            self.sync(ws)
            state = self.active()
            self.assertEqual((state["owner_label"], state["status"]), ("worker", "idle"))
            self.assertIsNone(state["paused_owner_label"])
            look = self.agent_look()
            self.assertEqual(look.status_code, 200, look.text)
            self.assertEqual([p["kind"] for p in look.json()["user_clicks"]], ["key", "click"])
            with ThreadPoolExecutor(1) as pool:
                future = pool.submit(self.client.post, LINE + "/act", headers=self.agent, json={
                    "actions": [{"name": "click", "args": {"x": 10, "y": 10}}], "look_after": False})
                while (message := ws.receive_json())["type"] != "drive_cmd":
                    pass
                ws.send_json({"type": "drive_cmd_ack", "session_id": sid, "cmd_id": message["cmd_id"],
                              "ok": True})
                self.assertTrue(future.result(timeout=5).json()["ok"])
            self.assertEqual(self.active()["owner_label"], "worker")

    def test_double_escape_still_ends_an_idle_grant(self):
        with self.helper() as (ws, _):
            sid = self.grant(ws)
            ws.send_json({"type": "drive_user_input", "session_id": sid, "kind": "escape_double"})
            self.assertEqual(ws.receive_json()["action"], "clear")
            self.assertEqual(ws.receive_json()["type"], "drive_stop")
            self.assertIsNone(self.active())
            self.assertEqual(self.agent_look().status_code, 403)

    def test_takeover_is_reported_then_handed_back_without_reapproval(self):
        with self.helper() as (ws, _):
            sid = self.grant(ws)
            self.take_over(ws, sid)
            state = self.active()
            self.assertEqual((state["owner_label"], state["paused_owner_label"]), ("Human", "worker"))
            blocked = self.agent_look()
            self.assertEqual(blocked.status_code, 409)
            self.assertIn("Hand back to worker", blocked.json()["detail"])
            self.assertEqual(self.client.post(LINE + "/release", headers=self.agent).status_code, 409)
            self.assertEqual(self.messages_for("worker"), ["Desktop control approved."])
            resumed = self.client.post(BASE + "/resume")
            self.assertEqual(resumed.status_code, 200, resumed.text)
            self.assertEqual((resumed.json()["owner_label"], resumed.json()["paused_owner_label"]),
                             ("worker", None))
            hud = ws.receive_json()
            self.assertEqual((hud["status"], hud["text"], hud["owner_label"]),
                             ("idle", "Handed back to worker", "worker"))
            self.assertEqual(self.messages_for("worker"),
                             ["Desktop control approved.", "Desktop control handed back to you."])
            self.assertIsNone(self.active()["paused_owner_label"])
            self.assertEqual(self.agent_look().status_code, 200)
            with ThreadPoolExecutor(1) as pool:
                future = pool.submit(self.client.post, LINE + "/act", headers=self.agent, json={
                    "actions": [{"name": "click", "args": {"x": 4, "y": 4}}], "look_after": False})
                while (message := ws.receive_json())["type"] != "drive_cmd":
                    pass
                ws.send_json({"type": "drive_cmd_ack", "session_id": sid, "cmd_id": message["cmd_id"],
                              "ok": True})
                self.assertTrue(future.result(timeout=5).json()["ok"])
            self.assertEqual(self.client.post(BASE + "/resume").status_code, 409)  # nothing left to return

    def test_work_interrupted_before_a_hand_back_never_runs_afterwards(self):
        entered, gate = threading.Event(), asyncio.Event()

        async def slow_frame(session, turn):
            entered.set()
            await gate.wait()
            return session.latest

        with self.helper() as (ws, _), patch.object(DriveSession, "frame_for_turn", slow_frame):
            sid = self.grant(ws)
            with ThreadPoolExecutor(1) as pool:
                future = pool.submit(self.client.post, LINE + "/act", headers=self.agent, json={
                    "actions": [{"name": "click", "args": {"x": 4, "y": 4}}], "look_after": False})
                self.assertTrue(entered.wait(5))
                ws.send_json({"type": "drive_user_input", "session_id": sid, "kind": "key"})
                self.assertEqual(ws.receive_json()["status"], "paused")
                self.assertEqual(self.client.post(BASE + "/resume").status_code, 200)
                self.assertEqual(ws.receive_json()["text"], "Handed back to worker")
                self.client.portal.call(gate.set)
                stale = future.result(timeout=5)
            self.assertEqual(stale.status_code, 409)
            self.sync(ws)  # pong comes first: the stale batch sent the helper nothing
            self.assertEqual(self.active()["owner_label"], "worker")
            with ThreadPoolExecutor(1) as pool:
                future = pool.submit(self.client.post, LINE + "/act", headers=self.agent, json={
                    "actions": [{"name": "click", "args": {"x": 4, "y": 4}}], "look_after": False})
                while (message := ws.receive_json())["type"] != "drive_cmd":
                    pass
                ws.send_json({"type": "drive_cmd_ack", "session_id": sid, "cmd_id": message["cmd_id"],
                              "ok": True})
                self.assertTrue(future.result(timeout=5).json()["ok"])

    def test_resume_rejects_people_who_do_not_own_the_session_and_machines(self):
        with self.helper() as (ws, _):
            self.assertEqual(self.client.post(BASE + "/resume").json()["detail"],
                             "No approved desktop session")
            sid = self.grant(ws)
            self.take_over(ws, sid)
            self.assertEqual(self.client.post(BASE + "/resume", headers=self.agent).status_code, 403)
            stranger = self.client.post(BASE + "/resume", headers=self.other)
            self.assertEqual((stranger.status_code, stranger.json()["detail"]),
                             (409, "No approved desktop session"))
            self.assertEqual(self.active()["paused_owner_label"], "worker")

    def test_resume_needs_a_paused_agent(self):
        with self.helper() as (ws, _):
            ws.send_json({"type": "drive_connect"})
            ws.receive_json()
            ws.receive_json()
            refused = self.client.post(BASE + "/resume")
            self.assertEqual((refused.status_code, refused.json()["detail"]),
                             (409, "No paused agent to hand control back to"))
            self.client.post(BASE + "/disconnect")

    def test_resume_refused_while_the_desktop_is_busy(self):
        with self.helper() as (ws, _):
            sid = self.grant(ws)
            self.take_over(ws, sid)
            session = self.hub.drive.active
            for busy in ({"held": {"shift"}}, {"audio_meta": object()}):
                before = {name: getattr(session, name) for name in busy}
                for name, value in busy.items():
                    setattr(session, name, value)
                refused = self.client.post(BASE + "/resume")
                self.assertEqual((refused.status_code, refused.json()["detail"]),
                                 (409, "Desktop is currently busy"))
                self.assertEqual(self.active()["paused_owner_label"], "worker")
                for name, value in before.items():
                    setattr(session, name, value)
            self.assertEqual(self.client.post(BASE + "/resume").status_code, 200)

    def test_resume_after_the_agent_detached_clears_the_hint(self):
        with self.helper() as (ws, _):
            sid = self.grant(ws)
            self.take_over(ws, sid)
            self.db._exec("UPDATE attachments SET status='exited' WHERE id='worker'")
            self.assertIsNone(self.active()["paused_owner_label"])
            refused = self.client.post(BASE + "/resume")
            self.assertEqual((refused.status_code, refused.json()["detail"]),
                             (409, "Previous agent is no longer attached"))
            self.assertIsNone(self.hub.drive.active.previous_owner)
            self.assertEqual(self.client.post(BASE + "/resume").json()["detail"],
                             "No paused agent to hand control back to")

    def test_invalidating_the_paused_agent_clears_the_hint_and_notifies_browsers(self):
        with self.helper() as (ws, _):
            sid = self.grant(ws)
            self.take_over(ws, sid)
            drive = self.hub.drive
            changes = []
            drive.changed = lambda *args: changes.append(args)
            self.client.portal.call(lambda: drive.invalidate(attachment="rival"))
            self.assertIsNotNone(drive.active.previous_owner)  # another attachment: untouched
            self.client.portal.call(lambda: drive.invalidate(attachment="worker"))
            self.assertIsNotNone(drive.active.previous_owner)  # still attached: untouched
            self.assertEqual(changes, [])
            self.db._exec("UPDATE attachments SET status='exited' WHERE id='worker'")
            self.client.portal.call(lambda: drive.invalidate(attachment="worker"))
            self.assertIsNone(drive.active.previous_owner)
            self.assertEqual(changes, [(drive.active.owner.user_id,)])
            self.assertIsNone(self.active()["paused_owner_label"])
            self.assertEqual(json.loads(json.dumps(self.active()))["owner_label"], "Human")


if __name__ == "__main__":
    unittest.main()
