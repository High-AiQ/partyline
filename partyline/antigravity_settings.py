"""Reading and extending the ``--settings`` value of an Antigravity (`agy`) command."""

from __future__ import annotations

import json
from pathlib import Path


def last_option(cmd: list[str], name: str) -> tuple[int, str] | None:
    """Index and value of the last ``name VALUE`` / ``name=VALUE``, the one agy applies."""
    found = None
    for index, arg in enumerate(cmd):
        if arg == name and index + 1 < len(cmd):
            found = index + 1, cmd[index + 1]
        elif arg.startswith(name + "="):
            found = index, arg.split("=", 1)[1]
    return found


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
    missing = [path for path in paths if path not in trusted]
    return json.dumps({**settings, "trustedWorkspaces": trusted + missing}) if missing else value
