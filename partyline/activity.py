"""Small, privacy-safe helpers for ephemeral transcript activity."""

import re
import time


def safe_activity_label(value: object) -> str:
    """Keep only a short action name; transcript arguments never reach the wire."""
    if not isinstance(value, str):
        return ""
    text = value.lower().strip().split(maxsplit=1)[0] if value.strip() else ""
    return re.sub(r"[^a-z0-9_\- ]", "", text)[:32].strip()


class ActivityThrottle:
    """Event-driven broadcast throttle keyed by attachment."""

    def __init__(self):
        self.last: dict[str, tuple[float, str]] = {}

    def should_broadcast(self, ident: str, label: str, now: float | None = None) -> bool:
        instant = time.monotonic() if now is None else now
        previous = self.last.get(ident)
        if previous and previous[1] == label and instant - previous[0] < 1:
            return False
        self.last[ident] = (instant, label)
        return True

    def forget(self, ident: str) -> None:
        self.last.pop(ident, None)
