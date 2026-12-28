"""Unit tests for Qwen3-VL-8B preset, normalized coordinate scaling, and guidance alignment."""

import inspect
import io
import json
import logging
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from PIL import Image

from partyline.desktop_drive_coords import scale_semantic_args, uses_normalized_coords
from partyline.desktop_drive_local_realtime import resolve_launcher
from partyline.desktop_drive_providers import _zoom_caption
from partyline.desktop_drive_settings import (
    DEFAULT_LOCAL_PLANNER_URL,
    LEGACY_MOTOR_VLM_MODEL,
    LOCAL_PLANNER_VLM_8B_MODEL,
    PLANNERS,
    DriveSettings,
)
from partyline.desktop_drive_subgoal import SubGoal, planner_jpeg, stream_options
from partyline.desktop_drive_tools import ToolCall, decode_plan_item, shrink_planner_jpeg
from partyline.desktop_drive_uia import resolve_uia
from tests.test_desktop_drive_engine import EngineTestCase, frame
from tests.test_desktop_drive_routes import DesktopFixture

PATH = "/api/settings/desktop-drive"
ELEMENTS = [{"role": "Button", "name": "Save", "cx": 10, "cy": 20}]


class PresetAndLauncherTests(DesktopFixture):
    def test_8b_preset_autofills_port_recovers_and_resolves_launcher(self):
        self.assertIn(LOCAL_PLANNER_VLM_8B_MODEL, PLANNERS)
        self.assertNotIn(LEGACY_MOTOR_VLM_MODEL, PLANNERS)
        resp = self.client.put(PATH, json={"planner_model": LOCAL_PLANNER_VLM_8B_MODEL})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["planner_base_url"], DEFAULT_LOCAL_PLANNER_URL)
        self.assertIn(LOCAL_PLANNER_VLM_8B_MODEL, body["available_planners"])
        self.assertIn(LOCAL_PLANNER_VLM_8B_MODEL, body["realtime_stt_states"])
        self.db.set_setting("desktop_drive:1", json.dumps({
            "planner_model": LOCAL_PLANNER_VLM_8B_MODEL,
            "planner_base_url": "http://127.0.0.1:0",
            "decision_model": "local",
        }))
        recovered = DriveSettings.load(self.db, 1)
        self.assertEqual((recovered.planner_model, recovered.planner_base_url),
                         (LOCAL_PLANNER_VLM_8B_MODEL, DEFAULT_LOCAL_PLANNER_URL))
        with patch.dict(os.environ, {}, clear=True):
            with patch("os.path.isfile", return_value=True), patch("os.access", return_value=True):
                self.assertEqual(resolve_launcher(LOCAL_PLANNER_VLM_8B_MODEL),
                                 ["/mnt/ai/run-qwen3-vl-8b-planner.sh"])
            with patch("os.path.isfile", return_value=False):
                self.assertIsNone(resolve_launcher(LOCAL_PLANNER_VLM_8B_MODEL))
        with patch.dict(os.environ, {"PARTYLINE_LOCAL_PLANNER_8B_CMD": "/bin/echo env-8b"}, clear=True):
            self.assertEqual(resolve_launcher(LOCAL_PLANNER_VLM_8B_MODEL), ["/bin/echo", "env-8b"])


