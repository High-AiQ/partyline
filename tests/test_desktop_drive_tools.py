import base64
import io
import json
import os
import unittest
from unittest.mock import patch

import httpx
from PIL import Image

from partyline.desktop_drive_providers import stream_plan
from partyline.desktop_drive_settings import DriveSettings
from partyline.desktop_drive_tools import (
    TOOL_TO_VERB,
    ToolCall,
    anthropic_tools,
    chat_completions_tools,
    crop_roi_jpeg,
    gemini_tools,
    openai_tools,
    validate_tool_call,
)


def make_test_jpeg(width: int = 800, height: int = 600, color=(40, 80, 120)) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (width, height), color)
    for px in range(min(width, 200)):
        for py in range(min(height, 100)):
            img.putpixel((px, py), (220, 40, 40))
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


class ToolSchemaAndValidationTests(unittest.TestCase):
    def test_provider_tool_schemas_cover_all_canonical_tools(self):
        expected = set(TOOL_TO_VERB)
        self.assertEqual(len(expected), 17)

        oa = openai_tools()
        self.assertEqual({t["name"] for t in oa}, expected)
        self.assertTrue(all(t["type"] == "function" and "parameters" in t for t in oa))

        an = anthropic_tools()
        self.assertEqual({t["name"] for t in an}, expected)
        self.assertTrue(all("input_schema" in t for t in an))

        gm = gemini_tools()
        self.assertEqual(len(gm), 1)
        decls = gm[0]["functionDeclarations"]
        self.assertEqual({t["name"] for t in decls}, expected)
        self.assertNotIn("additionalProperties", json.dumps(gm))
        by_name = {t["name"]: t for t in decls}
        self.assertNotIn("parameters", by_name["clear_overlay"])
        for name, decl in by_name.items():
            if name != "clear_overlay":
                self.assertTrue(decl["parameters"]["properties"], name)

        cc = chat_completions_tools()
        self.assertEqual({t["function"]["name"] for t in cc}, expected)
        self.assertTrue(all(t["type"] == "function" and "parameters" in t["function"] for t in cc))

    def test_validate_tool_call_canonical_mapping_and_bounds(self):
        cases = (
            ("click", {"x": 120.4, "y": 80.6}, ("click", {"x": 120, "y": 81, "button": "left"})),
            ("click", {"x": -10, "y": 9999, "button": "RIGHT"},
             ("click", {"x": 0, "y": 719, "button": "right"})),
            ("double_click", {"x": 50, "y": 60}, ("double", {"x": 50, "y": 60})),
            ("move", {"x": 10**310, "y": -(10**310)}, ("move", {"x": 1279, "y": 0})),
            ("drag", {"x1": 1, "y1": 2, "x2": 3000, "y2": -5},
             ("drag", {"x1": 1, "y1": 2, "x2": 1279, "y2": 0})),
            ("scroll", {"x": 100, "y": 200, "dx": 0, "dy": -5},
             ("scroll", {"x": 100, "y": 200, "dx": 0, "dy": -5})),
            ("type_text", {"text": "   "}, ("type", {"text": "   "})),
            ("press_key", {"key": "Ctrl + Shift + Tab"}, ("press", {"key": "ctrl+shift+tab"})),
            ("hold_key", {"key": "Shift"}, ("hold", {"key": "shift"})),
            ("release_key", {"key": "Shift"}, ("release", {"key": "shift"})),
            ("wait", {"ms": 250.2}, ("wait", {"ms": 250})),
            ("zoom", {"x": 640, "y": 360}, ("zoom", {"x": 640, "y": 360, "width": 480, "height": 320})),
            ("zoom", {"x": 10, "y": 10, "width": 50, "height": 2000},
             ("zoom", {"x": 10, "y": 10, "width": 160, "height": 720})),
            ("note", {"text": "Remember section 3"}, ("note", {"text": "Remember section 3"})),
            ("say", {"text": "Opening panel"}, ("say", {"text": "Opening panel"})),
            ("ask", {"text": "Proceed?"}, ("ask", {"text": "Proceed?"})),
            ("overlay", {"text": "Check", "color": "#AA11bb", "size": "lg", "theme": "light"},
             ("overlay", {"text": "Check", "x": None, "y": None,
                          "color": "#aa11bb", "size": "lg", "theme": "light"})),
            ("clear_overlay", {}, ("clear", {})),
            ("clear_overlay", None, ("clear", {})),
            ("done", {"text": "All set"}, ("done", {"text": "All set"})),
        )
        for name, args, expected in cases:
            with self.subTest(name=name, args=args):
                self.assertEqual(validate_tool_call(name, args, 1280, 720), expected)

        active = {"text": "Pinned", "x": 100, "y": 200, "color": "white", "size": "md", "theme": "dark"}
        self.assertEqual(
            validate_tool_call("overlay", {"color": "amber"}, 1280, 720, active_overlay=active),
            ("overlay", {**active, "color": "amber"}),
        )

    def test_validate_tool_call_rejects_malformed_inputs(self):
        bad_cases = (
            ("unknown_tool", {}),
            ("click", {"x": True, "y": 10}),
            ("click", {"x": 10, "y": float("nan")}),
            ("click", {"x": 10, "y": 10, "button": "side"}),
            ("click", {"x": 10, "y": 10, "extra": 1}),
            ("click", {"x": 10}),
            ("scroll", {"x": 10, "y": 10, "dx": 0, "dy": 101}),
            ("wait", {"ms": -1}),
            ("wait", {"ms": 5001}),
            ("press_key", {"key": ";rm -rf"}),
            ("hold_key", {"key": "ctrl+c"}),
            ("release_key", {"key": "ctrl+c"}),
            ("say", {"text": "   "}),
            ("done", {"text": "\ud800"}),
            ("note", {"text": "   "}),
            ("note", {"text": "n" * 501}),
            ("zoom", {"x": 10, "y": 10, "width": 0}),
            ("zoom", {"x": 10, "y": 10, "height": -10}),
            ("overlay", {"color": "red"}),
            ("overlay", {"text": "ok", "color": "javascript:alert(1)"}),
            ("clear_overlay", {"extra": True}),
        )
        for name, args in bad_cases:
            with self.subTest(name=name, args=args):
                with self.assertRaises(ValueError):
                    validate_tool_call(name, args, 1280, 720)


