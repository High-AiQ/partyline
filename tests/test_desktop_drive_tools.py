import io
import json
import unittest
from unittest.mock import patch

from PIL import Image

from partyline.desktop_drive_commands import GRAMMAR, KNOWN_VERBS, MAX_NOTE_TEXT
from partyline.desktop_drive_realtime_grammar import (
    REALTIME_GRAMMAR,
    REALTIME_TOOL_NAMES,
    planner_grammar,
    realtime_dispatch_ready,
    realtime_tools_for_vendor as grammar_realtime_tools,
)
from partyline.desktop_drive_tools import (
    MAX_TEXT_LEN,
    TOOL_TO_VERB,
    anthropic_tools,
    chat_completions_tools,
    crop_roi_jpeg,
    gemini_tools,
    openai_tools,
    realtime_tools_for_vendor,
    shrink_planner_jpeg,
    tools_for_vendor,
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
        expected = set(TOOL_TO_VERB) - {"exit_realtime_mode"}
        self.assertEqual(len(expected), 21)
        self.assertTrue({"move_relative", "key_burst", "set_keys", "realtime_mode"}.issubset(KNOWN_VERBS))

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

        scroll_schemas = (
            next(t["parameters"] for t in oa if t["name"] == "scroll"),
            next(t["input_schema"] for t in an if t["name"] == "scroll"),
            by_name["scroll"]["parameters"],
            next(t["function"]["parameters"] for t in cc if t["function"]["name"] == "scroll"),
        )
        for schema in scroll_schemas:
            self.assertEqual(schema["required"], ["x", "y"])
            for axis in ("dx", "dy"):
                self.assertEqual(schema["properties"][axis]["minimum"], -100)
                self.assertEqual(schema["properties"][axis]["maximum"], 100)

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
            ("scroll", {"x": 100, "y": 200, "dy": -5},
             ("scroll", {"x": 100, "y": 200, "dx": 0, "dy": -5})),
            ("scroll", {"x": 100, "y": 200, "dx": 3},
             ("scroll", {"x": 100, "y": 200, "dx": 3, "dy": 0})),
            ("scroll", {"x": 100, "y": 200},
             ("scroll", {"x": 100, "y": 200, "dx": 0, "dy": 0})),
            ("scroll", {"x": 100, "y": 200, "dx": None, "dy": None},
             ("scroll", {"x": 100, "y": 200, "dx": 0, "dy": 0})),
            ("scroll", {"x": 100, "y": 200, "dx": 0, "dy": -600},
             ("scroll", {"x": 100, "y": 200, "dx": 0, "dy": -10})),
            ("scroll", {"x": 100, "y": 200, "dy": -300},
             ("scroll", {"x": 100, "y": 200, "dx": 0, "dy": -5})),
            ("scroll", {"x": 100, "y": 200, "dy": 120},
             ("scroll", {"x": 100, "y": 200, "dx": 0, "dy": 2})),
            ("scroll", {"x": 100, "y": 200, "dy": 10000},
             ("scroll", {"x": 100, "y": 200, "dx": 0, "dy": 100})),
            ("scroll", {"x": 100, "y": 200, "dx": -10000, "dy": 101},
             ("scroll", {"x": 100, "y": 200, "dx": -100, "dy": 2})),
            ("type_text", {"text": "   "}, ("type", {"text": "   "})),
            ("press_key", {"key": "Ctrl + Shift + Tab"}, ("press", {"key": "ctrl+shift+tab"})),
            ("hold_key", {"key": "Shift"}, ("hold", {"key": "shift"})),
            ("release_key", {"key": "Shift"}, ("release", {"key": "shift"})),
            ("wait", {"ms": 250.2}, ("wait", {"ms": 250})),
            ("zoom", {"x": 640, "y": 360}, ("zoom", {"x": 640, "y": 360, "width": 480, "height": 320})),
            ("zoom", {"x": 10, "y": 10, "width": 50, "height": 2000},
             ("zoom", {"x": 10, "y": 10, "width": 160, "height": 720})),
            ("note", {"text": "Remember section 3"}, ("note", {"text": "Remember section 3"})),
            ("note", {"text": "n" * 600}, ("note", {"text": "n" * MAX_NOTE_TEXT})),
            ("note", {"text": " " * MAX_NOTE_TEXT + "tail"}, ("note", {"text": "tail"})),
            ("say", {"text": "Opening panel"}, ("say", {"text": "Opening panel"})),
            ("ask", {"text": "Proceed?"}, ("ask", {"text": "Proceed?"})),
            ("overlay", {"text": "Check", "color": "#AA11bb", "size": "lg", "theme": "light"},
             ("overlay", {"text": "Check", "x": None, "y": None,
                          "color": "#aa11bb", "size": "lg", "theme": "light"})),
            ("clear_overlay", {}, ("clear", {})),
            ("clear_overlay", None, ("clear", {})),
            ("done", {"text": "All set"}, ("done", {"text": "All set"})),
            ("move_relative", {"dx": -4000, "dy": 4000}, ("move_relative", {"dx": -4000, "dy": 4000})),
            ("move_relative", {"dx": 12, "dy": -3}, ("move_relative", {"dx": 12, "dy": -3})),
            ("key_burst", {"key": "Ctrl + E", "ms": 120}, ("key_burst", {"key": "ctrl+e", "ms": 120})),
            ("key_burst", {"key": "space", "ms": 10}, ("key_burst", {"key": "space", "ms": 10})),
            ("key_burst", {"key": "e", "ms": 2000}, ("key_burst", {"key": "e", "ms": 2000})),
            ("set_keys", {"keys": []}, ("set_keys", {"keys": []})),
            ("set_keys", {"keys": ["W", "Shift", "w"]}, ("set_keys", {"keys": ["w", "shift"]})),
            ("set_keys", {"keys": ["a", "b", "c", "d", "e", "f", "g", "h"]},
             ("set_keys", {"keys": ["a", "b", "c", "d", "e", "f", "g", "h"]})),
            ("realtime_mode", {"enabled": True, "objective": "steer and collect coins"},
             ("realtime_mode", {"enabled": True, "objective": "steer and collect coins"})),
            ("realtime_mode", {"enabled": False}, ("realtime_mode", {"enabled": False})),
            ("realtime_mode", {"enabled": False, "objective": "   "}, ("realtime_mode", {"enabled": False})),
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
            ("click", {"coordinate": [10, 10]}),
            ("click", {"x": 10, "y": 10, "double": False}),
            ("click", {"x": 10, "y": 10, "description": "a control"}),
            ("click", {"x": 10}),
            ("scroll", {"x": 10, "y": 10, "dx": 0, "dy": 10001}),
            ("scroll", {"x": 10, "y": 10, "dx": -10001, "dy": 0}),
            ("scroll", {"x": 10, "y": 10, "dy": float("nan")}),
            ("scroll", {"x": 10, "y": 10, "dy": float("inf")}),
            ("scroll", {"x": 10, "y": 10, "dy": True}),
            ("scroll", {"x": 10, "y": 10, "dy": "down"}),
            ("scroll", {"x": 10, "y": 10, "extra": 1}),
            ("wait", {"ms": -1}),
            ("wait", {"ms": 5001}),
            ("press_key", {"key": ";rm -rf"}),
            ("hold_key", {"key": "ctrl+c"}),
            ("release_key", {"key": "ctrl+c"}),
            ("say", {"text": "   "}),
            ("done", {"text": "\ud800"}),
            ("note", {"text": "   "}),
            ("note", {"text": "n" * (MAX_TEXT_LEN + 1)}),
            ("zoom", {"x": 10, "y": 10, "width": 0}),
            ("zoom", {"x": 10, "y": 10, "height": -10}),
            ("overlay", {"color": "red"}),
            ("overlay", {"text": "ok", "color": "javascript:alert(1)"}),
            ("clear_overlay", {"extra": True}),
            ("move_relative", {"dx": 4001, "dy": 0}),
            ("move_relative", {"dx": 0, "dy": -4001}),
            ("move_relative", {"dx": 12.6, "dy": 0}),
            ("move_relative", {"dx": 0, "dy": -3.2}),
            ("move_relative", {"dx": 12.0, "dy": 0}),
            ("move_relative", {"dx": True, "dy": 0}),
            ("move_relative", {"dx": float("nan"), "dy": 0}),
            ("move_relative", {"dx": 10}),
            ("key_burst", {"key": "e", "ms": 9}),
            ("key_burst", {"key": "e", "ms": 2001}),
            ("key_burst", {"key": "e", "ms": 120.4}),
            ("key_burst", {"key": "e", "ms": 100.0}),
            ("key_burst", {"key": ";rm -rf", "ms": 100}),
            ("key_burst", {"key": "e", "ms": True}),
            ("set_keys", {"keys": "w"}),
            ("set_keys", {"keys": ["a", "b", "c", "d", "e", "f", "g", "h", "i"]}),
            ("set_keys", {"keys": ["ctrl+c"]}),
            ("set_keys", {"keys": [123]}),
            ("realtime_mode", {"enabled": "yes"}),
            ("realtime_mode", {"enabled": 1}),
            ("realtime_mode", {"enabled": True, "objective": 42}),
            ("realtime_mode", {"enabled": True, "objective": "\ud800"}),
            ("realtime_mode", {"enabled": True, "extra": 1}),
        )
        for name, args in bad_cases:
            with self.subTest(name=name, args=args):
                with self.assertRaises(ValueError):
                    validate_tool_call(name, args, 1280, 720)

        for args in (
            {"x": 10, "y": 10, "dx": 0, "dy": 10001},
            {"x": 10, "y": 10, "dx": -10001, "dy": 0},
            {"x": 10, "y": 10, "dy": 10**400},
            {"x": 10, "y": 10, "dy": float("nan")},
            {"x": 10, "y": 10, "dy": float("inf")},
            {"x": 10, "y": 10, "dy": True},
            {"x": 10, "y": 10, "dy": "down"},
            {"x": 10, "y": 10, "extra": 1},
        ):
            with self.subTest(scroll_invalid=args):
                with self.assertRaisesRegex(ValueError, "^invalid scroll$"):
                    validate_tool_call("scroll", args, 1280, 720)

    def test_realtime_subset_schemas_and_grammars(self):
        expected_rt = {
            "set_keys", "move_relative", "key_burst", "click",
            "press_key", "say", "done",
        }
        self.assertEqual(REALTIME_TOOL_NAMES, expected_rt)
        expected_rt.add("exit_realtime_mode")
        self.assertEqual({t["name"] for t in realtime_tools_for_vendor("openai")}, expected_rt)
        self.assertEqual({t["name"] for t in realtime_tools_for_vendor("anthropic")}, expected_rt)
        gm_rt = realtime_tools_for_vendor("gemini")
        self.assertEqual({t["name"] for t in gm_rt[0]["functionDeclarations"]}, expected_rt)
        self.assertNotIn("additionalProperties", json.dumps(gm_rt))
        self.assertEqual(
            {t["function"]["name"] for t in realtime_tools_for_vendor("openrouter")},
            expected_rt,
        )
        self.assertEqual(grammar_realtime_tools("openai"), realtime_tools_for_vendor("openai"))

        for token in ("set_keys", "move_relative", "key_burst", "exit_realtime_mode", "done"):
            self.assertIn(token, REALTIME_GRAMMAR)
        self.assertLess(len(REALTIME_GRAMMAR.split()), 220)
        self.assertIn("ctrl+t", GRAMMAR)
        self.assertTrue(realtime_dispatch_ready())
        with patch("partyline.desktop_drive_loop.run_realtime_motor", None):
            self.assertFalse(realtime_dispatch_ready())
            self.assertEqual(len(tools_for_vendor("openai")), 17)
        self.assertEqual(len(tools_for_vendor("openai")), 21)
        self.assertEqual(len(tools_for_vendor("openai", include_realtime=True)), 21)
        self.assertNotIn("realtime_mode(", planner_grammar(include_realtime=False))
        self.assertIn("realtime_mode(", planner_grammar(include_realtime=True))


