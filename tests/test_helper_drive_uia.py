import asyncio
import json
import os
import unittest
from unittest.mock import Mock, patch

import threading

from partyline_helper import drive_uia, drive_uia_com, drive_uia_jobs, drive_uia_rank
from partyline_helper.drive_capture import Geometry
from partyline_helper.drive_session import MESSAGES, Drive
from partyline_helper.drive_uia import NOT_WINDOWS, READ_FAILED, Node, read_foreground_elements
from tests.screen_helper_fakes import FakeDesktop, FakeSocket, FakeTerminal
from partyline_helper.client import Session

BUTTON, EDIT, TEXT, PANE, GROUP = 50000, 50004, 50020, 50033, 50026
CHECK, DOC, WINDOW, LIST = 50002, 50030, 50032, 50008
COMBO, ITEM, MENU, MENU_ITEM = 50003, 50007, 50009, 50011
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


def row(kind, n, top=0, **fields):
    """One 20px-tall control per row, stacked from `top`, wide enough to leave room for a click center."""
    return node(kind, name=fields.pop("name", f"c{n}"), rect=(10, top + n * 6, 50, top + n * 6 + 4), **fields)


class ViewportClipTests(unittest.TestCase):
    def doc(self, *children, rect=(0, 100, 1000, 300), **fields):
        return node(DOC, name="https://example.test/", rect=rect, children=children, **fields)

    def test_scrolled_out_children_are_dropped_and_visible_ones_keep_exact_centres(self):
        above = node(CHECK, name="above", rect=(10, 20, 30, 40))  # IsOffscreen=False but outside the page
        below = node(CHECK, name="below", rect=(10, 400, 30, 420))
        seen = node(CHECK, name="seen", rect=(50, 150, 70, 170))
        items, _ = tree(self.doc(above, seen, below))
        self.assertEqual([i["name"] for i in items], ["https://example.test/", "seen"])
        self.assertEqual((items[1]["cx"], items[1]["cy"]), (60, 160))

    def test_partly_scrolled_control_is_clicked_inside_the_viewport_and_a_sliver_is_dropped(self):
        half = node(CHECK, name="half", rect=(10, 280, 30, 320))  # only y 280..300 is visible
        sliver = node(CHECK, name="sliver", rect=(10, 299, 30, 330))  # 1px visible
        top = node(CHECK, name="top", rect=(10, 60, 30, 120))  # only y 100..120 is visible
        items, _ = tree(self.doc(half, sliver, top))
        by_name = {i["name"]: i for i in items}
        self.assertNotIn("sliver", by_name)
        self.assertEqual((by_name["half"]["cx"], by_name["half"]["cy"]), (20, 290))
        self.assertEqual((by_name["half"]["y"], by_name["half"]["h"]), (280, 20))
        self.assertEqual((by_name["top"]["cx"], by_name["top"]["cy"]), (20, 110))

    def test_clip_nests_through_lists_tables_and_dialogs_but_not_the_root_window(self):
        inner = node(LIST, rect=(0, 0, 100, 100), children=(
            node(name="in", rect=(10, 10, 50, 30)), node(name="out", rect=(10, 120, 50, 140)),
            node(name="edge", rect=(90, 40, 140, 60))))
        dialog = node(WINDOW, rect=(200, 100, 400, 300),
                      children=(node(name="clipped", rect=(350, 250, 500, 350)),))
        beyond = node(name="beyond", rect=(600, 10, 640, 30))
        root = node(WINDOW, rect=(0, 0, 500, 500), children=(inner, dialog, beyond))
        items, _ = drive_uia.snapshot(root, GEO)
        by_name = {i["name"]: i for i in items}
        self.assertEqual(sorted(by_name), ["beyond", "clipped", "edge", "in"])
        self.assertEqual((by_name["edge"]["x"], by_name["edge"]["w"]), (90, 10))
        self.assertEqual((by_name["clipped"]["cx"], by_name["clipped"]["cy"]), (375, 275))

    def test_empty_rect_wrapper_still_traverses_and_does_not_narrow_the_clip(self):
        wrapper = node(GROUP, name="", rect=(0, 0, 0, 0), children=(
            node(LIST, rect=(0, 0, 0, 0), children=(node(CHECK, name="deep", rect=(50, 150, 70, 170)),)),))
        items, _ = tree(self.doc(wrapper))
        self.assertEqual([i["name"] for i in items], ["https://example.test/", "deep"])

    def test_box_defaults_to_the_monitor_and_rejects_slivers(self):
        self.assertIsNone(drive_uia.box(GEO, (10, 10, 11, 50)))
        self.assertIsNone(drive_uia.box(GEO, (10, 10, 50, 50), (0, 0, 40, 10)))
        self.assertEqual(drive_uia.box(GEO, (10, 10, 50, 50), (0, 0, 40, 30)), (10, 10, 30, 20, 25, 20))
        self.assertEqual(drive_uia.box(GEO, (990, 490, 1100, 600))[:4], (990, 490, 10, 10))


