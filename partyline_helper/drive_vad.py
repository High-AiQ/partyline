"""Adaptive speech-band endpoint detector for batch voice sessions."""
import cmath
import math
import struct
from collections import deque

from .drive_protocol import MAX_AUDIO

RATE = 16000
SAMPLES = 512  # 32 ms at 16 kHz
FRAME_BYTES = SAMPLES*2
ONSET = 3
PAUSE = 16
MAX_TAKE = min(MAX_AUDIO, RATE * 2 * 60)
WINDOW = tuple(.35875-.48829*math.cos(math.tau*i/SAMPLES)+.14128*math.cos(2*math.tau*i/SAMPLES)
               -.01168*math.cos(3*math.tau*i/SAMPLES)
               for i in range(SAMPLES))
NORMALIZE = 2 / (SAMPLES*sum(w*w for w in WINDOW))
ORDER = tuple(int(f"{i:09b}"[::-1], 2) for i in range(SAMPLES))
ROOTS = tuple(cmath.exp(-1j*math.tau*i/SAMPLES) for i in range(SAMPLES//2))


def band_features(data):
    """Blackman-Harris FFT, independent of the optional Windows capture dependencies."""
    samples = struct.unpack("<512h", data)
    bins = [samples[i]*WINDOW[i] for i in ORDER]
    half = 1
    while half < SAMPLES:
        stride = SAMPLES//(2*half)
        for base in range(0, SAMPLES, 2*half):
            for i in range(half):
                a = base+i
                b = a+half
                t = bins[b]*ROOTS[i*stride]
                bins[a], bins[b] = bins[a]+t, bins[a]-t
        half *= 2
    # 250–4500 Hz excludes DC and mains hum. Discard two narrow peaks including
    # their window skirts so even loud, off-bin dual tones can't seize control.
    power = [abs(z)**2 for z in bins[8:145]]
    for _ in range(2):
        peak = power.index(max(power))
        for i in range(max(0, peak-4), min(len(power), peak+5)):
            power[i] = 0
    # Hiss distributes energy over many bins. Require a distinct remaining
    # harmonic for onset, but retain the full residual RMS to learn the floor.
    total, peak = sum(power), max(power)
    level = math.sqrt(max(total, 36*peak)*NORMALIZE)
    return level, peak/total if total else 0.0


class Endpoint:
    def __init__(self, put, changed):
        self.put, self.changed = put, changed
        self.pending = bytearray()
        self.pre = deque(maxlen=9 + ONSET)
        self.onset = deque(maxlen=ONSET)
        self.quiet = self.size = 0
        self.floor = 20.0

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
        level, concentration = band_features(data)
        threshold = self.floor * (1.55 if self.onset or self.speaking else 2.25)
        loud = level >= max(12, threshold)
        if not loud or concentration < .075:
            self.floor += (.20 if level < self.floor else .12)*(level-self.floor)
        if not self.speaking:
            self.pre.append(data)
            if loud:
                self.onset.append(concentration)
            else:
                self.onset.clear()
            # Average across the syllable so one diffuse consonant need not
            # interrupt a quiet vowel, while steady broadband noise stays out.
            if len(self.onset) < ONSET or sum(self.onset) < .10*ONSET:
                return
            self.onset.clear()
            self.put(b"")
            data = b"".join(self.pre)
            self.pre.clear()
            self.size = len(data)
            self.changed()
        else:
            self.quiet = 0 if loud and concentration >= .075 else self.quiet + 1
            self.size += len(data)
        self.put(data)
        if self.quiet >= PAUSE or self.size + FRAME_BYTES > MAX_TAKE:
            self.put(b"", final=True)
            self.quiet = self.size = 0
            self.changed()
