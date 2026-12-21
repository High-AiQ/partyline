import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI, HTTPException

from partyline.desktop_drive_protocol import Ack, UserInput, decode_binary
from partyline.desktop_drive_routes import desktop_router
from tests.test_desktop_drive_engine import EngineTestCase, frame


class EngineIOTests(EngineTestCase):
    async def test_browser_disconnect_after_upload_aborts_stt_before_any_command(self):
        self.hub.session.return_value = self.session
        app = FastAPI()
        app.include_router(desktop_router(self.hub))
        scope = dict(type="http", method="POST", path="/api/desktop/utterance",
                     query_string=f"session_id={self.session.id}".encode(),
                     headers=[(b"content-type", b"audio/webm")],
                     state={"principal": SimpleNamespace(kind="user")})
        uploaded = False
        transcribing = asyncio.Event()
        resume = asyncio.Event()

        async def receive():
            nonlocal uploaded
            if not uploaded:
                uploaded = True
                return {"type": "http.request", "body": b"speech", "more_body": False}
            await transcribing.wait()
            resume.set()
            return {"type": "http.disconnect"}

        async def transcribe(*args, **kwargs):
            transcribing.set()
            await resume.wait()
            return "click"

        with patch("partyline.desktop_drive_loop.transcribe", transcribe):
            await asyncio.wait_for(app(scope, receive, AsyncMock()), 1)
        self.assertTrue(transcribing.is_set())
        self.assertEqual(self.session.result.status, "aborted")
        self.assertFalse(self.command.is_set())
        self.assertFalse(self.session.busy)
        self.assertEqual(self.session.status, "idle")
        self.assertTrue((await self.session.run(text="undo")).ok)

    async def test_shortcut_skips_planner_and_capture_and_handles_negative_ack(self):
        self.session.latest = None
        with patch("partyline.desktop_drive_loop.stream_plan") as plan:
            self.assertTrue((await self.session.run(text="next tab")).ok)
            self.ack = False
            self.assertEqual((await self.session.run(text="click")).status, "error")
            plan.assert_not_called()

    async def test_long_type_waits_for_each_chunk_ack(self):
        text = "a" * 249 + "🌱" + ' β\n" ' * 90
        self.ack = None
        task, result = self.session.submit(text="type " + json.dumps(text))
        self.addCleanup(task.cancel)
        chunks = []
        ids = set()
        for length in (250, 250, 200):
            await asyncio.wait_for(self.command.wait(), 1)
            self.command.clear()
            cmd = self.sent[-1]
            self.assertEqual(cmd["verb"], "type")
            self.assertEqual(set(self.session.pending), {cmd["cmd_id"]})
            self.assertNotIn(cmd["cmd_id"], ids)
            ids.add(cmd["cmd_id"])
            chunks.append(cmd["args"]["text"])
            self.assertEqual(len(chunks[-1]), length)
            self.session.ack(Ack(**cmd, ok=True))
        await asyncio.wait_for(task, 1)
        self.assertEqual("".join(chunks), text)
        self.assertEqual(result.actions, [{"verb": "type", "args": {"text": text}}])

    async def test_takeover_during_typing_stops_remaining_chunks(self):
        self.ack = None
        run = asyncio.create_task(self.session.run(text='type "' + "x" * 700 + '"'))
        await asyncio.wait_for(self.command.wait(), 1)
        first = self.sent[-1]
        await self.session.user_input(UserInput(kind="key", session_id=self.session.id))
        self.session.ack(Ack(**first, ok=True))
        result = await asyncio.wait_for(run, 1)
        self.assertTrue(result.paused_by_user)
        self.assertFalse(self.session.pending)
        self.assertEqual([m["args"]["text"] for m in self.sent if m.get("verb") == "type"], ["x" * 250])

    async def test_type_rechecks_connection_after_ack(self):
        self.hub.connected.side_effect = [True, False]
        result = await self.session.run(text='type "' + "x" * 700 + '"')
        self.assertEqual(result.status, "aborted")
        self.hub.drop.assert_called_once_with(self.session)
        self.assertEqual([m["args"]["text"] for m in self.sent if m.get("verb") == "type"], ["x" * 250])

    async def test_immediate_order_and_turn_refresh(self):
        seen = []

        async def plan(client, settings, prompt, jpeg):
            seen.append(jpeg)
            if len(seen) == 1:
                yield 'say "Here"\ncli'
                yield 'ck 21 7\n'
                self.assertEqual(self.sent[-1]["verb"], "click")
                yield 'press enter\n'
                self.session.frame(decode_binary(frame(self.session.id, 2))[0], b"fresh")
                self.session.frame(*decode_binary(frame(self.session.id)))
            else:
                yield 'done "Finished"\n'

        with patch("partyline.desktop_drive_loop.stream_plan", plan):
            result = await self.session.run(text="choose the option")
        self.assertTrue(result.ok)
        self.assertEqual(seen, [b"jpeg", b"fresh"])
        self.assertEqual([a["verb"] for a in result.actions], ["click", "press"])
        self.assertEqual(result.said, ["Here"])
        self.assertEqual(self.sent[-1]["text"], result.summary)

    async def test_pause_and_breadcrumbs(self):
        prompts = []

        async def plan(client, settings, prompt, jpeg):
            prompts.append(json.loads(prompt))
            if len(prompts) == 1:
                yield "hold shift\nclick 5 6\n"
            else:
                yield 'done "Done"\n'

        self.ack = None
        with patch("partyline.desktop_drive_loop.stream_plan", plan):
            task = asyncio.create_task(self.session.run(text="select a row"))
            await asyncio.wait_for(self.command.wait(), 1)
            for kind in ("click", "move", "move"):
                await self.session.user_input(UserInput(kind=kind, session_id=self.session.id, x=8, y=9))
            result = await task
            self.assertTrue(result.paused_by_user)
            self.assertEqual(self.session.status, "paused")
            self.assertEqual([m["verb"] for m in self.sent if "verb" in m], ["hold", "release"])
            self.assertTrue((await self.session.run(text="describe this point")).ok)
            points = prompts[1]["human_input"]
            self.assertEqual([p["kind"] for p in points], ["click", "move"])
            self.assertEqual([points[0]["x"], points[0]["y"]], [8, 9])
            self.assertIn("age_s", points[0])

    async def test_takeover_during_release_keeps_cleanup_alive(self):
        run, physical, resume = await self.blocked_release()
        for kind in ("click", "key"):
            await asyncio.wait_for(self.session.user_input(UserInput(kind=kind, session_id=self.session.id)),
                                   1)
        self.assertEqual(self.session.status, "paused")
        self.assertEqual(physical, {"ctrl", "shift"})
        self.assertEqual(self.session.held, physical)
        with self.assertRaises(HTTPException):
            self.session.submit(text="click")
        resume.set()
        result = await asyncio.wait_for(run, 1)
        self.assertTrue(result.paused_by_user)
        self.assertFalse(physical)
        self.assertFalse(self.session.held)
        self.assertEqual([m.get("verb") for m in self.sent if "verb" in m],
                         ["hold", "hold", "release", "release"])

    async def test_stop_can_preempt_blocked_release_after_pause(self):
        run, physical, _ = await self.blocked_release()
        event = UserInput(kind="click", session_id=self.session.id)
        await asyncio.wait_for(self.session.user_input(event), 1)
        await asyncio.wait_for(self.session.stop("Emergency stop", True), 1)
        self.assertFalse(physical)
        self.assertEqual(self.sent[-2]["type"], "drive_stop")
        self.assertEqual((await asyncio.wait_for(run, 1)).status, "aborted")

    async def test_cancelled_http_waiter_cannot_cancel_release(self):
        run, physical, resume = await self.blocked_release()
        run.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await run
        resume.set()
        await asyncio.wait_for(self.session.task, 1)
        self.assertFalse(physical)
        self.assertFalse(self.session.held)

    async def test_hud_followup_waits_for_confirmed_releases(self):
        run, physical, resume = await self.blocked_release()
        await self.session.pause()
        await self.session.submit_hud(text="undo")
        self.assertFalse(any(msg.get("verb") == "press" for msg in self.sent))
        resume.set()
        await asyncio.wait_for(run, 1)
        await asyncio.wait_for(self.session.task, 1)
        self.assertFalse(physical)
        self.assertEqual([m.get("verb") for m in self.sent if "verb" in m],
                         ["hold", "hold", "release", "release", "press"])

    async def test_failed_release_keeps_key_and_drops_grant(self):
        run, _, resume = await self.blocked_release()
        self.ack = False
        resume.set()
        self.assertFalse((await asyncio.wait_for(run, 1)).ok)
        self.assertEqual(self.session.held, {"ctrl", "shift"})
        self.hub.drop.assert_called_once_with(self.session)
        with self.assertRaises(HTTPException):
            self.session.submit(text="click")
