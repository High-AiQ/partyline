import unittest
from ctypes.wintypes import RECT
from unittest.mock import Mock

from partyline_helper import runtime
from partyline_helper.drive_hud import BADGES, Card, font, render, wrap
from partyline_helper.drive_hud_win32 import Window, exclude, placement
from partyline_helper.drive_input import EVENT_TAG
from partyline_helper.status import Status
from partyline_helper.tray import Tray
from tests.test_helper_windows import FAKE_BACKEND


class HudTests(unittest.TestCase):
    def test_states_hit_areas_and_scaled_render(self):
        self.assertEqual(Card().button(80, 180), "connect")
        self.assertIsNone(Card().button(280, 180))
        for status in BADGES:
            card = Card.from_hud(dict(status=status, owner_label="Owner", line_name="Line", text="Hello"))
            self.assertEqual(card.label, "Owner  /  Line")
            self.assertEqual(card.button(280, 180), "talk" if status != "disconnected" else None)
            self.assertIsNone(card.button(80, 40))
            self.assertEqual(render(card, 1.5).size, (579, 327))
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
        self.assertIn("partyline_helper.drive_vad", runtime.WINDOWS_CHECKED)

    def test_card_moves_away_from_both_drag_endpoints(self):
        area = RECT(0, 0, 1920, 1080)
        card = RECT(1400, 800, 1786, 1018)
        self.assertIsNone(placement(card, area, [(0, 0)]))
        self.assertEqual(placement(card, area, [(1500, 900), (60, 60)]), (12, 850))

    def test_native_messages_never_toggle_synthetically_or_own_talk(self):
        events = []
        window = Window(events.append)
        window.user = Mock()
        window.user.DefWindowProcW.return_value = 0
        window.scale = 1
        window.user.GetMessageExtraInfo.return_value = EVENT_TAG
        window.dispatch(99, 0x201, 0, 180 << 16 | 80)
        self.assertFalse(events)
        window.user.GetMessageExtraInfo.return_value = 0
        window.dispatch(99, 0x201, 0, 180 << 16 | 80)
        window.update(Card("idle"))
        window.dispatch(99, 0x201, 0, 180 << 16 | 280)
        window.dispatch(99, 0x215, 0, 0)
        window.dispatch(99, 0x202, 0, 0)
        self.assertEqual(events, [{"toggle": True}])
        window.user.SetCapture.assert_not_called()
        window.user.ScreenToClient.return_value = 1
        self.assertTrue(window.talk_at(280, 180))
        self.assertFalse(window.talk_at(80, 180))

    def test_tray_connect_disconnect(self):
        status = Status()
        tray = Tray(status, FAKE_BACKEND)
        status.drive_toggle = Mock()
        for active, action in [(False, "Connect"), (True, "Disconnect")]:
            status.drive_active = active
            item = next(m for m in tray.menu() if m.text == action + " Desktop Drive")
            item.action()
        self.assertEqual(status.drive_toggle.call_count, 2)