class CropRoiTests(unittest.TestCase):
    def test_crop_roi_jpeg_centering_clamping_and_errors(self):
        jpeg = make_test_jpeg(800, 600)
        crop, region = crop_roi_jpeg(jpeg, 400, 300, 400, 300, 800, 600)
        self.assertEqual(region, {"x": 200, "y": 150, "width": 400, "height": 300,
                                  "image_width": 800, "image_height": 600})
        with Image.open(io.BytesIO(crop)) as img:
            self.assertEqual(img.size, (400, 300))

        # Edge clamping near top-left and bottom-right.
        _, tl = crop_roi_jpeg(jpeg, 5, 5, 300, 200, 800, 600)
        self.assertEqual((tl["x"], tl["y"], tl["width"], tl["height"]), (0, 0, 300, 200))
        _, br = crop_roi_jpeg(jpeg, 799, 599, 300, 200, 800, 600)
        self.assertEqual((br["x"], br["y"], br["width"], br["height"]), (500, 400, 300, 200))

        # Minimum and maximum box clamping.
        _, min_box = crop_roi_jpeg(jpeg, 400, 300, 40, 40, 800, 600)
        self.assertEqual((min_box["width"], min_box["height"]), (160, 120))
        _, max_box = crop_roi_jpeg(jpeg, 400, 300, 2000, 2000, 800, 600)
        self.assertEqual((max_box["x"], max_box["y"], max_box["width"], max_box["height"]),
                         (0, 0, 800, 600))

        # Scaled frame dimensions map back to logical frame coordinates.
        _, scaled = crop_roi_jpeg(jpeg, 800, 600, 400, 300, 1600, 1200)
        self.assertEqual((scaled["x"], scaled["y"], scaled["width"], scaled["height"]),
                         (600, 450, 400, 300))
        self.assertEqual((scaled["image_width"], scaled["image_height"]), (800, 600))

        # Corrupt, empty, tiny, or invalid frame dimensions fail closed.
        tiny = make_test_jpeg(8, 8)
        for bad_bytes, w, h in ((b"not-a-jpeg", 800, 600), (b"", 800, 600),
                                (tiny, 8, 8), (jpeg, 0, 600)):
            with self.assertRaises(ValueError):
                crop_roi_jpeg(bad_bytes, 10, 10, 200, 200, w, h)


