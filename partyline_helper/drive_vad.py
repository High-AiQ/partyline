"""Detect speech in the helper's PCM stream and delimit hands-free takes."""
import struct
from collections import deque

from .drive_protocol import MAX_AUDIO

RATE = 16000
FRAME_BYTES = RATE * 2 // 10  # 100 ms, mono PCM16
ONSET = 2
MIN_VOICED = 4
PAUSE = 8
MAX_TAKE = min(MAX_AUDIO, RATE * 2 * 60)
RMS_THRESHOLD = 600


class Endpoint:
    """Use fixed 100 ms frames, retaining 300 ms before the onset."""

    def __init__(self, put, changed):
        self.put, self.changed = put, changed
        self.pending = bytearray()
        self.pre = deque(maxlen=3 + ONSET)
        self.voiced = self.quiet = self.size = 0

    @property
    def speaking(self):
        return self.size > 0

    def feed(self, data):
        self.pending.extend(data)
        while len(self.pending) >= FRAME_BYTES:
            frame = bytes(self.pending[:FRAME_BYTES])
            del self.pending[:FRAME_BYTES]
            self.frame(frame)

    def frame(self, data):
        # Compare mean square with the squared RMS threshold.
        energy = sum(x*x for x, in struct.iter_unpack("<h", data))
        loud = energy >= RMS_THRESHOLD**2 * (FRAME_BYTES // 2)
        if not self.speaking:
            self.pre.append(data)
            self.voiced = self.voiced + 1 if loud else 0
            if self.voiced < ONSET:
                return
            self.put(b"")  # immediate takeover
            data = b"".join(self.pre)
            self.pre.clear()
            self.size = len(data)
            self.changed()
        else:
            self.voiced += int(loud)
            self.quiet = 0 if loud else self.quiet + 1
            self.size += len(data)
        self.put(data)
        if self.quiet >= PAUSE or self.size + FRAME_BYTES > MAX_TAKE:
            valid = self.voiced >= MIN_VOICED
            self.put(b"", final=valid, cancel=not valid)
            self.voiced = self.quiet = self.size = 0
            self.changed()
