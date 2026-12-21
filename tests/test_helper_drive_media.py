import asyncio
import ctypes as c
import io
import struct
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from partyline.desktop_drive_protocol import Audio, Frame, decode_binary as server_decode
from partyline_helper.drive_audio import Microphone, WaveIn
from partyline_helper.drive_vad import Endpoint
from partyline_helper.drive_capture import Encoder, MonitorCapture, capture, select_monitor
from partyline_helper.drive_protocol import AUDIO, decode_binary, encode_binary
from tests.screen_helper_fakes import MONITOR, FakeDesktop, checkpoint


class MediaTests(unittest.IsolatedAsyncioTestCase):
    def test_monitor_metadata_change_gate_and_server_decode(self):
        desktop = FakeDesktop()
        desktop.monitors = lambda: [dict(MONITOR, id=2, x=100), MONITOR]
        monitor = select_monitor(desktop)
        self.assertEqual(monitor, MONITOR)
        encoder = Encoder(monitor, dict(session_id="test", max_long_edge=100, min_change=.01))
        packet = encoder.encode(desktop.image, 1)
        meta, data = server_decode(packet)
        self.assertIsInstance(meta, Frame)
        self.assertEqual(decode_binary(packet), (1, meta.model_dump(), data))
        self.assertEqual((meta.monitor_left, meta.monitor_width, meta.ts), (-100, 200, 1))
        with Image.open(io.BytesIO(data)) as jpeg:
            self.assertEqual((jpeg.format, jpeg.size), ("JPEG", (100, 50)))
        self.assertIsNone(encoder.encode(desktop.image, 2))
        desktop.image.putpixel((0, 0), (0, 0, 0))
        self.assertIsNone(encoder.encode(desktop.image, 3))
        meta, _ = server_decode(encoder.encode(Image.new("RGB", desktop.image.size), 4))
        self.assertEqual(meta.seq, 2)
        with self.assertRaises(RuntimeError):
            encoder.encode(Image.new("RGB", (1, 1)), 5)

    def test_older_windows_uses_capture_backend_default_border(self):
        factory = Mock()
        with patch.dict(sys.modules, windows_capture=SimpleNamespace(WindowsCapture=factory)):
            for build in (19041, 19045, 20347):
                MonitorCapture(MONITOR, build=build)
                factory.assert_called_with(monitor_index=1, cursor_capture=True, draw_border=None)

    def test_native_monitor_selection_and_mapped_buffer_ownership(self):
        callbacks = {}
        backend = Mock()
        backend.event.side_effect = lambda fn: callbacks.setdefault(fn.__name__, fn)
        factory = Mock(return_value=backend)
        with patch.dict(sys.modules, windows_capture=SimpleNamespace(WindowsCapture=factory)):
            source = MonitorCapture(MONITOR, build=20348)
        factory.assert_called_once_with(monitor_index=1, cursor_capture=True, draw_border=False)
        frames, closed = [], Mock()
        source.start(frames.append, closed)
        pixels = bytearray([0, 0, 255, 255] * 200 * 100)
        frame = SimpleNamespace(width=200, height=100, frame_buffer=memoryview(pixels))
        callbacks["on_frame_arrived"](frame, None)
        pixels[:] = bytes(len(pixels))
        _, jpeg = server_decode(Encoder(MONITOR, dict(session_id="s")).encode(frames[0], 2))
        red, green, blue = Image.open(io.BytesIO(jpeg)).getpixel((0, 0))
        self.assertGreater(red, 250)
        self.assertLess(green+blue, 5)
        callbacks["on_closed"]()
        closed.assert_called_once()
        source.stop()
        backend.start_free_threaded.return_value.stop.assert_called_once()

    async def test_initial_and_final_burst_frame(self):
        encoder = Encoder(MONITOR, dict(session_id="test", max_fps=20))
        out = asyncio.Queue()
        source = Mock()
        source.start.side_effect = lambda frame, closed: frame(Image.new("RGB", (200, 100)))
        task = asyncio.create_task(capture(encoder, out.put, lambda m: source))
        async with asyncio.timeout(2):
            first = server_decode(await out.get())[0]
            arrived, closed = source.start.call_args.args
            for color in ("red", "green", "white"):
                arrived(Image.new("RGB", (200, 100), color))
            last, data = server_decode(await out.get())
            self.assertEqual((first.seq, last.seq), (1, 2))
            self.assertEqual(Image.open(io.BytesIO(data)).getpixel((0, 0)), (255, 255, 255))
            closed()
            with self.assertRaises(RuntimeError):
                await task
            source.stop.assert_called_once()

    def test_binary_envelope_bounds(self):
        meta = dict(session_id="é", sample_rate=16000, channels=1, format="wav", final=True)
        packet = encode_binary(AUDIO, meta, b"data")
        self.assertEqual(decode_binary(packet), (2, meta, b"data"))
        self.assertEqual(server_decode(packet)[0].model_dump(exclude_defaults=True), meta)
        for bad in (b"", b"\x02\0\0\0\x04{}", b"\x03"+packet[1:], b"\x02\0\0\0\x02{}"):
            with self.assertRaises(ValueError):
                decode_binary(bad)
        for change in (dict(session_id="a"*8200), dict(channels=3), dict(sample_rate=0), dict(format="x")):
            with self.assertRaises(ValueError):
                encode_binary(AUDIO, meta | change, b"")

    async def test_talk_sources_and_final_pcm_with_partial_buffer(self):
        source = Mock()
        source.read.return_value = [b"ab"]
        source.stop.return_value = [b"cd"]
        out = asyncio.Queue()
        mic = Microphone("s", out.put, lambda: source)
        task = asyncio.create_task(mic.stream())
        async with asyncio.timeout(2):
            mic.hold("hud", True)
            mic.hold("keyboard", True)
            source.start.assert_called_once()
            opening, empty = server_decode(await out.get())
            self.assertFalse(opening.final)
            self.assertEqual(empty, b"")
            source.start.call_args.args[0]()
            first, raw = server_decode(await out.get())
            self.assertEqual(first, Audio(session_id="s", format="pcm16", sample_rate=16000,
                                          channels=1, final=False))
            self.assertEqual(raw, b"ab")
            mic.hold("hud", False)
            source.stop.assert_not_called()
            mic.hold("keyboard", False)
            self.assertEqual(server_decode(await out.get()), (first, b"cd"))
            final, raw = server_decode(await out.get())
            self.assertTrue(final.final)
            self.assertEqual(raw, b"")
            source.start.call_args.args[0]()
            await checkpoint()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self.assertTrue(out.empty())

    async def test_continuous_capture_preroll_noise_endpoints_and_cancel(self):
        device = Mock()
        device.stop.return_value = [b"discard"]
        out = asyncio.Queue()
        mic = Microphone("s", out.put, lambda: device)
        task = asyncio.create_task(mic.stream())

        async def cleanup():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        self.addAsyncCleanup(cleanup)
        mic.toggle(Mock())
        wake = device.start.call_args.args[0]
        quiet = struct.pack("<h", 20)*1600
        voice = struct.pack("<hh", 1500, -1500)*800

        async def feed(*chunks):
            device.read.return_value = chunks
            wake()
            await checkpoint()
            await checkpoint()

        async def read():
            async with asyncio.timeout(1):
                return server_decode(await out.get())

        await feed(voice, quiet*6, voice)
        self.assertTrue(out.empty())
        await feed(voice[:512], voice[512:])
        opening, data = await read()
        self.assertEqual((opening.final, data), (False, b""))
        self.assertEqual(await read(), (opening, quiet*3 + voice*2))
        await feed(quiet*8)
        for _ in range(8):
            self.assertEqual(await read(), (opening, quiet))
        cancelled, _ = await read()
        self.assertTrue(cancelled.cancel)
        self.assertFalse(cancelled.final)

        for _ in range(2):
            await feed(voice*4, quiet*7)
            self.assertEqual(await read(), (opening, b""))
            self.assertEqual(await read(), (opening, voice*2))
            for data in [voice]*2 + [quiet]*7:
                self.assertEqual(await read(), (opening, data))
            self.assertTrue(out.empty())
            await feed(quiet)
            self.assertEqual(await read(), (opening, quiet))
            final, data = await read()
            self.assertEqual((final.final, final.cancel, data), (True, False, b""))
            self.assertFalse(mic.speaking)
        await feed(voice*2)
        self.assertEqual(await read(), (opening, b""))
        self.assertEqual(await read(), (opening, voice*2))
        mic.toggle(Mock())
        toggled, data = await read()
        self.assertEqual((toggled.cancel, toggled.final, toggled.hands_free, toggled.stop_listening, data),
                         (True, False, True, True, b""))
        device.stop.assert_called_once()
        await feed(voice*8)
        self.assertTrue(out.empty())
        self.assertIsNone(mic.device)

    def test_hands_free_duration_limit_rearms(self):
        put = Mock()
        vad = Endpoint(put, Mock())
        with patch("partyline_helper.drive_vad.MAX_TAKE", 4*3200):
            vad.feed(struct.pack("<h", -5000)*6400)
            put.assert_called_with(b"", final=True, cancel=False)
            self.assertFalse(vad.speaking)
            vad.feed(struct.pack("<h", -5000)*3200)
            self.assertTrue(vad.speaking)

    def test_wave_buffer_reuse_and_release(self):
        mm = Mock()
        for name in ("waveInPrepareHeader", "waveInAddBuffer", "waveInStart", "waveInReset"):
            getattr(mm, name).return_value = 0

        def opened(ptr, mapper, fmt, callback, *_):
            ptr._obj.value = 44
            self.assertEqual((fmt._obj.bits, fmt._obj.rate, fmt._obj.channels), (16, 16000, 1))
            return 0

        mm.waveInOpen.side_effect = opened
        with patch.object(c, "WinDLL", return_value=mm, create=True), \
                patch.object(c, "WINFUNCTYPE", c.CFUNCTYPE, create=True):
            device = WaveIn()
            signal = Mock()
            device.start(signal)
            header = device.pending[0]
            c.memmove(header.data, b"ab", 2)
            header.flags, header.recorded = 1, 2
            device.callback(44, 0x3C0, 0, 0, 0)
            signal.assert_called_once()
            self.assertEqual(list(device.read()), [b"ab"])
            self.assertEqual(mm.waveInAddBuffer.call_count, 7)
            device.stop()
            mm.waveInStop.assert_called_once()
            self.assertEqual(mm.waveInUnprepareHeader.call_count, 6)
            mm.waveInClose.assert_called_once()
