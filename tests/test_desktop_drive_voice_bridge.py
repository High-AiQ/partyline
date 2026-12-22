import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from partyline.desktop_drive_voice_bridge import deliver_voice_to_agent, interrupt_for_voice, is_agent_owned


class VoiceBridgeTests(unittest.IsolatedAsyncioTestCase):
    def session(self):
        owner = SimpleNamespace(attachment_id="a", conv_id="c", user_id="u", owner_label="agent",
                                valid=Mock(return_value=True))
        db = SimpleNamespace(get_attachment=Mock(return_value={"name": "agent"}))
        return SimpleNamespace(owner=owner, db=db, hub=SimpleNamespace(runtime=SimpleNamespace(db=db)),
                               record_chat=Mock(), hud=AsyncMock(), task=None, interrupt=Mock(), queued=None)

    async def test_delivery_and_invalid_owner(self):
        session = self.session()
        self.assertTrue(await deliver_voice_to_agent(session, " hello "))
        session.record_chat.assert_called_once_with("user", " hello ", "message")
        session.hud.assert_awaited_once_with("idle", "Sent to agent: hello", caption="")
        self.assertEqual(session.owner.attachment_id, "a")
        session.owner.valid.return_value = False
        self.assertFalse(is_agent_owned(session))
        self.assertFalse(await deliver_voice_to_agent(session, "hello"))

    async def test_interrupt_keeps_owner(self):
        session = self.session()
        await interrupt_for_voice(session)
        session.interrupt.assert_called_once_with("paused", "Interrupted by user voice")
        self.assertEqual(session.owner.attachment_id, "a")

    async def test_post_and_notify(self):
        from unittest.mock import patch

        session = self.session()
        runtime = session.hub.runtime
        runtime.db.add_message = Mock(return_value={"id": "message"})
        runtime.broadcast = AsyncMock()
        runtime.route_mentions = AsyncMock()
        with patch("partyline.desktop_drive_voice_bridge.MessageResponse.model_validate",
                   return_value=Mock()), \
                patch("partyline.desktop_drive_voice_bridge.MessageEvent", return_value="event"):
            await deliver_voice_to_agent(session, " stop ", stopped=True)
        runtime.db.add_message.assert_called_once_with(
            "c", "human", "human", "@agent [desktop voice stop] stop")
        runtime.broadcast.assert_awaited_once_with("c", "event")
        runtime.route_mentions.assert_awaited_once_with("c", {"id": "message"})
        session.hud.assert_awaited_once_with("idle", "Stopped — told agent", caption="")

    async def test_hands_free_routes_and_ignores_chatter(self):
        from unittest.mock import patch

        from partyline.desktop_drive_audio_stream import SessionAudioBridge
        session = self.session()
        session.id = "test-session"
        session.device = {"owner_id": "u"}
        session.stopped, session.busy, session.held = False, False, set()
        session.awaiting_input, session.latest = False, None
        session.conversation_history = Mock(return_value=[])
        session.record_usage, session.submit_hud = Mock(), AsyncMock()
        session.status, session.caption = "idle", ""
        bridge = SessionAudioBridge(session)
        bridge._hf_gen = 1
        with patch("partyline.desktop_drive_audio_stream.DriveSettings.load"), \
                patch("partyline.desktop_drive_audio_stream.evaluate_addressed",
                      AsyncMock(return_value=True)):
            await bridge._process_hands_free_item(1, "open the menu", None)
        session.record_chat.assert_called_once_with("user", "open the menu", "message")
        session.submit_hud.assert_not_awaited()
        session.record_chat.reset_mock()
        with patch("partyline.desktop_drive_audio_stream.DriveSettings.load"), \
                patch("partyline.desktop_drive_audio_stream.evaluate_addressed",
                      AsyncMock(return_value=False)):
            await bridge._process_hands_free_item(1, "side chatter", None)
        session.record_chat.assert_not_called()
        session.interrupt.assert_not_called()

    async def test_real_db_message_contract_and_attribution(self):
        import tempfile
        from pathlib import Path

        from partyline import auth_store
        from partyline.db import Db

        with tempfile.TemporaryDirectory() as tmp:
            db = Db(Path(tmp) / "test.db")
            try:
                db.create_conversation("c", "Line")
                user = auth_store.create_user(db, "person@example.test", "person", "unused")
                db.add_attachment("a", "c", "agent", "fake", ["run"], "/tmp")
                session = self.session()
                session.db = db
                session.owner.user_id = user["id"]
                runtime = session.hub.runtime
                runtime.db = db
                runtime.broadcast, runtime.route_mentions = AsyncMock(), AsyncMock()
                self.assertTrue(await deliver_voice_to_agent(session, "hello"))
                msg = runtime.route_mentions.await_args.args[1]
                self.assertEqual((msg["sender"], msg["sender_type"], msg["body"]),
                                 ("person", "human", "@agent [desktop voice] hello"))
                self.assertEqual(runtime.broadcast.await_args.args[1].message.body, msg["body"])
            finally:
                db.close()

    async def test_hud_utterance_does_not_block_cleanup_ack(self):
        import asyncio

        from partyline.desktop_drive_audio_stream import SessionAudioBridge
        from partyline.desktop_drive_hub import DesktopDriveHub

        session = self.session()
        session.id, session.stopped, session.busy = "sid", False, True
        session.audio_stream = SessionAudioBridge(session)
        session.device = {"id": "device", "capabilities": ["drive"]}
        session.submit_hud = AsyncMock()
        ack = asyncio.Event()
        started = asyncio.Event()

        async def cleanup():
            try:
                await asyncio.Future()
            finally:
                started.set()
                await ack.wait()
        session.task = asyncio.create_task(cleanup())
        await asyncio.sleep(0)
        session.interrupt.side_effect = lambda *args: session.task.cancel()
        screen = SimpleNamespace(runtime=session.hub.runtime, devices={"device": session.device})
        hub = DesktopDriveHub(screen)
        hub.active = session
        await hub.receive(session.device, {"type": "drive_utterance", "session_id": "sid", "text": "hello"})
        await asyncio.wait_for(started.wait(), 1)
        self.assertEqual(session.owner.attachment_id, "a")
        ack.set()
        await asyncio.wait_for(session.audio_stream._voice_task, 1)
        session.record_chat.assert_called_once()
        session.submit_hud.assert_not_awaited()
        await hub.close()

    async def test_push_to_talk_transcription_error_is_reported(self):
        import asyncio
        from unittest.mock import patch

        from partyline.desktop_drive_audio_stream import SessionAudioBridge
        from partyline.desktop_drive_protocol import Audio
        from partyline.desktop_drive_stt import RealtimeSTTError

        session = self.session()
        session.id, session.stopped, session.busy = "sid", False, False
        session.device = {"owner_id": "u"}
        session.audio_meta, session.audio = None, bytearray()
        session.audio_stream = bridge = SessionAudioBridge(session)
        meta = Audio(session_id="sid", sample_rate=16000, channels=1, format="pcm16", final=True)
        entered, finish = asyncio.Event(), asyncio.Event()

        async def transcribe(*args, **kwargs):
            entered.set()
            await finish.wait()
            raise RealtimeSTTError("Speech unavailable")
        with patch("partyline.desktop_drive_voice_bridge.DriveSettings.load"), \
                patch("partyline.desktop_drive_voice_bridge.transcribe_drive_audio", transcribe):
            await bridge.ingest(meta, b"\x00\x00")
            await asyncio.wait_for(entered.wait(), 1)
            finish.set()
            await asyncio.wait_for(bridge._voice_task, 1)
        session.hud.assert_any_await("idle", "Speech unavailable", caption="")

    async def test_push_to_talk_onset_leaves_reader_free_for_cleanup(self):
        import asyncio

        from partyline.desktop_drive_audio_stream import SessionAudioBridge
        from partyline.desktop_drive_protocol import Audio

        session = self.session()
        session.id, session.stopped, session.busy = "sid", False, True
        session.device, session.audio_meta, session.audio = {"owner_id": "u"}, None, bytearray()
        session.audio_stream = bridge = SessionAudioBridge(session)
        ack, started = asyncio.Event(), asyncio.Event()

        async def action():
            try:
                await asyncio.Future()
            finally:
                started.set()
                await ack.wait()

        session.task = asyncio.create_task(action())
        await asyncio.sleep(0)
        session.interrupt.side_effect = lambda *args: session.task.cancel()
        meta = Audio(session_id="sid", sample_rate=16000, channels=1, format="pcm16", final=False)
        try:
            await bridge.ingest(meta, b"\x00\x00")
            await asyncio.wait_for(started.wait(), 1)
            self.assertEqual(session.owner.attachment_id, "a")
            ack.set()
            await asyncio.wait_for(bridge._voice_task, 1)
        finally:
            ack.set()
