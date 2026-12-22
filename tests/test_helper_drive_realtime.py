import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import patch

from PIL import Image

from partyline.desktop_drive_protocol import CaptureConfig, Command
from partyline_helper.drive_capture import Encoder
from partyline_helper.drive_input import Actions, Injector


class FakeInjector:
    def __init__(self):
        self.records = []
        self.moves = []

    def scan(self, code):
        return code + 1

    def send(self, record):
        self.records.append(record)

    def move_relative(self, x, y):
        self.moves.append((x, y))


class RealtimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_input(self):
        injector = FakeInjector()
        delays = []

        async def delay(value):
            delays.append(value)

        actions = Actions(None, injector, delay)
        await actions.execute('press', {'key': 'a'})
        self.assertEqual(delays, [.035])
        self.assertEqual(injector.records[0].data.ki.wScan, 66)
        await actions.execute('set_keys', {'keys': ['a']})
        await actions.execute('key_burst', {'key': 'a+b', 'ms': 1})
        self.assertEqual(delays[-1], .01)
        self.assertEqual(set(actions.held), {65})
        await actions.execute('game_tick', {'keys': ['b'], 'dx': 5000, 'dy': -101, 'tap': ['b', 'c']})
        self.assertEqual(set(actions.held), {66})
        self.assertEqual(tuple(map(sum, zip(*injector.moves, strict=True))), (4000, -101))
        self.assertEqual(len(injector.moves), 4)
        self.assertEqual(delays[-1], .035)
        with self.assertRaises(ValueError):
            actions.set_keys(['a'] * 9)
        Command(session_id='s', cmd_id='c', verb='game_tick', args={})

    def test_capture_config(self):
        options = CaptureConfig(session_id='s').model_dump()
        encoder = Encoder(dict(x=0, y=0, width=100, height=50), options)
        image = Image.new('RGB', (100, 50))
        self.assertIsNotNone(encoder.encode(image, 1))
        encoder.reconfigure({**options, 'max_long_edge': 40, 'max_fps': 20, 'jpeg_quality': 50})
        self.assertEqual((encoder.geometry.width, encoder.geometry.height), (40, 20))
        self.assertEqual((encoder.interval, encoder.quality), (.05, 50))
        self.assertIsNotNone(encoder.encode(image, 2))

    def test_reconfigure_waits_for_inflight_encode(self):
        options = CaptureConfig(session_id="s").model_dump()
        encoder = Encoder(dict(x=0, y=0, width=100, height=50), options)
        image = Image.new("RGB", (100, 50))
        entered, resume = Event(), Event()
        resize = Image.Image.resize

        def blocked_resize(image, *args, **kwargs):
            entered.set()
            if not resume.wait(5):
                raise TimeoutError("encode did not resume")
            return resize(image, *args, **kwargs)

        with ThreadPoolExecutor(max_workers=2) as pool, patch.object(Image.Image, "resize", blocked_resize):
            first = pool.submit(encoder.encode, image, 1)
            self.assertTrue(entered.wait(5))
            configured = pool.submit(encoder.reconfigure, {**options, "max_long_edge": 40})
            try:
                self.assertFalse(configured.done())
            finally:
                resume.set()
            self.assertIsNotNone(first.result(timeout=5))
            configured.result(timeout=5)
            self.assertIsNotNone(encoder.encode(image, 2))
            self.assertEqual(encoder.last.size, (40, 20))

    def test_relative_record(self):
        records = []
        injector = object.__new__(Injector)
        injector.send = records.append
        injector.move_relative(-4, 5)
        self.assertEqual((records[0].data.mi.dwFlags, records[0].data.mi.dx, records[0].data.mi.dy),
                         (1, -4, 5))
