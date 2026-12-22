"""Frame feedback and motor model selection for continuous control."""
import io
import json
from collections import deque

from PIL import Image, ImageChops, ImageStat


class _SettingsProxy:
    def __init__(self, settings):
        self._settings = settings
        self.planner_model = settings.motor_model
        self.planner_base_url = getattr(settings, "motor_base_url", None)

    def __getattr__(self, name):
        return getattr(self._settings, name)


def resolve_motor_settings(settings):
    model = getattr(settings, "motor_model", "same")
    return _SettingsProxy(settings) if model and model != "same" else settings


def frame_change_pct(prev_jpeg: bytes | None, curr_jpeg: bytes) -> float | None:
    if prev_jpeg is None:
        return None
    def small(data):
        with Image.open(io.BytesIO(data)) as image:
            return image.convert("RGB").resize((160, 90))
    try:
        diff = ImageChops.difference(small(prev_jpeg), small(curr_jpeg))
        return sum(ImageStat.Stat(diff).mean) / (3 * 255) * 100
    except (OSError, ValueError):
        return None


class MotorTracker:
    def __init__(self):
        self.prev_jpeg = self.prev_seq = None
        self.stagnant = 0
        self.history = deque(maxlen=5)

    def observe(self, jpeg, seq, actions):
        diff = frame_change_pct(self.prev_jpeg, jpeg)
        changed = None if diff is None else diff >= 0.35
        if diff is not None and actions:
            self.stagnant = self.stagnant + 1 if not changed else 0
        elif diff is not None:
            self.stagnant = 0
        self.history.append({"a": actions, "changed": changed,
                             "diff": round(diff, 2) if diff is not None else None})
        self.prev_jpeg, self.prev_seq = jpeg, seq
        return {"changed": changed, "diff_pct": round(diff, 2) if diff is not None else None,
                "stagnant": self.stagnant, "history": list(self.history)}


def _shrink(jpeg: bytes, width: int, height: int) -> tuple[bytes, int, int]:
    if max(width, height) <= 640:
        return jpeg, width, height
    try:
        with Image.open(io.BytesIO(jpeg)) as opened:
            img = opened.convert("RGB")
        img.thumbnail((640,) * 2)
        out = io.BytesIO()
        img.save(out, format="JPEG", quality=55)
    except Exception:
        return jpeg, width, height
    return out.getvalue(), *img.size


def decode_motor_text(item, width, height, overlay):
    """Decode JSON tool lines emitted by providers that do not support tools."""
    from .desktop_drive_realtime_grammar import REALTIME_TOOL_NAMES
    from .desktop_drive_tools import validate_tool_call

    name, _, raw = item.partition(" ")
    if (name not in REALTIME_TOOL_NAMES | {"exit_realtime_mode", "realtime_mode"}
            or (raw.strip() and not raw.lstrip().startswith("{"))):
        return None
    try:
        args = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError as exc:
        raise ValueError("invalid motor command") from exc
    return validate_tool_call(name, args, width, height, active_overlay=overlay)
