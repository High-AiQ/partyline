"""Record decision usage and combine speech usage once per utterance."""

from collections import deque
from contextlib import suppress

from .desktop_drive_usage import extract_provider_usage


def report_usage(callback, role, model_key, counters):
    if callback:
        vendor, _, model = model_key.partition(":")
        with suppress(Exception):
            callback(role=role, vendor=vendor, model=model or vendor, **counters)


def decision_usage(callback, key, payload=None):
    report_usage(callback, "decision", key, extract_provider_usage(key.partition(":")[0], payload))


class SpeechMeter:
    """Reserve sent PCM at commit or server VAD boundaries until each item completes."""

    def __init__(self, model_key, on_usage):
        self.key, self.callback = model_key, on_usage
        self.seconds = self.allocated = 0.
        self.commits = deque()
        self.items = {}
        self.counters = {}
        self._discarded: float | None = None
        self._discarded_counters: dict[str, dict] = {}

    def _take(self, duration):
        seconds = min(self.seconds, max(0., duration))
        self.seconds = round(self.seconds - seconds, 9)
        self.allocated += seconds
        return seconds

    def commit(self):
        self._discarded = None
        self._discarded_counters.clear()
        if self.seconds:
            start = self.allocated
            self._take(self.seconds)
            self.commits.append((start, self.allocated))

    def discard(self) -> None:
        self._discarded = self._take(self.seconds)
        self.counters.pop("", None)
        self._discarded_counters.clear()

    def clear_discard(self) -> None:
        self._discarded = None
        self._discarded_counters.clear()

    def _next_commit(self):
        start, end = self.commits.popleft()
        return round(end - start, 9)

    def _through_vad_stop(self, stop):
        # VAD uses an absolute stream offset. A delayed stop can land inside
        # a manual commit, leaving its suffix for the following item.
        for index, (start, end) in enumerate(self.commits):
            if start < stop <= end + 1e-9:
                if stop < end - 1e-9:
                    self.commits[index] = (stop, end)
                else:
                    del self.commits[index]
                return round(min(stop, end) - start, 9)
        return self._take(stop - self.allocated)

    def event(self, event, final, *, has_text: bool = True):
        item = event.get("item_id")
        if not isinstance(item, str):
            item = ""
        usage = extract_provider_usage(self.key.partition(":")[0], event)
        if self._discarded is not None:
            if usage:
                self._discarded_counters.setdefault(item, {}).update(usage)
            if not final:
                return
            dropped, self._discarded = self._discarded, None
            reset_counters, self._discarded_counters = self._discarded_counters, {}
            if not has_text:
                return
            counters = {}
            for vals in reset_counters.values():
                counters.update(vals)
            self._report(dropped, counters)
            return
        kind = event.get("type")
        if kind == "input_audio_buffer.speech_stopped" and item:
            end = event.get("audio_end_ms")
            if type(end) in (int, float) and 0 < end < 1e12 and item not in self.items:
                self.items[item] = self._through_vad_stop(end / 1000)
        elif kind == "input_audio_buffer.committed" and item and item not in self.items:
            self.items[item] = self._next_commit() if self.commits else self._take(self.seconds)
        if usage:
            self.counters.setdefault(item, {}).update(usage)
        if final:
            counters = self.counters.pop("", {})
            counters.update(self.counters.pop(item, {}))
            if item in self.items:
                duration = self.items.pop(item)
            elif self.commits:
                duration = self._next_commit()
            else:
                # Without a boundary, only consume the duration reported for this item.
                duration = self._take(counters.get("audio_seconds", self.seconds))
            self._report(duration, counters)

    def _report(self, duration, counters):
        if duration or counters:
            counters.setdefault("audio_seconds", duration)
            report_usage(self.callback, "stt", self.key, counters)

    def flush(self):
        self._discarded = None
        self._discarded_counters.clear()
        for item, duration in self.items.items():
            self._report(duration, self.counters.pop(item, {}))
        self.items.clear()
        while self.commits:
            self._report(self._next_commit(), self.counters.pop("", {}))
        for counters in self.counters.values():
            self._report(self._take(counters.get("audio_seconds", self.seconds)), counters)
        self.counters.clear()
        self._report(self._take(self.seconds), {})
