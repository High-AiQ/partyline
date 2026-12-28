import asyncio
import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

from partyline.desktop_drive_commands import MAX_ACTIONS, MAX_TURNS, STAGNANT_NUDGE
from partyline.desktop_drive_loop import _STAGNANT_ASK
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

    async def test_dispatch_is_the_boundary_for_judging_what_an_action_did(self):
        verdict = SimpleNamespace(step_done=True, replan=False, summary="Judged done")
        send = self.session.device["socket"].send_json
        for name, before_dispatch, summary in (("frame before the ACK", False, "Judged done"),
                                               ("frame before the dispatch", True, "planned")):
            with self.subTest(name):
                self.session.latest = None
                self.session.frame(*decode_binary(frame(self.session.id, 1)))
                turns = 0

                def repaint():
                    self.session.frame(decode_binary(frame(self.session.id, 2))[0], b"repainted")

                async def send_json(message, during=not before_dispatch, repaint=repaint):
                    if message["type"] == "drive_cmd" and during:
                        repaint()
                    await send(message)

                async def plan(*_args, before=before_dispatch, repaint=repaint):
                    nonlocal turns
                    turns += 1
                    if turns > 1:
                        yield 'done "planned"\n'
                        return
                    if before:
                        repaint()
                    yield "click 10 20\n"

                self.session.device["socket"].send_json = send_json
                latest = AsyncMock(side_effect=lambda _turn: self.session.latest)
                with patch("partyline.desktop_drive_loop.stream_plan", plan), \
                        patch.object(self.session, "frame_for_turn", latest), \
                        patch("partyline.desktop_drive_loop.evaluate_step",
                              AsyncMock(return_value=verdict)) as judge:
                    result = await self.session.run(text="click the button")
                self.assertEqual((result.ok, result.summary), (True, summary))
                self.assertEqual(self.session.ack_seq, 2)
                self.assertEqual(self.session.dispatch_seq, 2 if before_dispatch else 1)
                self.assertEqual(judge.await_count, 0 if before_dispatch else 1)

    async def test_limits(self):
        turn = 0

        async def plan(*args):
            nonlocal turn
            turn += 1
            yield f"move {turn % 2 * 90} 0\n" * 20

        with patch("partyline.desktop_drive_loop.stream_plan", plan), \
                patch.object(self.session, "frame_for_turn", return_value=self.session.latest):
            result = await self.session.run(text="keep moving")
        self.assertFalse(result.ok)
        self.assertEqual(len(result.actions), MAX_ACTIONS * MAX_TURNS)

    async def test_frame_for_turn_waits_0_20s_timeout_and_wakes_immediately(self):
        self.session.changed.clear()
        timeouts = []

        async def fake_wait_for(coro, timeout):
            timeouts.append(timeout)
            coro.close()
            raise TimeoutError

        with patch("partyline.desktop_drive_session.asyncio.wait_for", fake_wait_for):
            stale = await self.session.frame_for_turn(1)
            await self.session.frame_for_turn(1, timeout=0.35)
        self.assertEqual(stale[0].seq, 1)
        self.assertEqual(timeouts, [0.2, 0.35])

        # Immediate wake when a fresh frame arrives before timeout.
        loop = asyncio.get_running_loop()
        loop.call_soon(self.session.frame, decode_binary(frame(self.session.id, 2))[0], b"fast")
        fresh = await self.session.frame_for_turn(1)
        self.assertEqual((fresh[0].seq, fresh[1]), (2, b"fast"))
        self.assertFalse(self.session.changed.is_set())

    async def test_turn_prompt_tracks_screen_changed_across_turns(self):
        prompts = []

        async def plan(_client, _settings, prompt, _jpeg):
            prompts.append(json.loads(prompt))
            if len(prompts) == 1:
                yield "press ctrl+t\n"
            elif len(prompts) == 2:
                yield "click 10 20\n"
                self.session.frame(decode_binary(frame(self.session.id, 2))[0], b"after-click")
            else:
                yield 'done "Finished"\n'

        async def fake_frame_for_turn(_turn):
            return self.session.latest

        with patch("partyline.desktop_drive_loop.stream_plan", plan), \
                patch.object(self.session, "frame_for_turn", fake_frame_for_turn):
            res = await self.session.run(text="open a tab and click")
        self.assertTrue(res.ok)
        self.assertNotIn("screen_changed", prompts[0])
        self.assertIs(prompts[1]["screen_changed"], False)
        self.assertIs(prompts[2]["screen_changed"], True)

    async def test_stagnant_repeat_circuit_breaker_and_changing_frames_allowed(self):
        # 1a. First stagnant trip sends STAGNANT_NUDGE once and lets the planner recover with done(...).
        nudge_prompts = []

        async def recover_after_nudge(_client, _settings, prompt, _jpeg):
            payload = json.loads(prompt)
            nudge_prompts.append(payload)
            if payload.get("continuation_nudge") == STAGNANT_NUDGE:
                yield 'done "Summarized from notes"\n'
            else:
                yield 'note "section"\nscroll 50 25 0 -10\n'

        with patch("partyline.desktop_drive_loop.stream_plan", recover_after_nudge), \
                patch.object(self.session, "frame_for_turn", return_value=self.session.latest) as f_turn:
            recovered = await self.session.run(text="read the article")
        self.assertTrue(recovered.ok)
        self.assertEqual(recovered.status, "done")
        self.assertFalse(recovered.needs_input)
        self.assertEqual(recovered.summary, "Summarized from notes")
        self.assertEqual(len(nudge_prompts), 4)
        self.assertNotIn("continuation_nudge", nudge_prompts[2])
        self.assertIs(nudge_prompts[3]["screen_changed"], False)
        self.assertEqual(nudge_prompts[3]["continuation_nudge"], STAGNANT_NUDGE)
        self.assertEqual(nudge_prompts[3]["notes"], ["section", "section", "section"])
        self.assertEqual([c.args[0] for c in f_turn.await_args_list], [0, 1, 2, 3, 0])

        # 1b. Ignoring STAGNANT_NUDGE and repeating again still pauses cleanly via _STAGNANT_ASK.
        repeat_prompts = []

        async def repeat_ctrl_t(_client, _settings, prompt, _jpeg):
            repeat_prompts.append(json.loads(prompt))
            yield "press ctrl+t\n"

        with patch("partyline.desktop_drive_loop.stream_plan", repeat_ctrl_t), \
                patch.object(self.session, "frame_for_turn", return_value=self.session.latest):
            res = await self.session.run(text="open a new tab")
        self.assertTrue(res.ok)
        self.assertEqual(res.status, "needs_input")
        self.assertTrue(res.needs_input)
        self.assertTrue(self.session.awaiting_input)
        self.assertEqual(res.summary, _STAGNANT_ASK)
        self.assertEqual(len(repeat_prompts), 6)
        self.assertEqual(len(res.actions), 6)
        self.assertEqual(repeat_prompts[3].get("continuation_nudge"), STAGNANT_NUDGE)
        self.assertNotIn("continuation_nudge", repeat_prompts[4])
        self.assertNotIn("continuation_nudge", repeat_prompts[5])
        self.assertEqual(self.session.active_overlay["text"], res.summary)
        overlays = [m for m in self.sent if m["type"] == "drive_overlay"]
        self.assertEqual(overlays[-1]["text"], res.summary)
        self.assertEqual(self.session.view()["messages"][-1]["kind"], "question")
        self.assertEqual(self.session.view()["messages"][-1]["text"], res.summary)

        # 2. Identical actions WITH changing frames (e.g. scrolling down a long page 4 times) are NOT blocked.
        self.session.awaiting_input = False
        scroll_turns = 0

        async def scroll_page(*args):
            nonlocal scroll_turns
            scroll_turns += 1
            if scroll_turns <= 4:
                yield "scroll 50 25 0 -5\n"
                self.session.frame(decode_binary(frame(self.session.id, 1 + scroll_turns))[0],
                                   f"page-{scroll_turns}".encode())
            else:
                yield 'done "Reached bottom"\n'

        async def fake_frame_for_turn(_turn):
            return self.session.latest

        with patch("partyline.desktop_drive_loop.stream_plan", scroll_page), \
                patch.object(self.session, "frame_for_turn", fake_frame_for_turn):
            res2 = await self.session.run(text="scroll to the bottom")
        self.assertTrue(res2.ok)
        self.assertEqual(res2.status, "done")
        self.assertFalse(res2.needs_input)
        self.assertEqual(res2.summary, "Reached bottom")
        self.assertEqual(len(res2.actions), 4)

        # 3. Switching to a different action on turn 3 resets the stagnant repeat streak.
        step = 0

        async def adapt_on_third(*args):
            nonlocal step
            step += 1
            if step <= 2:
                yield "press ctrl+t\n"
            elif step == 3:
                yield "click 20 10\n"
            else:
                yield 'done "Opened via button"\n'

        with patch("partyline.desktop_drive_loop.stream_plan", adapt_on_third), \
                patch.object(self.session, "frame_for_turn", fake_frame_for_turn):
            res3 = await self.session.run(text="open a new tab")
        self.assertTrue(res3.ok)
        self.assertEqual(res3.status, "done")
        self.assertFalse(res3.needs_input)
        self.assertEqual(res3.summary, "Opened via button")

    async def test_stagnant_breaker_checks_post_action_freshness_on_threshold_turn(self):
        # 1. Fresh frame delivered after the 3rd ACK before stream close must NOT trip the breaker.
        real_wait_for = asyncio.wait_for
        prompts = []

        async def fast_wait_for(coro, timeout):
            if timeout != 0.2 or self.session.changed.is_set():
                return await real_wait_for(coro, timeout)
            coro.close()
            raise TimeoutError

        async def third_turn_updates_before_close(_client, _settings, prompt, _jpeg):
            prompts.append(json.loads(prompt))
            if len(prompts) < 3:
                yield "scroll 50 25 0 -5\n"
            elif len(prompts) == 3:
                yield "scroll 50 25 0 -5\n"
                self.session.frame(decode_binary(frame(self.session.id, 2))[0], b"after-third")
            else:
                yield 'done "Scrolled"\n'

        with patch("partyline.desktop_drive_loop.stream_plan", third_turn_updates_before_close), \
                patch("partyline.desktop_drive_session.asyncio.wait_for", fast_wait_for):
            res = await self.session.run(text="scroll down the page")
        self.assertTrue(res.ok)
        self.assertEqual(res.status, "done")
        self.assertFalse(res.needs_input)
        self.assertEqual(res.summary, "Scrolled")
        self.assertEqual(len(res.actions), 3)
        self.assertIs(prompts[3]["screen_changed"], True)

        # 2. Fresh frame still in flight during the 3rd turn's 0.20s post-action wait must wake and continue.
        self.session.latest = None
        self.session.frame(*decode_binary(frame(self.session.id, 1)))
        wait_timeouts = []
        turns = 0

        async def wait_delivering_on_third(coro, timeout):
            if timeout != 0.2:
                return await real_wait_for(coro, timeout)
            wait_timeouts.append(timeout)
            if len(wait_timeouts) == 3:
                asyncio.get_running_loop().call_soon(
                    self.session.frame, decode_binary(frame(self.session.id, 2))[0], b"in-flight")
                return await real_wait_for(coro, timeout)
            coro.close()
            raise TimeoutError

        async def third_turn_in_flight(_client, _settings, prompt, _jpeg):
            nonlocal turns
            turns += 1
            if turns <= 3:
                yield "scroll 50 25 0 -5\n"
            else:
                self.assertIs(json.loads(prompt)["screen_changed"], True)
                yield 'done "Caught in-flight frame"\n'

        with patch("partyline.desktop_drive_loop.stream_plan", third_turn_in_flight), \
                patch("partyline.desktop_drive_session.asyncio.wait_for", wait_delivering_on_third):
            res2 = await self.session.run(text="scroll down the page again")
        self.assertTrue(res2.ok)
        self.assertEqual(res2.status, "done")
        self.assertFalse(res2.needs_input)
        self.assertEqual(res2.summary, "Caught in-flight frame")
        self.assertEqual(len(res2.actions), 3)
        # Exactly 3 post-action waits (turns 1, 2, and threshold turn 2->3); turn 3 skips redundant wait.
        self.assertEqual(wait_timeouts, [0.2, 0.2, 0.2])

    async def test_near_identical_pointer_repeat_trips_after_five_turns_even_with_changing_frames(self):
        prompts = []

        async def hover_jitter(_client, _settings, prompt, _jpeg):
            prompts.append(json.loads(prompt))
            turns = len(prompts)
            yield f"click {40 + turns} {20 + turns % 3}\n"
            self.session.frame(decode_binary(frame(self.session.id, 1 + turns))[0], b"hover")

        async def latest(_turn):
            return self.session.latest

        with patch("partyline.desktop_drive_loop.stream_plan", hover_jitter), \
                patch.object(self.session, "frame_for_turn", latest):
            res = await self.session.run(text="click the button")
        self.assertEqual((res.status, res.needs_input, len(prompts)), ("needs_input", True, 5))
        self.assertEqual(res.summary, _STAGNANT_ASK)
        self.assertFalse(any(p.get("continuation_nudge") == STAGNANT_NUDGE for p in prompts))
        self.assertEqual(len(res.actions), 5)

        # Page Down advancing twice then stalling at the bottom hits both thresholds on turn 5 ("repeat"
        # with an unchanged post-action frame) and still grants the single STAGNANT_NUDGE recovery turn.
        self.session.awaiting_input = False
        self.session.latest = None
        self.session.frame(*decode_binary(frame(self.session.id, 1)))
        bottom_prompts = []

        async def page_down_to_bottom(_client, _settings, prompt, _jpeg):
            payload = json.loads(prompt)
            bottom_prompts.append(payload)
            if payload.get("continuation_nudge") == STAGNANT_NUDGE:
                yield 'done "Summarized full article"\n'
                return
            turn_idx = len(bottom_prompts)
            yield f'note "page {turn_idx}"\npress pagedown\n'
            if turn_idx <= 2:
                self.session.frame(decode_binary(frame(self.session.id, 1 + turn_idx))[0],
                                   f"p-{turn_idx}".encode())

        with patch("partyline.desktop_drive_loop.stream_plan", page_down_to_bottom), \
                patch.object(self.session, "frame_for_turn", side_effect=latest) as f_turn:
            bottom_res = await self.session.run(text="read and summarize the article")
        self.assertTrue(bottom_res.ok)
        self.assertEqual(bottom_res.status, "done")
        self.assertFalse(bottom_res.needs_input)
        self.assertEqual(bottom_res.summary, "Summarized full article")
        self.assertEqual(len(bottom_prompts), 6)
        self.assertIs(bottom_prompts[5]["screen_changed"], False)
        self.assertEqual(bottom_prompts[5]["continuation_nudge"], STAGNANT_NUDGE)
        self.assertEqual(bottom_prompts[5]["notes"], ["page 1", "page 2", "page 3", "page 4", "page 5"])
        self.assertEqual([c.args[0] for c in f_turn.await_args_list], [0, 1, 2, 3, 4, 5, 0])

        # Pointer actions further apart than 24px, or a different button, never count as repeats.
        turns = 0

        async def spread(*args):
            nonlocal turns
            turns += 1
            yield f"click {(turns % 2) * 60} 10\n" if turns < 8 else 'done "Finished"\n'
            self.session.frame(decode_binary(frame(self.session.id, 20 + turns))[0], b"moved")

        with patch("partyline.desktop_drive_loop.stream_plan", spread), \
                patch.object(self.session, "frame_for_turn", latest):
            res = await self.session.run(text="click around")
        self.assertEqual((res.status, turns), ("done", 8))

    async def test_httpx_client_reuses_connections_with_limits(self):
        async def plan(*args):
            yield 'done "Fine"\n'

        with patch("partyline.desktop_drive_loop.stream_plan", plan), \
                patch("partyline.desktop_drive_loop.httpx.AsyncClient", wraps=httpx.AsyncClient) as cls:
            await self.session.run(text="finish")
        kwargs = cls.call_args.kwargs
        self.assertEqual(kwargs["timeout"], 30)
        limits = kwargs["limits"]
        self.assertEqual((limits.max_keepalive_connections, limits.max_connections), (6, 12))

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