class PriorityTests(unittest.TestCase):
    def browser(self, chrome=80, page=50, **options):
        bar = [node(BUTTON, name=f"tab{n}", rect=(5 + n * 11, 5, 15 + n * 11, 25)) for n in range(chrome)]
        bar.insert(20, node(EDIT, name="Address", rect=(300, 30, 700, 50)))
        controls = [node(CHECK if n % 2 else BUTTON, name=f"page{n}", rect=(10, 100 + n * 7, 50, 105 + n * 7))
                    for n in range(page)]
        document = node(DOC, name="https://example.test/", rect=(0, 60, 1000, 500), children=tuple(controls))
        return tree(node(PANE, name="", rect=(0, 0, 1000, 60), children=tuple(bar)), document, **options)

    def test_document_and_all_page_controls_precede_a_capped_slice_of_chrome(self):
        items, truncated = self.browser()
        names = [i["name"] for i in items]
        self.assertEqual(names[0], "https://example.test/")
        self.assertEqual(names[1:51], [f"page{n}" for n in range(50)])
        self.assertEqual(len(items) - 51, 15)
        self.assertIn("Address", names[51:])  # beyond the first 15 chrome items, still kept
        self.assertTrue(truncated)  # chrome was left out
        self.assertEqual([i["id"] for i in items], list(range(1, 67)))

    def test_chrome_cap_scales_with_a_small_limit_and_a_small_page_is_not_starved(self):
        items, _ = self.browser(max_elements=20)
        self.assertEqual([i["name"] for i in items[:6]],
                         ["https://example.test/", *[f"page{n}" for n in range(5)]])
        self.assertEqual(len(items), 20)
        small, truncated = self.browser(chrome=30, page=3)  # fewer than 5 page controls: fill normally
        self.assertEqual(len(small), 1 + 3 + 31)
        self.assertFalse(truncated)

    def test_page_overflow_is_truncated_without_chrome(self):
        items, truncated = self.browser(page=50, max_elements=30)
        self.assertEqual(len(items), 30)
        self.assertTrue(all(i["name"].startswith("page") or i["role"] == "Document" for i in items))
        self.assertTrue(truncated)

    def test_modal_dialog_comes_first_and_survives_a_tight_limit(self):
        dialog = node(WINDOW, name="Confirm", rect=(300, 200, 700, 400), children=(
            node(name="OK", rect=(320, 350, 380, 380)), node(name="Cancel", rect=(400, 350, 460, 380)),
            node(EDIT, name="Reason", rect=(320, 250, 600, 280), focused=True)))
        page = node(DOC, name="https://example.test/", rect=(0, 60, 1000, 500), children=tuple(
            row(CHECK, n, top=100) for n in range(20)))
        bar = node(PANE, name="", rect=(0, 0, 1000, 60), children=tuple(
            node(name=f"tab{n}", rect=(5 + n * 11, 5, 15 + n * 11, 25)) for n in range(30)))
        items, _ = tree(bar, page, dialog, max_elements=10)
        names = [i["name"] for i in items]
        self.assertEqual(names[:3], ["OK", "Cancel", "Reason"])
        self.assertEqual(names[3], "https://example.test/")
        self.assertEqual(len(items), 10)

    def test_focused_chrome_control_is_always_kept(self):
        bar = node(PANE, name="", rect=(0, 0, 1000, 60), children=tuple(
            node(name=f"tab{n}", rect=(5 + n * 11, 5, 15 + n * 11, 25), focused=n == 29) for n in range(30)))
        page = node(DOC, name="https://example.test/", rect=(0, 60, 1000, 500), children=tuple(
            row(CHECK, n, top=100) for n in range(30)))
        items, _ = tree(bar, page, max_elements=12)
        self.assertEqual(len(items), 12)
        self.assertIn("tab29", [i["name"] for i in items])
        self.assertEqual(items[-1]["name"], "tab29")

    def test_focus_inside_the_page_survives_the_element_limit(self):
        controls = [row(CHECK, n, top=100, focused=n == 3) for n in range(4)]
        page = node(DOC, name="https://example.test/", rect=(0, 60, 1000, 500), children=tuple(controls))
        items, truncated = tree(page, max_elements=3)
        self.assertEqual([i["name"] for i in items], ["https://example.test/", "c0", "c3"])
        self.assertEqual([i["id"] for i in items], [1, 2, 3])
        self.assertTrue(truncated)

    def test_focus_survives_the_byte_budget(self):
        wide = [node(CHECK, name="x" * 200, value="y" * 200, automation_id="z" * 200,
                     rect=(10, 60 + n * 2, 50, 62 + n * 2)) for n in range(150)]
        bar = node(PANE, name="", rect=(0, 0, 1000, 60), children=(
            node(name="tab", rect=(5, 5, 15, 25), focused=True),))
        items, truncated = tree(bar, node(DOC, name="u", rect=(0, 60, 1000, 500), children=tuple(wide)),
                                max_elements=250)
        self.assertTrue(truncated)
        self.assertEqual(items[-1]["name"], "tab")
        self.assertEqual([i["id"] for i in items], list(range(1, len(items) + 1)))
        self.assertLess(sum(len(json.dumps(i)) + 2 for i in items), drive_uia.MAX_BYTES - drive_uia.ENVELOPE)

    def test_a_small_page_counts_controls_not_its_document_node_and_leaves_chrome_uncapped(self):
        boxes = [row(CHECK, n, top=100) for n in range(4)]
        page = node(DOC, name="https://example.test/", rect=(0, 60, 1000, 500), children=tuple(boxes))
        bar = node(PANE, name="", rect=(0, 0, 1000, 60), children=tuple(
            node(name=f"tab{n}", rect=(5 + n * 11, 5, 15 + n * 11, 25)) for n in range(30)))
        items, truncated = tree(bar, page)
        self.assertEqual(len(items), 35)
        self.assertFalse(truncated)

    def test_the_address_bar_is_the_widest_chrome_edit_even_after_a_find_field(self):
        bar = node(PANE, name="", rect=(0, 0, 1000, 60), children=(
            node(EDIT, name="Find", rect=(800, 5, 900, 25)),
            *[node(name=f"tab{n}", rect=(5 + n * 11, 5, 15 + n * 11, 25)) for n in range(30)],
            node(EDIT, name="Address", rect=(300, 30, 700, 50))))
        page = node(DOC, name="https://example.test/", rect=(0, 60, 1000, 500), children=tuple(
            row(CHECK, n, top=100) for n in range(10)))
        names = [i["name"] for i in tree(bar, page)[0]]
        self.assertIn("Address", names)
        self.assertEqual(len(names), 11 + 15)
        self.assertIn("Find", names)
        self.assertNotIn("tab29", names)

    def test_native_focus_does_not_displace_the_breadth_first_prefix(self):
        items, truncated = tree(node(name="first"), node(name="second", focused=True), max_elements=1)
        self.assertEqual([i["name"] for i in items], ["first"])
        self.assertTrue(truncated)

    def test_focused_chrome_comes_before_ordinary_chrome(self):
        bar = node(PANE, name="", rect=(0, 0, 1000, 60), children=tuple(
            node(name=f"tab{n}", rect=(5 + n * 11, 5, 15 + n * 11, 25), focused=n == 9) for n in range(12)))
        page = node(DOC, name="https://example.test/", rect=(0, 60, 1000, 500), children=tuple(
            row(CHECK, n, top=100) for n in range(6)))
        names = [i["name"] for i in tree(bar, page)[0]]
        self.assertEqual(names[7], "tab9")
        self.assertEqual(names[8:11], ["tab0", "tab1", "tab2"])

    def test_the_address_bar_is_the_edit_showing_the_page_url_even_when_another_edit_is_wider(self):
        bar = node(PANE, name="", rect=(0, 0, 1000, 60), children=(
            node(EDIT, name="Search tabs", rect=(100, 5, 900, 25)),
            *[node(name=f"tab{n}", rect=(5 + n * 11, 30, 15 + n * 11, 50)) for n in range(30)],
            node(EDIT, name="Address", rect=(300, 50, 400, 58), value="example.test/page")))
        page = node(DOC, name="Title", rect=(0, 60, 1000, 500), value="https://www.example.test/page/",
                    children=tuple(row(CHECK, n, top=100) for n in range(10)))
        names = [i["name"] for i in tree(bar, page, max_elements=40)[0]]
        self.assertEqual(names[11], "Address")

    def test_the_address_bar_survives_an_earlier_chrome_item_failing_the_byte_cap(self):
        def fat(n, top):
            return node(CHECK, name="x" * 200, value="y" * 200, automation_id="z" * 200,
                        rect=(10, top + n * 2, 50, top + n * 2 + 2))
        page = node(DOC, name="u", rect=(0, 60, 1000, 500), children=tuple(fat(n, 60) for n in range(98)))
        chrome = node(PANE, name="", rect=(0, 0, 1000, 60), children=(
            *[fat(n, 300) for n in range(10)], node(EDIT, name="Address", rect=(300, 5, 700, 25))))
        items, truncated = tree(page, chrome, max_elements=250)
        self.assertTrue(truncated)
        self.assertEqual(items[-1]["name"], "Address")
        self.assertLess(sum(1 for i in items if i["name"] == "x" * 200), 108)

    def test_address_bar_never_displaces_the_page_or_focus_when_one_slot_remains(self):
        bar = node(PANE, name="", rect=(0, 0, 1000, 60), children=(
            node(EDIT, name="Address", rect=(300, 5, 700, 25)),
            node(name="tab", rect=(5, 30, 15, 50), focused=True)))
        page = node(DOC, name="https://example.test/", rect=(0, 60, 1000, 500))
        items, truncated = tree(bar, page, max_elements=2)
        self.assertEqual([i["name"] for i in items], ["https://example.test/", "tab"])
        self.assertTrue(truncated)
        roomy, _ = tree(bar, page, max_elements=3)
        self.assertEqual([i["name"] for i in roomy], ["https://example.test/", "tab", "Address"])

    def test_native_app_without_a_document_keeps_plain_breadth_first_order(self):
        buttons = [node(name=f"b{n}", rect=(10, 10 + n * 8, 50, 14 + n * 8)) for n in range(40)]
        inside = node(CHECK, name="in", rect=(10, 10, 40, 30))
        outside = node(CHECK, name="out", rect=(10, 400, 40, 420))
        listing = node(LIST, rect=(0, 0, 500, 250), children=(inside, outside))
        items, truncated = tree(*buttons, listing)
        self.assertEqual([i["name"] for i in items], [f"b{n}" for n in range(40)] + ["in"])
        self.assertFalse(truncated)
        capped, truncated = tree(*buttons, listing, max_elements=25)
        self.assertEqual([i["id"] for i in capped], list(range(1, 26)))
        self.assertTrue(truncated)

    def test_crop_and_byte_budget_still_apply_to_the_prioritised_list(self):
        items, _ = self.browser(crop={"x": 30, "y": 120, "width": 160, "height": 120})
        names = [i["name"] for i in items]
        self.assertEqual(names[0], "https://example.test/")
        self.assertTrue(all(n in ("https://example.test/", "Address") or n.startswith(("page", "tab"))
                            for n in names))
        self.assertLess(len(items), 66)
        wide = [node(CHECK, name="x" * 200, value="y" * 200, automation_id="z" * 200,
                     rect=(10, 60 + n * 2, 50, 62 + n * 2)) for n in range(150)]
        fat, truncated = tree(node(DOC, name="u", rect=(0, 60, 1000, 500), children=tuple(wide)),
                              max_elements=250)
        self.assertTrue(truncated)
        self.assertLess(sum(len(json.dumps(i)) + 2 for i in fat), drive_uia.MAX_BYTES - drive_uia.ENVELOPE)


