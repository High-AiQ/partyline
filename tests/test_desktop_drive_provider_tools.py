import base64
import json
import os
import unittest
from unittest.mock import patch

import httpx

from partyline.desktop_drive_providers import PlannerStreamError, chat_completions_url, stream_plan
from partyline.desktop_drive_realtime_grammar import REALTIME_GRAMMAR
from partyline.desktop_drive_settings import DriveSettings
from partyline.desktop_drive_stream_parser import MAX_TOOL_ARG_CHARS, StreamParser
from partyline.desktop_drive_tools import ToolCall, realtime_tools_for_vendor


class ProviderToolStreamingTests(unittest.IsolatedAsyncioTestCase):
    @patch.dict(os.environ, {"OPENAI_API_KEY": "oa-k", "ANTHROPIC_API_KEY": "an-k",
                             "GEMINI_API_KEY": "gm-k", "OPENROUTER_API_KEY": "or-k"})
    async def test_all_providers_stream_tool_calls_zoom_image_and_usage(self):
        base_jpeg, zoom_jpeg = b"full-frame", b"zoom-crop"
        zoom_b64 = base64.b64encode(zoom_jpeg).decode("ascii")
        zoom_region = {"x": 120, "y": 80, "width": 400, "height": 300}
        seen_bodies = {}

        def respond(request):
            body = json.loads(request.content)
            serialized = json.dumps(body)
            self.assertIn(zoom_b64, serialized)
            self.assertIn("x=120, y=80, width=400, height=300", serialized)
            if request.url.host == "api.openai.com":
                seen_bodies["openai"] = body
                sse = (
                    'event: response.output_item.done\n'
                    'data: {"type":"response.output_item.done","item":{"id":"fc_1","type":"function_call",'
                    '"name":"click","arguments":"{\\"x\\":150,\\"y\\":95}"}}\n\n'
                    'event: response.completed\n'
                    'data: {"type":"response.completed","response":{"output":['
                    '{"id":"fc_1","type":"function_call",'
                    '"name":"click","arguments":"{\\"x\\":150,\\"y\\":95}"}],'
                    '"usage":{"input_tokens":1200,"input_tokens_details":{"cached_tokens":300},'
                    '"output_tokens":45}}}\n\n'
                )
                return httpx.Response(200, text=sse)
            if request.url.host == "api.anthropic.com":
                seen_bodies["anthropic"] = body
                sse = (
                    'event: message_start\n'
                    'data: {"type":"message_start","message":{"usage":{"input_tokens":900,'
                    '"cache_read_input_tokens":250,"output_tokens":1}}}\n\n'
                    'event: content_block_start\n'
                    'data: {"type":"content_block_start","index":0,"content_block":{"type":"tool_use",'
                    '"id":"tu_1","name":"note","input":{}}}\n\n'
                    'event: content_block_delta\n'
                    'data: {"type":"content_block_delta","index":0,"delta":{"type":"input_json_delta",'
                    '"partial_json":"{\\"text\\": \\"Item"}}\n\n'
                    'event: content_block_delta\n'
                    'data: {"type":"content_block_delta","index":0,"delta":{"type":"input_json_delta",'
                    '"partial_json":" 42\\"}"}}\n\n'
                    'event: content_block_stop\n'
                    'data: {"type":"content_block_stop","index":0}\n\n'
                    'event: content_block_start\n'
                    'data: {"type":"content_block_start","index":1,"content_block":{"type":"tool_use",'
                    '"id":"tu_2","name":"clear_overlay","input":{}}}\n\n'
                    'event: content_block_stop\n'
                    'data: {"type":"content_block_stop","index":1}\n\n'
                    'event: message_delta\n'
                    'data: {"type":"message_delta","delta":{"stop_reason":"tool_use"},'
                    '"usage":{"output_tokens":60}}\n\n'
                )
                return httpx.Response(200, text=sse)
            if request.url.host == "generativelanguage.googleapis.com":
                seen_bodies["gemini"] = body
                ev = {
                    "candidates": [{"content": {"parts": [
                        {"thought": True, "text": "hidden thought"},
                        {"functionCall": {"name": "zoom", "args": {"x": 300, "y": 200}}},
                    ]}}],
                    "usageMetadata": {
                        "promptTokenCount": 700, "cachedContentTokenCount": 100, "candidatesTokenCount": 30,
                    },
                }
                return httpx.Response(200, text=f"data: {json.dumps(ev)}\n\n")
            seen_bodies["openrouter"] = body
            chunks = [
                {"choices": [{"delta": {"tool_calls": [
                    {"index": 0, "function": {"name": "say", "arguments": '{"text":'}},
                ]}}]},
                {"choices": [{"delta": {"tool_calls": [
                    {"index": 0, "function": {"arguments": ' "Working"}'}},
                ]}, "finish_reason": "tool_calls"}]},
                {"choices": [], "usage": {
                    "prompt_tokens": 500, "prompt_tokens_details": {"cached_tokens": 50},
                    "completion_tokens": 25, "cost": 0.0012,
                }},
            ]
            sse = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
            return httpx.Response(200, text=sse)

        expectations = (
            ("openai:gpt-6-luna", [ToolCall("click", {"x": 150, "y": 95})],
             {"input_tokens": 1200, "cached_tokens": 300, "output_tokens": 45, "provider_cost_usd": None}),
            ("anthropic:claude-haiku-5-5",
             [ToolCall("note", {"text": "Item 42"}), ToolCall("clear_overlay", {})],
             {"input_tokens": 1150, "cached_tokens": 250, "output_tokens": 60, "provider_cost_usd": None}),
            ("gemini:gemini-helium", [ToolCall("zoom", {"x": 300, "y": 200})],
             {"input_tokens": 700, "cached_tokens": 100, "output_tokens": 30, "provider_cost_usd": None}),
            ("openrouter:openai/gpt-6-luna", [ToolCall("say", {"text": "Working"})],
             {"input_tokens": 500, "cached_tokens": 50, "output_tokens": 25, "provider_cost_usd": 0.0012}),
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            for model, expected_events, expected_usage in expectations:
                usages = []
                events = [item async for item in stream_plan(
                    client, DriveSettings(planner_model=model), '{"instruction":"test"}', base_jpeg,
                    zoom_jpeg=zoom_jpeg, zoom_region=zoom_region, on_usage=usages.append,
                )]
                self.assertEqual(events, expected_events, model)
                self.assertEqual(usages, [expected_usage], model)

        # The integrated planner advertises realtime tools and the realtime_mode prompt by default.
        self.assertEqual(len(seen_bodies["openai"]["tools"]), 21)
        self.assertIn("realtime_mode(", seen_bodies["openai"]["input"][0]["content"][0]["text"])
        self.assertEqual(seen_bodies["openai"]["tool_choice"], "required")
        self.assertEqual(seen_bodies["openai"]["reasoning"], {"effort": "low"})
        self.assertEqual(len(seen_bodies["anthropic"]["tools"]), 21)
        self.assertEqual(seen_bodies["anthropic"]["tool_choice"], {"type": "any"})
        self.assertEqual(len(seen_bodies["gemini"]["tools"][0]["functionDeclarations"]), 21)
        self.assertEqual(seen_bodies["gemini"]["toolConfig"], {"functionCallingConfig": {"mode": "ANY"}})
        self.assertEqual(
            seen_bodies["gemini"]["generationConfig"],
            {"thinkingConfig": {"thinkingBudget": 0}},
        )
        self.assertEqual(len(seen_bodies["openrouter"]["tools"]), 21)
        self.assertEqual(seen_bodies["openrouter"]["tool_choice"], "required")
        self.assertEqual(seen_bodies["openrouter"]["stream_options"], {"include_usage": True})

    @patch.dict(os.environ, {"OPENAI_API_KEY": "oa-k"})
    async def test_broken_usage_callback_does_not_fail_stream(self):
        sse = (
            'event: response.output_item.done\n'
            'data: {"type":"response.output_item.done","item":{"id":"fc_1","type":"function_call",'
            '"name":"done","arguments":"{\\"text\\":\\"Finished\\"}"}}\n\n'
            'event: response.completed\n'
            'data: {"type":"response.completed","response":'
            '{"usage":{"input_tokens":10,"output_tokens":5}}}\n\n'
        )
        transport = httpx.MockTransport(lambda _r: httpx.Response(200, text=sse))
        async with httpx.AsyncClient(transport=transport) as client:
            items = [item async for item in stream_plan(
                client, DriveSettings(planner_model="openai:gpt-6-luna"), "prompt", b"jpeg",
                on_usage=lambda _u: (_ for _ in ()).throw(RuntimeError("boom")),
            )]
        self.assertEqual(items, [ToolCall("done", {"text": "Finished"})])

    async def test_openai_compatible_falls_back_to_line_grammar_when_tools_rejected(self):
        seen_bodies = []

        def respond(request):
            body = json.loads(request.content)
            seen_bodies.append(body)
            if "tools" in body or "tool_choice" in body or "stream_options" in body:
                return httpx.Response(400, json={"error": "tools not supported"})
            ev = {"choices": [{"delta": {"content": 'click 10 20\ndone "OK"\n'}}]}
            return httpx.Response(200, text=f"data: {json.dumps(ev)}\n\ndata: [DONE]\n\n")

        settings = DriveSettings(
            planner_model="openai-compatible:local",
            planner_base_url="https://local.example.test/v1",
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            tokens = [item async for item in stream_plan(client, settings, "prompt", b"jpeg")]
        self.assertEqual("".join(tokens), 'click 10 20\ndone "OK"\n')
        self.assertEqual(len(seen_bodies), 2)
        self.assertIn("tools", seen_bodies[0])
        self.assertEqual(seen_bodies[0]["tool_choice"], "auto")
        self.assertNotIn("tools", seen_bodies[1])
        self.assertNotIn("tool_choice", seen_bodies[1])
        self.assertNotIn("stream_options", seen_bodies[1])

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _r: httpx.Response(400, text="bad"))
        ) as client:
            with self.assertRaises(httpx.HTTPStatusError):
                _ = [item async for item in stream_plan(client, settings, "prompt", b"jpeg")]

    @patch.dict(os.environ, {"OPENAI_API_KEY": "oa-k", "OPENROUTER_API_KEY": "or-k",
                             "ANTHROPIC_API_KEY": "an-k", "GEMINI_API_KEY": "gm-k"})
    async def test_incomplete_or_filtered_tool_calls_are_never_dispatched(self):
        tc_chunk = {"choices": [{"delta": {"tool_calls": [
            {"index": 0, "function": {"name": "click", "arguments": '{"x": 10, "y": 20}'}},
        ]}}]}
        or_settings = DriveSettings(planner_model="openrouter:openai/gpt-6-luna")
        for sse in (
            f"data: {json.dumps(tc_chunk)}\n\n",
            f"data: {json.dumps(tc_chunk)}\n\ndata: [DONE]\n\n",
            (f"data: {json.dumps(tc_chunk)}\n\n"
             'data: {"choices":[{"delta":{},"finish_reason":"length"}]}\n\ndata: [DONE]\n\n'),
            (f"data: {json.dumps(tc_chunk)}\n\n"
             'data: {"choices":[{"delta":{},"finish_reason":"content_filter"}]}\n\ndata: [DONE]\n\n'),
        ):
            emitted = []
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(lambda _r, text=sse: httpx.Response(200, text=text))
            ) as client:
                with self.assertRaises(ValueError):
                    async for item in stream_plan(client, or_settings, "prompt", b"jpeg"):
                        emitted.append(item)
            self.assertEqual(emitted, [])

        # Anthropic gates completed tool blocks on a successful stop_reason (never yields before max_tokens).
        an_move = (
            'event: content_block_start\n'
            'data: {"type":"content_block_start","index":0,"content_block":'
            '{"type":"tool_use","id":"tu_1","name":"move","input":{}}}\n\n'
            'event: content_block_delta\n'
            'data: {"type":"content_block_delta","index":0,"delta":'
            '{"type":"input_json_delta","partial_json":"{\\"x\\": 10, \\"y\\": 20}"}}\n\n'
            'event: content_block_stop\n'
            'data: {"type":"content_block_stop","index":0}\n\n'
        )
        an_max = (
            an_move
            + 'event: message_delta\n'
            + 'data: {"type":"message_delta","delta":{"stop_reason":"max_tokens"},'
            + '"usage":{"output_tokens":10}}\n\n'
        )
        an_open = an_move.split("event: content_block_stop")[0]
        an_settings = DriveSettings(planner_model="anthropic:claude-haiku-5-5")
        for sse in (an_open, an_move, an_max):
            emitted = []
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(lambda _r, text=sse: httpx.Response(200, text=text))
            ) as client:
                with self.assertRaises(ValueError):
                    async for item in stream_plan(client, an_settings, "prompt", b"jpeg"):
                        emitted.append(item)
            self.assertEqual(emitted, [])

        # OpenAI emits completed function_call immediately on output_item.done,
        # while still raising on response.incomplete; unfinished added items emit nothing.
        oa_incomplete = (
            'event: response.output_item.done\n'
            'data: {"type":"response.output_item.done","item":{"id":"fc_1","type":"function_call",'
            '"name":"move","arguments":"{\\"x\\":10,\\"y\\":20}"}}\n\n'
            'event: response.incomplete\n'
            'data: {"type":"response.incomplete"}\n\n'
        )
        emitted = []
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _r: httpx.Response(200, text=oa_incomplete))
        ) as client:
            with self.assertRaises(ValueError):
                async for item in stream_plan(
                    client, DriveSettings(planner_model="openai:gpt-6-luna"), "prompt", b"jpeg",
                ):
                    emitted.append(item)
        self.assertEqual(emitted, [ToolCall("move", {"x": 10, "y": 20})])

        oa_unfinished = (
            'event: response.output_item.added\n'
            'data: {"type":"response.output_item.added","item":{"id":"fc_1","type":"function_call",'
            '"name":"move"}}\n\n'
            'event: response.incomplete\n'
            'data: {"type":"response.incomplete"}\n\n'
        )
        oa_bad_status = (
            'event: response.output_item.done\n'
            'data: {"type":"response.output_item.done","item":{"id":"fc_1","type":"function_call",'
            '"status":"incomplete","name":"click","arguments":"{\\"x\\":10,\\"y\\":20}"}}\n\n'
            'event: response.completed\n'
            'data: {"type":"response.completed"}\n\n'
        )
        for sse in (oa_unfinished, oa_bad_status):
            unfinished = []
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(lambda _r, text=sse: httpx.Response(200, text=text))
            ) as client:
                with self.assertRaises(ValueError):
                    async for item in stream_plan(
                        client, DriveSettings(planner_model="openai:gpt-6-luna"), "prompt", b"jpeg",
                    ):
                        unfinished.append(item)
            self.assertEqual(unfinished, [])

        # Gemini MAX_TOKENS candidate fails closed.
        gm_max = 'data: {"candidates":[{"finishReason":"MAX_TOKENS","content":{"parts":[]}}]}\n\n'
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _r: httpx.Response(200, text=gm_max))
        ) as client:
            with self.assertRaises(ValueError):
                _ = [item async for item in stream_plan(
                    client, DriveSettings(planner_model="gemini:gemini-helium"), "prompt", b"jpeg",
                )]

    @patch.dict(os.environ, {"OPENAI_API_KEY": "oa-k"})
    async def test_native_tool_suppresses_prefix_and_suffix_text_and_reports_usage_early(self):
        def done_ev(inp, out):
            ev = {"type": "response.completed",
                  "response": {"usage": {"input_tokens": inp, "output_tokens": out}}}
            return f"event: response.completed\ndata: {json.dumps(ev)}\n\n"
        mixed_sse = (
            'event: response.output_text.delta\n'
            'data: {"type":"response.output_text.delta","delta":"move 10 20\\n"}\n\n'
            'event: response.output_item.done\n'
            'data: {"type":"response.output_item.done","item":{"id":"fc_1","type":"function_call",'
            '"name":"ask","arguments":"{\\"text\\":\\"Proceed?\\"}"}}\n\n'
            'event: response.output_text.delta\n'
            'data: {"type":"response.output_text.delta","delta":"move 30 40\\n"}\n\n'
            + done_ev(50, 9)
        )
        usages = []
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _r: httpx.Response(200, text=mixed_sse))
        ) as client:
            items = [item async for item in stream_plan(
                client, DriveSettings(planner_model="openai:gpt-6-luna"), "prompt", b"jpeg",
                on_usage=usages.append,
            )]
        self.assertEqual(items, [ToolCall("ask", {"text": "Proceed?"})])
        self.assertEqual(len(usages), 1)

        # Completed function_call items stream immediately on output_item.done, and closing
        # early still drains response.completed to report usage.
        seven_moves = "".join(
            f'event: response.output_item.done\ndata: {{"type":"response.output_item.done","item":'
            f'{{"id":"fc_{i}","type":"function_call","name":"move","arguments":"{{\\"x\\":{i},\\"y\\":1}}"}}}}\n\n'
            for i in range(7)
        ) + done_ev(99, 33)
        early_usages = []
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _r: httpx.Response(200, text=seven_moves))
        ) as client:
            gen = stream_plan(
                client, DriveSettings(planner_model="openai:gpt-6-luna"), "prompt", b"jpeg",
                on_usage=early_usages.append,
            )
            first = await anext(gen)
            # First tool call arrives immediately BEFORE response.completed (usage not yet emitted).
            self.assertEqual(first, ToolCall("move", {"x": 0, "y": 1}))
            self.assertEqual(early_usages, [])
            await gen.aclose()
        self.assertEqual(early_usages, [{
            "input_tokens": 99, "cached_tokens": 0, "output_tokens": 33, "provider_cost_usd": None,
        }])

        # Two-chunk non-replayable AsyncByteStream: closing after chunk 1 continues the SAME
        # iterator (never calling response.aiter_lines() twice) and captures chunk 2 usage.
        class TwoChunkStream(httpx.AsyncByteStream):
            def __init__(self, chunks: list[bytes]):
                self._chunks = chunks

            async def __aiter__(self):
                for chunk in self._chunks:
                    yield chunk

        chunk1 = (
            b'event: response.output_item.done\n'
            b'data: {"type":"response.output_item.done","item":{"id":"fc_1","type":"function_call",'
            b'"status":"completed","name":"click","arguments":"{\\"x\\":5,\\"y\\":6}"}}\n\n'
        )
        chunk2 = done_ev(77, 19).encode()
        chunk_usages = []
        stream_transport = httpx.MockTransport(
            lambda _r: httpx.Response(200, stream=TwoChunkStream([chunk1, chunk2]))
        )
        async with httpx.AsyncClient(transport=stream_transport) as client:
            gen = stream_plan(
                client, DriveSettings(planner_model="openai:gpt-6.1-terra"), "prompt", b"jpeg",
                on_usage=chunk_usages.append,
            )
            first = await anext(gen)
            self.assertEqual(first, ToolCall("click", {"x": 5, "y": 6}))
            self.assertEqual(chunk_usages, [])
            await gen.aclose()
        self.assertEqual(chunk_usages, [{
            "input_tokens": 77, "cached_tokens": 0, "output_tokens": 19, "provider_cost_usd": None,
        }])

        # Gating off (loop lacks run_realtime_motor) falls back to the 17 core tools without the prompt.
        wired_body = {}

        def capture_wired(request):
            wired_body.update(json.loads(request.content))
            return httpx.Response(200, text=done_ev(10, 5))

        with patch("partyline.desktop_drive_loop.run_realtime_motor", None):
            async with httpx.AsyncClient(transport=httpx.MockTransport(capture_wired)) as client:
                _ = [item async for item in stream_plan(
                    client, DriveSettings(planner_model="openai:gpt-6.1-terra"), "prompt", b"jpeg",
                )]
        self.assertEqual(len(wired_body["tools"]), 17)
        self.assertNotIn("realtime_mode(", wired_body["input"][0]["content"][0]["text"])

    @patch.dict(os.environ, {"OPENAI_API_KEY": "oa-k", "GEMINI_API_KEY": "gm-k"})
    async def test_fast_mode_reasoning_and_thinking_fallbacks_and_overrides(self):
        oa_ok = (
            'event: response.output_item.done\n'
            'data: {"type":"response.output_item.done","item":{"id":"fc_1","type":"function_call",'
            '"name":"set_keys","arguments":"{\\"keys\\":[\\"w\\"]}"}}\n\n'
            'event: response.completed\n'
            'data: {"type":"response.completed","response":{"output":['
            '{"id":"fc_1","type":"function_call","name":"set_keys","arguments":"{\\"keys\\":[\\"w\\"]}"}'
            ']}}\n\n'
        )
        # OpenAI fast=False falls back from reasoning.effort=low to omitting reasoning on 400.
        default_bodies = []

        def oa_default_fallback(request):
            body = json.loads(request.content)
            default_bodies.append(body)
            if "reasoning" in body:
                return httpx.Response(400, json={"error": "reasoning unsupported"})
            return httpx.Response(200, text=oa_ok)

        async with httpx.AsyncClient(transport=httpx.MockTransport(oa_default_fallback)) as client:
            items = [item async for item in stream_plan(
                client, DriveSettings(planner_model="openai:gpt-6.1-terra"), "prompt", b"jpeg",
            )]
        self.assertEqual(items, [ToolCall("set_keys", {"keys": ["w"]})])
        self.assertEqual(len(default_bodies), 2)
        self.assertEqual(default_bodies[0]["reasoning"], {"effort": "low"})
        self.assertNotIn("reasoning", default_bodies[1])

        # OpenAI fast=True tries none -> low -> omitted, plus honors overrides.
        fast_bodies = []

        def oa_fast_fallback(request):
            body = json.loads(request.content)
            fast_bodies.append(body)
            if "reasoning" in body:
                return httpx.Response(422, json={"error": "effort unsupported"})
            return httpx.Response(200, text=oa_ok)

        rt_oa = realtime_tools_for_vendor("openai")
        async with httpx.AsyncClient(transport=httpx.MockTransport(oa_fast_fallback)) as client:
            items = [item async for item in stream_plan(
                client, DriveSettings(planner_model="openai:gpt-6.1-terra"), "tick", b"jpeg",
                fast=True, system_prompt=REALTIME_GRAMMAR, max_output_tokens=256, tools_override=rt_oa,
            )]
        self.assertEqual(items, [ToolCall("set_keys", {"keys": ["w"]})])
        self.assertEqual(len(fast_bodies), 3)
        self.assertEqual(fast_bodies[0]["reasoning"], {"effort": "none"})
        self.assertEqual(fast_bodies[1]["reasoning"], {"effort": "low"})
        self.assertNotIn("reasoning", fast_bodies[2])
        self.assertEqual(fast_bodies[0]["max_output_tokens"], 256)
        self.assertEqual(fast_bodies[0]["input"][0]["content"][0]["text"], REALTIME_GRAMMAR)
        self.assertEqual(len(fast_bodies[0]["tools"]), 8)

        # Gemini sends thinkingBudget=0 + maxOutputTokens and retries once without thinkingConfig on 400.
        gm_bodies = []
        gm_ev = {"candidates": [{"content": {"parts": [
            {"functionCall": {"name": "move_relative", "args": {"dx": 15, "dy": -5}}},
        ]}}]}

        def gm_fallback(request):
            body = json.loads(request.content)
            gm_bodies.append(body)
            if "thinkingConfig" in (body.get("generationConfig") or {}):
                return httpx.Response(400, json={"error": "thinkingConfig unsupported"})
            return httpx.Response(200, text=f"data: {json.dumps(gm_ev)}\n\n")

        rt_gm = realtime_tools_for_vendor("gemini")
        async with httpx.AsyncClient(transport=httpx.MockTransport(gm_fallback)) as client:
            items = [item async for item in stream_plan(
                client, DriveSettings(planner_model="gemini:gemini-4-hydrogen"), "tick", b"jpeg",
                fast=True, system_prompt=REALTIME_GRAMMAR, max_output_tokens=192, tools_override=rt_gm,
            )]
        self.assertEqual(items, [ToolCall("move_relative", {"dx": 15, "dy": -5})])
        self.assertEqual(len(gm_bodies), 2)
        self.assertEqual(
            gm_bodies[0]["generationConfig"],
            {"maxOutputTokens": 192, "thinkingConfig": {"thinkingBudget": 0}},
        )
        self.assertEqual(gm_bodies[1]["generationConfig"], {"maxOutputTokens": 192})
        self.assertEqual(gm_bodies[0]["systemInstruction"]["parts"][0]["text"], REALTIME_GRAMMAR)
        self.assertEqual(len(gm_bodies[0]["tools"][0]["functionDeclarations"]), 8)

