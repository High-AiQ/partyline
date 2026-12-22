import asyncio
import json
import os
import unittest
from unittest.mock import Mock, patch

import threading

from partyline_helper import drive_uia, drive_uia_com
from partyline_helper.drive_capture import Geometry
from partyline_helper.drive_session import MESSAGES, Drive
from partyline_helper.drive_uia import NOT_WINDOWS, READ_FAILED, Node, read_foreground_elements
from tests.screen_helper_fakes import FakeDesktop, FakeSocket, FakeTerminal
from partyline_helper.client import Session

BUTTON, EDIT, TEXT, PANE, GROUP = 50000, 50004, 50020, 50033, 50026
GEO = Geometry(monitor_left=0, monitor_top=0, monitor_width=1000, monitor_height=500, width=1000, height=500)


def node(kind=BUTTON, rect=(100, 100, 200, 140), **fields):
    return Node(control_type=kind, name=fields.pop("name", "Go"), rect=rect, **fields)


def tree(*children, geometry=GEO, **options):
    root = Node(control_type=PANE, rect=(0, 0, 1000, 500), children=tuple(children))
    elements, truncated = drive_uia.snapshot(root, geometry, **options)
    return elements, truncated


def provider_for(root, title="Doc", pid=7):
    return lambda own_pid, deadline: None if own_pid == pid else (title, pid, root)


class MappingTests(unittest.TestCase):
    def test_identity_scale_gives_box_and_click_center(self):
        (item,), truncated = tree(node(name="Submit", rect=(600, 395, 680, 425)))
        self.assertFalse(truncated)
        self.assertEqual((item["id"], item["role"], item["name"]), (1, "Button", "Submit"))
        self.assertEqual((item["x"], item["y"], item["w"], item["h"]), (600, 395, 80, 30))
        self.assertEqual((item["cx"], item["cy"]), (640, 410))
        self.assertTrue(item["enabled"])
        self.assertFalse(item["focused"])

    def test_negative_multi_monitor_origin_and_hidpi_downscale(self):
        # 1.5x desktop: 1500x750 physical pixels shown as a 1000x500 screenshot, left of the primary.
        geo = Geometry(monitor_left=-1500, monitor_top=-200, monitor_width=1500, monitor_height=750,
                       width=1000, height=500)
        (item,), _ = tree(node(rect=(-1200, -50, -900, 100)), geometry=geo)
        self.assertEqual((item["cx"], item["cy"]), geo.jpeg(-1050, 25))
        self.assertEqual(item["x"], geo.jpeg(-1200, -50)[0])
        self.assertEqual(item["y"], geo.jpeg(-1200, -50)[1])
        self.assertTrue(200 <= item["w"] <= 201 and 100 <= item["h"] <= 101)
        self.assertTrue(0 <= item["cx"] < 1000 and 0 <= item["cy"] < 500)

    def test_partly_outside_monitor_is_clipped_not_dropped(self):
        (item,), _ = tree(node(rect=(950, 480, 1200, 700)))
        self.assertEqual((item["x"], item["y"]), (950, 480))
        self.assertEqual((item["x"] + item["w"], item["y"] + item["h"]), (1000, 500))
        self.assertLess(item["cx"], 1000)

    def test_unfetched_pixels_never_leave_the_monitor(self):
        geo = Geometry(monitor_left=1000, monitor_top=0, monitor_width=1000, monitor_height=500, width=500,
                       height=250)
        items, _ = tree(node(rect=(0, 0, 900, 500)), node(rect=(1900, 10, 2100, 40)), geometry=geo)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["x"] + items[0]["w"], 500)


