"""One full monitor selected at start. WGC arranges the initial frame and change events."""
import asyncio
import sys
import threading
import time
from dataclasses import asdict, dataclass
from io import BytesIO

from PIL import Image, ImageChops, ImageStat

from .bounds import bounded
from .drive_protocol import FRAME, encode_binary


def scale(value, source, target):
    return round(max(0, min(source - 1, value)) * (target - 1) / max(1, source - 1))


@dataclass(frozen=True)
class Geometry:
    monitor_left: int
    monitor_top: int
    monitor_width: int
    monitor_height: int
    width: int
    height: int

    def physical(self, x, y):
        return (self.monitor_left + scale(x, self.width, self.monitor_width),
                self.monitor_top + scale(y, self.height, self.monitor_height))

    def jpeg(self, x, y):
        return (scale(x - self.monitor_left, self.monitor_width, self.width),
                scale(y - self.monitor_top, self.monitor_height, self.height))


def select_monitor(desktop):
    x, y = desktop.pointer()
    monitors = desktop.monitors()
    for m in monitors:
        if 0 <= x - m["x"] < m["width"] and 0 <= y - m["y"] < m["height"]:
            return m
    return next(m for m in monitors if m["primary"])


@dataclass(frozen=True)
class Pixels:
    size: tuple[int, int]
    bgra: bytes


class Encoder:
    def __init__(self, monitor, options):
        self.lock = threading.Lock()
        self.session_id = options["session_id"]
        self.last = None
        self.seq = 0
        self.monitor = monitor
        self.geometry = None
        self.reconfigure(options)

    def reconfigure(self, options):
        with self.lock:
            self._reconfigure(options)

    def _reconfigure(self, options):
        self.edge = int(bounded(options.get("max_long_edge"), 1280, 1, 16384))
        self.quality = int(bounded(options.get("jpeg_quality"), 75, 1, 100))
        self.threshold = bounded(options.get("min_change"), .0005, 0, 1)
        self.interval = 1 / bounded(options.get("max_fps"), 12, .1, 120)
        geometry = self.bounds(self.monitor["width"], self.monitor["height"])
        if geometry != self.geometry:
            self.last = None
        self.geometry = geometry

    def bounds(self, w, h):
        m = self.monitor
        ratio = min(1, self.edge / max(w, h))
        return Geometry(m["x"], m["y"], w, h, max(1, round(w * ratio)), max(1, round(h * ratio)))

    def encode(self, image, ts):
        with self.lock:
            return self._encode(image, ts)

    def _encode(self, image, ts):
        if image.size != (self.monitor["width"], self.monitor["height"]):
            raise RuntimeError("Monitor layout changed")
        if isinstance(image, Pixels):
            image = Image.frombytes("RGB", image.size, image.bgra, "raw", "BGRX")
        geo = self.geometry
        image = image.resize((geo.width, geo.height)).convert("RGB")
        if self.last is not None and self.threshold:
            diff = ImageChops.difference(image, self.last)
            if max(ImageStat.Stat(diff).mean) / 255 < self.threshold:
                return None
        self.last = image
        self.seq += 1
        data = BytesIO()
        image.save(data, "JPEG", quality=self.quality)
        meta = dict(session_id=self.session_id, seq=self.seq, ts=ts, **asdict(geo))
        return encode_binary(FRAME, meta, data.getvalue())


class MonitorCapture:
    def __init__(self, monitor, build=None):
        from windows_capture import WindowsCapture

        if build is None:
            build = sys.getwindowsversion().build
        # Older builds support monitor capture but reject either explicit border setting.
        border = False if build >= 20348 else None
        self.source = WindowsCapture(monitor_index=monitor["id"], cursor_capture=True, draw_border=border)
        self.control = None

    def start(self, arrived, closed):
        @self.source.event
        def on_frame_arrived(frame, _control):
            try:
                # Copy mapped rows before returning. Convert only frames that survive the FPS gate.
                arrived(Pixels((frame.width, frame.height), frame.frame_buffer.tobytes()))
            except Exception:
                closed()

        @self.source.event
        def on_closed():
            closed()

        self.control = self.source.start_free_threaded()

    def stop(self):
        if self.control:
            self.control.stop()
            self.control.wait()


async def capture(encoder, send, source_factory=MonitorCapture):
    """Coalesce bursts, retaining the last change even if the desktop then goes still."""
    source = source_factory(encoder.monitor)
    loop = asyncio.get_running_loop()
    ready = asyncio.Event()
    latest = None
    stopped = False

    def arrived(image):
        nonlocal latest
        latest = image, time.time()
        if not stopped:
            loop.call_soon_threadsafe(ready.set)

    def closed():
        nonlocal stopped
        stopped = True
        loop.call_soon_threadsafe(ready.set)

    deadline = 0
    try:
        source.start(arrived, closed)
        async with asyncio.timeout(5):
            await ready.wait()
        while True:
            await ready.wait()
            if deadline > loop.time():
                # no-poll (b): one send deadline per pending frame burst
                await asyncio.sleep(deadline - loop.time())
            ready.clear()
            if stopped:
                raise RuntimeError("Monitor capture ended")
            packet = await asyncio.to_thread(encoder.encode, *latest)
            if packet:
                await send(packet)
            deadline = loop.time() + encoder.interval
    finally:
        stopped = True
        await asyncio.to_thread(source.stop)