class CropRoiTests(unittest.TestCase):
    def test_crop_roi_jpeg_centering_clamping_and_errors(self):
        jpeg = make_test_jpeg(800, 600)
        crop, region = crop_roi_jpeg(jpeg, 400, 300, 400, 300, 800, 600)
        self.assertEqual(region, {"x": 200, "y": 150, "width": 400, "height": 300,
                                  "image_width": 800, "image_height": 600})
        with Image.open(io.BytesIO(crop)) as img:
            self.assertEqual(img.size, (400, 300))

        _, tl = crop_roi_jpeg(jpeg, 5, 5, 300, 200, 800, 600)
        self.assertEqual((tl["x"], tl["y"], tl["width"], tl["height"]), (0, 0, 300, 200))
        _, br = crop_roi_jpeg(jpeg, 799, 599, 300, 200, 800, 600)
        self.assertEqual((br["x"], br["y"], br["width"], br["height"]), (500, 400, 300, 200))

        _, min_box = crop_roi_jpeg(jpeg, 400, 300, 40, 40, 800, 600)
        self.assertEqual((min_box["width"], min_box["height"]), (160, 120))
        _, max_box = crop_roi_jpeg(jpeg, 400, 300, 2000, 2000, 800, 600)
        self.assertEqual((max_box["x"], max_box["y"], max_box["width"], max_box["height"]),
                         (0, 0, 800, 600))

        _, scaled = crop_roi_jpeg(jpeg, 800, 600, 400, 300, 1600, 1200)
        self.assertEqual((scaled["x"], scaled["y"], scaled["width"], scaled["height"]),
                         (600, 450, 400, 300))
        self.assertEqual((scaled["image_width"], scaled["image_height"]), (800, 600))

        tiny = make_test_jpeg(8, 8)
        for bad_bytes, w, h in ((b"not-a-jpeg", 800, 600), (b"", 800, 600),
                                (tiny, 8, 8), (jpeg, 0, 600)):
            with self.assertRaises(ValueError):
                crop_roi_jpeg(bad_bytes, 10, 10, 200, 200, w, h)

    def test_shrink_planner_jpeg_downscales_only_large_images(self):
        large = make_test_jpeg(1920, 1080)
        shrunk = shrink_planner_jpeg(large)
        self.assertLess(len(shrunk), len(large))
        with Image.open(io.BytesIO(shrunk)) as img:
            self.assertEqual(img.size, (1024, 576))

        small = make_test_jpeg(640, 480)
        self.assertIs(shrink_planner_jpeg(small), small)
        for bad in (b"", b"not-a-jpeg", make_test_jpeg(8, 8)):
            self.assertIs(shrink_planner_jpeg(bad), bad)
