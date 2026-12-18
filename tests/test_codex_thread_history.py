"""Resumed Codex: compaction and live activity read from the thread store."""

import sqlite3
import time
import unittest
from contextlib import closing
from unittest.mock import AsyncMock, patch

from partyline.adapters.bundled.codex.adapter import PartylineAdapter
from partyline.adapters.receipts import BEGAN, ENDED
from tests import test_codex_adapter as base
from tests.adapter_event_clock import install as event_clock


class ResumedStoreSignalsTest(unittest.IsolatedAsyncioTestCase):
    setUp = base.CodexThreadHistoryTest.setUp
    write_store = base.CodexThreadHistoryTest.write_store
    item = staticmethod(base.CodexThreadHistoryTest.item)
    run_tail = base.CodexThreadHistoryTest.run_tail

    def ms(self, offset: float) -> int:
        return int((self.spawned_at + offset) * 1000)

    def compaction(self, ident: str, offset: float) -> tuple:
        return self.item(ident, "contextCompaction",
                         {"type": "contextCompaction", "id": ident}, at_ms=self.ms(offset))

    async def test_post_spawn_compaction_counts_once_across_polls_and_is_not_speech(self):
        noted = AsyncMock()
        self.adapter.att["on_compaction"] = noted
        self.write_store(items=[self.compaction("c1", 1)])
        polls = 0

        async def keep_polling(*_a, **_k):
            nonlocal polls
            polls += 1
            self.write_store_extra(f"n{polls}")  # bumps data_version: a real re-read
            if polls == 3:
                self.adapter._alive = False

        with patch.object(self.adapter, "wait_for_change", new=keep_polling):
            self.assertTrue(await self.th.tail_thread_history(
                self.adapter, self.home, "thread-1", timeout=0.0))
        self.assertEqual(polls, 3)
        noted.assert_awaited_once_with("auto")
        self.assertEqual(self.messages, [])

    def write_store_extra(self, ident: str) -> None:
        db = sqlite3.connect(self.db_path)
        db.execute("INSERT INTO thread_items VALUES(?,?,?,?,?,?)",
                   ("thread-1", "turn-1", ident, self.ms(1), "{}", "sleep"))
        db.commit()
        db.close()

    async def test_compaction_inside_the_lookback_but_before_spawn_is_ignored(self):
        noted = AsyncMock()
        self.adapter.att["on_compaction"] = noted
        self.write_store(items=[self.compaction("c1", -2)])
        await self.run_tail()
        noted.assert_not_awaited()

    async def test_compaction_without_the_callback_is_harmless(self):
        self.write_store(items=[self.compaction("c1", 1)])
        self.assertTrue(await self.run_tail())
        self.assertEqual(self.messages, [])

    async def test_compaction_precedes_the_turn_end_in_the_same_snapshot(self):
        events = []

        async def compacted(trigger):
            events.append(f"compaction:{trigger}")

        async def boundary(att, event):
            events.append("ended" if event == ENDED else "began")

        self.adapter.att["on_compaction"] = compacted
        self.write_store(items=[self.compaction("c1", 1)],
                         turns=[("thread-1", "turn-1", "completed", int(self.spawned_at), None)])
        with patch.object(self.th, "receipt", boundary):
            await self.run_tail()
        self.assertEqual(events, ["compaction:auto", "began", "ended"])

    async def test_a_writer_commit_between_reads_cannot_split_compaction_from_turn_end(self):
        events = []

        async def compacted(trigger):
            events.append("compaction")

        async def boundary(att, event):
            events.append("ended" if event == ENDED else "began")

        self.adapter.att["on_compaction"] = compacted
        self.write_store(turns=[("thread-1", "turn-1", "inProgress", int(self.spawned_at), None)])
        writer = sqlite3.connect(self.db_path)
        self.addCleanup(writer.close)
        writer.execute("PRAGMA journal_mode=WAL")
        real_fetch_items = self.th.fetch_items
        landed = []

        def fetch_then_commit(*args):
            rows = real_fetch_items(*args)
            if not landed:  # one commit lands between the item read and the turn read
                landed.append(True)
                writer.execute("INSERT INTO thread_items VALUES(?,?,?,?,?,?)",
                               ("thread-1", "turn-1", "c1", self.ms(1),
                                '{"type": "contextCompaction"}', "contextCompaction"))
                writer.execute("UPDATE thread_turns SET status='completed'")
                writer.commit()
            return rows

        polls = 0

        async def two_polls(*_a, **_k):
            nonlocal polls
            polls += 1
            if polls == 2:
                self.adapter._alive = False

        with (patch.object(self.th, "receipt", boundary),
              patch.object(self.th, "fetch_items", fetch_then_commit),
              patch.object(self.adapter, "wait_for_change", new=two_polls)):
            await self.th.tail_thread_history(self.adapter, self.home, "thread-1", timeout=0.0)
        self.assertEqual(events, ["began", "compaction", "ended"])

    async def assert_turn_events(self, steps, *, final_items=()):
        self.write_store()
        events = []

        async def boundary(_att, event):
            events.append(event)

        async def compacted(trigger):
            events.append(f"compaction:{trigger}")

        def snapshots():
            for index, (turn, offset, status, expected) in enumerate(steps):
                with closing(sqlite3.connect(self.db_path)) as db, db:
                    db.execute("INSERT OR REPLACE INTO thread_turns VALUES(?,?,?,?,?)",
                               ("thread-1", turn, status, int(self.spawned_at) + offset, None))
                    if index == len(steps) - 1:
                        db.executemany("INSERT INTO thread_items VALUES(?,?,?,?,?,?)", final_items)
                yield expected

        changes = snapshots()
        expected = next(changes)

        async def advance(*_a, **_k):
            nonlocal expected
            self.assertEqual(events, expected)
            events.clear()
            expected = next(changes, None)
            if expected is None:
                self.adapter._alive = False

        self.adapter.att["on_compaction"] = compacted
        with (patch.object(self.th, "receipt", boundary),
              patch.object(self.adapter, "wait_for_change", new=advance)):
            await self.th.tail_thread_history(self.adapter, self.home, "thread-1")

    async def test_overlapping_turns_end_after_outer_compaction(self):
        await self.assert_turn_events([
            ("turn-1", 0, "inProgress", [BEGAN]),
            ("inner", 1, "inProgress", []),
            ("inner", 1, "completed", []),
            ("turn-1", 0, "completed", ["compaction:auto", ENDED]),
        ], final_items=[self.compaction("c1", 3)])

    async def test_inner_turns_can_complete_out_of_order(self):
        await self.assert_turn_events([
            ("outer", 0, "inProgress", [BEGAN]),
            ("first", 1, "inProgress", []),
            ("second", 2, "inProgress", []),
            ("second", 2, "completed", []),
            ("first", 1, "completed", []),
            ("outer", 0, "completed", [ENDED]),
        ])

    async def test_fast_turn_only_emits_receipts_when_idle(self):
        await self.assert_turn_events([
            ("first", 0, "completed", [BEGAN, ENDED]),
            ("outer", 1, "inProgress", [BEGAN]),
            ("inner", 2, "completed", []),
            ("outer", 1, "completed", [ENDED]),
        ])

    async def test_sequential_turns_each_emit_receipts(self):
        await self.assert_turn_events([
            ("first", 0, "inProgress", [BEGAN]),
            ("first", 0, "completed", [ENDED]),
            ("second", 1, "inProgress", [BEGAN]),
            ("second", 1, "completed", [ENDED]),
        ])

    async def test_interrupted_and_failed_turns_end_activity(self):
        await self.assert_turn_events([
            ("first", 0, "inProgress", [BEGAN]),
            ("first", 0, "interrupted", [ENDED]),
            ("second", 1, "inProgress", [BEGAN]),
            ("second", 1, "failed", [ENDED]),
        ])

    async def test_post_spawn_tool_and_thinking_rows_report_activity(self):
        labels = []
        self.adapter.att["on_activity"] = AsyncMock(side_effect=labels.append)
        rows = [
            ("r1", "reasoning", {"type": "reasoning"}),
            ("x1", "commandExecution", {"type": "commandExecution", "command": "secret"}),
            ("f1", "fileChange", {"type": "fileChange"}),
            ("m1", "mcpToolCall", {"type": "mcpToolCall", "server": "s", "tool": "lookup"}),
            ("m2", "mcpToolCall", {"type": "mcpToolCall"}),
            ("w1", "webSearch", {"type": "webSearch"}),
            ("c1", "collabAgentToolCall", {"type": "collabAgentToolCall"}),
            ("i1", "imageView", {"type": "imageView"}),
            ("u1", "userMessage", {"type": "userMessage", "content": []}),
            ("s1", "sleep", {"type": "sleep"}),
        ]
        self.write_store(items=[
            self.item(ident, kind, body, at_ms=self.ms(1 + n / 100))
            for n, (ident, kind, body) in enumerate(rows)])
        await self.run_tail()
        self.assertEqual(labels, ["thinking", "command", "edit", "lookup", "tool",
                                  "search", "agent", "image"])
        self.assertEqual(self.messages, [])

    async def test_pre_spawn_activity_is_ignored_and_speech_follows_activity(self):
        order = []

        async def activity(label):
            order.append(f"activity:{label}")

        self.adapter.att["on_activity"] = activity
        post = self.adapter.post

        async def spoke(sender, sender_type, body):
            order.append(f"speech:{body}")
            await post(sender, sender_type, body)

        self.adapter.post = spoke
        self.write_store(items=[
            self.item("old", "reasoning", {"type": "reasoning"}, at_ms=self.ms(-2)),
            self.item("new", "commandExecution", {"type": "commandExecution"},
                      at_ms=self.ms(1)),
            self.item("a1", "agentMessage", {"type": "agentMessage", "text": "done"},
                      at_ms=self.ms(2)),
        ])
        await self.run_tail()
        self.assertEqual(order, ["activity:command", "speech:done"])


