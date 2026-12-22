"""Single, unambiguous directives executed at the current pointer."""

import asyncio
import re
from contextlib import suppress

from .desktop_drive_commands import parse_command

SHORTCUTS = {
    "left": "left", "right": "right", "up": "up", "down": "down",
    "enter": "enter", "escape": "escape", "backspace": "backspace",
    "close window": "alt+f4",
    "page up": "pageup", "page down": "pagedown",
    "next tab": "ctrl+tab", "previous tab": "ctrl+shift+tab",
    "zoom in": "ctrl+=", "zoom out": "ctrl+-", "reload": "ctrl+r", "refresh": "ctrl+r",
    "go back": "alt+left", "go forward": "alt+right", "find": "ctrl+f", "undo": "ctrl+z",
}

STOP_PHRASES = frozenset((
    "stop", "stop it", "stop driving", "pause", "wait", "cancel", "abort", "hold on",
    "never mind", "nevermind", "never mind that",
))


def is_stop_command(text: str) -> bool:
    """True when the whole utterance is a bare stop/pause/cancel phrase (no LLM needed)."""
    return " ".join(re.sub(r"[.!?,]", " ", (text or "").lower()).split()) in STOP_PHRASES


def instant(text):
    directive = text.strip()
    if not directive or directive.endswith("?"):
        return None
    phrase = " ".join(directive.lower().rstrip(".!").split())
    if phrase in SHORTCUTS:
        return "press", {"key": SHORTCUTS[phrase]}
    if match := re.fullmatch(r"scroll (up|down)(?: (\d{1,3}|page))?", phrase):
        direction, amount = match.groups()
        if amount == "page":
            return "press", {"key": "page" + direction}
        steps = int(amount or 3)
        if 1 <= steps <= 100:
            return "scroll", {"dx": 0, "dy": steps if direction == "up" else -steps}
    if phrase in ("click", "right click", "double click"):
        if phrase == "double click":
            return "double", {}
        return "click", {"button": "right" if phrase == "right click" else "left"}
    if phrase.startswith(("type ", "press ")):
        try:
            command = 'type ' + directive.split(maxsplit=1)[1] if phrase.startswith("type ") else phrase
            return parse_command(command, 1, 1, strict=True)
        except ValueError:
            pass
    return None


def fast_steer(text: str) -> bool:
    """Short corrections ("no", "left", "higher") need no addressed-check while steering live."""
    return instant(text) is not None or len(text.split()) <= 3


async def cancel_task(task: asyncio.Task | None) -> None:
    if task is not None and task is not asyncio.current_task() and not task.done():
        task.cancel()
        with suppress(Exception, asyncio.CancelledError):
            await task


async def wait_shielded(task: asyncio.Task | None, timeout: float | None = None) -> None:
    if task is not None and not task.done():
        with suppress(Exception):
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout)
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise


async def pause_and_settle(session, timeout: float = 4.0) -> None:
    """Pause the running directive and give it a bounded moment to unwind."""
    prev = session.task
    await session.pause()
    await wait_shielded(prev, timeout)
