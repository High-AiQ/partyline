import ctypes as c
import unittest

from PIL import Image
from ctypes.wintypes import RECT
from unittest.mock import Mock, call, patch

from partyline_helper import runtime
from partyline_helper.drive_hud import BADGES, Card, font, render, wrap
from partyline_helper.drive_hooks import DragTracker, MouseEvent
from partyline_helper.drive_hud_win32 import AVOID, DRAG_END, DRAG_MOVE, REDRAW, Window, placement
from partyline_helper.drive_layered import configure, create, exclude, present
from partyline_helper.drive_overlay import Note, lines_for, position, render as render_note
from partyline_helper.drive_overlay_win32 import Overlay
from partyline_helper.drive_input import EVENT_TAG
from partyline_helper.status import Status
from partyline_helper.tray import Tray
from tests.test_helper_windows import FAKE_BACKEND


def connected_window(emit):
    window = Window(emit)
    window.visible = True
    window.card = window.painted = Card("idle")
    window.scale, window.hwnd = 1, 99
    window.user = Mock()
    return window


class HudTests(unittest.TestCase):
    def test_states_hit_areas_and_scaled_render(self):
        for status in BADGES:
            for caption in ("", "words " * 200):
                card = Card.from_hud(dict(status=status, text="Hello", caption=caption))
                mid = 170 if caption and card.connected else 74
                self.assertEqual(card.size, (mid*2, 124 if mid == 170 else 96))
                for y in (32, 76):
                    self.assertEqual(card.button(mid, y), "talk" if card.connected else "connect")
                self.assertEqual(card.button(mid+45, 76), "disconnect" if card.connected else "connect")
                self.assertIsNone(card.button(mid-40, 32))
                self.assertIsNone(card.button(mid, 108))
                image = render(card, 1.5)
                self.assertEqual(image.size, tuple(round(1.5*n) for n in card.size))
                self.assertEqual(image.mode, "RGBA")
                self.assertEqual(image.getpixel((0, 0))[3], 0)
                self.assertGreater(image.getpixel((round(mid*1.5), 48))[3], 240)
                if mid == 170:
                    self.assertGreater(image.getpixel((255, 161))[3], 200)
        self.assertEqual(Card("idle", mic="Listening").badge, BADGES["listening"])
        self.assertEqual(Card("driving", mic="Speaking").badge, BADGES["speaking"])
        face = font(17, False)
        lines = list(wrap("test " * 800, face, 346, 3))
        self.assertTrue(lines[-1].endswith("…"))
        self.assertEqual(len(lines), 3)
        self.assertTrue(all(face.getlength(line) <= 346 for line in lines))

    def test_exclusion_required_before_show(self):
        u = Mock()
        with self.assertRaises(OSError):
            exclude(u, 77, 19040)
        u.SetWindowDisplayAffinity.assert_not_called()
        u.SetWindowDisplayAffinity.return_value = 0
        with self.assertRaises(OSError):
            exclude(u, 77, 19041)
        u.SetWindowDisplayAffinity.assert_called_once_with(77, 0x11)
        u.SetWindowDisplayAffinity.return_value = 1
        exclude(u, 77, 22000)
        self.assertIn("partyline_helper.drive_hud_win32", runtime.WINDOWS_CHECKED)
        for module in ("drive_vad", "drive_layered", "drive_overlay", "drive_overlay_win32"):
            self.assertIn("partyline_helper."+module, runtime.WINDOWS_CHECKED)

    def test_card_moves_away_from_both_drag_endpoints(self):
        area = RECT(0, 0, 1920, 1080)
        rect = RECT(886, 10, 1034, 106)
        self.assertIsNone(placement(rect, area, [(887, 11)], render(Card())))
        self.assertEqual(placement(rect, area, [(960, 42), (86, 44)], render(Card())), (12, 972))

    def test_message_pump_ready_without_showing_disconnected_window(self):
        window = Window(Mock())
        u = Mock()
        u.CreateWindowExW.side_effect = [12, 13]
        u.GetDpiForWindow.return_value = 96
        u.GetMessageW.return_value = 0
        with (patch.object(c, "WinDLL", create=True, return_value=u),
              patch.object(c, "WINFUNCTYPE", c.CFUNCTYPE, create=True),
              patch("sys.getwindowsversion", create=True, return_value=Mock(build=22000))):
            window.pump()
        self.assertTrue(window.ready.is_set())
        u.ShowWindow.assert_called_once_with(12, 0)
        u.UpdateLayeredWindow.assert_not_called()

    @patch("partyline_helper.drive_hud_win32.present")
    def test_hidden_until_connected_and_recentered_after_disconnect(self, present):
        window = Window(Mock())
        u = window.user = Mock()
        window.gdi, window.tracker = Mock(), Mock()
        window.scale, window.hwnd = 1.5, 12
        window.area = RECT(100, 40, 1920, 1080)
        window.paint(initial=True)
        self.assertFalse(window.visible)
        u.ShowWindow.assert_called_once_with(12, 0)
        present.assert_not_called()

        def connect():
            window.update(Card(status="idle"))
            window.dispatch(12, REDRAW, 0, 0)
            self.assertTrue(window.visible)
            image, pos = present.call_args.args[-2:]
            self.assertEqual((image.size, pos), ((222, 144), (899, 55)))
            u.ShowWindow.assert_called_with(12, 8)
            u.GetWindowRect.assert_not_called()

        connect()
        window.update(Card(status="disconnected", text="Stopped"))
        window.dispatch(12, REDRAW, 0, 0)
        self.assertFalse(window.visible)
        self.assertFalse(window.talk_at(111, 48))
        self.assertEqual(window.avoid((111, 48)), 1)
        self.assertEqual(window.dispatch(12, AVOID, 0, 0), 1)
        u.ScreenToClient.assert_not_called()
        u.SendMessageW.assert_not_called()
        u.ShowWindow.assert_called_with(12, 0)
        present.assert_called_once()
        connect()
        self.assertEqual(present.call_count, 2)
        self.assertEqual(u.ShowWindow.call_args_list, [call(12, 0), call(12, 8)] * 2)
        u.PostQuitMessage.assert_not_called()

    @patch("partyline_helper.drive_hud_win32.present")
    def test_disconnect_cancels_caption_reveal_and_drag(self, present):
        window = connected_window(Mock())
        window.gdi, window.tracker = Mock(), Mock()
        window.area = RECT(0, 0, 1920, 1080)
        window.card = Card("idle", caption="Next")
        window.paint(initial=True)
        window.user.SetTimer.assert_called_once()
        window.user.GetAsyncKeyState.return_value = 0x8000
        window.rect = lambda: RECT(880, 10, 1040, 110)
        window.dispatch(99, 0x201, 1, 32 << 16 | window.surface.width//2)
        self.assertIsNotNone(window.drag)
        window.update(Card())
        window.dispatch(99, REDRAW, 0, 0)
        self.assertIsNone(window.drag)
        window.tracker.stop.assert_called_once()
        window.user.KillTimer.assert_called_once_with(99, 1)
        window.dispatch(99, DRAG_END, 100, 0)
        window.dispatch(99, 0x201, 1, 76 << 16 | 74)
        window.user.SetWindowPos.assert_not_called()
        window.emit.assert_not_called()
        present.assert_called_once()

    @patch("partyline_helper.drive_hud_win32.present")
    def test_work_area_center_and_caption_reveal_keep_controls_aligned(self, present):
        window = Window(Mock())
        window.user, window.gdi = Mock(), Mock()
        window.scale, window.hwnd = 1.5, 12
        window.area = RECT(0, 40, 1920, 1080)
        window.card = Card("idle")
        window.paint(initial=True)
        self.assertEqual(present.call_args.args[-1], (849, 55))
        window.rect = lambda: RECT(849, 55, 1071, 199)
        window.card = Card("idle", caption="Open the last file")
        window.paint()
        widths = []
        for _ in range(6):
            image, (x, y) = present.call_args.args[-2:]
            widths.append(image.width)
            self.assertEqual((x+image.width//2, y), (960, 55))
            self.assertTrue(window.talk_at(image.width//2, 48))
            self.assertFalse(window.talk_at(image.width//2+67, 114))
            window.dispatch(12, 0x113, 1, 0)
        self.assertEqual(widths, sorted(set(widths)))
        self.assertEqual(widths[-1], 510)
        window.user.KillTimer.assert_called_with(12, 1)
        window.card = Card("idle")
        window.paint()
        self.assertEqual(present.call_args.args[-2].size, (222, 144))
        window.user.ShowWindow.assert_called_once_with(12, 8)

    def test_click_drag_and_native_messages_never_own_talk(self):
        events = []
        window = connected_window(events.append)
        u = window.user
        window.area = RECT(0, 0, 1920, 1080)
        u.GetMessageExtraInfo.return_value = EVENT_TAG
        window.dispatch(99, 0x201, 0, 76 << 16 | 119)
        self.assertFalse(events)
        u.GetMessageExtraInfo.return_value = 0
        u.GetAsyncKeyState.return_value = 0x8000
        window.dispatch(99, 0x201, 0, 76 << 16 | 74)
        window.dispatch(99, 0x201, 0, 76 << 16 | 119)
        self.assertEqual(events, [{"disconnect": True}])
        window.tracker = Mock()
        window.rect = lambda: RECT(10, 10, 158, 106)
        window.dispatch(99, 0x201, 0, 32 << 16 | 74)
        window.tracker.start.assert_called_once()
        window.dispatch(99, DRAG_MOVE, 100, 0)
        u.SetWindowPos.assert_called_once_with(99, None, 26, 0, 0, 0, 0x15)
        window.dispatch(99, 0x202, 0, 32 << 16 | 74)
        self.assertIsNone(window.drag)
        window.tracker.stop.assert_called()
        self.assertEqual(len(events), 1)
        u.PostQuitMessage.assert_not_called()

    def test_temporary_hook_follows_outside_drag_until_release(self):
        window = connected_window(Mock())
        u = window.user
        window.area = RECT(0, 0, 1920, 1080)
        window.rect = lambda: RECT(10, 10, 158, 106)
        u.GetMessageExtraInfo.return_value = 0
        u.GetAsyncKeyState.return_value = 0x8000
        u.CallNextHookEx.return_value = 0
        u.SetWindowsHookExW.return_value = 100
        with patch.object(c, "WinDLL", create=True), patch.object(c, "WINFUNCTYPE", c.CFUNCTYPE, create=True):
            window.tracker = DragTracker(u, 99, DRAG_MOVE, DRAG_END)
        window.dispatch(99, 0x201, 1, 32 << 16 | 74)
        u.SetWindowsHookExW.assert_called_once()
        event = MouseEvent()
        event.point.x, event.point.y = -10, 700
        event.flags = 1
        window.tracker.callback(0, 0x202, c.addressof(event))
        u.PostMessageW.assert_not_called()
        event.flags = 0
        for msg, target in [(0x200, DRAG_MOVE), (0x202, DRAG_END)]:
            window.tracker.callback(0, msg, c.addressof(event))
            u.PostMessageW.assert_called_with(99, target, -10, 700)
            window.dispatch(99, target, c.c_size_t(-10).value, 700)
            u.SetWindowPos.assert_called_with(99, None, 0, 668, 0, 0, 0x15)
        self.assertIsNone(window.drag)
        window.emit.assert_not_called()
        u.UnhookWindowsHookEx.assert_called_once_with(100)
        self.assertEqual(u.CallNextHookEx.call_count, 3)

    def test_drag_uses_physical_primary_button_on_press_and_redraw(self):
        for swapped, primary in ((0, 1), (1, 2)):
            with self.subTest(swapped=swapped):
                window = connected_window(Mock())
                u = window.user
                window.tracker = Mock()
                window.rect = lambda: RECT(10, 10, 158, 106)
                u.GetSystemMetrics.return_value = swapped
                u.GetAsyncKeyState.side_effect = lambda key, vk=primary: -32768 if key == vk else 0
                window.dispatch(99, 0x201, 1, 32 << 16 | 74)
                window.tracker.start.assert_called_once()
                window.tracker.stop.assert_not_called()
                window.dispatch(99, REDRAW, 0, 0)
                self.assertIsNotNone(window.drag)
                window.tracker.stop.assert_not_called()
                u.GetSystemMetrics.assert_called_with(23)
                self.assertEqual([call.args[0] for call in u.GetAsyncKeyState.call_args_list],
                                 [primary, primary])
                u.GetAsyncKeyState.side_effect = lambda key: 1
                window.dispatch(99, REDRAW, 0, 0)
                window.tracker.stop.assert_called_once()
                self.assertIsNone(window.drag)

    def test_quick_click_released_before_hook_installation(self):
        window = connected_window(Mock())
        window.tracker = Mock()
        window.user.GetAsyncKeyState.return_value = 0
        window.rect = lambda: RECT(10, 10, 158, 106)
        window.dispatch(99, 0x201, 1, 32 << 16 | 74)
        window.tracker.stop.assert_called()
        window.dispatch(99, 0x202, 0, 32 << 16 | 74)
        self.assertIsNone(window.drag)
        window.emit.assert_not_called()

    def test_drag_never_suppresses_redraw_after_missed_release(self):
        window = connected_window(Mock())
        u = window.user
        window.tracker = Mock()
        window.paint = Mock()
        window.rect = lambda: RECT(10, 10, 158, 106)
        u.GetAsyncKeyState.return_value = 0x8000
        window.dispatch(99, 0x201, 1, 32 << 16 | 74)
        window.update(Card("idle", caption="Still listening"))
        window.dispatch(99, REDRAW, 0, 0)
        self.assertIsNotNone(window.drag)
        window.paint.assert_called_once()
        u.GetAsyncKeyState.return_value = 0
        window.update(Card("paused"))
        window.dispatch(99, REDRAW, 0, 0)
        self.assertIsNone(window.drag)
        self.assertEqual(window.paint.call_count, 2)
        window.tracker.stop.assert_called()
        u.PostQuitMessage.assert_not_called()

    def test_light_accents_contrast_on_translucent_white(self):
        def luminance(rgb):
            values = [int(rgb[i:i+2], 16)/255 for i in (1, 3, 5)]
            linear = [v/12.92 if v <= .04045 else ((v+.055)/1.055)**2.4 for v in values]
            return sum(a*b for a, b in zip(linear, (.2126, .7152, .0722), strict=True))

        from partyline.desktop_drive_commands import OVERLAY_COLORS
        from partyline_helper.drive_overlay import COLORS

        self.assertLessEqual(OVERLAY_COLORS, COLORS.keys())
        for color in OVERLAY_COLORS | {"dark", "amber"}:
            ink = Note("Next", theme="light", color=color).ink
            # White at alpha 240 over black is the darkest possible card.
            ratio = (luminance("#f0f0f0")+.05)/(luminance(ink)+.05)
            self.assertGreaterEqual(ratio, 4.5, color)
        self.assertEqual(Note("Next", theme="light", color="#008844").ink, "#008844")

    def test_layered_surface_and_click_through_exclusion(self):
        u, g = Mock(), Mock()
        configure(u, g)
        self.assertEqual(len(u.UpdateLayeredWindow.argtypes), 9)
        self.assertEqual(len(g.CreateDIBSection.argtypes), 6)
        u.CreateWindowExW.return_value = 2**40
        with patch("sys.getwindowsversion", create=True, return_value=Mock(build=22000)):
            create(u)
            self.assertEqual(u.CreateWindowExW.call_args.args[0], 0x08080088)
            overlay = Overlay(u, g)
            self.assertEqual(u.CreateWindowExW.call_args.args[0], 0x080800A8)
            u.SetWindowDisplayAffinity.assert_called_with(2**40, 0x11)
            u.ShowWindow.assert_not_called()
            overlay.show(None, 1)
            u.ShowWindow.assert_called_once_with(2**40, 0)
            u.SetWindowDisplayAffinity.return_value = False
            with self.assertRaises(OSError):
                create(u)
            u.DestroyWindow.assert_called_once_with(2**40)

        buf = c.create_string_buffer(8)

        def dib(dc, info, mode, bits, *_):
            self.assertEqual((info._obj.height, info._obj.bits), (-2, 32))
            bits._obj.value = c.addressof(buf)
            return 23

        g.CreateDIBSection.side_effect = dib
        image = Image.new("RGBA", (1, 2), (255, 0, 100, 128))
        image.putpixel((0, 1), (255, 255, 255, 0))
        present(u, g, overlay.hwnd, image, (-10, 40))
        self.assertEqual(buf.raw, bytes([50, 0, 128, 128, 0, 0, 0, 0]))
        u.UpdateLayeredWindow.return_value = False
        with self.assertRaises(OSError):
            present(u, g, overlay.hwnd, image, (-10, 40))
        self.assertEqual(g.SelectObject.call_count, 4)
        self.assertEqual(g.DeleteObject.call_count, 2)
        self.assertEqual(g.DeleteDC.call_count, 2)

    @patch("partyline_helper.drive_overlay_win32.present")
    @patch("partyline_helper.drive_overlay_win32.work_area")
    @patch("partyline_helper.drive_overlay_win32.create", return_value=17)
    def test_overlay_uses_target_monitor_scale_and_clears(self, create, area, present):
        area.return_value = RECT(-1200, -100, 0, 900)
        u, g = Mock(), Mock()
        overlay = Overlay(u, g)
        note = Note("Next", anchor=(-80, 200), scale=2)
        overlay.show(note, 1)
        area.assert_called_once_with(u, (-80, 200))
        image, xy = present.call_args.args[-2:]
        self.assertEqual(image.size, render_note(note, 2, (1200, 1000)).size)
        self.assertEqual(xy, (-104-image.width, 200-image.height//2))
        u.ShowWindow.assert_called_with(17, 4)
        overlay.show(None, 1)
        u.ShowWindow.assert_called_with(17, 0)
        overlay.close()
        u.DestroyWindow.assert_called_once_with(17)

    def test_note_size_wrap_color_and_work_area(self):
        area = RECT(-1200, -100, 0, 900)
        self.assertEqual(position(area, (400, 100), None, 1), (-800, 14))
        self.assertEqual(position(area, (400, 100), (-980, None), 1), (-980, 14))
        self.assertEqual(position(area, (400, 100), (None, 120), 1), (-800, 120))
        self.assertEqual(position(area, (400, 100), (-1, 899), 1), (-413, 800))
        self.assertEqual(position(area, (400, 100), (-1200, -100), 2), (-1176, -100))
        self.assertEqual(Note("hello", theme="light").ink, "#1b2230")
        self.assertEqual(Note("hello", color="#0aBCdE").ink, "#0aBCdE")
        self.assertEqual(Note("hello", color="invalid").ink, "#f5f8ff")
        heights = []
        for size in ("sm", "md", "lg", "xl"):
            image = render_note(Note("Stop", size=size, color="red"), 1, (800, 600))
            self.assertEqual(image.getpixel((0, 0))[3], 0)
            self.assertTrue(any(r > 180 and g < 130 and b < 160 and a > 210
                                for _, (r, g, b, a) in image.getcolors(image.width*image.height)))
            heights.append(image.height)
        self.assertEqual(sorted(set(heights)), heights)
        image = render_note(Note("Word "*500, theme="light"), 2, (400, 500))
        self.assertLessEqual(image.width, 400)
        self.assertLessEqual(image.height, 500)
        lines = lines_for("First line\nSecond line\nThird", font(20, False), 300, 2)
        self.assertEqual(lines, ["First line", "Second line…"])

    def test_tray_connect_disconnect(self):
        status = Status()
        tray = Tray(status, FAKE_BACKEND)
        status.drive_toggle = Mock()
        for active, action in [(False, "Connect"), (True, "Disconnect")]:
            status.drive_active = active
            item = next(m for m in tray.menu() if m.text == action + " Desktop Drive")
            item.action()
        self.assertEqual(status.drive_toggle.call_count, 2)
