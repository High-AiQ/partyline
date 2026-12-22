import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image

from partyline.screen_hub import ScreenHub
from partyline_helper.client import Session
from partyline_helper.drive_hooks import Classifier
from partyline_helper.drive_hud import Card
from partyline_helper.drive_hud_win32 import Window
from partyline_helper.drive_input import EVENT_TAG
from partyline_helper.drive_session import Drive
from partyline_helper.drive_protocol import decode_binary
from partyline_helper.drive_overlay import Note
from tests.helper_socket import Pipe, until
from tests.screen_helper_fakes import FakeDesktop, FakeSocket, FakeTerminal


async def frames(encoder, send):
    await send(encoder.encode(Image.new("RGB", (200, 100)), 1.5))
    await asyncio.Event().wait()


def make_session(socket, desktop=None):
    session = Session(socket, desktop or FakeDesktop(), FakeTerminal(), "Desk")
    session.drive = Drive(session, window=Mock(), hooks=Mock(), injector=Mock(), frames=frames)
    return session


class SessionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.session = make_session(FakeSocket())
        self.socket = self.session.socket
        self.drive = self.session.drive
        self.assertEqual(self.drive.open(),
                         ["drive", "drive_needs_input", "drive_realtime_input", "drive_uia"])
        self.addAsyncCleanup(self.drive.close)
        await self.session.dispatch(dict(type="drive_start", session_id="s", audio_cancel=True))
        self.grant = self.drive.active
        self.calls = self.grant.actions.injector.send

    async def send(self, verb, **args):
        await self.session.dispatch(dict(type="drive_cmd", session_id="s", cmd_id=verb,
                                         verb=verb, args=args))

    async def ack(self, ok=True):
        msg = await asyncio.wait_for(self.socket.next("drive_cmd_ack"), 1)
        self.assertEqual(msg["ok"], ok)
        self.assertEqual(msg["session_id"], "s")
        return msg["cmd_id"]

    async def hold(self):
        await self.send("hold", key="alt")
        self.assertEqual(await self.ack(), "hold")
        self.assertTrue(self.grant.actions.held)

    async def test_takeover_cancels_typing_releases_keys_and_allows_cleanup(self):
        await self.hold()
        started = asyncio.Event()

        async def block(_):
            started.set()
            await asyncio.Event().wait()

        self.grant.actions.delay = block
        await self.send("type", text="abc")
        await asyncio.wait_for(started.wait(), 1)
        self.grant.event(dict(kind="click", x=1, y=2, button="left"))
        self.assertFalse(self.grant.actions.held)
        self.assertEqual(self.calls.call_count, 4)
        self.assertEqual((await self.socket.next("drive_user_input"))["kind"], "click")
        self.assertEqual(await self.ack(False), "type")
        await self.send("press", key="tab")
        self.assertEqual(await self.ack(False), "press")
        await self.send("release", key="alt")
        self.assertEqual(await self.ack(), "release")
        self.assertEqual(self.calls.call_count, 4)

    async def test_queued_action_cancelled_before_start_and_release_ack_flows(self):
        await self.send("type", text="abc")
        self.grant.event(dict(kind="move", x=1, y=3))
        await self.send("release", key="shift")
        first = await self.socket.next("drive_cmd_ack")
        second = await self.socket.next("drive_cmd_ack")
        self.assertEqual({m["cmd_id"]: m["ok"] for m in (first, second)}, {"release": True, "type": False})
        self.calls.assert_not_called()

    async def test_hud_pause_stop_and_stale_grant(self):
        await self.hold()
        hud = dict(type="drive_hud", session_id="s", owner_label="Human", text="Hi", line_name=None)
        await self.session.dispatch(dict(hud, status="paused"))
        self.assertFalse(self.grant.actions.held)
        await self.send("release", key="alt")
        await self.ack()
        await self.session.dispatch(dict(hud, status="driving"))
        await self.hold()
        await self.session.dispatch(dict(type="drive_stop", session_id="expired", reason="ignore"))
        self.assertTrue(self.grant.actions.held)
        await self.session.dispatch(dict(type="drive_stop", session_id="s", reason="stop"))
        self.assertFalse(self.grant.actions.held)
        self.grant.hooks.stop.assert_called_once()
        self.assertIsNone(self.drive.active)
        self.grant.event(dict(kind="escape_double"))
        self.assertFalse(self.session.status.drive_active)

    async def test_late_target_cannot_rearm_before_pause(self):
        hud = dict(type="drive_hud", session_id="s", owner_label="Human", text="Hi", line_name=None)
        await self.session.dispatch(dict(hud, status="thinking"))
        self.grant.event(dict(kind="key"))
        await self.session.dispatch(dict(hud, status="driving"))
        await self.send("click", x=0, y=0)
        await self.ack(False)
        self.calls.assert_not_called()
        await self.session.dispatch(dict(hud, status="paused"))
        await self.session.dispatch(dict(hud, status="driving"))
        await self.send("click", x=0, y=0)
        await self.ack()
        self.drive.hud.avoid.assert_called_once_with((-100, 0))

    async def test_hud_click_toggles_only_once_and_preserves_keyboard_push_to_talk(self):
        mic = self.grant.mic
        device = Mock()
        device.stop.return_value = []
        mic.source = lambda: device
        events = Classifier(self.grant.encoder.geometry)
        hud = Window(self.drive.control)
        hud.user, hud.scale = Mock(), 1
        hud.visible = True
        hud.painted = Card("idle")

        for ignored in (dict(tag=EVENT_TAG), dict(injected=True)):
            self.assertIsNone(events.mouse(0x201, 74, 76, 0, hwnd=5, hud=5, talk_at=hud.talk_at, **ignored))

        def click():
            self.assertIsNone(events.mouse(0x201, 74, 76, 0, hwnd=5, hud=5, talk_at=hud.talk_at))
            hud.dispatch(5, 0x201, 0, 76 << 16 | 74)
            self.grant.event(events.mouse(0x202, 74, 76, .3, hwnd=5, hud=5, talk_at=hud.talk_at))
            hud.dispatch(5, 0x202, 0, 0)

        click()
        self.assertEqual(self.drive.hud.update.call_args.args[0].mic, "Listening")
        self.grant.event({"talk": True})
        self.grant.event({"talk": False})
        device.stop.assert_not_called()
        await self.hold()
        mic.endpoint.feed(bytes(range(97))*40)
        self.assertTrue(self.grant.actions.held)
        await self.send("press", key="tab")
        await self.ack()
        self.assertEqual(self.drive.hud.update.call_args.args[0].mic, "Speaking")
        self.grant.update(Card("listening", "Listening"))
        self.assertFalse(self.grant.actions.held)
        self.assertEqual(self.drive.hud.update.call_args.args[0].mic, "Speaking")
        click()
        self.assertIsNone(mic.device)
        device.stop.assert_called_once()
        self.assertFalse(self.drive.hud.update.call_args.args[0].mic)
        self.grant.event({"talk": True})
        self.assertEqual(mic.holds, {"keyboard"})
        self.grant.event({"talk": False})
        self.assertIsNone(mic.device)
        self.assertEqual(device.stop.call_count, 2)
        self.assertTrue(self.socket.messages["drive_user_input"].empty())

    async def test_live_audio_negotiation_and_keyboard_fallback(self):
        await self.session.dispatch(dict(type="drive_start", session_id="new", live_audio=True))
        grant = self.drive.active
        device = Mock()
        device.read.return_value = [bytes(1024)]
        device.stop.return_value = []
        grant.mic.source = lambda: device

        async def audio():
            async with asyncio.timeout(1):
                while True:
                    kind, meta, data = decode_binary(await self.socket.binaries.get())
                    if kind == 2:
                        self.assertEqual(meta["session_id"], "new")
                        return meta, data

        grant.event({"hands_free": True})
        self.assertIsNone(grant.mic.endpoint)
        grant.event({"talk": True})
        grant.event({"talk": False})
        device.stop.assert_not_called()
        device.start.call_args.args[0]()
        meta, data = await audio()
        self.assertEqual((meta["stream"], meta["final"], data), (True, False, bytes(1024)))
        grant.event({"hands_free": True})
        self.assertTrue(meta["hands_free"])
        self.assertEqual(await audio(), (dict(meta, cancel=True, stop_listening=True), b""))
        grant.event({"talk": True})
        grant.event({"talk": False})
        ptt, _ = await audio()
        self.assertNotIn("stream", ptt)
        self.assertNotIn("hands_free", ptt)
        self.assertTrue((await audio())[0]["final"])

    async def test_note_mapping_clear_stale_session_and_emergency_stop(self):
        await self.session.dispatch(dict(type="drive_start", session_id="new", max_long_edge=100))
        layer = self.drive.hud.overlay
        layer.reset_mock()
        msg = dict(type="drive_overlay", session_id="new", action="set", text="Choose", x=99, y=49,
                   size="xl", color="red", theme="light")
        await self.session.dispatch(dict(msg, session_id="s"))
        layer.assert_not_called()
        await self.session.dispatch(msg)
        layer.assert_called_once_with(Note("Choose", (99, 99), "red", "xl", "light", 1.5, (-100, 0)))
        await self.session.dispatch(dict(msg, action="clear"))
        layer.assert_called_with(None)
        await self.session.dispatch(dict(msg, x=None, y=None))
        self.assertIsNone(layer.call_args.args[0].anchor)
        self.drive.active.event({"kind": "escape_double"})
        layer.assert_called_with(None)
        layer.reset_mock()
        await self.session.dispatch(msg)
        layer.assert_not_called()

    async def test_needs_input_releases_and_caption_resets_on_disconnect(self):
        await self.hold()
        await self.session.dispatch(dict(type="drive_hud", session_id="s", status="needs_input",
                                         caption="Select\nthis"))
        card = self.drive.hud.update.call_args.args[0]
        self.assertEqual((card.status, card.caption), ("needs_input", "Select this"))
        self.assertFalse(self.grant.actions.held)
        await self.send("press", key="tab")
        await self.ack(False)
        self.drive.control({"disconnect": True})
        self.assertEqual((await self.socket.next("drive_disconnect"))["session_id"], "s")
        self.drive.hud.overlay.assert_called_with(None)
        self.assertFalse(self.drive.hud.update.call_args.args[0].caption)

    async def test_legacy_server_gets_only_push_to_talk(self):
        await self.session.dispatch(dict(type="drive_start", session_id="legacy"))
        grant = self.drive.active
        device = Mock()
        device.stop.return_value = []
        grant.mic.source = lambda: device
        grant.update(Card("idle", "Connected"))
        legacy = self.drive.hud.update.call_args.args[0]
        self.assertIsNone(legacy.button(74, 76))
        grant.event({"hands_free": True})
        device.start.assert_not_called()
        grant.event({"talk": True})
        device.start.assert_called_once()
        grant.event({"talk": False})
        device.stop.assert_called_once()
        self.assertIsNone(grant.mic.endpoint)

    async def test_disconnect_closes_armed_mic_and_rejects_stale_hook(self):
        device = Mock()
        self.grant.mic.source = lambda: device
        self.grant.event({"hands_free": True})
        self.drive.disconnect("Disconnected")
        self.grant.event({"hands_free": True})
        device.start.assert_called_once()
        device.stop.assert_called_once()
        self.assertIsNone(self.grant.mic.endpoint)

    async def test_stop_retries_transient_key_up(self):
        await self.send("hold", key="ctrl")
        await self.ack()
        self.calls.side_effect = [OSError(), None]
        await self.session.dispatch(dict(type="drive_stop", session_id="s", reason="stop"))
        self.assertIsNone(self.drive.active)
        self.assertFalse(self.grant.actions.held)
        self.assertEqual(self.calls.call_count, 3)
        self.assertEqual([call.args[0].data.ki.dwFlags for call in self.calls.call_args_list], [0, 2, 2])

    async def test_persistent_release_failure_blocks_new_grant_until_clean(self):
        await self.hold()
        self.calls.side_effect = OSError()
        self.session.status.attention = Mock()
        self.drive.stop("stop")
        self.session.status.attention.assert_called_once()
        self.assertIs(self.drive.pending_release, self.grant.actions)
        await self.session.dispatch(dict(type="drive_start", session_id="next"))
        self.assertIsNone(self.drive.active)
        self.assertEqual((await self.socket.next("drive_disconnect"))["session_id"], "next")
        self.calls.side_effect = None
        await self.session.dispatch(dict(type="drive_start", session_id="clean"))
        self.assertIsNone(self.drive.pending_release)
        self.assertFalse(self.grant.actions.held)
        self.assertEqual(self.drive.active.id, "clean")

    async def test_failed_key_up_survives_socket_replacement(self):
        await self.send("hold", key="ctrl")
        await self.ack()
        self.calls.side_effect = OSError()
        await self.drive.close()
        self.assertIn(17, self.grant.actions.held)

        socket = FakeSocket()
        replacement = make_session(socket, self.session.desktop)
        replacement.drive.open()
        self.addAsyncCleanup(replacement.drive.close)
        await replacement.dispatch(dict(type="drive_start", session_id="blocked"))
        self.assertEqual((await socket.next("drive_disconnect"))["session_id"], "blocked")
        self.assertIsNone(replacement.drive.active)
        replacement.drive.hooks.assert_not_called()
        self.assertIn(17, self.grant.actions.held)
        self.calls.side_effect = None
        await replacement.dispatch(dict(type="drive_start", session_id="clean"))
        self.assertFalse(self.grant.actions.held)
        self.assertIsNone(replacement.drive.pending_release)
        self.assertEqual(replacement.drive.active.id, "clean")

    async def test_idle_click_or_key_keeps_the_grant_unpaused_but_a_busy_one_pauses(self):
        self.assertFalse(self.grant.paused)
        self.grant.event(dict(kind="click", x=1, y=2, button="left"))
        self.grant.event({"kind": "key"})
        self.assertFalse(self.grant.paused)
        self.assertEqual((await self.socket.next("drive_user_input"))["kind"], "click")
        await self.send("click", x=0, y=0)
        await self.ack()
        hud = dict(type="drive_hud", session_id="s", owner_label="Human", text="Hi", line_name=None)
        await self.session.dispatch(dict(hud, status="thinking"))
        self.assertTrue(self.grant.busy)
        self.grant.event(dict(kind="click", x=1, y=2, button="left"))
        self.assertTrue(self.grant.paused)

    async def test_idle_click_still_pauses_with_held_keys_and_never_on_idle_move(self):
        self.grant.event(dict(kind="move", x=1, y=3))
        self.assertFalse(self.grant.paused)
        await self.hold()
        self.grant.event(dict(kind="click", x=1, y=2, button="left"))
        self.assertTrue(self.grant.paused)
        self.assertFalse(self.grant.actions.held)

    async def test_pause_between_typing_chunks_rejects_next_chunk(self):
        hud = dict(type="drive_hud", session_id="s", owner_label="Human", text="Hi", line_name=None)
        await self.session.dispatch(dict(hud, status="driving"))
        self.grant.actions.delay = AsyncMock()
        await self.send("type", text="a"*250)
        await self.ack()
        self.grant.event({"kind": "key"})
        await self.send("type", text="b"*250)
        await self.ack(False)
        self.assertEqual(self.calls.call_count, 500)

    async def test_hook_loss_fails_closed(self):
        await self.hold()
        self.drive.hooks.call_args.args[2]({"kind": "escape_double"})
        event = await asyncio.wait_for(self.socket.next("drive_user_input"), 1)
        self.assertEqual(event["kind"], "escape_double")
        self.assertFalse(self.grant.actions.held)
        self.assertIsNone(self.drive.active)

    async def test_microphone_failure_and_unavailable_hook(self):
        await self.hold()
        self.grant.mic.source = Mock(side_effect=OSError)
        self.grant.event({"hands_free": True})
        self.assertFalse(self.grant.actions.held)
        self.assertEqual((await self.socket.next("drive_disconnect"))["session_id"], "s")
        self.drive.hooks.return_value.start.side_effect = RuntimeError()
        await self.session.dispatch(dict(type="drive_start", session_id="next"))
        self.assertEqual((await self.socket.next("drive_disconnect"))["session_id"], "next")
        self.assertIsNone(self.drive.active)


class HubTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pipe = Pipe()
        self.session = make_session(self.pipe.helper)
        self.drive = self.session.drive
        self.hub = ScreenHub(SimpleNamespace(db=Mock(), sockets={}))
        self.hub.runtime.db.get_setting.return_value = None
        self.hub._device_event = AsyncMock()
        self.hub.updates.connected = AsyncMock()
        self.server = asyncio.create_task(self.hub.connect(self.pipe.server, {"id": "desk", "owner_id": 1}))
        self.helper = asyncio.create_task(self.session.run())
        self.addAsyncCleanup(self.shutdown)
        await until(lambda: "desk" in self.hub.devices)
        self.assertEqual(self.hub.devices["desk"]["capabilities"],
                         ["drive", "drive_needs_input", "drive_realtime_input", "drive_uia"])
        self.session.status.drive_toggle()
        await until(lambda: self.hub.drive.active and self.hub.drive.active.latest)
        self.remote = self.hub.drive.active
        self.grant = self.drive.active
        self.assertEqual(self.grant.id, self.remote.id)
        self.assertEqual(self.remote.latest[0].monitor_left, -100)

    async def shutdown(self):
        self.pipe.cut()
        await asyncio.wait_for(asyncio.gather(self.server, self.helper), 2)

    async def test_helper_utterance_command_ack_and_disconnect(self):
        self.assertIsNone(self.drive.utterance("  "))
        await self.drive.utterance("press ctrl+l")
        await until(lambda: self.remote.result and self.remote.result.ok)
        self.assertEqual(self.remote.result.actions, [{"verb": "press", "args": {"key": "ctrl+l"}}])
        self.assertEqual(self.grant.actions.injector.send.call_count, 4)
        self.drive.control({"toggle": True})
        await until(lambda: self.hub.drive.active is None)
        self.assertIsNone(self.drive.active)

    async def test_cleanup_barrier_and_human_followup(self):
        async def plan(*args):
            yield 'hold shift\ntype "hello"\n'

        started = asyncio.Event()

        async def block(_):
            started.set()
            await asyncio.Event().wait()

        self.grant.actions.delay = block
        with patch("partyline.desktop_drive_loop.stream_plan", plan):
            task = asyncio.create_task(self.remote.run(text="choose"))
            await asyncio.wait_for(started.wait(), 3)
            self.grant.event(dict(kind="right", x=40, y=20))
            result = await task
            self.assertTrue(result.paused_by_user)
            self.assertEqual(result.user_clicks[-1]["x"], 40)
            self.assertFalse(self.remote.held or self.grant.actions.held)
            self.assertTrue((await self.remote.run(text="click")).ok)

    async def test_socket_loss_releases_held_keys(self):
        await asyncio.wait_for(self.remote._dispatch("hold", {"key": "ctrl"}), 1)
        self.assertTrue(self.grant.actions.held)
        self.pipe.cut()
        await asyncio.wait_for(self.helper, 1)
        self.assertFalse(self.grant.actions.held)
        self.assertIsNone(self.session.status.drive_toggle)
        self.grant.hooks.stop.assert_called_once()

    async def test_helper_live_audio_hands_free_captions_and_overlays(self):
        from partyline_helper.drive_hud import EXPANDED, render
        from partyline_helper.drive_overlay import render as render_overlay

        self.assertFalse(self.grant.live_audio)
        self.assertTrue(self.grant.can_listen)
        self.remote.record_chat("assistant", "Select one", "question")
        await self.remote.hud("needs_input", "Select one", target={"x": 20, "y": 10}, caption="Which one?")
        await until(lambda: self.grant.card.status == "needs_input")
        card = self.grant.card
        self.assertEqual((card.text, card.caption), ("Select one", "Which one?"))
        self.assertEqual(card.target, {"x": 20, "y": 10})
        self.assertEqual(card.messages[0]["text"], "Select one")
        self.assertEqual((card.owner, card.line), (self.remote.owner.owner_label, self.remote.line_name))
        self.assertEqual(render(card).size, EXPANDED)

        layer = self.drive.hud.overlay
        for x, y, anchor in [(20, 10, (-80, 10)), (20, None, (-80, None)), (None, 10, (None, 10))]:
            layer.reset_mock()
            await self.remote.set_overlay(text="Choose", x=x, y=y, color="#ff00aa", size="lg", theme="light")
            await until(lambda: layer.called)
            note = layer.call_args.args[0]
            self.assertEqual(note.anchor, anchor)
            self.assertEqual(note.ink, "#ff00aa")
            self.assertGreater(render_overlay(note, 1, (200, 100)).width, 100)
        layer.reset_mock()
        await self.remote.clear_overlay()
        await until(lambda: layer.called)
        layer.assert_called_once_with(None)
