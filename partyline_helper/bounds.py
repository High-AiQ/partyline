"""WebSocket message size and numeric capture limits."""
import math

MAX_MESSAGE_BYTES = 1_000_000  # server reference calls must fit helpers installed with this limit


def bounded(value, default, low, high):
    number = float(value if value is not None else default)
    if not math.isfinite(number) or not low <= number <= high:
        raise ValueError("Capture setting outside supported bounds")
    return number