class FreshRolloutCompactionTest(unittest.IsolatedAsyncioTestCase):
    async def run_records(self, records, noted):
        async def post(*_a):
            return None

        async def on_status(_status):
            return None

        att = {"command": ["codex"], "cli_session": "s", "name": "terra",
               "resume": False, "on_compaction": noted}
        adapter = PartylineAdapter(att, post, on_status)
        event_clock(adapter)
        adapter.alive = lambda: True
        adapter._fresh = lambda _timestamp: True
        adapter._find_rollout = lambda: "rollout.jsonl"
        adapter.send_keys = AsyncMock()

        async def tail(_path, handle):
            for record in records:
                await handle(record)

        adapter._tail_jsonl = tail
        with (patch("partyline.adapters.bundled.codex.adapter.asyncio.sleep", AsyncMock()),
              patch("builtins.open", side_effect=OSError)):
            await adapter._run()

    async def test_compacted_record_counts_once_even_with_a_completed_item_twin(self):
        noted = AsyncMock()
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
        compacted = {"timestamp": stamp, "type": "compacted",
                     "payload": {"message": "", "replacement_history": []}}
        twin = {"timestamp": stamp, "type": "event_msg",
                "payload": {"type": "item_completed",
                            "item": {"type": "ContextCompaction", "id": "c1"}}}
        await self.run_records([compacted, twin], noted)
        noted.assert_awaited_once_with("auto")


if __name__ == "__main__":
    unittest.main()
