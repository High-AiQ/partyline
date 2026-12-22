import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from partyline.desktop_drive_voice_bridge import deliver_voice_to_agent, interrupt_for_voice, is_agent_owned


class VoiceBridgeTests(unittest.IsolatedAsyncioTestCase):
    def session(self):
        owner = SimpleNamespace(attachment_id="a", conv_id="c", user_id="u", owner_label="agent",
                                valid=Mock(return_value=True))
        db = SimpleNamespace(get_attachment=Mock(return_value={"name": "agent"}),
                             get_user=Mock(return_value={"username": "person"}))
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
            "c", "person", "user", "@agent [desktop voice stop] stop")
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