class NormalizedCoordsAndGuidanceTests(unittest.TestCase):
    def test_detection_and_downscale_defaults(self):
        sig = inspect.signature(shrink_planner_jpeg)
        self.assertEqual((sig.parameters["max_long_edge"].default, sig.parameters["quality"].default),
                         (1024, 72))
        for model in (LEGACY_MOTOR_VLM_MODEL, LOCAL_PLANNER_VLM_8B_MODEL,
                      "openai-compatible:org/qwen3_vl_custom", "openrouter:qwen/qwen3-vl-8b-instruct"):
            self.assertTrue(uses_normalized_coords(model), model)
        for model in ("openai:gpt-6-luna", "gemini:gemini-4-hydrogen", "anthropic:claude-sonnet-5-5",
                      "fake:test", "openai-compatible:local", "qwen3-vl:other", ""):
            self.assertFalse(uses_normalized_coords(model), model)

    def test_planner_jpeg_caps_unzoomed_frames_of_normalized_models(self):
        def jpeg(width, height):
            Image.new("RGB", (width, height), "navy").save(buf := io.BytesIO(), "JPEG")
            return buf.getvalue()

        large, small = jpeg(3840, 2160), jpeg(1280, 720)
        rich, zoom = {"elements": ["x"] * 10}, (b"crop", {})
        goal = SubGoal(controls=True)
        for name, bound, extra, active_zoom, nudge, normalized, size in (
            ("rich", goal, rich, None, None, True, (1024, 576)),
            ("rich native", goal, rich, None, None, False, (1024, 576)),
            ("nudge", goal, rich, None, "retry", True, (1280, 720)),
            ("few controls", goal, {}, None, None, True, (1280, 720)),
            ("voice", SubGoal(), {}, None, None, True, (1280, 720)),
            ("zoom", goal, rich, zoom, None, True, (3840, 2160)),
            ("nudge native", goal, rich, None, "retry", False, (3840, 2160)),
        ):
            with self.subTest(name):
                out = planner_jpeg(bound, extra, active_zoom, nudge, large, normalized=normalized)
                self.assertEqual(Image.open(io.BytesIO(out)).size, size)
        self.assertIs(planner_jpeg(goal, {}, None, None, small, normalized=True), small)

    def test_scaling_before_clamping_and_crop_bounds(self):
        log = logging.getLogger("test.qwen3_vl")

        def dec(kind, item, w, h, *, overlay=None, norm=True):
            return decode_plan_item(kind, item, w, h, overlay, used_tools=(kind == "tool"),
                                    has_output=False, plain_lines=[], logger=log, normalized_coords=norm)

        cases = (
            ("tool", ToolCall("click", {"x": 950, "y": 28}), 1920, 1080, True,
             ("click", {"x": 1824, "y": 30, "button": "left"})),
            ("line", "click 950 28 right", 1920, 1080, True,
             ("click", {"x": 1824, "y": 30, "button": "right"})),
            ("tool", ToolCall("click", {"x": 950, "y": 500}), 800, 600, True,
             ("click", {"x": 760, "y": 300, "button": "left"})),
            ("line", "click 950 500", 800, 600, True, ("click", {"x": 760, "y": 300, "button": "left"})),
            ("tool", ToolCall("click", {"x": 950, "y": 500}), 100, 100, True,
             ("click", {"x": 95, "y": 50, "button": "left"})),
            ("tool", ToolCall("double_click", {"x": 500, "y": 250}), 800, 600, True,
             ("double", {"x": 400, "y": 150})),
            ("tool", ToolCall("move", {"x": 250, "y": 750}), 800, 600, True, ("move", {"x": 200, "y": 450})),
            ("tool", ToolCall("drag", {"x1": 100, "y1": 200, "x2": 950, "y2": 800}), 800, 600, True,
             ("drag", {"x1": 80, "y1": 120, "x2": 760, "y2": 480})),
            ("tool", ToolCall("scroll", {"x": 950, "y": 500, "dx": 2, "dy": -5}), 800, 600, True,
             ("scroll", {"x": 760, "y": 300, "dx": 2, "dy": -5})),
            ("tool", ToolCall("zoom", {"x": 950, "y": 28, "width": 250, "height": 300}), 1920, 1080, True,
             ("zoom", {"x": 1824, "y": 30, "width": 480, "height": 324})),
            ("tool", ToolCall("zoom", {"x": 500, "y": 500}), 800, 600, True,
             ("zoom", {"x": 400, "y": 300, "width": 480, "height": 320})),
            ("tool", ToolCall("click", {"x": 10**310, "y": -(10**310)}), 800, 600, True,
             ("click", {"x": 799, "y": 0, "button": "left"})),
            ("tool", ToolCall("click", {"x": 950, "y": 28}), 1920, 1080, False,
             ("click", {"x": 950, "y": 28, "button": "left"})),
            ("tool", ToolCall("click", {"x": 950, "y": 500}), 800, 600, False,
             ("click", {"x": 799, "y": 500, "button": "left"})),
        )
        for kind, item, w, h, norm, expected in cases:
            self.assertEqual(dec(kind, item, w, h, norm=norm), expected)
        active = {"text": "Pinned", "x": 123, "y": 456, "color": "white", "size": "md", "theme": "dark"}
        self.assertEqual(
            dec("tool", ToolCall("overlay", {"color": "amber"}), 800, 600, overlay=active)[1]["x"], 123)
        self.assertEqual(
            dec("tool", ToolCall("overlay", {"text": "Hi", "x": 950, "y": 500}), 800, 600)[1]["x"], 760)
        self.assertIsNone(
            dec("tool", ToolCall("overlay", {"text": "Hi", "x": None, "y": 500}), 800, 600)[1]["x"])
        self.assertEqual(
            scale_semantic_args("click_element",
                                {"name": "Save", "crop": {"x": 500, "y": 500, "width": 0, "height": -5}},
                                800, 600)["crop"],
            {"x": 400, "y": 300, "width": 1, "height": 1},
        )
        self.assertIs(scale_semantic_args("click_element",
                                          {"name": "Save", "crop": {"x": 0, "y": 0, "width": True,
                                                                    "height": 5}},
                                          800, 600)["crop"]["width"], True)

    def test_guidance_and_zoom_caption_align_with_normalized_coords(self):
        qwen = SimpleNamespace(planner_model=LOCAL_PLANNER_VLM_8B_MODEL)
        other = SimpleNamespace(planner_model="openai:gpt-6-luna")
        for goal, semantic in ((SubGoal(), False), (SubGoal(controls=True), True)):
            opts = stream_options(qwen, goal, semantic)
            self.assertIn("0..1000", opts["system_prompt"])
            self.assertNotIn("always click full-screen pixel coords", opts["system_prompt"])
            self.assertNotIn("use the listed (cx, cy) pixel coordinates", opts["system_prompt"])
            tools_json = json.dumps(opts["tools_override"])
            self.assertIn("0..1000 normalized", tools_json)
            if semantic:
                self.assertIn("pass the listed (cx, cy), already\n  0..1000", opts["system_prompt"])
                self.assertIn("elements list is already in this same 0..1000", opts["system_prompt"])
                self.assertIn("so is every point in completed_so_far", opts["system_prompt"])
                self.assertNotIn("do NOT copy raw", opts["system_prompt"])
                self.assertNotIn("in full-screen pixels", tools_json)
            o_opts = stream_options(other, goal, semantic)
            if not semantic:
                self.assertEqual(o_opts, {})
            else:
                self.assertNotIn("0..1000", o_opts["system_prompt"])
        region = {"x": 100, "y": 50, "width": 320, "height": 240}
        self.assertIn("0..1000 normalized", _zoom_caption(region, normalized=True))
        self.assertIn("0..1000 normalized", _zoom_caption(None, normalized=True))
        self.assertIn("full-screen pixels", _zoom_caption(region, normalized=False))


