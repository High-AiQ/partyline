"""Adaptive noise-floor endpointing for local Realtime STT streams."""

import math

DEFAULT_SILENCE_S = 0.55
DEFAULT_SILENCE_RMS = 300.0
DEFAULT_SPEECH_RATIO = 2.2
DEFAULT_TRANSCRIPT_IDLE_S = 1.0
DEFAULT_MAX_IDLE_AUDIO_S = 12.0

_DOWN_TAU_S = 0.15
_UP_TAU_S = 0.55
_SEED_STEADY_S = 0.20
_STEADY_ADAPT_S = 1.0
_STEADY_TOLERANCE = 0.35
_STEADY_MIN_BAND = 50.0
_INITIAL_AMBIENT_MULT = 5.0
_EPS = 1e-9


class AdaptiveEndpoint:
    """Track ambient RMS noise floor, post-speech silence, and dead-air duration."""

    def __init__(
        self, *, silence_duration_s: float = DEFAULT_SILENCE_S,
        base_rms: float = DEFAULT_SILENCE_RMS, speech_ratio: float = DEFAULT_SPEECH_RATIO,
        max_idle_audio_s: float = DEFAULT_MAX_IDLE_AUDIO_S,
    ) -> None:
        self.silence_duration_s, self.base_rms = float(silence_duration_s), float(base_rms)
        self.speech_ratio, self.max_idle_audio_s = float(speech_ratio), float(max_idle_audio_s)
        self.floor, self._seeded, self._speculative_seed = 0.0, False, False
        self.has_speech, self.silent_s, self.idle_audio_s = False, 0.0, 0.0
        self._peak_rms = self._steady_rms = self._steady_s = 0.0
        self._steady_frames = 0

    @property
    def threshold(self) -> float:
        return max(self.base_rms, self.floor * self.speech_ratio)

    def note_transcript(self) -> None:
        self.idle_audio_s = 0.0

    def reset_utterance(self) -> None:
        self.has_speech = self._speculative_seed = False
        self.silent_s = self.idle_audio_s = self._peak_rms = 0.0

    def _update_steady(self, rms: float, duration_s: float) -> None:
        band = max(_STEADY_MIN_BAND, self._steady_rms * _STEADY_TOLERANCE)
        if self._steady_frames and abs(rms - self._steady_rms) <= band:
            self._steady_rms += (rms - self._steady_rms) * 0.2
            self._steady_s += duration_s
            self._steady_frames += 1
        else:
            self._steady_rms, self._steady_s, self._steady_frames = rms, duration_s, 1

    def _is_steady_ambient(self, min_s: float, *, has_transcript: bool) -> bool:
        return (not has_transcript and self._steady_frames >= 2
                and self._steady_s + _EPS >= min_s
                and self._steady_rms <= self.base_rms * _INITIAL_AMBIENT_MULT)

    def _adapt_floor(self, rms: float, duration_s: float, *, has_transcript: bool) -> bool:
        """Update noise floor and return whether this frame is active speech."""
        is_speech = rms >= self.threshold
        if not self._seeded:
            if rms < self.base_rms:
                self.floor, self._seeded = rms, True
                return False
            if self._is_steady_ambient(_SEED_STEADY_S, has_transcript=has_transcript):
                self.floor, self._seeded, self._speculative_seed = self._steady_rms, True, True
                self.has_speech, self.silent_s = False, 0.0
                return rms >= self.threshold
            return is_speech
        if self._speculative_seed and rms < self.floor and rms * self.speech_ratio < self._peak_rms:
            self.floor, self._speculative_seed = rms, False
            if self._peak_rms >= self.threshold:
                self.has_speech = True
            return rms >= self.threshold
        if is_speech:
            if self._is_steady_ambient(_STEADY_ADAPT_S, has_transcript=has_transcript):
                self.floor += (rms - self.floor) * (1.0 - math.exp(-duration_s / _UP_TAU_S))
                self._speculative_seed = True
                if rms < self.threshold:
                    self.has_speech, self.silent_s = False, 0.0
                    return False
            else:
                self._speculative_seed = False
        elif rms < self.floor:
            self.floor += (rms - self.floor) * (1.0 - math.exp(-duration_s / _DOWN_TAU_S))
        else:
            self.floor += (rms - self.floor) * (1.0 - math.exp(-duration_s / _UP_TAU_S))
        return is_speech

    def feed(self, rms: float, duration_s: float, *, has_transcript: bool = False) -> str | None:
        """Feed one frame's RMS and duration; return 'commit', 'reset', or None."""
        if duration_s <= 0:
            return None
        self.idle_audio_s = 0.0 if has_transcript else self.idle_audio_s + duration_s
        self._peak_rms = max(self._peak_rms, rms)
        self._update_steady(rms, duration_s)
        if self._adapt_floor(rms, duration_s, has_transcript=has_transcript):
            self.has_speech, self.silent_s = True, 0.0
        elif self.has_speech:
            self.silent_s += duration_s
            if self.silent_s + _EPS >= self.silence_duration_s:
                return "commit"
        if (not has_transcript and self.max_idle_audio_s > 0
                and self.idle_audio_s + _EPS >= self.max_idle_audio_s):
            return "reset"
        return None
