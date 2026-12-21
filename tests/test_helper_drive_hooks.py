import asyncio
import ctypes
import unittest
from unittest.mock import AsyncMock, Mock

from partyline_helper.drive_capture import Geometry
from partyline_helper.drive_hooks import Classifier, Hooks
from partyline_helper.drive_hud import Card
from partyline_helper.drive_hud_win32 import Window
from partyline_helper.drive_input import EVENT_TAG, Actions, Injector, Input, absolute, keyboard, mouse

GEO = Geometry(-1920, -500, 1920, 1080, 1280, 720)


class HookTests(unittest.TestCase):
    def test_coordinate_edges_round_trip_and_clipping(self):
        for point in [(0, 0), (1, 1), (640, 360), (1279, 719)]:
            self.assertEqual(point, GEO.jpeg(*GEO.physical(*point)))
        self.assertEqual(GEO.physical(0, 0), (-1920, -500))
        self.assertEqual(GEO.physical(1280, 720), (-1, 579))
        self.assertEqual(GEO.jpeg(200, -900), (1279, 0))
        for x in (-1920, -55, -1, 100, 1919):
            self.assertEqual(absolute(x, -1920, 3840)*3840//65536 - 1920, x)

    def test_physical_clicks_and_movement_only(self):
        events = Classifier(GEO)
        for ignored in (dict(tag=EVENT_TAG), dict(injected=True), dict(hwnd=5, hud=5)):
            self.assertIsNone(events.mouse(0x201, -1, 579, 1, **ignored))
        self.assertEqual(events.mouse(0x201, -1, 579, 1, hwnd=1, hud=5),
                         dict(kind="click", x=1279, y=719, button="left"))
        self.assertEqual(events.mouse(0x201, -1, 579, 1.3)["kind"], "double")
        self.assertEqual(events.mouse(0x204, 0, 0, 2)["kind"], "right")
        self.assertEqual(events.mouse(0x207, 0, 0, 3)["button"], "middle")
        self.assertEqual(events.mouse(0x200, 0, 0, 4)["kind"], "move")
        self.assertIsNone(events.mouse(0x202, 0, 0, 4))

    def test_only_physical_click_release_on_scaled_emblem_or_label_toggles(self):
        events = Classifier(GEO)
        window = Window(Mock())
        window.visible = True
        window.hwnd = 5
        window.user = Mock()

        def to_client(hwnd, point):
            point._obj.x -= 100
            point._obj.y -= 10
            return True

        window.user.ScreenToClient.side_effect = to_client

        def event(msg, dx=0, y=32, **kw):
            return events.mouse(msg, 100+round((mid+dx)*scale), 10+round(y*scale), 1,
                                hwnd=5, hud=5, talk_at=window.talk_at, scale=scale, **kw)

        for scale in (1, 1.25, 1.5, 1.75, 2):
            for mid in (74, 170):
                window.painted = Card("idle", caption="yes" if mid == 170 else "")
                window.scale = scale
                for y in (32, 76):
                    self.assertIsNone(event(0x201, y=y))
                    self.assertEqual(event(0x202, y=y), {"hands_free": True})
                    self.assertIsNone(event(0x202, y=y))
                for dx, y in [(45, 76), (0, 106), (-40, 45)]:
                    self.assertIsNone(event(0x201, dx, y))
                    self.assertIsNone(event(0x202, dx, y))
                for kw in (dict(injected=True), dict(tag=EVENT_TAG)):
                    self.assertIsNone(event(0x201, **kw))
                    self.assertIsNone(event(0x202))
                self.assertIsNone(event(0x201))
                self.assertIsNone(event(0x200, 6))
                self.assertIsNone(event(0x202))

    def test_escape_needs_two_distinct_physical_presses(self):
        events = Classifier(GEO)
        self.assertIsNone(events.key(27, True, 1, tag=EVENT_TAG))
        self.assertIsNone(events.key(27, True, 1, injected=True))
        self.assertEqual(events.key(27, True, 1.1), {"kind": "key"})
        self.assertIsNone(events.key(27, True, 1.2))
        events.key(27, False, 1.3)
        self.assertEqual(events.key(27, True, 1.6), {"kind": "key"})
        events.key(27, False, 1.7)
        self.assertEqual(events.key(27, True, 1.8), {"kind": "escape_double"})

    def test_talk_releases_on_either_key_and_never_repeats(self):
        for ctrl in (162, 163):
            for release in (32, ctrl):
                events = Classifier(GEO)
                events.key(ctrl, True, 1)
                self.assertEqual(events.key(32, True, 1), {"talk": True})
                self.assertIsNone(events.key(32, True, 1))
                self.assertEqual(events.key(release, False, 1), {"talk": False})
        self.assertEqual(Classifier(GEO, "f5").key(116, True, 1), {"talk": True})

    def test_unexpected_hook_exit(self):
        emitted = []
        hooks = Hooks(GEO, Mock(), emitted.append)
        hooks.pump = Mock()
        hooks.run()
        self.assertEqual(emitted, [{"kind": "escape_double"}])
        hooks.stop()
        hooks.run()
        self.assertEqual(len(emitted), 1)

    def test_sendinput_layout_and_tags(self):
        self.assertEqual(ctypes.sizeof(Input), 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28)
        user = Mock()
        user.GetSystemMetrics.side_effect = {76: -1920, 77: 0, 78: 3840, 79: 1080}.get
        user.SendInput.return_value = 1
        injector = Injector(user)
        injector.move(-1, 20)
        count, ptr, size = user.SendInput.call_args.args
        self.assertEqual((count, size), (1, ctypes.sizeof(Input)))
        self.assertEqual(ptr._obj.data.mi.dwFlags, 0xC001)
        self.assertEqual(ptr._obj.data.mi.dwExtraInfo, EVENT_TAG)
        user.SendInput.return_value = 0
        with self.assertRaises(OSError):
            injector.send(keyboard(18))


class InputTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.injector = Mock()
        self.actions = Actions(GEO, self.injector, AsyncMock(), clock=lambda: 0)

    def records(self):
        result = []
        for call in self.injector.send.call_args_list:
            record = call.args[0]
            data = record.data.ki if record.type else record.data.mi
            self.assertEqual(data.dwExtraInfo, EVENT_TAG)
            result.append(data)
        return result

    async def test_held_modifiers_chords_and_error_cleanup(self):
        for verb, key in (("hold", "ctrl"), ("press", "ctrl+l"), ("hold", "a"), ("press", "win")):
            await self.actions.execute(verb, {"key": key})
        self.assertEqual(set(self.actions.held), {17, 65})
        with self.assertRaises(KeyError):
            await self.actions.execute("press", {"key": "bogus"})
        self.assertFalse(self.actions.held)
        self.assertEqual([(k.wVk, k.dwFlags) for k in self.records()],
                         [(17, 0), (76, 0), (76, 2), (65, 0), (91, 1), (91, 3), (65, 2), (17, 2)])
        await self.actions.execute("release", {"key": "ctrl"})

    async def test_all_release_attempts_even_on_failure(self):
        self.actions.held = {1: keyboard(1, True), "left": mouse(4)}
        self.injector.send.side_effect = [OSError(), OSError(), None, None]
        with self.assertRaises(OSError):
            self.actions.release_all()
        self.assertEqual(list(self.actions.held), ["left"])
        self.actions.release_all()
        self.assertFalse(self.actions.held)

    async def test_instant_click_scroll_and_drag(self):
        for button in ("left", "right", "middle"):
            await self.actions.execute("click", {"button": button})
        await self.actions.execute("double", {})
        await self.actions.execute("scroll", dict(dx=-1, dy=2))
        self.injector.move.assert_not_called()
        self.assertEqual([m.dwFlags for m in self.records()], [2, 4, 8, 16, 32, 64, 2, 4, 2, 4, 4096, 2048])
        self.assertEqual(self.records()[-1].mouseData, 240)
        await self.actions.execute("drag", dict(x1=0, y1=0, x2=1279, y2=719))
        self.injector.move.assert_called_with(-1, 579)
        await self.actions.execute("move", dict(x=0, y=0))
        self.injector.move.assert_called_with(-1920, -500)
        self.assertEqual([m.dwFlags for m in self.records()[-2:]], [2, 4])

    async def test_maximum_directive_in_server_chunks_on_coarse_timer(self):
        elapsed = 0
        records = []

        async def delay(duration):
            nonlocal elapsed
            if duration:
                elapsed += max(duration, .016)

        self.injector.send = records.append
        actions = Actions(GEO, self.injector, delay, clock=lambda: elapsed)
        text = "a"*4096
        for offset in range(0, len(text), 250):
            start = elapsed
            chunk = text[offset:offset+250]
            await actions.execute("type", {"text": chunk})
            self.assertLess(elapsed-start, 8)
            self.assertAlmostEqual(elapsed-start, .010*len(chunk), delta=.017)
        self.assertLess(elapsed, 60)
        self.assertEqual(len(records), 2*len(text))

    async def test_oversized_command_never_types_a_prefix(self):
        with self.assertRaises(ValueError):
            await self.actions.execute("type", {"text": "a"*251})
        self.injector.send.assert_not_called()

    async def test_utf16_pacing_and_interruptible_drag(self):
        await self.actions.execute("type", dict(text="A😀"))
        self.assertEqual([k.dwFlags for k in self.records()], [4, 6]*3)
        self.assertEqual(self.actions.delay.await_count, 2)
        self.actions.delay.assert_awaited_with(.010)
        self.actions.delay.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await self.actions.execute("drag", dict(x1=0, y1=0, x2=1, y2=1))
        self.assertEqual(self.records()[-1].dwFlags, 4)
        self.assertFalse(self.actions.held)
