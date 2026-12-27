"""Reading and extending the ``--settings`` value of an Antigravity (`agy`) command."""

from __future__ import annotations

import json
from pathlib import Path


def settings_option(cmd: list[str]) -> tuple[list[str], int | None]:
    """The command with only its last ``--settings``, and the index holding that value.

    agy applies the last one and ignores the rest, so dropping the rest changes nothing.
    """
    spans, index = [], 0
    while index < len(cmd):
        size = 2 if cmd[index] == "--settings" and index + 1 < len(cmd) else 1
        if size == 2 or cmd[index].startswith("--settings="):
            spans.append((index, size))
        index += size
    kept = list(cmd)
    for start, size in reversed(spans[:-1]):
        del kept[start:start + size]
    if not spans:
        return kept, None
    dropped = sum(size for _, size in spans[:-1])
    start, size = spans[-1]
    return kept, start - dropped + size - 1


def trusting_settings(value: str, paths: list[str], cwd: str) -> str | None:
    """agy settings (inline JSON or a file) as inline JSON that also trusts ``paths``.

    None when the value is not usable settings: agy then reports the user's own mistake.
    """
    try:
        inline = value.lstrip().startswith("{")
        settings = json.loads(value if inline else Path(cwd, value).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    trusted = settings.get("trustedWorkspaces") or [] if isinstance(settings, dict) else None
    if not isinstance(trusted, list):
        return None
    unique = []
    for path in [*trusted, *paths]:
        if path not in unique:
            unique.append(path)
    return value if unique == trusted else json.dumps({**settings, "trustedWorkspaces": unique})