class ProviderToolStreamingTests(unittest.IsolatedAsyncioTestCase):
    @patch.dict(os.environ, {"OPENAI_API_KEY": "oa-k", "ANTHROPIC_API_KEY": "an-k",
                             "GEMINI_API_KEY": "gm-k", "OPENROUTER_API_KEY": "or-k"})
    async def test_all_providers_stream_tool_calls_zoom_image_and_usage(self):
        base_jpeg = b"full-frame"
        zoom_jpeg = b"zoom-crop"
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
                    'data: {"type":"message_delta","usage":{"output_tokens":60}}\n\n'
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
             {"input_tokens": 900, "cached_tokens": 250, "output_tokens": 60, "provider_cost_usd": None}),
            ("gemini:gemini-helium", [ToolCall("zoom", {"x": 300, "y": 200})],
             {"input_tokens": 700, "cached_tokens": 100, "output_tokens": 30, "provider_cost_usd": None}),
            ("openrouter:openai/gpt-6-luna", [ToolCall("say", {"text": "Working"})],
             {"input_tokens": 500, "cached_tokens": 50, "output_tokens": 25, "provider_cost_usd": 0.0012}),
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            for model, expected_events, expected_usage in expectations:
                usages = []
                settings = DriveSettings(planner_model=model)
                events = [item async for item in stream_plan(
                    client, settings, '{"instruction":"test"}', base_jpeg,
                    zoom_jpeg=zoom_jpeg, zoom_region=zoom_region, on_usage=usages.append,
                )]
                self.assertEqual(events, expected_events, model)
                self.assertEqual(usages, [expected_usage], model)

        self.assertEqual(len(seen_bodies["openai"]["tools"]), 17)
        self.assertEqual(len(seen_bodies["anthropic"]["tools"]), 17)
        self.assertEqual(len(seen_bodies["gemini"]["tools"][0]["functionDeclarations"]), 17)
        self.assertEqual(len(seen_bodies["openrouter"]["tools"]), 17)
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
        self.assertNotIn("tools", seen_bodies[1])
        self.assertNotIn("tool_choice", seen_bodies[1])
        self.assertNotIn("stream_options", seen_bodies[1])

        # Persistent 400 still fails cleanly.
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _r: httpx.Response(400, text="bad"))
        ) as client:
            with self.assertRaises(httpx.HTTPStatusError):
                _ = [item async for item in stream_plan(client, settings, "prompt", b"jpeg")]

    @patch.dict(os.environ, {"OPENROUTER_API_KEY": "or-k", "ANTHROPIC_API_KEY": "an-k",
                             "GEMINI_API_KEY": "gm-k"})
    async def test_incomplete_or_filtered_tool_calls_are_never_dispatched(self):
        tc_chunk = {"choices": [{"delta": {"tool_calls": [
            {"index": 0, "function": {"name": "click", "arguments": '{"x": 10, "y": 20}'}},
        ]}}]}
        bad_chat_streams = (
            f"data: {json.dumps(tc_chunk)}\n\n",
            f"data: {json.dumps(tc_chunk)}\n\ndata: [DONE]\n\n",
            (f"data: {json.dumps(tc_chunk)}\n\n"
             'data: {"choices":[{"delta":{},"finish_reason":"length"}]}\n\ndata: [DONE]\n\n'),
            (f"data: {json.dumps(tc_chunk)}\n\n"
             'data: {"choices":[{"delta":{},"finish_reason":"content_filter"}]}\n\ndata: [DONE]\n\n'),
        )
        or_settings = DriveSettings(planner_model="openrouter:openai/gpt-6-luna")
        for sse in bad_chat_streams:
            emitted = []
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(lambda _r, text=sse: httpx.Response(200, text=text))
            ) as client:
                with self.assertRaises(ValueError):
                    async for item in stream_plan(client, or_settings, "prompt", b"jpeg"):
                        emitted.append(item)
            self.assertEqual(emitted, [])

        # Anthropic open tool block at EOF and max_tokens stop_reason both fail closed.
        an_truncated = (
            'event: content_block_start\n'
            'data: {"type":"content_block_start","index":0,"content_block":'
            '{"type":"tool_use","id":"tu_1","name":"click","input":{}}}\n\n'
            'event: content_block_delta\n'
            'data: {"type":"content_block_delta","index":0,"delta":'
            '{"type":"input_json_delta","partial_json":"{\\"x\\": 10"}}\n\n'
        )
        an_max = (
            'event: message_delta\n'
            'data: {"type":"message_delta","delta":{"stop_reason":"max_tokens"},'
            '"usage":{"output_tokens":10}}\n\n'
        )
        an_settings = DriveSettings(planner_model="anthropic:claude-haiku-5-5")
        for sse in (an_truncated, an_max):
            emitted = []
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(lambda _r, text=sse: httpx.Response(200, text=text))
            ) as client:
                with self.assertRaises(ValueError):
                    async for item in stream_plan(client, an_settings, "prompt", b"jpeg"):
                        emitted.append(item)
            self.assertEqual(emitted, [])

        # Gemini MAX_TOKENS candidate fails closed.
        gm_max = 'data: {"candidates":[{"finishReason":"MAX_TOKENS","content":{"parts":[]}}]}\n\n'
        gm_settings = DriveSettings(planner_model="gemini:gemini-helium")
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _r: httpx.Response(200, text=gm_max))
        ) as client:
            with self.assertRaises(ValueError):
                _ = [item async for item in stream_plan(client, gm_settings, "prompt", b"jpeg")]