class EndToEndQwen3VLLoopTests(EngineTestCase):
    async def test_prompt_elements_are_normalized_while_clicks_and_report_stay_native(self):
        from partyline.desktop_drive_protocol import decode_binary

        controls = [{"role": "Button", "name": "Save", "cx": 1824, "cy": 30},
                    {"role": "Button", "name": "Edge", "cx": 5000, "cy": -4},
                    {"role": "Text", "name": "Bare"}]
        requests, prompts = [], []
        socket = self.session.device["socket"]
        orig_send = socket.send_json

        async def send_json(message):
            if message["type"] != "drive_uia_request":
                return await orig_send(message)
            requests.append(message["max_elements"])
            resolve_uia(self.session, {"req_id": message["req_id"], "ok": True,
                                       "window": {"title": "Ready"}, "elements": controls})

        socket.send_json = send_json
        self.session.device["capabilities"] = ["drive_uia"]
        self.session.hub.realtime_supervisor = None
        meta, jpeg = decode_binary(frame(self.session.id, 1))
        self.session.latest = (SimpleNamespace(**{**vars(meta), "width": 1920, "height": 1080}), jpeg)

        async def plan(_c, _s, prompt, _j, **_kw):
            prompts.append(json.loads(prompt))
            yield ToolCall("click_element", {"name": "Save"}) if len(prompts) == 1 else 'done "ok"\n'

        native = ['Button "Save" (1824,30)', 'Button "Edge" (5000,-4)', 'Text "Bare"']
        for model, shown in (
            (LOCAL_PLANNER_VLM_8B_MODEL, ['Button "Save" (950,28)', 'Button "Edge" (1000,0)', 'Text "Bare"']),
            ("openai:gpt-6-luna", native),
        ):
            with self.subTest(model=model):
                for seen in (self.sent, requests, prompts):
                    seen.clear()
                self.session.db.get_setting.return_value = json.dumps(
                    {"planner_model": model, "decision_model": "local"})
                still = AsyncMock(return_value=self.session.latest)
                with patch.object(self.session, "frame_for_turn", still), \
                        patch("partyline.desktop_drive_loop.stream_plan", plan):
                    res = await self.session.run(text="save it", goal=SubGoal(
                        controls=True, skip_step_eval=True, include_final_elements=True))
                self.assertTrue(res.ok, res.summary)
                self.assertEqual([p["elements"] for p in prompts], [shown, shown])
                self.assertEqual([m["args"] for m in self.sent if m["type"] == "drive_cmd"],
                                 [{"x": 1824, "y": 30, "button": "left"}])
                # Two turns and the landing report: the click itself used the turn's cached controls.
                self.assertEqual(requests, [120, 120, 120])
                self.assertEqual(res.elements, native)

    async def test_loop_scales_qwen3_vl_and_keeps_native_models_unscaled(self):
        from partyline.desktop_drive_protocol import decode_binary
        from partyline.desktop_drive_tools import crop_roi_jpeg

        seen_crops, prompts = [], []
        socket = self.session.device["socket"]
        orig_send = socket.send_json

        async def send_capture(message):
            if message["type"] == "drive_uia_request":
                if message.get("crop") is not None:
                    seen_crops.append(message["crop"])
                resolve_uia(self.session, {"req_id": message["req_id"], "ok": True,
                                           "window": {"title": "Ready"}, "elements": ELEMENTS})
                return
            await orig_send(message)

        socket.send_json = send_capture
        self.session.device["capabilities"] = ["drive_uia"]
        buf = io.BytesIO()
        Image.new("RGB", (800, 600), "teal").save(buf, "JPEG", quality=85)
        meta = decode_binary(frame(self.session.id, 1))[0]
        self.session.latest = (SimpleNamespace(**{**vars(meta), "width": 800, "height": 600}), buf.getvalue())
        self.session.hub.realtime_supervisor = None
        goal = SubGoal(controls=True, skip_step_eval=True)

        async def drive(*turns):
            prompts.clear()

            async def plan(_c, _s, prompt, _j, **_kw):
                prompts.append(prompt)
                for item in turns[min(len(prompts), len(turns)) - 1]:
                    yield item

            with patch.object(self.session, "frame_for_turn", AsyncMock(return_value=self.session.latest)), \
                    patch("partyline.desktop_drive_loop.stream_plan", plan):
                return await self.session.run(text="go", goal=goal)

        self.session.db.get_setting.return_value = json.dumps({
            "planner_model": LOCAL_PLANNER_VLM_8B_MODEL, "decision_model": "local",
        })
        with patch("partyline.desktop_drive_tools.crop_roi_jpeg", wraps=crop_roi_jpeg) as zoom_spy:
            res = await drive(
                [ToolCall("click", {"x": 950, "y": 500}),
                 ToolCall("drag", {"x1": 100, "y1": 200, "x2": 950, "y2": 800}),
                 ToolCall("scroll", {"x": 500, "y": 500, "dy": -5}),
                 ToolCall("zoom", {"x": 950, "y": 500, "width": 250, "height": 500}),
                 ToolCall("click_element", {"name": "Save",
                                            "crop": {"x": 500, "y": 500, "width": 0, "height": 500}}),
                 ToolCall("click_element", {"name": "Save"})],
                ['done "ok"\n'],
            )
        self.assertTrue(res.ok, res.summary)
        cmds = [(m["verb"], m["args"]) for m in self.sent if m["type"] == "drive_cmd"]
        self.assertEqual(cmds[:3], [("click", {"x": 760, "y": 300, "button": "left"}),
                                    ("drag", {"x1": 80, "y1": 120, "x2": 760, "y2": 480}),
                                    ("scroll", {"x": 400, "y": 300, "dx": 0, "dy": -5})])
        self.assertEqual(zoom_spy.call_args.args[1:], (760, 300, 200, 300, 800, 600))
        self.assertEqual(seen_crops, [{"x": 400, "y": 300, "width": 1, "height": 300}])
        self.assertNotIn("crop", res.actions[4]["args"])

        self.sent.clear()
        seen_crops.clear()
        self.session.db.get_setting.return_value = json.dumps({
            "planner_model": "openai:gpt-6-luna", "decision_model": "local",
        })
        native = await drive(
            [ToolCall("click", {"x": 950, "y": 500}),
             ToolCall("click_element", {"name": "Save",
                                        "crop": {"x": 400, "y": 300, "width": 200, "height": 150}})],
            ['done "ok"\n'],
        )
        self.assertTrue(native.ok, native.summary)
        cmds = [(m["verb"], m["args"]) for m in self.sent if m["type"] == "drive_cmd"]
        self.assertEqual(cmds[0], ("click", {"x": 799, "y": 500, "button": "left"}))
        self.assertEqual(seen_crops, [{"x": 400, "y": 300, "width": 200, "height": 150}])

    async def test_timeline_is_normalized_and_replaces_native_actions_in_the_prompt(self):
        from partyline.desktop_drive_protocol import decode_binary

        meta, jpeg = decode_binary(frame(self.session.id, 1))
        self.session.latest = (SimpleNamespace(**{**vars(meta), "width": 1920, "height": 1080}), jpeg)
        self.session.hub.realtime_supervisor = None
        prompts = []

        async def plan(_c, _s, prompt, _j, **_kw):
            prompts.append(json.loads(prompt))
            if len(prompts) > 1:
                yield 'done "ok"\n'
                return
            yield ToolCall("click", {"x": 950, "y": 28})
            yield ToolCall("note", {"text": "menu open"})
            yield ToolCall("drag", {"x1": 101, "y1": 203, "x2": 951, "y2": 807})
            yield ToolCall("double_click", {"x": 333, "y": 667})

        ran = ["1. click(950,28)", "2. note: menu open", "3. drag(101,203,951,807)",
               "4. double_click(333,667)"]
        for goal in (SubGoal(controls=True, skip_step_eval=True), SubGoal(skip_step_eval=True)):
            with self.subTest(controls=goal.controls):
                prompts.clear()
                self.session.db.get_setting.return_value = json.dumps(
                    {"planner_model": LOCAL_PLANNER_VLM_8B_MODEL, "decision_model": "local"})
                still = AsyncMock(return_value=self.session.latest)
                with patch.object(self.session, "frame_for_turn", still), \
                        patch("partyline.desktop_drive_loop.stream_plan", plan):
                    res = await self.session.run(text="go", goal=goal)
                self.assertTrue(res.ok, res.summary)
                self.assertEqual(res.actions[0]["args"], {"x": 1824, "y": 30, "button": "left"})
                self.assertEqual(len(res.actions), 3)
                if goal.controls:
                    self.assertEqual((prompts[1]["actions"], prompts[1]["completed_so_far"]), ([], ran))
                else:
                    self.assertEqual(prompts[1]["actions"], res.actions)
                    self.assertNotIn("completed_so_far", prompts[1])
