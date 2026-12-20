"""Quote targets across transcript, wire and durable history."""

import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import WebSocketDisconnect

from partyline.adapters.briefing import format_digest
from partyline.db import Db
from partyline.resume_backlog import addressed_backlog
from partyline.runtime import ChatRuntime
from partyline.solo_line import addressed
from tests.test_solo_line import Recorder


class ReplyTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Db(f"{tmp.name}/test.db")
        self.addCleanup(self.db.close)
        self.db.create_conversation("line", "Line")
        self.runtime = ChatRuntime(self.db)
        for name in ("one", "two"):
            self.db.add_attachment(name, "line", name, "fake", ["fake"], tmp.name, "owner")
            self.db.set_attachment_status(name, "running", "owner")
            self.runtime.live[name] = Recorder(self.db.get_attachment(name))
        self.target = self.db.add_message("line", "one", "agent", "older\n   topic")

    def test_upgrade_and_reopen(self):
        self.db._exec("ALTER TABLE messages DROP COLUMN reply_to_message_id")
        for _ in range(2):
            reopened = Db(self.db.path)
            try:
                self.assertIsNone(reopened.message_by_id("line", 1)["reply_to_message_id"])
            finally:
                reopened.close()

    async def test_wire_error_then_hydrated_broadcast_and_wake(self):
        ws = AsyncMock()
        ws.receive_json.side_effect = [
            {"type": "hello"}, {"body": "wrong", "reply_to_message_id": 404},
            {"body": "answer", "reply_to_message_id": 1}, WebSocketDisconnect(),
        ]
        with patch("partyline.runtime.hello_payload", return_value={"type": "hello"}), \
                patch("partyline.docker_workloads.inventory.kick"):
            await self.runtime.websocket(ws, "line", "human", "build", "version")
        events = [call.args[0] for call in ws.send_json.await_args_list]
        self.assertEqual(events[-2]["type"], "error")
        reply = events[-1]["message"]
        self.assertEqual(reply["reply_to"]["preview"], "older topic")
        self.assertEqual(reply["reply_to_message_id"], 1)
        self.assertEqual(self.runtime.live["one"].wakes, 1)
        self.assertEqual(self.runtime.live["two"].wakes, 0)
        self.assertIn('[human #2 (replying to #1 by one: "older topic")]: answer',
                      format_digest(self.runtime.live["one"].delivered))

    async def test_solo_listener_receives_replies_to_people_and_departed_agents(self):
        self.db.set_attachment_status("one", "exited", "owner")
        self.runtime.live.pop("one")
        listener = self.runtime.live["two"]
        human = self.db.add_message("line", "reader", "human", "question")
        for target in (human, self.target):
            with self.subTest(sender=target["sender"]):
                before = listener.wakes
                reply = await self.runtime.post_message("line", "author", "human", "answer", target["id"])
                self.assertEqual(listener.wakes, before + 1)
                self.assertEqual(listener.delivered[-1]["id"], reply["id"])
                self.assertTrue(addressed(self.db, listener.att, [reply]))
                self.assertIn(reply["id"], [m["id"] for m in addressed_backlog(self.runtime, listener.att)])
        await self.runtime.post_message("line", "author", "human", "@one check", human["id"])
        self.assertEqual(listener.wakes, 2)

    def test_solo_resume_keeps_earlier_replies_even_after_target_deletion(self):
        self.db._exec("DELETE FROM attachments WHERE id='one'")
        self.db.set_attachment_status("two", "exited", "owner")
        reply = self.db.add_message("line", "author", "human", "answer", self.target["id"])
        self.db._exec("DELETE FROM messages WHERE id=?", (self.target["id"],))
        self.db.add_message("line", "author", "human", "later")
        pending = addressed_backlog(self.runtime, self.db.get_attachment("two"))
        self.assertIn(reply["id"], [m["id"] for m in pending])

    async def test_explicit_addresses_override_and_self_never_wakes(self):
        for body in ("ask @two", "two: check"):
            await self.runtime.post_message("line", "human", "human", body, 1)
        await self.runtime.post_message("line", "one", "agent", "my note", 1)
        self.assertEqual(self.runtime.live["one"].wakes, 0)
        self.assertEqual(self.runtime.live["two"].wakes, 2)

    async def test_transcript_recency_visibility_and_older_reply(self):
        post = self.runtime.post_callback("two", "line", "owner")
        hidden = self.db.add_message("line", "one", "agent", "private")
        self.db._exec("UPDATE messages SET audience_attachment_id='one' WHERE id=?", (hidden["id"],))
        notice = self.db.add_message("line", "system", "system", "notice")
        self.assertTrue(format_digest([notice]).startswith("[system]: notice"))
        await post("two", "agent", "[REPLY:#1]\nsequential")
        latest = self.db.list_messages("line")[-1]
        self.assertEqual(latest["body"], "sequential")
        self.assertIsNone(latest["reply_to_message_id"])
        await post("two", "agent", "[Reply:#1]  revisiting")
        latest = self.db.list_messages("line")[-1]
        self.assertEqual(latest["body"], "revisiting")
        self.assertEqual(latest["reply_to"]["id"], 1)
        self.assertEqual(self.runtime.live["one"].wakes, 1)
        for target in (hidden["id"], notice["id"], 99999, "9" * 5000):
            await post("two", "agent", f"[reply:#{target}] keep")
            latest = self.db.list_messages("line")[-1]
            self.assertIsNone(latest["reply_to"])
            self.assertEqual(latest["body"], "keep")
        for text in ("[reply:#1]  ", "[reply:#1]joined", "example [reply:#1] text"):
            await post("two", "agent", text)
            self.assertEqual(self.db.list_messages("line")[-1]["body"], text)
        await self.runtime.post_callback("one", "line", "owner")("one", "agent", "[reply:#2] answer")
        latest = self.db.list_messages("line")[-1]
        self.assertEqual(latest["reply_to_message_id"], hidden["id"])
        self.assertTrue(latest["reply_to"]["unavailable"])
        self.assertNotIn("private", format_digest([latest]))

    def test_preview_is_bounded_and_disappears_with_target(self):
        self.db._exec("UPDATE messages SET body=? WHERE id=1", ("word " * 100,))
        reply = self.db.add_message("line", "human", "human", "a", 1)
        self.assertLessEqual(len(reply["reply_to"]["preview"]), 150)
        self.assertTrue(reply["reply_to"]["preview"].endswith("…"))
        self.db._exec("DELETE FROM messages WHERE id=1")
        self.assertTrue(self.db.message_by_id("line", reply["id"])["reply_to"]["unavailable"])
