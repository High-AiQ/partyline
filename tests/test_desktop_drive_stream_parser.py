"""Tests for PlannerStreamError reason codes, StreamParser hardening, and SSE error handling."""

import unittest

import httpx

from partyline.desktop_drive_providers import PlannerStreamError, stream_plan
from partyline.desktop_drive_settings import DriveSettings
from partyline.desktop_drive_stream_parser import MAX_TOOL_ARG_CHARS, StreamParser
from partyline.desktop_drive_tools import ToolCall


class StreamParserReasonTests(unittest.IsolatedAsyncioTestCase):
    def test_null_error_and_null_index_are_tolerated(self):
        parser = StreamParser("openai-compatible")
        items, done = parser.feed({"error": None, "choices": [{"delta": {"tool_calls": [
            {"index": None, "function": {"name": "click", "arguments": '{"x": 5, "y": 6}'}},
        ]}}]})
        self.assertEqual((items, done), ([], False))
        items, _ = parser.feed({"error": None, "choices": [{"delta": {}, "finish_reason": "tool_calls"}]})
        self.assertEqual(items, [ToolCall("click", {"x": 5, "y": 6})])

    def test_error_fields_types_and_event_names_fail_with_stream_error(self):
        cases = (
            ("openai-compatible", {"error": {"message": "SECRET"}}, None),
            ("openai-compatible", {"type": "error", "message": "SECRET"}, None),
            ("openai-compatible", {"choices": []}, "error"),
            ("anthropic", {"type": "error", "message": "SECRET"}, None),
            ("openai", {"type": "response.incomplete"}, None),
        )
        for vendor, ev, ev_name in cases:
            with self.subTest(vendor=vendor, ev=ev, ev_name=ev_name), \
                    self.assertRaises(PlannerStreamError) as cm:
                StreamParser(vendor).feed(ev, ev_name)
            self.assertEqual(cm.exception.reason, "stream_error")

    def test_bad_tool_args_json_type_and_size(self):
        big_int = '{"x": ' + "9" * 5000 + "}"
        for expected_reason, raw_args in (
            ("bad_tool_args_json", '{"x": 1'),
            ("bad_tool_args_json", big_int),
            ("bad_tool_args_type", "[1, 2]"),
            ("bad_tool_args_size", "a" * (MAX_TOOL_ARG_CHARS + 1)),
        ):
            with self.subTest(reason=expected_reason, size=len(raw_args)):
                init_args = "" if expected_reason == "bad_tool_args_size" else raw_args
                p = StreamParser("openai-compatible")
                p.feed({"choices": [{"delta": {"tool_calls": [
                    {"index": 0, "function": {"name": "click", "arguments": init_args}},
                ]}}]})
                with self.assertRaises(PlannerStreamError) as cm:
                    if expected_reason == "bad_tool_args_size":
                        p.feed({"choices": [{"delta": {"tool_calls": [
                            {"index": 0, "function": {"arguments": raw_args}},
                        ]}}]})
                    else:
                        p.feed({"choices": [{"delta": {}, "finish_reason": "tool_calls"}]})
                self.assertEqual(cm.exception.reason, expected_reason)

    def test_non_string_chunks_and_malformed_tool_entries_fail(self):
        for bad_args in ([1], 123, {"x": 1}, True):
            with self.subTest(bad_args=bad_args), self.assertRaises(PlannerStreamError) as cm:
                StreamParser("openai-compatible").feed({"choices": [{"delta": {"tool_calls": [
                    {"index": 0, "function": {"name": "clear_overlay", "arguments": bad_args}},
                ]}}]})
            self.assertEqual(cm.exception.reason, "bad_tool_args_type")

        an = StreamParser("anthropic")
        an.feed({"type": "content_block_start", "index": 0, "content_block": {
            "type": "tool_use", "name": "click", "input": {},
        }})
        with self.assertRaises(PlannerStreamError) as cm:
            an.feed({"type": "content_block_delta", "index": 0, "delta": {
                "type": "input_json_delta", "partial_json": [1],
            }})
        self.assertEqual(cm.exception.reason, "bad_tool_args_type")

        for bad_args in (123, {"x": 1}):
            with self.subTest(openai_args=bad_args), self.assertRaises(PlannerStreamError) as cm:
                StreamParser("openai").feed({"type": "response.output_item.done", "item": {
                    "id": "fc_1", "type": "function_call", "name": "click", "arguments": bad_args,
                }})
            self.assertEqual(cm.exception.reason, "bad_tool_args_type")

        for bad_obj in ([], False, 0, ""):
            with self.subTest(anthropic_input=bad_obj):
                an_bad = StreamParser("anthropic")
                an_bad.feed({"type": "content_block_start", "index": 0, "content_block": {
                    "type": "tool_use", "name": "clear_overlay", "input": bad_obj,
                }})
                with self.assertRaises(PlannerStreamError) as cm:
                    an_bad.feed({"type": "content_block_stop", "index": 0})
                self.assertEqual(cm.exception.reason, "bad_tool_args_type")
            with self.subTest(gemini_args=bad_obj), self.assertRaises(PlannerStreamError) as cm:
                StreamParser("gemini").feed({"candidates": [{"content": {"parts": [
                    {"functionCall": {"name": "clear_overlay", "args": bad_obj}},
                ]}}]})
            self.assertEqual(cm.exception.reason, "bad_tool_args_type")

        # Missing Anthropic input and missing Gemini args still yield {}.
        an_ok = StreamParser("anthropic")
        an_ok.feed({"type": "content_block_start", "index": 0, "content_block": {
            "type": "tool_use", "name": "clear_overlay",
        }})
        an_ok.feed({"type": "content_block_stop", "index": 0})
        items, _ = an_ok.feed({"type": "message_delta", "delta": {"stop_reason": "tool_use"}})
        self.assertEqual(items, [ToolCall("clear_overlay", {})])
        gm_items, _ = StreamParser("gemini").feed({"candidates": [{"content": {"parts": [
            {"functionCall": {"name": "clear_overlay"}},
        ]}}]})
        self.assertEqual(gm_items, [ToolCall("clear_overlay", {})])

        for bad_tc in ("not-a-dict", {"index": "oops", "function": {}},
                       {"index": float("inf"), "function": {}}, {"index": 1e400, "function": {}},
                       {"index": 0, "function": []}):
            with self.subTest(bad_tc=bad_tc), self.assertRaises(PlannerStreamError) as cm:
                StreamParser("openai-compatible").feed({"choices": [{"delta": {"tool_calls": [bad_tc]}}]})
            self.assertEqual(cm.exception.reason, "bad_tool_args_type")

    def test_turn_too_large_and_finish_reasons(self):
        with self.assertRaises(PlannerStreamError) as cm:
            StreamParser("openai-compatible").feed(
                {"choices": [{"delta": {"content": "x" * (MAX_TOOL_ARG_CHARS + 1)}}]})
        self.assertEqual(cm.exception.reason, "turn_too_large")

        finish_cases = (
            ("openai-compatible", {"choices": [{"delta": {}, "finish_reason": "length"}]},
             "bad_finish_length"),
            ("openai-compatible", {"choices": [{"delta": {}, "finish_reason": "max_tokens"}]},
             "bad_finish_length"),
            ("openai-compatible", {"choices": [{"delta": {}, "finish_reason": "MAX_TOKENS"}]},
             "bad_finish_length"),
            ("openai-compatible", {"choices": [{"delta": {}, "finish_reason": "content_filter"}]},
             "bad_finish_filter"),
            ("openai-compatible", {"choices": [{"delta": {}, "finish_reason": "refusal"}]},
             "bad_finish_filter"),
            ("openai-compatible", {"choices": [{"delta": {}, "finish_reason": "SAFETY"}]},
             "bad_finish_filter"),
            ("openai-compatible", {"choices": [{"delta": {}, "finish_reason": "RECITATION"}]},
             "bad_finish_filter"),
            ("anthropic", {"type": "message_delta", "delta": {"stop_reason": "max_tokens"}},
             "bad_finish_length"),
            ("anthropic", {"type": "message_delta", "delta": {"stop_reason": "refusal"}},
             "bad_finish_filter"),
            ("gemini", {"candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": []}}]},
             "bad_finish_length"),
            ("gemini", {"candidates": [{"finishReason": "SAFETY", "content": {"parts": []}}]},
             "bad_finish_filter"),
            ("gemini", {"candidates": [{"finishReason": "RECITATION", "content": {"parts": []}}]},
             "bad_finish_filter"),
            ("gemini", {"candidates": [{"finishReason": "MALFORMED_FUNCTION_CALL",
                                        "content": {"parts": []}}]},
             "bad_finish_other"),
        )
        for vendor, ev, expected_reason in finish_cases:
            with self.subTest(vendor=vendor, reason=expected_reason), \
                    self.assertRaises(PlannerStreamError) as cm:
                StreamParser(vendor).feed(ev)
            self.assertEqual(cm.exception.reason, expected_reason)

        p = StreamParser("openai-compatible")
        p.feed({"choices": [{"delta": {"tool_calls": [
            {"index": 0, "function": {"name": "click", "arguments": '{"x": 1, "y": 2}'}},
        ]}}]})
        with self.assertRaises(PlannerStreamError) as cm:
            p.feed({"choices": [{"delta": {}, "finish_reason": "weird_stop"}]})
        self.assertEqual(cm.exception.reason, "bad_finish_other")

    async def test_stream_plan_classifies_bad_sse_json_and_truncated_stream(self):
        settings = DriveSettings(
            planner_model="openai-compatible:local",
            planner_base_url="https://local.example.test/v1",
        )
        big_int_sse = "data: " + '{"n": ' + "9" * 5000 + "}\n\n"
        for sse in ("data: {not-json}\n\n", "data: [1, 2, 3]\n\n", big_int_sse):
            with self.subTest(sse=sse[:30]):
                async with httpx.AsyncClient(
                    transport=httpx.MockTransport(lambda _r, text=sse: httpx.Response(200, text=text))
                ) as client:
                    with self.assertRaises(PlannerStreamError) as cm:
                        _ = [item async for item in stream_plan(client, settings, "prompt", b"jpeg")]
                self.assertEqual(cm.exception.reason, "bad_sse_json")

        trunc_sse = (
            'data: {"choices":[{"delta":{"tool_calls":[{"index":0,'
            '"function":{"name":"click","arguments":"{\\"x\\":1"}}]}}]}\n\n'
        )
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _r: httpx.Response(200, text=trunc_sse))
        ) as client:
            with self.assertRaises(PlannerStreamError) as cm:
                _ = [item async for item in stream_plan(client, settings, "prompt", b"jpeg")]
        self.assertEqual(cm.exception.reason, "stream_truncated")

    def test_chat_emits_completed_earlier_tool_calls_incrementally(self):
        p = StreamParser("openrouter")
        items, done = p.feed({"choices": [{"delta": {"tool_calls": [
            {"index": 0, "function": {"name": "click", "arguments": '{"x": 10,'}},
        ]}}]})
        self.assertEqual((items, done), ([], False))
        items, done = p.feed({"choices": [{"delta": {"tool_calls": [
            {"index": 0, "function": {"arguments": ' "y": 20}'}},
        ]}}]})
        # Single tool still waits for finish_reason.
        self.assertEqual((items, done), ([], False))
        items, done = p.feed({"choices": [{"delta": {"tool_calls": [
            {"index": 1, "function": {"name": "type", "arguments": '{"text": "hi"}'}},
        ]}}]})
        self.assertEqual((items, done), ([ToolCall("click", {"x": 10, "y": 20})], False))
        items, done = p.feed({"choices": [{"delta": {"tool_calls": [
            {"index": 2, "function": {"name": "press", "arguments": '{"key": "Enter"}'}},
        ]}}]})
        self.assertEqual((items, done), ([ToolCall("type", {"text": "hi"})], False))
        items, done = p.feed({"choices": [{"delta": {}, "finish_reason": "tool_calls"}]})
        self.assertEqual((items, done), ([ToolCall("press", {"key": "Enter"})], False))

        # Re-targeting an already-emitted index fails cleanly.
        p_dup = StreamParser("openrouter")
        p_dup.feed({"choices": [{"delta": {"tool_calls": [
            {"index": 0, "function": {"name": "click", "arguments": '{"x": 1, "y": 2}'}},
            {"index": 1, "function": {"name": "say", "arguments": '{"text": "go"}'}},
        ]}}]})
        with self.assertRaises(PlannerStreamError) as cm:
            p_dup.feed({"choices": [{"delta": {"tool_calls": [
                {"index": 0, "function": {"arguments": "{}"}},
            ]}}]})
        self.assertEqual(cm.exception.reason, "bad_tool_args_type")

        # Incomplete earlier tool stays buffered without jumping ahead to later complete tools.
        p_inter = StreamParser("openrouter")
        items, _ = p_inter.feed({"choices": [{"delta": {"tool_calls": [
            {"index": 0, "function": {"name": "click", "arguments": '{"x": 1'}},
            {"index": 1, "function": {"name": "say", "arguments": '{"text": "hi"}'}},
            {"index": 2, "function": {"name": "press", "arguments": '{"key": "Tab"}'}},
        ]}}]})
        self.assertEqual(items, [])
        items, _ = p_inter.feed({"choices": [{"delta": {"tool_calls": [
            {"index": 0, "function": {"arguments": ', "y": 2}'}},
        ]}}]})
        self.assertEqual(items, [])
        items, _ = p_inter.feed({"choices": [{"delta": {}, "finish_reason": "tool_calls"}]})
        self.assertEqual(items, [
            ToolCall("click", {"x": 1, "y": 2}),
            ToolCall("say", {"text": "hi"}),
            ToolCall("press", {"key": "Tab"}),
        ])

        # Empty-argument tool waits for finish_reason rather than emitting mid-stream.
        p_empty = StreamParser("openrouter")
        items, _ = p_empty.feed({"choices": [{"delta": {"tool_calls": [
            {"index": 0, "function": {"name": "clear_overlay", "arguments": ""}},
            {"index": 1, "function": {"name": "say", "arguments": '{"text": "ok"}'}},
        ]}}]})
        self.assertEqual(items, [])
        items, _ = p_empty.feed({"choices": [{"delta": {}, "finish_reason": "tool_calls"}]})
        self.assertEqual(items, [ToolCall("clear_overlay", {}), ToolCall("say", {"text": "ok"})])

        # Bad finish_reason still raises after earlier tool calls were already emitted.
        for reason, expected in (
            ("length", "bad_finish_length"),
            ("content_filter", "bad_finish_filter"),
            ("weird_stop", "bad_finish_other"),
        ):
            with self.subTest(finish_reason=reason):
                p_bad = StreamParser("openrouter")
                items, _ = p_bad.feed({"choices": [{"delta": {"tool_calls": [
                    {"index": 0, "function": {"name": "click", "arguments": '{"x": 1, "y": 2}'}},
                    {"index": 1, "function": {"name": "say", "arguments": '{"text": "ok"}'}},
                ]}}]})
                self.assertEqual(items, [ToolCall("click", {"x": 1, "y": 2})])
                with self.assertRaises(PlannerStreamError) as cm:
                    p_bad.feed({"choices": [{"delta": {}, "finish_reason": reason}]})
                self.assertEqual(cm.exception.reason, expected)

    def test_chat_out_of_order_waits_for_contiguous_prefix_and_guards_flushed_indices(self):
        # Out-of-order 1, 2, 0 must not emit index 1 before index 0 arrives.
        p_ooo = StreamParser("openrouter")
        emitted = []
        for idx, text in ((1, "one"), (2, "two"), (0, "zero")):
            items, _ = p_ooo.feed({"choices": [{"delta": {"tool_calls": [
                {"index": idx, "function": {"name": "say", "arguments": f'{{"text": "{text}"}}'}},
            ]}}]})
            emitted.extend(items)
        self.assertEqual(emitted, [])
        items, _ = p_ooo.feed({"choices": [{"delta": {}, "finish_reason": "tool_calls"}]})
        self.assertEqual(items, [
            ToolCall("say", {"text": "zero"}),
            ToolCall("say", {"text": "one"}),
            ToolCall("say", {"text": "two"}),
        ])

        # Once index 3 arrives after 1, 2, 0, the contiguous prefix 0, 1, 2 emits in order.
        p_ooo2 = StreamParser("openrouter")
        for idx, text in ((1, "one"), (2, "two"), (0, "zero")):
            items, _ = p_ooo2.feed({"choices": [{"delta": {"tool_calls": [
                {"index": idx, "function": {"name": "say", "arguments": f'{{"text": "{text}"}}'}},
            ]}}]})
            self.assertEqual(items, [])
        items, _ = p_ooo2.feed({"choices": [{"delta": {"tool_calls": [
            {"index": 3, "function": {"name": "say", "arguments": '{"text": "three"}'}},
        ]}}]})
        self.assertEqual(items, [
            ToolCall("say", {"text": "zero"}),
            ToolCall("say", {"text": "one"}),
            ToolCall("say", {"text": "two"}),
        ])
        items, _ = p_ooo2.feed({"choices": [{"delta": {}, "finish_reason": "tool_calls"}]})
        self.assertEqual(items, [ToolCall("say", {"text": "three"})])

        # Negative indices are rejected on receipt both standalone and after early emission.
        with self.assertRaises(PlannerStreamError) as cm:
            StreamParser("openrouter").feed({"choices": [{"delta": {"tool_calls": [
                {"index": -1, "function": {"name": "say", "arguments": '{"text": "neg"}'}},
            ]}}]})
        self.assertEqual(cm.exception.reason, "bad_tool_args_type")

        p_neg = StreamParser("openrouter")
        items, _ = p_neg.feed({"choices": [{"delta": {"tool_calls": [
            {"index": 0, "function": {"name": "say", "arguments": '{"text": "zero"}'}},
            {"index": 1, "function": {"name": "say", "arguments": '{"text": "one"}'}},
        ]}}]})
        self.assertEqual(items, [ToolCall("say", {"text": "zero"})])
        with self.assertRaises(PlannerStreamError) as cm:
            p_neg.feed({"choices": [{"delta": {"tool_calls": [
                {"index": -1, "function": {"name": "say", "arguments": '{"text": "neg"}'}},
            ]}}]})
        self.assertEqual(cm.exception.reason, "bad_tool_args_type")

        # A chunk targeting index 0 after finish flushed index 0 must raise bad_tool_args_type.
        p_post = StreamParser("openrouter")
        p_post.feed({"choices": [{"delta": {"tool_calls": [
            {"index": 0, "function": {"name": "say", "arguments": '{"text": "first"}'}},
        ]}}]})
        items, _ = p_post.feed({"choices": [{"delta": {}, "finish_reason": "tool_calls"}]})
        self.assertEqual(items, [ToolCall("say", {"text": "first"})])
        with self.assertRaises(PlannerStreamError) as cm:
            p_post.feed({"choices": [{"delta": {"tool_calls": [
                {"index": 0, "function": {"name": "say", "arguments": '{"text": "dup"}'}},
            ]}}]})
        self.assertEqual(cm.exception.reason, "bad_tool_args_type")

        # Duplicate index 1 after finish flushed index 1 also raises bad_tool_args_type.
        p_post_multi = StreamParser("openrouter")
        items, _ = p_post_multi.feed({"choices": [{"delta": {"tool_calls": [
            {"index": 0, "function": {"name": "say", "arguments": '{"text": "zero"}'}},
            {"index": 1, "function": {"name": "say", "arguments": '{"text": "one"}'}},
        ]}}]})
        self.assertEqual(items, [ToolCall("say", {"text": "zero"})])
        items, _ = p_post_multi.feed({"choices": [{"delta": {}, "finish_reason": "tool_calls"}]})
        self.assertEqual(items, [ToolCall("say", {"text": "one"})])
        with self.assertRaises(PlannerStreamError) as cm:
            p_post_multi.feed({"choices": [{"delta": {"tool_calls": [
                {"index": 1, "function": {"arguments": '{"text": "dup"}'}},
            ]}}]})
        self.assertEqual(cm.exception.reason, "bad_tool_args_type")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