class ChatCompletionsUrlTests(unittest.TestCase):
    def test_base_url_shapes_normalize_to_chat_completions(self):
        for base, expected in (
            ("http://127.0.0.1:8125", "http://127.0.0.1:8125/v1/chat/completions"),
            ("http://127.0.0.1:8125/", "http://127.0.0.1:8125/v1/chat/completions"),
            ("http://127.0.0.1:8125/v1", "http://127.0.0.1:8125/v1/chat/completions"),
            ("https://openrouter.ai/api/v1", "https://openrouter.ai/api/v1/chat/completions"),
            ("https://openrouter.ai/api/v1/", "https://openrouter.ai/api/v1/chat/completions"),
            ("http://127.0.0.1:8125/v1/chat/completions", "http://127.0.0.1:8125/v1/chat/completions"),
            (" http://127.0.0.1:8125/v1/chat/completions/ ", "http://127.0.0.1:8125/v1/chat/completions"),
        ):
            self.assertEqual(chat_completions_url(base), expected, base)


class StreamParserReasonTests(unittest.IsolatedAsyncioTestCase):
    def test_stream_parser_classifies_reasons_and_handles_null_fields(self):
        # Null error field and null tool_calls[].index are tolerated on valid chunks.
        parser = StreamParser("openai-compatible")
        items, done = parser.feed({"error": None, "choices": [{"delta": {"tool_calls": [
            {"index": None, "function": {"name": "click", "arguments": '{"x": 5, "y": 6}'}},
        ]}}]})
        self.assertEqual((items, done), ([], False))
        items, _ = parser.feed({"error": None, "choices": [{"delta": {}, "finish_reason": "tool_calls"}]})
        self.assertEqual(items, [ToolCall("click", {"x": 5, "y": 6})])

        # Truthy error fails with stream_error.
        with self.assertRaises(PlannerStreamError) as cm:
            StreamParser("openai-compatible").feed({"error": {"message": "SECRET"}})
        self.assertEqual(cm.exception.reason, "stream_error")

        # Malformed JSON, non-dict args, non-string raw args, oversized args, and oversized text.
        bad_arg_cases = (
            ("bad_tool_args_json", '{"x": 1'),
            ("bad_tool_args_type", "[1, 2]"),
            ("bad_tool_args_size", "a" * (MAX_TOOL_ARG_CHARS + 1)),
        )
        for expected_reason, raw_args in bad_arg_cases:
            with self.subTest(reason=expected_reason):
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

        # Non-string raw args (OpenAI function_call item) and non-dict / invalid-index chat tool call.
        with self.assertRaises(PlannerStreamError) as cm:
            StreamParser("openai").feed({"type": "response.output_item.done", "item": {
                "id": "fc_1", "type": "function_call", "name": "click", "arguments": 123,
            }})
        self.assertEqual(cm.exception.reason, "bad_tool_args_type")
        for bad_tc in ("not-a-dict", {"index": "oops", "function": {}}, {"index": 0, "function": []}):
            with self.subTest(bad_tc=bad_tc), self.assertRaises(PlannerStreamError) as cm:
                StreamParser("openai-compatible").feed({"choices": [{"delta": {"tool_calls": [bad_tc]}}]})
            self.assertEqual(cm.exception.reason, "bad_tool_args_type")

        # Oversized buffered text.
        with self.assertRaises(PlannerStreamError) as cm:
            StreamParser("openai-compatible").feed(
                {"choices": [{"delta": {"content": "x" * (MAX_TOOL_ARG_CHARS + 1)}}]})
        self.assertEqual(cm.exception.reason, "turn_too_large")

        # Finish/stop reasons across vendors.
        finish_cases = (
            ("openai-compatible", {"choices": [{"delta": {}, "finish_reason": "length"}]},
             "bad_finish_length"),
            ("openai-compatible", {"choices": [{"delta": {}, "finish_reason": "content_filter"}]},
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

        # Unrecognized chat finish_reason with pending tools -> bad_finish_other.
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
        for sse in ("data: {not-json}\n\n", "data: [1, 2, 3]\n\n"):
            with self.subTest(sse=sse):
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
