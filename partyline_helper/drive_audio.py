"""Event-driven waveIn capture. Push-to-talk and hands-free share one device."""
import asyncio
import ctypes as c
from collections import deque

from .drive_protocol import AUDIO, MAX_AUDIO, encode_binary
from .drive_vad import FRAME_BYTES, RATE, Endpoint


class Format(c.Structure):
    _pack_ = 1
    _fields_ = [("tag", c.c_ushort), ("channels", c.c_ushort), ("rate", c.c_uint32),
                ("bytes", c.c_uint32), ("align", c.c_ushort), ("bits", c.c_ushort), ("extra", c.c_ushort)]


class Header(c.Structure):
    _fields_ = [("data", c.c_void_p), ("size", c.c_uint32), ("recorded", c.c_uint32),
                ("user", c.c_size_t), ("flags", c.c_uint32), ("loops", c.c_uint32),
                ("next", c.c_void_p), ("reserved", c.c_size_t)]


def check(result):
    if result:
        raise OSError(f"Microphone failure ({result})")


class WaveIn:
    def __init__(self):
        self.mm = c.WinDLL("winmm")
        self.device = c.c_void_p()
        self.prepared = []
        self.pending = deque()

    def start(self, signal):
        callback = c.WINFUNCTYPE(None, c.c_void_p, c.c_uint, c.c_size_t, c.c_size_t, c.c_size_t)

        @callback
        def received(handle, msg, instance, header, unused):
            if msg == 0x3C0:  # WIM_DATA. Never call wave functions from a driver callback.
                signal()

        self.callback = received
        fmt = Format(1, 1, RATE, RATE * 2, 2, 16, 0)
        check(self.mm.waveInOpen(c.byref(self.device), -1, c.byref(fmt), received, 0, 0x30000))
        for _ in range(6):
            buffer = c.create_string_buffer(FRAME_BYTES)
            header = Header(c.addressof(buffer), len(buffer))
            check(self.mm.waveInPrepareHeader(self.device, c.byref(header), c.sizeof(header)))
            self.prepared.append((header, buffer))
            self.add(header)
        check(self.mm.waveInStart(self.device))

    def add(self, header):
        header.recorded = 0
        check(self.mm.waveInAddBuffer(self.device, c.byref(header), c.sizeof(header)))
        self.pending.append(header)

    def read(self, refill=True):
        while self.pending and self.pending[0].flags & 1:  # WHDR_DONE
            header = self.pending.popleft()
            data = c.string_at(header.data, header.recorded)
            if refill:
                self.add(header)
            if data:
                yield data

    def stop(self):
        if not self.device.value:
            return []
        try:
            self.mm.waveInStop(self.device)
            check(self.mm.waveInReset(self.device))
            return list(self.read(False))
        finally:
            for header, _ in self.prepared:
                self.mm.waveInUnprepareHeader(self.device, c.byref(header), c.sizeof(header))
            self.mm.waveInClose(self.device)
            self.device = c.c_void_p()


class Microphone:
    def __init__(self, session_id, send, source=WaveIn, live_audio=False):
        self.meta = dict(session_id=session_id, format="pcm16", sample_rate=RATE, channels=1)
        self.send, self.source = send, source
        self.live_audio = bool(live_audio)
        self.holds = set()
        self.device = None
        self.queue = asyncio.Queue()
        self.size = 0
        self.endpoint = None
        self.streaming = False

    @property
    def active_hands_free(self):
        return bool(self.endpoint or self.streaming)

    @property
    def speaking(self):
        return bool(self.endpoint and self.endpoint.speaking)

    def put(self, data, final=False, cancel=False, *, stream=False, hands_free=False,
            stop_listening=False):
        if stream:
            if len(data) > MAX_AUDIO or self.queue.qsize() >= 64:
                raise ValueError("Microphone stream exceeded limit")
        else:
            self.size += len(data)
            if self.size > MAX_AUDIO or self.queue.qsize() >= 64:
                raise ValueError("Microphone stream exceeded limit")
        meta = dict(self.meta, final=final)
        if cancel:
            meta["cancel"] = True
        if stream:
            meta["stream"] = True
        if hands_free:
            meta["hands_free"] = True
        if stop_listening:
            meta["stop_listening"] = True
        self.queue.put_nowait(encode_binary(AUDIO, meta, data))
        if final or cancel or stream:
            self.size = 0

    def _put_hands_free(self, data, final=False, cancel=False):
        self.put(data, final=final, cancel=cancel, hands_free=True)

    def open(self):
        loop = asyncio.get_running_loop()
        self.size = 0
        self.device = device = self.source()
        device.start(lambda: loop.call_soon_threadsafe(self.queue.put_nowait, device))

    def toggle(self, changed):
        if self.holds:
            return
        if self.streaming:
            self.put(b"", final=False, cancel=True, stream=True, stop_listening=True)
            self.close()
        elif self.endpoint:
            self.put(b"", cancel=True, hands_free=True, stop_listening=True)
            self.close()
        else:
            if self.live_audio:
                self.streaming = True
            else:
                self.endpoint = Endpoint(self._put_hands_free, changed)
            self.open()
        changed()

    def hold(self, source, pressed):
        if self.active_hands_free:
            return
        if pressed:
            self.holds.add(source)
            if not self.device:
                self.open()
                # Trigger server takeover immediately, before the first 100 ms buffer fills.
                self.put(b"")
        else:
            self.holds.discard(source)
            if not self.holds and self.device:
                for data in self.close():
                    self.put(data)
                self.put(b"", True)

    def close(self):
        self.holds.clear()
        self.endpoint = None
        self.streaming = False
        device, self.device = self.device, None
        return device.stop() if device else []

    async def stream(self):
        while True:
            item = await self.queue.get()
            if isinstance(item, bytes):
                await self.send(item)
            elif item is self.device:
                for data in item.read():
                    if self.streaming:
                        self.put(data, final=False, stream=True, hands_free=True)
                    elif self.endpoint:
                        self.endpoint.feed(data)
                    else:
                        self.put(data)