class PopupPriorityTests(unittest.TestCase):
    """Popups appended after a page that alone exceeds the element limit."""
    URL = "https://example.test/"
    BACKGROUND = [f"b{n}" for n in range(150)]

    def grid(self, count=150, prefix="b", kind=CHECK, **fields):
        return [node(kind, name=f"{prefix}{n}", rect=(10 + n % 15 * 40, 70 + n // 15 * 20,
                                                      40 + n % 15 * 40, 85 + n // 15 * 20), **fields)
                for n in range(count)]

    def options(self, kind=ITEM, count=3, prefix="o", focused=None):
        return tuple(node(kind, name=f"{prefix}{n}", rect=(710, 110 + n * 5, 890, 114 + n * 5),
                          focused=n == focused) for n in range(count))

    def popup(self, kind, children, **fields):
        return node(kind, name=fields.pop("name", ""), rect=(700, 80, 900, 480), children=tuple(children),
                    **fields)

    def page(self, *extra, background=None, cut_off=True, **options):
        """Names in order for a dense page whose last children are `extra`."""
        children = (*(self.grid() if background is None else background), *extra)
        document = node(DOC, name=self.URL, rect=(0, 60, 1000, 500), children=children)
        bar = node(PANE, name="", rect=(0, 0, 1000, 60), children=(
            node(EDIT, name="Address", rect=(300, 30, 700, 50)),))
        items, truncated = tree(bar, document, **options)
        self.assertEqual(truncated, cut_off)
        return [i["name"] for i in items]

    def test_a_dense_page_without_a_popup_keeps_reading_order(self):
        self.assertEqual(self.page(), [self.URL, *self.BACKGROUND[:119]])

    def test_an_open_menu_at_the_end_of_a_dense_page_comes_first(self):
        heading = node(TEXT, name="Actions", rect=(710, 90, 890, 105))
        names = self.page(self.popup(MENU, (heading, *self.options(MENU_ITEM))))
        self.assertEqual(names, ["Actions", "o0", "o1", "o2", self.URL, *self.BACKGROUND[:115]])
        loose = self.page(*self.options(MENU_ITEM))  # a menu item needs no Menu parent
        self.assertEqual(loose[:4], ["o0", "o1", "o2", self.URL])

    def test_a_submenu_beside_its_parent_menu_is_not_clipped_by_it(self):
        flyout = node(MENU, name="", rect=(900, 80, 990, 200), children=(
            node(MENU_ITEM, name="nested", rect=(905, 90, 985, 110)),
            node(MENU_ITEM, name="scrolled out", rect=(905, 300, 985, 320))))
        parent = node(MENU_ITEM, name="more", rect=(710, 90, 890, 105), children=(flyout,))
        names = self.page(self.popup(MENU, (parent,)))
        self.assertEqual(names[:3], ["more", "nested", self.URL])

    def test_a_submenu_is_still_clipped_by_a_list_or_dialog_between_the_menus(self):
        flyout = node(MENU, name="", rect=(700, 80, 990, 480), children=(
            node(MENU_ITEM, name="inside", rect=(710, 110, 890, 130)),
            node(MENU_ITEM, name="outside", rect=(710, 300, 890, 320))))
        for kind in (LIST, WINDOW):
            between = node(kind, name="", rect=(700, 80, 900, 200), children=(flyout,))
            names = self.page(self.popup(MENU, (between,)))
            self.assertIn("inside", names)
            self.assertNotIn("outside", names)

    def test_the_walk_keeps_its_default_shape_and_the_module_its_ranking_names(self):
        root = Node(control_type=PANE, rect=(0, 0, 1000, 500), children=self.options(MENU_ITEM, count=1))
        ((item, dialog, page),), document, truncated = drive_uia.collect(root, GEO, None, None)
        self.assertEqual(item["name"], "o0")
        self.assertFalse(any((dialog, page, document, truncated)))
        items, *_ = drive_uia.prioritise([(item, dialog, page)], 5)
        self.assertEqual(items, [item])
        for name in ("bare", "address_bar", "MIN_CHROME", "MAX_CHROME", "MIN_PAGE", "INTERACTIVE",
                     "CONTAINERS"):
            self.assertIs(getattr(drive_uia, name), getattr(drive_uia_rank, name))

    def test_only_an_expanded_combo_box_is_promoted_with_its_options(self):
        def combo(expand):
            return self.popup(COMBO, (self.popup(LIST, self.options()),), name="combo", expand=expand)
        self.assertEqual(self.page(combo(1))[:5], ["combo", "o0", "o1", "o2", self.URL])
        self.assertEqual(self.page(combo(0)), [self.URL, *self.BACKGROUND[:119]])

    def test_only_a_list_holding_the_focus_is_promoted(self):
        static = self.popup(LIST, self.options(prefix="static"))
        for active in (self.popup(LIST, self.options(focused=1)),
                       self.popup(LIST, self.options(), focused=True)):
            names = self.page(static, active)
            self.assertEqual(names, ["o0", "o1", "o2", self.URL, *self.BACKGROUND[:116]])
        few = self.page(static, background=self.grid(20), max_elements=22)
        self.assertEqual(few, [self.URL, *self.BACKGROUND[:20], "static0"])

    def test_a_small_popover_with_a_focused_filter_and_options_is_promoted(self):
        search = node(EDIT, name="Filter", rect=(710, 90, 890, 105), focused=True)
        for kind in (PANE, GROUP, 50025):
            names = self.page(self.popup(kind, (search, self.popup(LIST, self.options()))))
            self.assertEqual(names[:5], ["Filter", "o0", "o1", "o2", self.URL])
        plain = self.page(self.popup(PANE, (search, *self.options(CHECK))))  # nothing to choose from
        self.assertEqual(plain, [self.URL, *self.BACKGROUND[:118], "Filter"])

    def test_a_container_past_the_popover_size_stays_in_page_order(self):
        search = node(EDIT, name="Filter", rect=(710, 90, 890, 105), focused=True)
        limit = drive_uia_rank.POPUP_CONTAINER_MAX
        at_limit = self.page(self.popup(PANE, (search, *self.options(count=limit - 1))))
        self.assertEqual(at_limit[:2], ["Filter", "o0"])
        self.assertEqual(at_limit[limit], self.URL)
        wide = self.popup(PANE, (search, *self.options(count=limit)))
        self.assertEqual(self.page(wide), [self.URL, *self.BACKGROUND[:118], "Filter"])
        zoomed = self.page(wide, cut_off=False, crop={"x": 700, "y": 100, "width": 160, "height": 120})
        self.assertIn("o0", zoomed)
        self.assertEqual(zoomed[0], self.URL)  # a crop does not make the wrapper small

    def test_a_wrapper_around_a_document_or_an_unread_subtree_is_not_a_popover(self):
        search = node(EDIT, name="Filter", rect=(710, 90, 890, 105), focused=True)
        document = node(DOC, name=self.URL, rect=(0, 60, 1000, 500), children=(search, *self.options()))
        tab = node(name="tab", rect=(5, 5, 15, 25))
        items, _ = tree(node(PANE, name="", rect=(0, 0, 1000, 500), children=(tab, document)))
        self.assertEqual([i["name"] for i in items], [self.URL, "Filter", "o0", "o1", "o2", "tab"])
        names = self.page(self.popup(PANE, (search, *self.options()), cut=True))
        self.assertEqual(names[0], self.URL)

    def test_a_dialog_stays_ahead_of_a_popup(self):
        dialog = node(WINDOW, name="Confirm", rect=(300, 200, 600, 400), children=(
            node(name="OK", rect=(320, 350, 380, 380)),))
        names = self.page(self.popup(MENU, self.options(MENU_ITEM)), dialog)
        self.assertEqual(names[:5], ["OK", "o0", "o1", "o2", self.URL])

    def test_page_popup_controls_count_towards_the_chrome_cap(self):
        bar = node(PANE, name="", rect=(0, 0, 1000, 60), children=tuple(
            node(name=f"tab{n}", rect=(5 + n * 11, 5, 15 + n * 11, 25)) for n in range(30)))
        document = node(DOC, name=self.URL, rect=(0, 60, 1000, 500), children=(
            *self.grid(2), self.popup(MENU, self.options(MENU_ITEM))))
        names = [i["name"] for i in tree(bar, document)[0]]
        self.assertEqual(names[:6], ["o0", "o1", "o2", self.URL, "b0", "b1"])
        self.assertEqual(len(names), 6 + drive_uia_rank.MAX_CHROME)

    def test_a_native_app_puts_an_open_menu_first_and_keeps_the_focus(self):
        background = self.grid()
        background[140].focused = True
        items, truncated = tree(*background, self.popup(MENU, self.options(MENU_ITEM)))
        self.assertTrue(truncated)
        self.assertEqual([i["name"] for i in items], ["o0", "o1", "o2", *self.BACKGROUND[:116], "b140"])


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

    def test_activation_failure_is_an_error_not_an_unbounded_client(self):
        uia, made = Mock(), []

        def create(cls, interface):
            made.append(cls)
            raise PermissionError("activation refused")

        with self.assertRaises(PermissionError):
            drive_uia_com.open_automation(create, uia, 1.0)
        self.assertEqual(made, [uia.CUIAutomation8])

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


class ClientReuseTests(unittest.TestCase):
    def setUp(self):
        self.log, self.made, self.local = [], [], threading.local()

    def connect(self):
        def create(cls, interface):
            self.made.append(FakeAutomation(self.log))
            return self.made[-1]
        return create, Mock()

    def read(self, deadline=11.5):
        with patch.object(drive_uia_com.time, "monotonic", return_value=10.0):
            return drive_uia_com.read_window(self.local, self.connect, 77, deadline)

    def test_reads_share_one_client_and_refresh_its_timeouts(self):
        with patch.object(FakeAutomation, "CreateCacheRequest", side_effect=Mock) as requests:
            self.assertEqual(self.read()[0], "Title")
            self.read(deadline=12.0)
        self.assertEqual((len(self.made), requests.call_count), (1, 1))
        self.assertEqual([entry[1] for entry in self.log if entry[0] != "fetch"], [1500, 1500, 2000, 2000])
        self.assertEqual([entry[0] for entry in self.log].count("fetch"), 2)

    def test_a_failed_read_drops_the_client_and_the_next_one_recovers(self):
        self.read()
        for step in ("ElementFromHandleBuildCache", "__setattr__"):
            with patch.object(FakeAutomation, step, side_effect=OSError("disconnected")):
                with self.assertRaises(OSError):
                    self.read()
            made = len(self.made)
            self.assertEqual(self.read()[0], "Title")
            self.assertEqual(len(self.made), made + 1)

    def test_a_failed_connection_is_retried_by_the_next_read(self):
        with self.assertRaises(PermissionError):
            drive_uia_com.read_window(self.local, Mock(side_effect=PermissionError), 77, 11.5)
        self.assertEqual(self.read()[0], "Title")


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


    def test_patterns_are_read_only_from_roles_that_show_them(self):
        def asked(kind, **props):
            el = Element(ControlType=kind, Name="x", IsPassword=False, **props)
            with patch.object(Element, "GetCachedPropertyValueEx", return_value=None) as read:
                drive_uia_com.convert(el, deadline=float("inf"))
            return {call.args[0] for call in read.call_args_list}

        value, toggle, selected, expand = 30045, 30086, 30079, 30070
        for kind in (LIST, WINDOW, PANE, GROUP, 50025, 50006):  # 50006 is an image: not a listed role
            self.assertEqual(asked(kind), set(), kind)
        self.assertEqual(asked(PANE, HasKeyboardFocus=True), {value})
        self.assertEqual(asked(GROUP, IsKeyboardFocusable=True), {value, expand})
        self.assertEqual(asked(50025, IsKeyboardFocusable=True), {value, toggle, selected, expand})
        for kind, idents in ((EDIT, {value}), (TEXT, {value}), (DOC, {value}), (50013, {selected}),
                             (CHECK, {toggle, expand}), (50003, {value, expand}), (50019, {selected, expand}),
                             (50007, {value, toggle, selected, expand})):
            self.assertEqual(asked(kind), idents, kind)


class MessageQueueTests(unittest.TestCase):
    """The Windows wait, with the two DLLs replaced."""
    def setUp(self):
        self.user, self.kernel = Mock(), Mock()
        self.kernel.CreateEventW.return_value = 5
        self.queue = drive_uia_jobs.MessageQueue(self.user, self.kernel)

    def test_an_idle_thread_dispatches_messages_until_a_read_arrives(self):
        waits = []

        def wait(*args):
            waits.append(args[2:])
            if len(waits) == 3:
                self.queue.put("read")
            return 1 if len(waits) < 3 else 0

        self.user.MsgWaitForMultipleObjectsEx.side_effect = wait
        self.user.PeekMessageW.side_effect = [1, 1, 0]
        self.assertEqual(self.queue.get(), "read")
        self.assertEqual(self.user.DispatchMessageW.call_count, 2)
        self.assertEqual(waits, [(0xFFFFFFFF, 0x4FF, 4)] * 3)  # no timeout: it never polls
        self.kernel.SetEvent.assert_called_once_with(self.queue.ready)

    def test_a_queued_read_is_taken_without_waiting(self):
        self.queue.put("read")
        self.assertEqual(self.queue.get(), "read")
        self.user.MsgWaitForMultipleObjectsEx.assert_not_called()

    def test_a_failed_wait_still_serves_the_next_read(self):
        self.user.MsgWaitForMultipleObjectsEx.side_effect = lambda *_: (self.queue.put("read"), 0xFFFFFFFF)[1]
        self.assertEqual(self.queue.get(), "read")
        self.user.PeekMessageW.assert_not_called()

    def test_a_missing_event_is_an_error(self):
        self.kernel.CreateEventW.return_value = None
        with self.assertRaises(OSError):
            drive_uia_jobs.MessageQueue(self.user, self.kernel)


class WorkerTests(unittest.TestCase):
    def test_every_read_runs_on_one_daemon_thread_even_after_a_failure(self):
        worker = drive_uia.Worker()
        self.assertIsNone(worker.jobs)  # nothing starts before the first read
        first = worker.submit(threading.current_thread).result(5)
        with self.assertRaises(SystemExit):
            worker.submit(Mock(side_effect=SystemExit)).result(5)
        self.assertIs(worker.submit(threading.current_thread).result(5), first)
        self.assertTrue(first.daemon)

    def test_a_thread_that_cannot_start_frees_the_gate(self):
        worker = drive_uia.Worker()
        with patch.object(drive_uia.threading.Thread, "start", side_effect=RuntimeError("no threads")):
            with self.assertRaises(RuntimeError):
                worker.submit(Mock())
        self.assertIsNone(worker.job)
        self.assertEqual(worker.submit(lambda: 7).result(5), 7)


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
