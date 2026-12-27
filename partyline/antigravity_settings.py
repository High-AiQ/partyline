"""Reading and extending the options of an Antigravity (`agy`) command."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

# Flags that take the next argument as their value (agy 1.6.4), so a prompt or a
# name that looks like an option is never read as one. Every other flag is a switch.
VALUE_FLAGS = frozenset((
    "add-dir", "agent", "conversation", "effort", "hub-port", "i", "input-format", "json-schema",
    "log-file", "mode", "model", "output-format", "p", "print", "print-timeout", "project", "prompt",
    "prompt-interactive", "r", "resume", "settings"))


class Option(NamedTuple):
    index: int
    size: int  # arguments it spans: 1 for ``--name=VALUE``, 2 for ``--name VALUE``
    name: str
    value: str


def value_options(cmd: list[str]) -> Iterator[Option]:
    """Each option that carries a value, in order; agy accepts one dash or two."""
    index = 1
    while index < len(cmd) and cmd[index] != "--":
        flag, inline, value = cmd[index].partition("=")
        name, size = flag.lstrip("-"), 1
        if flag.startswith("-") and name in VALUE_FLAGS:
            if not inline and index + 1 < len(cmd):
                size, value = 2, cmd[index + 1]
            if inline or size == 2:
                yield Option(index, size, name, value)
        index += size


def trust(cmd: list[str], paths: list[str], cwd: str) -> list[str]:
    """The command with one ``--settings`` that also trusts ``paths``.

    agy applies the last ``--settings`` and ignores the rest, so only the last is kept.
    """
    found = [option for option in value_options(cmd) if option.name == "settings"]
    if not found:
        return [*cmd, "--settings", json.dumps({"trustedWorkspaces": paths})]
    *ignored, last = found
    value = trusting_settings(last.value, paths, cwd) or last.value
    flag = cmd[last.index].partition("=")[0]
    kept = list(cmd)
    kept[last.index:last.index + last.size] = [flag, value] if last.size == 2 else [f"{flag}={value}"]
    for option in reversed(ignored):
        del kept[option.index:option.index + option.size]
    return kept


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