class FilterTests(unittest.TestCase):
    def test_drops_offscreen_empty_rect_and_out_of_monitor(self):
        items, _ = tree(node(name="off", offscreen=True), node(name="flat", rect=(5, 5, 5, 50)),
                        node(name="inverted", rect=(50, 50, 10, 10)),
                        node(name="gone", rect=(2000, 0, 2100, 40)), node(name="kept"))
        self.assertEqual([i["name"] for i in items], ["kept"])

    def test_prunes_empty_containers_but_keeps_named_text_and_interactive(self):
        items, _ = tree(
            node(PANE, name=""), node(GROUP, name="", value=""), node(TEXT, name=""),
            node(TEXT, name="Total"), node(TEXT, name="", value="42"), node(EDIT, name="", enabled=False),
            node(GROUP, name="", focused=True), node(PANE, name="", focusable=True))
        self.assertEqual([i["role"] for i in items], ["Text", "Text", "Edit", "Group", "Pane"])
        self.assertEqual(items[1]["value"], "42")
        self.assertFalse(items[2]["enabled"])
        self.assertTrue(items[3]["focused"])

    def test_walks_nested_children_breadth_first_with_sequential_ids(self):
        inner = node(name="inner", children=(node(name="deep"),))
        items, _ = tree(inner, node(name="sibling"))
        self.assertEqual([(i["id"], i["name"]) for i in items],
                         [(1, "inner"), (2, "sibling"), (3, "deep")])

    def test_state_fields_and_text_clipping(self):
        (item,), _ = tree(node(EDIT, name="n" * 500, value="v" * 500, automation_id="id", toggle=1,
                               selected=True, expand=1))
        self.assertEqual((len(item["name"]), len(item["value"])), (200, 200))
        self.assertEqual((item["automation_id"], item["toggle"], item["expand"]), ("id", "on", "expanded"))
        self.assertTrue(item["selected"])

    def test_unknown_control_types_are_skipped(self):
        items, _ = tree(node(kind=99999))
        self.assertEqual(items, [])

    def test_password_value_is_never_emitted(self):
        (item,), _ = tree(node(EDIT, name="Secret", value="hunter2", password=True))
        self.assertTrue(item["password"])
        self.assertNotIn("value", item)
        self.assertNotIn("hunter2", json.dumps(item))
        (plain,), _ = tree(node(EDIT, name="User", value="alice"))
        self.assertEqual(plain["value"], "alice")
        self.assertNotIn("password", plain)


class CropAndBudgetTests(unittest.TestCase):
    def test_crop_is_centred_and_keeps_only_intersecting_boxes(self):
        near = node(name="near", rect=(500, 250, 540, 270))
        edge = node(name="edge", rect=(580, 250, 640, 270))  # touches the crop's right side by 1px
        far = node(name="far", rect=(10, 10, 40, 30))
        crop = {"x": 500, "y": 250, "width": 160, "height": 100}  # covers x 420..580, y 200..300
        items, _ = tree(near, edge, far, crop=crop)
        self.assertEqual([i["name"] for i in items], ["near"])
        items, _ = tree(near, edge, far, crop=dict(crop, width=162))
        self.assertEqual([i["name"] for i in items], ["near", "edge"])

    def test_crop_at_the_frame_edge_matches_the_servers_clamped_region(self):
        # The server shifts a box centred near an edge inward: x=0, width=160 returns pixels 0..159.
        inside = node(name="inside", rect=(100, 250, 150, 270))
        outside = node(name="outside", rect=(161, 250, 200, 270))
        items, _ = tree(inside, outside, crop={"x": 0, "y": 250, "width": 160, "height": 100})
        self.assertEqual([i["name"] for i in items], ["inside"])
        far = node(name="far", rect=(900, 450, 990, 490))
        items, _ = tree(far, crop={"x": 999, "y": 499, "width": 160, "height": 120})
        self.assertEqual([i["name"] for i in items], ["far"])

    def test_small_crop_is_widened_to_the_servers_minimum(self):
        wide = node(name="wide", rect=(560, 250, 570, 260))  # 60px right of centre, inside 160x120
        items, _ = tree(wide, crop={"x": 500, "y": 255, "width": 10, "height": 10})
        self.assertEqual([i["name"] for i in items], ["wide"])

    def test_max_elements_truncates_and_clamps(self):
        kids = [node(name=f"b{i}") for i in range(300)]
        items, truncated = tree(*kids, max_elements=3)
        self.assertEqual((len(items), truncated), (3, True))
        items, truncated = tree(*kids, max_elements=10_000)
        self.assertEqual((len(items), truncated), (250, True))
        items, truncated = tree(*kids, max_elements=0)
        self.assertEqual(len(items), 1)
        items, truncated = tree(*kids, max_elements="many")
        self.assertEqual(len(items), 120)
        items, truncated = tree(*kids[:5], max_elements=5)
        self.assertEqual((len(items), truncated), (5, False))

    def test_payload_budget_truncates(self):
        kids = [node(EDIT, name="n" * 200, value="v" * 200, automation_id="a" * 200) for _ in range(200)]
        items, truncated = tree(*kids, max_elements=250)
        self.assertTrue(truncated)
        self.assertLess(len(items), 200)
        self.assertLessEqual(len(json.dumps(items)), 64 * 1024)

    def test_whole_reply_stays_inside_the_budget_with_worst_case_envelope(self):
        kids = [node(EDIT, name="é" * 200, value="é" * 200, automation_id="é" * 200) for _ in range(200)]
        root = Node(control_type=PANE, children=tuple(kids))
        result = read_foreground_elements(GEO, max_elements=250, provider=provider_for(root, title="é" * 500))
        wire = dict(type="drive_uia_result", session_id="s" * 64, req_id="r" * 128, **result)
        self.assertTrue(result["truncated"])
        self.assertLessEqual(len(json.dumps(wire)), 64 * 1024)

    def test_node_cap_and_deadline_truncate(self):
        wide = [node(name=f"b{i}") for i in range(drive_uia.MAX_NODES + 10)]
        root = Node(control_type=PANE, rect=(0, 0, 1000, 500), children=tuple(wide))
        _, truncated = drive_uia.snapshot(root, GEO, max_elements=250)
        self.assertTrue(truncated)
        with patch.object(drive_uia.time, "monotonic", return_value=10.0):
            items, truncated = drive_uia.snapshot(root, GEO, deadline=5.0)
        self.assertEqual((items, truncated), ([], True))

    def test_reader_that_stopped_early_marks_truncated(self):
        root = Node(control_type=PANE, rect=(0, 0, 1000, 500), cut=True)
        self.assertEqual(drive_uia.snapshot(root, GEO), ([], True))


