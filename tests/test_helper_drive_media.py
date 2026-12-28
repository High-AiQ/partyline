import asyncio
import ctypes as c
import io
import math
import random
import struct
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from partyline.desktop_drive_protocol import Audio, Frame, decode_binary as server_decode
from partyline_helper.drive_audio import Microphone, WaveIn
from partyline_helper.drive_vad import FRAME_BYTES, ONSET, PAUSE, RATE, Endpoint
from partyline_helper.drive_capture import Encoder, MonitorCapture, capture, select_monitor
from partyline_helper.drive_protocol import AUDIO, decode_binary, encode_binary
from tests.screen_helper_fakes import MONITOR, FakeDesktop, checkpoint


def tones(frames, frequencies=(340, 680, 1020, 1360, 1700), level=100):
    count = frames*FRAME_BYTES//2
    return struct.pack(f"<{count}h", *(round(level*sum(math.sin(math.tau*f*i/RATE)
                                                      for f in frequencies)) for i in range(count)))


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

    def test_default_gate_keeps_a_small_control_change_and_paces_at_twelve_frames(self):
        encoder = Encoder(dict(x=0, y=0, width=1280, height=720), dict(session_id="test"))
        self.assertAlmostEqual(encoder.interval, 1/12)
        screen = Image.new("RGB", (1280, 720), "white")
        self.assertIsNotNone(encoder.encode(screen, 1))
        screen.paste("black", (100, 100, 130, 120))  # a short word typed into a field
        self.assertIsNotNone(encoder.encode(screen, 2))
        screen.putpixel((5, 5), (0, 0, 0))
        self.assertIsNone(encoder.encode(screen, 3))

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
        quiet = struct.pack("<h", 20)*(FRAME_BYTES//2)
        voice = tones(1)

        async def feed(*chunks):
            device.read.return_value = chunks
            wake()
            await checkpoint()
            await checkpoint()

        async def read():
            async with asyncio.timeout(1):
                return server_decode(await out.get())

        await feed(voice, quiet*10, voice*(ONSET-1))
        self.assertTrue(out.empty())
        await feed(voice[:512], voice[512:])
        opening, data = await read()
        self.assertEqual((opening.final, opening.hands_free, opening.stream, data), (False, True, False, b""))
        self.assertEqual(await read(), (opening, quiet*9 + voice*ONSET))
        await feed(quiet*(PAUSE-1))
        for _ in range(PAUSE-1):
            self.assertEqual(await read(), (opening, quiet))
        self.assertTrue(out.empty())
        await feed(quiet)
        self.assertEqual(await read(), (opening, quiet))
        final, data = await read()
        self.assertEqual((final.final, final.cancel, data), (True, False, b""))
        self.assertFalse(mic.speaking)
        await feed(voice*ONSET)
        self.assertEqual(await read(), (opening, b""))
        self.assertEqual(await read(), (opening, voice*ONSET))
        mic.toggle(Mock())
        cancelled, data = await read()
        self.assertEqual((cancelled, data),
                         (opening.model_copy(update=dict(cancel=True, stop_listening=True)), b""))
        device.stop.assert_called_once()
        await feed(voice*8)
        self.assertTrue(out.empty())
        self.assertIsNone(mic.device)

    def test_no_takeover_for_dc_hum_or_two_steady_tones_then_short_quiet_word(self):
        put = Mock()
        vad = Endpoint(put, Mock())
        vad.feed(struct.pack("<h", 14000)*4096)
        for freqs in [(60,), (120,), (60, 120), (440, 880), (697, 1209), (441, 498)]:
            vad.feed(tones(24, freqs, 14000))
            put.assert_not_called()
        vad.feed(tones(4, (60, 120, 330, 490, 760, 910), 35))
        self.assertTrue(vad.speaking)
        vad.feed(bytes(FRAME_BYTES*PAUSE))
        put.assert_called_with(b"", final=True)
        self.assertFalse(vad.speaking)

    def test_dual_tones_with_background_hiss_do_not_trigger_takeover(self):
        for frequencies in ((), (697, 1209), (441, 498), (60, 120)):
            with self.subTest(frequencies=frequencies):
                noise = random.Random(42)
                samples = struct.iter_unpack("<h", tones(32, frequencies, 1000))
                noisy = b"".join(struct.pack("<h", x+noise.randint(-30, 30)) for x, in samples)
                put, changed = Mock(), Mock()
                vad = Endpoint(put, changed)
                vad.feed(bytes(12*FRAME_BYTES)+noisy+bytes(PAUSE*FRAME_BYTES))
                put.assert_not_called()
                changed.assert_not_called()
                vad.feed(tones(4, level=25)+bytes(PAUSE*FRAME_BYTES))
                put.assert_called_with(b"", final=True)

    def test_sustained_hiss_trains_floor_without_taking_over_or_holding_a_take(self):
        rng = random.Random(42)
        hiss = struct.pack("<64000h", *(rng.randint(-200, 200) for _ in range(4*RATE)))
        put, changed = Mock(), Mock()
        vad = Endpoint(put, changed)
        vad.feed(bytes(12*FRAME_BYTES)+hiss)
        self.assertGreater(vad.floor, 50)
        put.assert_not_called()
        changed.assert_not_called()
        vad.feed(tones(ONSET, level=150))
        self.assertTrue(vad.speaking)
        vad.feed(hiss[:PAUSE*FRAME_BYTES])
        put.assert_called_with(b"", final=True)
        self.assertFalse(vad.speaking)

    def test_quiet_short_command_with_and_without_mains_hum(self):
        # Two strong vowel peaks and much weaker harmonics at about 36 counts RMS.
        count = 4*FRAME_BYTES//2
        for hum in (0, 5000):
            with self.subTest(hum=hum):
                samples = []
                for i in range(count):
                    t = math.tau*i/RATE
                    vowel = 35*(math.sin(340*t)+math.sin(680*t))
                    harmonics = 6*sum(math.sin(f*t) for f in (1020, 1360, 1700))
                    samples.append(round(vowel+harmonics+hum*(math.sin(60*t)+math.sin(120*t))))
                put = Mock()
                vad = Endpoint(put, Mock())
                background = tones(12, (60, 120), hum)
                vad.feed(background+struct.pack(f"<{count}h", *samples))
                self.assertTrue(vad.speaking)
                vad.feed(tones(PAUSE, (60, 120), hum))
                put.assert_called_with(b"", final=True)

    def test_floor_adapts_before_speech_and_duration_limit_rearms(self):
        put = Mock()
        vad = Endpoint(put, Mock())
        for level in range(10, 70, 5):
            vad.feed(tones(8, level=level))
        put.assert_not_called()
        self.assertGreater(vad.floor, 70)
        vad.feed(bytes(32*FRAME_BYTES))
        self.assertLess(vad.floor, 5)
        with patch("partyline_helper.drive_vad.MAX_TAKE", 12*FRAME_BYTES):
            vad.feed(tones(ONSET))
            put.assert_called_with(b"", final=True)
            self.assertFalse(vad.speaking)
            vad.feed(tones(ONSET))
            self.assertTrue(vad.speaking)

    async def test_live_continuous_silence_and_shutdown_under_backpressure(self):
        source, changed = Mock(), Mock()
        source.read.return_value = [bytes(FRAME_BYTES)]
        source.stop.return_value = [b"cd"]
        gate, out = asyncio.Event(), asyncio.Queue()

        async def send(packet):
            await out.put(decode_binary(packet))
            await gate.wait()

        mic = Microphone("s", send, lambda: source)
        mic.live_audio = True
        task = asyncio.create_task(mic.stream())
        try:
            async with asyncio.timeout(2):
                mic.toggle(changed)
                signal = source.start.call_args.args[0]
                signal()
                meta = dict(session_id="s", format="pcm16", channels=1, sample_rate=16000,
                            stream=True, hands_free=True, final=False)
                self.assertEqual(await out.get(), (AUDIO, meta, bytes(FRAME_BYTES)))
                source.read.return_value = [bytes([i])*FRAME_BYTES for i in range(100)]
                signal()
                await checkpoint()
                self.assertLessEqual(len(mic.queue), 16)
                self.assertFalse(mic.speaking)
                mic.toggle(changed)
                signal()
                gate.set()
                await checkpoint()
                packets = [out.get_nowait() for _ in range(out.qsize())]
                self.assertLessEqual(len(packets), 16)
                self.assertEqual(packets, [(AUDIO, dict(meta, cancel=True, stop_listening=True), b"")])
                self.assertEqual(changed.call_count, 2)
                self.assertFalse(mic.hands_free)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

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
            self.assertEqual(len(mm.waveInOpen.argtypes), 6)
            self.assertEqual(mm.waveInAddBuffer.restype, c.c_uint)
            self.assertEqual(mm.waveInReset.argtypes, [c.c_void_p])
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
