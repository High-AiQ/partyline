"""Conservative zero-network offline heuristics for local Desktop Drive decisions."""

import io
import json
from contextlib import suppress

from PIL import Image

DIVERGENCE_THRESHOLD = 0.35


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
    divergence = frame_divergence(prev_jpeg, jpeg) if prev_jpeg is not None else None
    has_pointer = any(
        isinstance(act, dict) and isinstance(act.get("args"), dict)
        and ("x" in act["args"] or "x1" in act["args"])
        for act in remaining
    )
    answers = {}
    for question in questions:
        if question.name == "replan":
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
