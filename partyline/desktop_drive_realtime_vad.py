"""Adaptive noise-floor endpointing for local Realtime STT streams."""

import math

DEFAULT_SILENCE_S, DEFAULT_SILENCE_RMS = 0.95, 300.0
DEFAULT_SPEECH_RATIO, DEFAULT_TRANSCRIPT_IDLE_S = 2.2, 1.4
DEFAULT_MAX_IDLE_AUDIO_S = 12.0
OPENAI_REALTIME_URL = "wss://api.openai.com/v1/realtime?intent=transcription"
OPENAI_SAMPLE_RATE, COMPATIBLE_SAMPLE_RATE = 24000, 16000
DELTA_EVENTS = frozenset({"conversation.item.input_audio_transcription.delta",
                          "transcription.delta", "delta"})
DONE_EVENTS = frozenset({"conversation.item.input_audio_transcription.completed",
                         "transcription.done", "done"})


def event_has_turn_detection(event: dict) -> bool:
    """Return True if a session.updated event advertises server-side turn detection."""
    sess = event.get("session") if isinstance(event.get("session"), dict) else {}
    audio = sess.get("audio") if isinstance(sess.get("audio"), dict) else {}
    audio_in = audio.get("input") if isinstance(audio.get("input"), dict) else {}
    td = event.get("turn_detection") or sess.get("turn_detection") or audio_in.get("turn_detection")
    return isinstance(td, dict) and bool(td)


def openai_session_update(model: str) -> dict:
    return {"type": "session.update", "session": {"type": "transcription", "audio": {"input": {
        "format": {"type": "audio/pcm", "rate": OPENAI_SAMPLE_RATE},
        "transcription": {"model": model},
        "turn_detection": {"type": "semantic_vad", "eagerness": "auto"},
    }}}}

_DOWN_TAU_S, _UP_TAU_S = 0.15, 0.55
_SEED_STEADY_S, _STEADY_ADAPT_S = 0.20, 1.0
_STEADY_TOLERANCE, _STEADY_MIN_BAND = 0.35, 50.0
_INITIAL_AMBIENT_MULT, _EPS = 5.0, 1e-9


class AdaptiveEndpoint:
    """Track ambient RMS noise floor, post-speech silence, dead-air, and commit gating."""

    def __init__(self, *, silence_duration_s: float = DEFAULT_SILENCE_S,
                 base_rms: float = DEFAULT_SILENCE_RMS, speech_ratio: float = DEFAULT_SPEECH_RATIO,
                 max_idle_audio_s: float = DEFAULT_MAX_IDLE_AUDIO_S) -> None:
        self.silence_duration_s, self.base_rms = float(silence_duration_s), float(base_rms)
        self.speech_ratio, self.max_idle_audio_s = float(speech_ratio), float(max_idle_audio_s)
        self.floor, self._seeded, self._speculative_seed = 0.0, False, False
        self.has_speech, self.silent_s, self.idle_audio_s = False, 0.0, 0.0
        self._peak_rms = self._steady_rms = self._steady_s = 0.0
        self._steady_frames = self.transcript_gen = 0
        self._pending_commits: set[str] = set()
        self._idle_commit_gen: int | None = None

    @property
    def threshold(self) -> float:
        return max(self.base_rms, self.floor * self.speech_ratio)

    def note_transcript(self) -> None:
        self.idle_audio_s, self._idle_commit_gen = 0.0, None
        self._pending_commits.discard("reset")
        self.transcript_gen += 1

    def arm_commit(self, kind: str) -> None:
        if kind == "idle":
            self._idle_commit_gen = self.transcript_gen
        else:
            self._pending_commits.add(kind)

    def cancel_client_commits(self) -> None:
        self._pending_commits.difference_update(("commit", "silence"))
        self._idle_commit_gen = None

    def consume_commit(self, *, has_transcript: bool, allow_acoustic: bool = True) -> str | None:
        pending, idle_gen = self._pending_commits.copy(), self._idle_commit_gen
        self._pending_commits.clear()
        self._idle_commit_gen = None
        idle_ok = idle_gen == self.transcript_gen and has_transcript
        if (allow_acoustic and ("commit" in pending or "silence" in pending)) or idle_ok:
            return "commit"
        if ("reset" in pending and not has_transcript and not self.has_speech
                and self.max_idle_audio_s > 0 and self.idle_audio_s + _EPS >= self.max_idle_audio_s):
            return "reset"
        return None

    def reset_utterance(self) -> None:
        self.has_speech = self._speculative_seed = False
        self.silent_s = self.idle_audio_s = self._peak_rms = 0.0
        self._pending_commits.clear()
        self._idle_commit_gen, self.transcript_gen = None, self.transcript_gen + 1

    def _update_steady(self, rms: float, duration_s: float) -> None:
        band = max(_STEADY_MIN_BAND, self._steady_rms * _STEADY_TOLERANCE)
        if self._steady_frames and abs(rms - self._steady_rms) <= band:
            self._steady_rms += (rms - self._steady_rms) * 0.2
            self._steady_s, self._steady_frames = self._steady_s + duration_s, self._steady_frames + 1
        else:
            self._steady_rms, self._steady_s, self._steady_frames = rms, duration_s, 1

    def _is_steady_ambient(self, min_s: float, *, has_transcript: bool) -> bool:
        return (not has_transcript and self._steady_frames >= 2
                and self._steady_s + _EPS >= min_s
                and self._steady_rms <= self.base_rms * _INITIAL_AMBIENT_MULT)

    def _adapt_floor(self, rms: float, duration_s: float, *, has_transcript: bool) -> bool:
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
            self.has_speech = self.has_speech or self._peak_rms >= self.threshold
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
        if duration_s <= 0:
            return None
        self.idle_audio_s = 0.0 if has_transcript else self.idle_audio_s + duration_s
        self._peak_rms = max(self._peak_rms, rms)
        self._update_steady(rms, duration_s)
        if self._adapt_floor(rms, duration_s, has_transcript=has_transcript):
            self.has_speech, self.silent_s = True, 0.0
            self._pending_commits.difference_update(("commit", "silence", "reset"))
        elif self.has_speech:
            self.silent_s += duration_s
            if self.silent_s + _EPS >= self.silence_duration_s:
                return "commit"
        if (not has_transcript and not self.has_speech and self.max_idle_audio_s > 0
                and self.idle_audio_s + _EPS >= self.max_idle_audio_s):
            return "reset"
        return None