class ReaderTests(unittest.TestCase):
    def test_result_shape(self):
        root = Node(control_type=PANE, children=(node(name="Submit"),))
        result = read_foreground_elements(GEO, provider=provider_for(root, title="T" * 500, pid=9), own_pid=1)
        self.assertTrue(result["ok"])
        self.assertEqual(result["window"], {"title": "T" * 200, "pid": 9})
        self.assertFalse(result["truncated"])
        self.assertEqual(result["elements"][0]["name"], "Submit")

    def test_own_window_is_never_read(self):
        read = Mock(return_value=None)
        self.assertEqual(read_foreground_elements(GEO, provider=read, own_pid=42),
                         {"ok": True, "window": None, "elements": [], "truncated": False})
        self.assertEqual(read.call_args.args[0], 42)

    def test_without_provider_other_platforms_get_a_clean_error(self):
        with patch.object(drive_uia.sys, "platform", "linux"):
            self.assertEqual(read_foreground_elements(GEO), {"ok": False, "error": NOT_WINDOWS})


class Array:
    def __init__(self, items):
        self.items, self.fetched, self.Length = items, 0, len(items)

    def GetElement(self, index):
        self.fetched += 1
        return self.items[index]


class Element:
    """A cached COM element: properties are attributes, unsupported patterns return a sentinel."""
    def __init__(self, kids=None, patterns=None, **props):
        self.props, self.patterns, self.kids = props, patterns or {}, Array(kids or [])

    def __getattr__(self, name):
        if name.startswith("Cached") and name[6:] in self.props:
            return self.props[name[6:]]
        raise AttributeError(name)

    def GetCachedChildren(self):
        return self.kids

    def GetCachedPropertyValueEx(self, ident, ignore_default):
        assert ignore_default is True
        return self.patterns.get(ident, object())


class FakeAutomation:
    def __init__(self, log):
        self.log = log
        self.ControlViewCondition = "control-view"

    def __setattr__(self, name, value):
        if name in ("ConnectionTimeout", "TransactionTimeout"):
            self.log.append((name, value))
        object.__setattr__(self, name, value)

    def CreateCacheRequest(self):
        return Mock()

    def ElementFromHandleBuildCache(self, hwnd, cache):
        self.log.append(("fetch", hwnd, cache.TreeScope))
        return Element(ControlType=PANE, Name="Title", IsPassword=False)


class AutomationTests(unittest.TestCase):
    def test_timeouts_are_set_on_the_automation8_object_before_the_fetch(self):
        log, made = [], []
        uia = Mock()

        def create(cls, interface):
            made.append((cls, interface))
            return FakeAutomation(log)

        with patch.object(drive_uia_com.time, "monotonic", return_value=10.0):
            automation = drive_uia_com.open_automation(create, uia, deadline=11.5)
        self.assertEqual(made, [(uia.CUIAutomation8, uia.IUIAutomation2)])
        title, root = drive_uia_com.fetch(automation, 77, deadline=float("inf"))
        self.assertEqual((title, root.name), ("Title", "Title"))
        self.assertEqual(log, [("ConnectionTimeout", 1500), ("TransactionTimeout", 1500),
                               ("fetch", 77, drive_uia.SUBTREE)])

    def test_older_windows_without_automation8_falls_back(self):
        uia, made = Mock(), []

        def create(cls, interface):
            made.append(cls)
            if cls is uia.CUIAutomation8:
                raise OSError("class not registered")
            return "legacy"

        self.assertEqual(drive_uia_com.open_automation(create, uia, 1.0), "legacy")
        self.assertEqual(made, [uia.CUIAutomation8, uia.CUIAutomation])


    def test_a_failing_timeout_setter_is_an_error_not_an_unbounded_client(self):
        class Broken:
            def __setattr__(self, name, value):
                raise OSError("setter failed")

        made = []
        uia = Mock()

        def create(cls, interface):
            made.append(cls)
            return Broken()

        with self.assertRaises(OSError):
            drive_uia_com.open_automation(create, uia, deadline=1.0)
        self.assertEqual(made, [uia.CUIAutomation8])


