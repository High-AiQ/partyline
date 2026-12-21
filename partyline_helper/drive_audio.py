"""Event-driven waveIn capture. Push-to-talk and hands-free share one device."""
import asyncio
import ctypes as c
from collections import deque

from .drive_layered import bind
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

        mm = self.mm
        bind(mm.waveInOpen, c.c_uint, c.POINTER(c.c_void_p), c.c_uint, c.POINTER(Format),
             callback, c.c_size_t, c.c_uint32)
        for fn in (mm.waveInPrepareHeader, mm.waveInAddBuffer, mm.waveInUnprepareHeader):
            bind(fn, c.c_uint, c.c_void_p, c.POINTER(Header), c.c_uint)
        for fn in (mm.waveInStart, mm.waveInStop, mm.waveInReset, mm.waveInClose):
            bind(fn, c.c_uint, c.c_void_p)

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
        self.holds = set()
        self.device = None
        self.queue = deque()
        self.ready = asyncio.Event()
        self.live_audio = live_audio
        self.failure = None
        self.size = 0
        self.endpoint = None

    @property
    def speaking(self):
        return bool(self.endpoint and self.endpoint.speaking)

    @property
    def hands_free(self):
        return self.device is not None and not self.holds

    def put(self, data, final=False, cancel=False, *, stream=False, hands_free=False, stop_listening=False):
        meta = dict(self.meta, final=final)
        if hands_free or stream:
            meta["hands_free"] = True
        if stop_listening:
            meta["stop_listening"] = True
        if stream:
            meta["stream"] = True
        else:
            self.size += len(data)
            if self.size > MAX_AUDIO:
                raise ValueError("Microphone take exceeded limit")
        if cancel:
            meta["cancel"] = True
        droppable = stream and not (final or cancel)
        # Drop stale live PCM under congestion. Preserve take boundaries and batch bytes.
        if len(self.queue) >= 16:
            for i, (stale_pcm, _) in enumerate(self.queue):
                if stale_pcm:
                    del self.queue[i]
                    break
            else:
                if droppable:
                    return
                if len(self.queue) >= 64:
                    raise ValueError("Microphone backlog exceeded limit")
        self.queue.append((droppable, encode_binary(AUDIO, meta, data)))
        self.ready.set()
        if final or cancel:
            self.size = 0

    def _put_hands_free(self, data, final=False, cancel=False):
        self.put(data, final=final, cancel=cancel, hands_free=True)

    def open(self):
        loop = asyncio.get_running_loop()
        self.size = 0
        self.device = device = self.source()
        device.start(lambda: loop.call_soon_threadsafe(self.drain, device))

    def drain(self, device):
        if device is not self.device or self.failure:
            return
        try:
            for data in device.read():
                if self.endpoint:
                    self.endpoint.feed(data)
                else:
                    self.put(data, stream=self.hands_free)
        except Exception as exc:
            self.failure = exc
            self.ready.set()

    def toggle(self, changed):
        if self.holds:
            return
        if self.hands_free:
            self.close()
            # A listener shutdown cancels undecided speech, even between batch takes.
            if self.live_audio:
                self.queue = deque(item for item in self.queue if not item[0])
            self.put(b"", cancel=True, hands_free=True, stream=self.live_audio, stop_listening=True)
        else:
            if not self.live_audio:
                self.endpoint = Endpoint(self._put_hands_free, changed)
            self.open()
        changed()

    def hold(self, source, pressed):
        if self.hands_free:
            return
        if pressed:
            self.holds.add(source)
            if not self.device:
                self.open()
                # Trigger server takeover immediately, before the first buffer fills.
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
        device, self.device = self.device, None
        return device.stop() if device else []

    async def stream(self):
        while True:
            await self.ready.wait()
            if self.failure:
                raise self.failure
            _, packet = self.queue.popleft()
            if not self.queue:
                self.ready.clear()
            await self.send(packet)
