import asyncio
import json
import os
from unittest.mock import patch

import httpx

from partyline.desktop_drive_commands import MAX_TURNS
from partyline.desktop_drive_protocol import Ack, decode_binary
from tests.test_desktop_drive_engine import EngineTestCase, frame


class EngineStreamTests(EngineTestCase):
    async def test_truncated_action_is_never_dispatched(self):
        async def broken_stream(*args):
            yield "cli"
            raise httpx.RemoteProtocolError("truncated")

        with patch("partyline.desktop_drive_loop.stream_plan", broken_stream), \
                patch.object(self.session, "frame_for_turn", return_value=self.session.latest) as capture:
            result = await self.session.run(text="select the option")
        self.assertEqual(result.status, "error")
        self.assertFalse(any(msg["type"] == "drive_cmd" for msg in self.sent))
        capture.assert_awaited_once()

        async def malformed_stream(*args):
            yield "cli"
            yield "ck 10"

        with patch("partyline.desktop_drive_loop.stream_plan", malformed_stream), \
                patch.object(self.session, "frame_for_turn", return_value=self.session.latest):
            result = await self.session.run(text="select the option")
        self.assertEqual(result.status, "error")
        self.assertFalse(any(msg["type"] == "drive_cmd" for msg in self.sent))

    async def test_final_done_without_trailing_newline_and_markdown_fences(self):
        async def plan(*args):
            yield '```text\nclick 10 20\ndone "Opened it"\n```'

        with patch("partyline.desktop_drive_loop.stream_plan", plan):
            result = await self.session.run(text="open item")
        self.assertTrue(result.ok)
        self.assertEqual(result.summary, "Opened it")
        self.assertEqual([a["verb"] for a in result.actions], ["click"])

        async def bare_done(*args):
            yield 'done "Finished without newline"'

        with patch("partyline.desktop_drive_loop.stream_plan", bare_done):
            result = await self.session.run(text="finish it")
        self.assertTrue(result.ok)
        self.assertEqual(result.summary, "Finished without newline")

    async def test_done_line_still_fails_if_openai_stream_is_incomplete_or_truncated(self):
        self.hub.runtime.db.get_setting.return_value = json.dumps({
            "planner_model": "openai:gpt-6-luna",
            "decision_model": "local",
        })
        incomplete_sse = (
            'event: response.output_text.delta\n'
            'data: {"type":"response.output_text.delta","delta":"done \\"Done\\"\\n"}\n\n'
            'event: response.incomplete\n'
            'data: {"type":"response.incomplete"}\n\n'
        )
        truncated_sse = (
            'event: response.output_text.delta\n'
            'data: {"type":"response.output_text.delta","delta":"done \\"Done\\"\\n"}\n\n'
        )
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}):
            for sse in (incomplete_sse, truncated_sse):
                client = httpx.AsyncClient(
                    transport=httpx.MockTransport(lambda _r, text=sse: httpx.Response(200, text=text))
                )
                with patch("partyline.desktop_drive_loop.httpx.AsyncClient", return_value=client):
                    result = await self.session.run(text="finish cleanly")
                self.assertFalse(result.ok)
                self.assertEqual(result.status, "error")

            complete_sse = (
                'event: response.output_text.delta\n'
                'data: {"type":"response.output_text.delta","delta":"done \\"Opened it\\""}\n\n'
                'event: response.completed\n'
                'data: {"type":"response.completed"}\n\n'
            )
            client = httpx.AsyncClient(
                transport=httpx.MockTransport(lambda _r: httpx.Response(200, text=complete_sse))
            )
            with patch("partyline.desktop_drive_loop.httpx.AsyncClient", return_value=client):
                result = await self.session.run(text="finish cleanly")
            self.assertTrue(result.ok)
            self.assertEqual(result.summary, "Opened it")

    async def test_frame_for_turn_clears_changed_and_waits_for_fresh_frame(self):
        self.assertTrue(self.session.changed.is_set())
        first = await self.session.frame_for_turn(0)
        self.assertEqual(first[0].seq, 1)
        self.assertFalse(self.session.changed.is_set())

        async def deliver_later():
            await asyncio.sleep(0.02)
            self.session.frame(decode_binary(frame(self.session.id, 2))[0], b"post-action")

        delivery = asyncio.create_task(deliver_later())
        second = await self.session.frame_for_turn(1)
        await delivery
        self.assertEqual((second[0].seq, second[1]), (2, b"post-action"))
        self.assertFalse(self.session.changed.is_set())

    async def test_action_ack_is_the_frame_freshness_boundary(self):
        self.ack = None
        task = asyncio.create_task(self.session.run(text="click"))
        await asyncio.wait_for(self.command.wait(), 1)
        self.session.frame(*decode_binary(frame(self.session.id, 2)))
        self.session.ack(Ack(**self.sent[-1], ok=True))
        self.assertFalse(self.session.changed.is_set())
        # A new frame can land before the command task wakes.
        self.session.frame(*decode_binary(frame(self.session.id, 3)))
        self.assertTrue((await task).ok)
        self.assertTrue(self.session.changed.is_set())
        self.assertEqual((await self.session.frame_for_turn(1))[0].seq, 3)
        self.session.changed.clear()
        with patch.object(self.session.changed, "wait", side_effect=TimeoutError) as wait:
            self.assertEqual((await self.session.frame_for_turn(2))[0].seq, 3)
            wait.assert_awaited_once()

    async def test_limits(self):
        async def plan(*args):
            yield "move 0 0\n" * 20

        with patch("partyline.desktop_drive_loop.stream_plan", plan), \
                patch.object(self.session, "frame_for_turn", return_value=self.session.latest):
            result = await self.session.run(text="keep moving")
        self.assertFalse(result.ok)
        self.assertEqual(len(result.actions), 6 * MAX_TURNS)

    async def test_plain_text_fallback_and_invalid_action_fail_closed(self):
        async def plain_reply(*args):
            yield "Yes, I can hear you clearly.\n"

        with patch("partyline.desktop_drive_loop.stream_plan", plain_reply), \
                self.assertLogs("partyline.desktop_drive_loop", level="WARNING") as logs:
            res = await self.session.run(text="can you hear me?")
        self.assertTrue(res.ok)
        self.assertEqual(res.status, "done")
        self.assertEqual(res.actions, [])
        self.assertEqual(res.summary, "Yes, I can hear you clearly.")
        self.assertEqual(self.session.active_overlay["text"], "Yes, I can hear you clearly.")
        self.assertTrue(any("verb='<unknown>'" in line for line in logs.output))
        self.assertFalse(any("Yes" in line or "clearly" in line for line in logs.output))

        # Resilient search turn with float coords, uppercase verb, unquoted type, quoted key, spaced combo.
        async def search_turn(*args):
            yield "Click 40.4 20.6\n"
            yield "press ctrl + l\n"
            yield "type zebras\n"
            yield 'press "enter"\n'
            yield "done Searched for zebras\n"

        with patch("partyline.desktop_drive_loop.stream_plan", search_turn):
            res = await self.session.run(text="search for zebras")
        self.assertTrue(res.ok)
        self.assertEqual(res.summary, "Searched for zebras")
        self.assertEqual(res.actions, [
            {"verb": "click", "args": {"x": 40, "y": 21, "button": "left"}},
            {"verb": "press", "args": {"key": "ctrl+l"}},
            {"verb": "type", "args": {"text": "zebras"}},
            {"verb": "press", "args": {"key": "enter"}},
        ])

        # Invalid action syntax (including tab-separated and malformed quotes) and mixed prose fail closed.
        for bad_turn in (
            "click bad coords\n",
            "click\tbad coords\n",
            'type "unterminated\n',
            'overlay {"color": "notacolor"}\n',
            "press ;rm -rf\n",
            '{"color": "red"}\n',
            "Sure, clicking now:\nclick 10 20\n",
            "click 10 20\nNow waiting for the page\n",
        ):
            async def bad_plan(*args, bad_turn=bad_turn):
                yield bad_turn

            with patch("partyline.desktop_drive_loop.stream_plan", bad_plan):
                res = await self.session.run(text="do the thing")
            self.assertFalse(res.ok, bad_turn)
            self.assertEqual(res.status, "error", bad_turn)
            self.assertEqual(
                res.summary,
                "Planner reply could not be understood as desktop commands.",
                bad_turn,
            )
