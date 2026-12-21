"""Conservative zero-network offline heuristics for local Desktop Drive decisions."""

import io
import json
from contextlib import suppress

from PIL import Image

from .desktop_drive_instant import instant

DIVERGENCE_THRESHOLD = 0.35
_FILLERS = frozenset({
    "uh", "um", "hmm", "hm", "huh", "mm", "mhm", "ah", "oh", "well", "so",
    "anyway", "oops", "whoa", "wow", "ugh", "haha", "lol",
})
_IDLE_CHATTER = frozenset({
    "never mind", "nevermind", "hold on", "wait a second", "wait a sec",
    "one second", "one sec", "just a second", "excuse me", "sorry",
    "thank you", "thanks", "okay", "ok", "yeah", "yep", "nope", "no", "yes",
    "right", "cool", "nice", "interesting", "alright", "all right",
})
_THIRD_PARTY_PREFIXES = ("hey guys", "hey everyone", "hey team", "hey man", "hey dude")
_DIRECT_PREFIXES = (
    "hey assistant", "hey computer", "computer", "assistant", "desktop",
    "please", "can you", "could you", "would you", "click", "double click",
    "right click", "scroll", "open", "close", "type", "press", "hit", "tap",
    "go ", "move", "drag", "search", "find", "show", "hide", "clear", "remove",
    "delete", "get rid", "dismiss", "write", "put ", "make it", "make that",
    "change", "switch", "select", "copy", "paste", "save", "undo", "redo",
    "refresh", "reload", "zoom", "back", "forward", "next", "previous",
    "stop", "pause", "read", "tell me", "explain", "what", "where", "who",
    "why", "how", "which", "is there", "are there", "do you",
)


def local_is_for_me(transcript: str, awaiting_input: bool) -> tuple[bool, float]:
    """Conservative offline gate distinguishing desktop commands from side chatter."""
    raw = (transcript or "").strip()
    if not raw:
        return False, 0.95
    phrase = " ".join(raw.lower().rstrip(".!?,").split())
    if not phrase or phrase in _FILLERS or phrase.startswith(_THIRD_PARTY_PREFIXES):
        return False, 0.9
    if awaiting_input:
        if phrase in ("hold on", "wait a second", "wait a sec", "one second", "one sec", "excuse me"):
            return False, 0.85
        return True, 0.85
    if instant(raw) is not None:
        return True, 0.95
    if phrase in _IDLE_CHATTER:
        return False, 0.85
    if raw.endswith("?"):
        return True, 0.85
    if phrase.startswith(_DIRECT_PREFIXES):
        return True, 0.85
    return False, 0.8


def frame_divergence(prev_jpeg: bytes, jpeg: bytes) -> float | None:
    """Normalized visual difference in [0.0, 1.0], or None if either frame cannot be decoded."""
    try:
        with Image.open(io.BytesIO(prev_jpeg)) as first:
            first.load()
            if prev_jpeg == jpeg:
                return 0.0
            with Image.open(io.BytesIO(jpeg)) as second:
                a = first.convert("L").resize((32, 18)).tobytes()
                b = second.convert("L").resize((32, 18)).tobytes()
        return sum(abs(x - y) for x, y in zip(a, b, strict=True)) / (len(a) * 255.0)
    except OSError:
        return None


def local_decisions(prompt: str, jpeg: bytes, questions, answer_cls,
                    prev_jpeg: bytes | None = None) -> dict:
    """Evaluate bounded decision questions offline; abstain to planner when inconclusive."""
    context: dict = {}
    with suppress(ValueError, TypeError):
        parsed = json.loads(prompt)
        if isinstance(parsed, dict):
            context = parsed
    recent = context.get("recent_actions") or []
    remaining = context.get("remaining_actions") or []
    divergence = frame_divergence(prev_jpeg, jpeg) if prev_jpeg is not None and jpeg else None
    has_pointer = any(
        isinstance(act, dict) and isinstance(act.get("args"), dict)
        and ("x" in act["args"] or "x1" in act["args"])
        for act in remaining
    )
    answers = {}
    for question in questions:
        if question.name == "is_for_me":
            addressed, conf = local_is_for_me(
                str(context.get("transcript") or ""),
                bool(context.get("awaiting_input")),
            )
            answers[question.name] = answer_cls(addressed, conf)
        elif question.name == "replan":
            if divergence is not None and divergence >= DIVERGENCE_THRESHOLD and has_pointer:
                conf = min(0.95, 0.8 + (divergence - DIVERGENCE_THRESHOLD) * 0.5)
                answers[question.name] = answer_cls(True, conf)
            elif divergence == 0.0 and recent and remaining and remaining[0] == recent[-1]:
                answers[question.name] = answer_cls(True, 0.85)
            else:
                answers[question.name] = answer_cls(False, 0.5)
        elif question.name == "step_done":
            # Visual goal completion is inconclusive offline; let the planner confirm done.
            answers[question.name] = answer_cls(False, 0.0)
        else:
            answers[question.name] = answer_cls(None, 0.0)
    return answers
