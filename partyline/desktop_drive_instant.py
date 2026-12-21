"""Single, unambiguous directives executed at the current pointer."""

import re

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
