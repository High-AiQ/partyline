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
                               record_chat=Mock(), hud=AsyncMock(), task=None, interrupt=Mock(),
                               queued=None, stopped=False, busy=False)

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

    async def test_transcription_does_not_disturb_new_human_owner(self):
        import asyncio
        from unittest.mock import patch

        from partyline.desktop_drive_stt import RealtimeSTTError
        from partyline.desktop_drive_voice_bridge import transcribe_for_agent

        for outcome in ("hello", "", RealtimeSTTError("unavailable")):
            with self.subTest(outcome=outcome):
                session = self.session()
                session.device = {"owner_id": "u"}
                entered, finish = asyncio.Event(), asyncio.Event()

                async def transcribe(*args, entered=entered, finish=finish, outcome=outcome, **kwargs):
                    entered.set()
                    await finish.wait()
                    if isinstance(outcome, Exception):
                        raise outcome
                    return outcome
                with patch("partyline.desktop_drive_voice_bridge.DriveSettings.load"), \
                        patch("partyline.desktop_drive_voice_bridge.transcribe_drive_audio", transcribe):
                    task = asyncio.create_task(transcribe_for_agent(session, b"audio"))
                    await entered.wait()
                    session.owner = SimpleNamespace(attachment_id=None)
                    session.hud.reset_mock()
                    finish.set()
                    await task
                session.hud.assert_not_awaited()
                session.record_chat.assert_not_called()

    async def test_queued_utterance_cannot_interrupt_after_takeover(self):
        import asyncio

        from partyline.desktop_drive_audio_stream import SessionAudioBridge
        from partyline.desktop_drive_voice_bridge import queue_voice, utterance_for_agent

        session = self.session()
        session.audio_stream = SessionAudioBridge(session)
        session.busy = True
        entered, finish = asyncio.Event(), asyncio.Event()

        async def blocker():
            entered.set()
            await finish.wait()
        queue_voice(session, blocker)
        await entered.wait()
        queue_voice(session, lambda: utterance_for_agent(session, "hello"))
        tail = session.audio_stream._voice_task
        session.owner = SimpleNamespace(attachment_id=None)
        finish.set()
        await tail
        session.interrupt.assert_not_called()
        session.record_chat.assert_not_called()

    async def test_cancelled_tail_does_not_cancel_future_voice(self):
        import asyncio

        from partyline.desktop_drive_audio_stream import SessionAudioBridge
        from partyline.desktop_drive_voice_bridge import queue_voice

        session = self.session()
        session.audio_stream = bridge = SessionAudioBridge(session)
        entered = asyncio.Event()

        async def blocker():
            entered.set()
            await asyncio.Future()
        queue_voice(session, blocker)
        await entered.wait()
        old = bridge._voice_task
        old.cancel()
        delivered = AsyncMock()
        queue_voice(session, delivered)
        tail = bridge._voice_task
        await tail
        delivered.assert_awaited_once()

    async def test_stream_close_does_not_cancel_push_to_talk(self):
        import asyncio

        from partyline.desktop_drive_audio_stream import SessionAudioBridge
        from partyline.desktop_drive_voice_bridge import queue_voice

        session = self.session()
        session.audio_stream = bridge = SessionAudioBridge(session)
        entered, finish = asyncio.Event(), asyncio.Event()

        async def pending():
            entered.set()
            await finish.wait()
        queue_voice(session, pending)
        await entered.wait()
        task = bridge._voice_task
        await bridge.close(cancel_hands_free=True)
        self.assertFalse(task.cancelled())
        finish.set()
        await task

    async def test_partial_agent_audio_is_dropped_after_takeover(self):
        from partyline.desktop_drive_audio_stream import SessionAudioBridge
        from partyline.desktop_drive_protocol import Audio

        session = self.session()
        session.id, session.busy = "sid", False
        session.device = {"owner_id": "u"}
        session.audio_meta, session.audio = None, bytearray()
        session.submit_hud = AsyncMock()
        session.audio_stream = bridge = SessionAudioBridge(session)
        meta = Audio(session_id="sid", sample_rate=16000, channels=1, format="pcm16", final=False)
        await bridge.ingest(meta, b"\x00\x00")
        session.owner = SimpleNamespace(attachment_id=None)
        session.hud.reset_mock()
        await bridge.ingest(meta.model_copy(update={"final": True}), b"\x00\x00")
        session.submit_hud.assert_not_awaited()
        session.hud.assert_not_awaited()
        self.assertIsNone(session.audio_meta)

    async def test_hands_free_takeover_during_address_check_drops_utterance(self):
        import asyncio
        from unittest.mock import patch

        from partyline.desktop_drive_audio_stream import SessionAudioBridge

        session = self.session()
        session.id, session.device = "sid", {"owner_id": "u"}
        session.held, session.awaiting_input, session.latest = set(), False, None
        session.conversation_history = Mock(return_value=[])
        session.record_usage, session.submit_hud = Mock(), AsyncMock()
        session.set_caption = AsyncMock()
        session.audio_stream = bridge = SessionAudioBridge(session)
        entered, finish = asyncio.Event(), asyncio.Event()

        async def decide(*args, **kwargs):
            entered.set()
            await finish.wait()
            return True
        with patch("partyline.desktop_drive_audio_stream.DriveSettings.load"), \
                patch("partyline.desktop_drive_audio_stream.evaluate_addressed", decide):
            await bridge._on_final("open menu")
            task = bridge._hf_worker
            await entered.wait()
            session.owner = SimpleNamespace(attachment_id=None)
            session.busy = True
            finish.set()
            await task
        session.interrupt.assert_not_called()
        session.submit_hud.assert_not_awaited()
        session.record_chat.assert_not_called()

    async def test_routing_feedback_does_not_interrupt_new_directive(self):
        import asyncio
        from unittest.mock import patch

        session = self.session()
        runtime = session.hub.runtime
        runtime.db.add_message = Mock(return_value={"id": "message"})
        entered, finish = asyncio.Event(), asyncio.Event()

        async def broadcast(*args):
            entered.set()
            await finish.wait()
        runtime.broadcast, runtime.route_mentions = broadcast, AsyncMock()
        with patch("partyline.desktop_drive_voice_bridge.MessageResponse.model_validate",
                   return_value=Mock()), \
                patch("partyline.desktop_drive_voice_bridge.MessageEvent", return_value="event"):
            task = asyncio.create_task(deliver_voice_to_agent(session, "hello"))
            await entered.wait()
            session.busy = True
            finish.set()
            await task
        runtime.route_mentions.assert_awaited_once()
        session.hud.assert_not_awaited()

    async def test_transcription_feedback_does_not_interrupt_new_directive(self):
        import asyncio
        from unittest.mock import patch

        from partyline.desktop_drive_stt import RealtimeSTTError
        from partyline.desktop_drive_voice_bridge import transcribe_for_agent

        for outcome in ("hello", "", RealtimeSTTError("unavailable")):
            session = self.session()
            session.device = {"owner_id": "u"}
            entered, finish = asyncio.Event(), asyncio.Event()

            async def transcribe(*args, entered=entered, finish=finish, outcome=outcome, **kwargs):
                entered.set()
                await finish.wait()
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome
            with patch("partyline.desktop_drive_voice_bridge.DriveSettings.load"), \
                    patch("partyline.desktop_drive_voice_bridge.transcribe_drive_audio", transcribe):
                task = asyncio.create_task(transcribe_for_agent(session, b"audio"))
                await entered.wait()
                session.hud.reset_mock()
                session.busy = True
                finish.set()
                await task
            session.hud.assert_not_awaited()

    async def test_stream_final_keeps_grant_of_audio_after_takeover(self):
        import asyncio
        from unittest.mock import patch

        from partyline.desktop_drive_audio_stream import SessionAudioBridge
        from partyline.desktop_drive_protocol import Audio

        session = self.session()
        session.id, session.device = "sid", {"owner_id": "u"}
        session.status, session.text, session.caption = "idle", "", ""
        session.record_usage, session.set_caption = Mock(), AsyncMock()
        session.submit_hud = AsyncMock()
        bridge = session.audio_stream = SessionAudioBridge(session)
        streams, ready = [], asyncio.Event()

        class Stream:
            closed, has_pending_audio = False, False

            async def start(self):
                ready.set()

            async def send_audio(self, *args, **kwargs):
                pass

            async def close(self):
                self.closed = True

        def factory(settings, **callbacks):
            stream = Stream()
            stream.callbacks = callbacks
            streams.append(stream)
            return stream

        meta = Audio(session_id="sid", sample_rate=16000, channels=1, format="pcm16",
                     final=False, stream=True)
        with patch("partyline.desktop_drive_audio_stream.DriveSettings.load") as load, \
                patch("partyline.desktop_drive_audio_stream.realtime_ready", return_value=True), \
                patch("partyline.desktop_drive_audio_stream.live_callbacks", return_value={}), \
                patch("partyline.desktop_drive_audio_stream.create_realtime_stream", factory):
            load.return_value.realtime_stt_model = "test"
            await bridge.handle_chunk(meta, b"audio")
            await asyncio.wait_for(ready.wait(), 1)
            session.owner = SimpleNamespace(attachment_id=None)
            session.busy = True
            await streams[0].callbacks["on_final"]("open menu")
            session.interrupt.assert_not_called()
            session.submit_hud.assert_not_awaited()
            await bridge.handle_chunk(meta, b"next")
            reset = bridge._reset_task
            await asyncio.wait_for(reset, 1)
            self.assertTrue(streams[0].closed)
            ready.clear()
            await bridge.handle_chunk(meta, b"new")
            await asyncio.wait_for(ready.wait(), 1)
            self.assertEqual(len(streams), 2)
            await bridge.close()

    async def test_confirmed_stop_survives_later_chatter(self):
        import asyncio
        from unittest.mock import patch

        from partyline.desktop_drive_audio_stream import SessionAudioBridge
        from partyline.desktop_drive_voice_bridge import confirmed_voice_stop

        session = self.session()
        session.id, session.device = "sid", {"owner_id": "u"}
        session.held, session.awaiting_input, session.latest = {"w"}, False, None
        session.status, session.text, session.caption, session.busy = "driving", "Working", "", True
        session.conversation_history = Mock(return_value=[])
        session.record_usage, session.submit_hud = Mock(), AsyncMock()
        bridge = session.audio_stream = SessionAudioBridge(session)
        entered, finish, stops = asyncio.Event(), asyncio.Event(), []

        async def release():
            entered.set()
            await finish.wait()
        session.release_keys = release

        def confirm(*args):
            task = confirmed_voice_stop(*args)
            stops.append(task)
            return task
        with patch("partyline.desktop_drive_audio_stream.DriveSettings.load"), \
                patch("partyline.desktop_drive_audio_stream.confirmed_voice_stop", confirm), \
                patch("partyline.desktop_drive_audio_stream.evaluate_addressed",
                      AsyncMock(return_value=False)):
            bridge._enqueue_hands_free(text="stop")
            await asyncio.wait_for(entered.wait(), 1)
            bridge._enqueue_hands_free(text="side chatter")
            await bridge._hf_worker
            finish.set()
            await asyncio.wait_for(stops[0], 1)
        session.record_chat.assert_called_once_with("user", "stop", "message")
        session.submit_hud.assert_not_awaited()
        self.assertEqual(session.owner.attachment_id, "a")

    async def test_confirmed_stop_does_not_interrupt_after_takeover_before_start(self):
        from partyline.desktop_drive_voice_bridge import confirmed_voice_stop

        session = self.session()
        session.busy = True
        original = session.owner
        task = confirmed_voice_stop(session, "stop", original)
        session.owner = SimpleNamespace(attachment_id=None)
        session.queued = {"text": "human follow-up"}
        await task
        self.assertEqual(session.queued, {"text": "human follow-up"})
        session.interrupt.assert_not_called()
        session.hud.assert_not_awaited()
        session.record_chat.assert_not_called()
