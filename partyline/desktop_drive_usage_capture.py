"""Record decision usage and combine speech usage once per utterance."""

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
    def __init__(self, model_key, on_usage):
        self.key, self.callback = model_key, on_usage
        self.seconds = 0.
        self.counters = {}

    def event(self, event, final):
        self.counters.update(extract_provider_usage(self.key.partition(":")[0], event))
        if final:
            self.flush()

    def flush(self):
        if self.seconds or self.counters:
            self.counters.setdefault("audio_seconds", self.seconds)
            report_usage(self.callback, "stt", self.key, self.counters)
            self.seconds, self.counters = 0., {}