class ConvertTests(unittest.TestCase):
    def leaf(self, **props):
        return Element(ControlType=BUTTON, Name="b", IsPassword=False, **props)

    def test_wide_child_list_stops_at_the_node_cap(self):
        kids = [self.leaf() for _ in range(4000)]
        top = Element(kids, ControlType=PANE, Name="w", IsPassword=False)
        root = drive_uia_com.convert(top, deadline=float("inf"))
        self.assertEqual(top.kids.fetched, drive_uia.MAX_NODES - 1)  # the root counts too
        self.assertTrue(root.cut)

    def test_a_tree_exactly_at_the_cap_is_not_marked_truncated(self):
        top = Element([self.leaf() for _ in range(drive_uia.MAX_NODES - 1)], ControlType=PANE, Name="w",
                      IsPassword=False)
        self.assertFalse(drive_uia_com.convert(top, deadline=float("inf")).cut)

    def test_deadline_stops_the_fetch(self):
        top = Element([self.leaf() for _ in range(50)], ControlType=PANE, Name="w", IsPassword=False)
        root = drive_uia_com.convert(top, deadline=0.0)
        self.assertEqual((top.kids.fetched, root.cut), (0, True))

    def test_unreadable_password_flag_never_leaks_a_value(self):
        edit = Element(ControlType=EDIT, Name="x", patterns={30045: "hunter2"})  # no IsPassword property
        node_ = drive_uia_com.convert(edit, deadline=float("inf"))
        self.assertTrue(node_.password)
        self.assertEqual(node_.value, "")

    def test_unsupported_patterns_are_not_invented_and_supported_ones_pass(self):
        plain = drive_uia_com.convert(self.leaf(), deadline=float("inf"))
        self.assertEqual((plain.toggle, plain.selected, plain.expand, plain.value), (None, None, None, ""))
        box_ = drive_uia_com.convert(self.leaf(patterns={30086: 1, 30079: True, 30070: 2, 30045: "v"}),
                                 deadline=float("inf"))
        self.assertEqual((box_.toggle, box_.selected, box_.expand, box_.value), (1, True, 2, "v"))


def make_session():
    session = Session(FakeSocket(), FakeDesktop(), FakeTerminal(), "Desk")

    async def frames(encoder, send):
        await asyncio.Event().wait()

    session.drive = Drive(session, window=Mock(), hooks=Mock(), injector=Mock(), frames=frames,
                          uia_reader=Mock(return_value={"ok": True, "window": None, "elements": [],
                                                        "truncated": False}))
    return session


class WireTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.session = make_session()
        patcher = patch.object(drive_uia, "WORKER", drive_uia.Worker())
        patcher.start()
        self.addCleanup(patcher.stop)
        self.socket, self.drive = self.session.socket, self.session.drive
        self.assertIn("drive_uia", self.drive.open())
        self.addAsyncCleanup(self.drive.close)
        await self.session.dispatch(dict(type="drive_start", session_id="s"))
        self.grant = self.drive.active

    async def request(self, session_id="s", **fields):
        await self.session.dispatch(dict(type="drive_uia_request", session_id=session_id, **fields))

    async def test_capability_and_message_registered(self):
        self.assertIn("drive_uia_request", MESSAGES)
        self.assertEqual(self.drive.open()[-1], "drive_uia")

    async def test_request_round_trips_with_geometry_limits_and_crop(self):
        crop = {"x": 10, "y": 20, "width": 30, "height": 40}
        await self.request(req_id="r1", max_elements=7, crop=crop)
        reply = await asyncio.wait_for(self.socket.next("drive_uia_result"), 1)
        self.assertEqual((reply["session_id"], reply["req_id"], reply["ok"]), ("s", "r1", True))
        self.assertEqual(reply["elements"], [])
        call = self.drive.uia_reader.call_args
        self.assertIs(call.args[0], self.grant.encoder.geometry)
        self.assertEqual((call.kwargs["max_elements"], call.kwargs["crop"]), (7, crop))
        self.assertEqual(call.kwargs["own_pid"], os.getpid())

    async def test_escaped_unicode_title_and_req_id_cannot_overflow_the_wire_budget(self):
        kids = tuple(node(EDIT, rect=(-50, 10, 50, 40), name="\U0001f600" * 200, value="\U0001f600" * 200)
                     for _ in range(60))
        root = Node(control_type=PANE, children=kids)
        self.drive.uia_reader = lambda geometry, **kw: read_foreground_elements(
            geometry, provider=provider_for(root, title="\U0001f600" * 500), **kw)
        await self.request(req_id="\U0001f600" * 300, max_elements=250)
        reply = await asyncio.wait_for(self.socket.next("drive_uia_result"), 1)
        self.assertEqual(len(reply["req_id"]), 128)
        self.assertLessEqual(len(json.dumps(reply)), 64 * 1024)
        self.assertTrue(reply["truncated"])
        self.assertTrue(reply["elements"])

    async def test_a_hung_reader_times_out_then_new_reads_are_refused_until_it_ends(self):
        release = threading.Event()
        self.drive.uia_reader = lambda geometry, **kw: (release.wait(), {"ok": True, "elements": []})[1]
        real = drive_uia.wait

        async def expire(job):
            job.cancel()  # a running thread cannot be cancelled; the reply gives up on it
            raise TimeoutError

        with patch.object(drive_uia, "wait", expire):
            await self.request(req_id="slow")
            first = await asyncio.wait_for(self.socket.next("drive_uia_result"), 1)
        self.assertEqual((first["ok"], first["req_id"]), (False, "slow"))
        self.assertIn("in time", first["error"])
        await self.request(req_id="again")
        busy = await asyncio.wait_for(self.socket.next("drive_uia_result"), 1)
        self.assertEqual((busy["ok"], busy["req_id"]), (False, "again"))
        self.assertIn("busy", busy["error"])
        self.assertIs(self.drive.active, self.grant)
        release.set()
        await real(drive_uia.WORKER.job)
        await self.request(req_id="after")
        self.assertTrue((await asyncio.wait_for(self.socket.next("drive_uia_result"), 1))["ok"])

    async def test_thread_launch_failure_replies_and_frees_the_gate(self):
        with patch.object(drive_uia.threading.Thread, "start", side_effect=RuntimeError("no threads")):
            await self.request(req_id="x")
            reply = await asyncio.wait_for(self.socket.next("drive_uia_result"), 1)
        self.assertEqual((reply["ok"], reply["error"], reply["req_id"]), (False, READ_FAILED, "x"))
        self.assertIsNone(drive_uia.WORKER.job)
        self.assertIs(self.drive.active, self.grant)
        await self.request(req_id="y")
        self.assertTrue((await asyncio.wait_for(self.socket.next("drive_uia_result"), 1))["ok"])

    async def test_missing_req_id_and_malformed_crop_are_tolerated(self):
        await self.request(crop={"x": "no"})
        reply = await asyncio.wait_for(self.socket.next("drive_uia_result"), 1)
        self.assertEqual(reply["req_id"], "")
        self.assertIsNone(self.drive.uia_reader.call_args.kwargs["crop"])

    async def test_reader_failure_is_isolated_to_the_reply(self):
        self.drive.uia_reader.side_effect = OSError("com error with secret path")
        await self.request(req_id="r2")
        reply = await asyncio.wait_for(self.socket.next("drive_uia_result"), 1)
        self.assertEqual((reply["ok"], reply["error"], reply["req_id"]), (False, READ_FAILED, "r2"))
        self.assertNotIn("secret", json.dumps(reply))
        self.assertIs(self.drive.active, self.grant)
        self.drive.uia_reader.side_effect = None
        await self.request(req_id="r3")
        again = await asyncio.wait_for(self.socket.next("drive_uia_result"), 1)
        self.assertTrue(again["ok"])

    async def test_requests_for_another_or_ended_session_are_ignored(self):
        await self.request(session_id="other", req_id="x")
        self.drive.uia_reader.assert_not_called()
        self.drive.stop("done")
        await self.request(req_id="y")
        self.drive.uia_reader.assert_not_called()


if __name__ == "__main__":
    unittest.main()
