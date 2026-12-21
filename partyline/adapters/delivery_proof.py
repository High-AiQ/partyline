"""Composer readiness and payload-verified paste matching for deferred delivery."""

from __future__ import annotations

import re

_CODEX_BLOCKERS = (
    "interrupted",
    "press enter",
    "trust this",
    "sign in",
    "log in",
    "update available",
)
_TRUNCATION_MARKER = re.compile(r"<truncated \d+ bytes>")
_USER_REQUEST_OPEN = "<USER_REQUEST>"
MIN_TRUNCATED_PREFIX = 512


def codex_composer_ready(screen: str) -> bool:
    """Whether Codex's interactive composer is drawn and not gated by a banner or dialog."""
    lines = [line.strip() for line in screen.splitlines() if line.strip()]
    if not lines:
        return False
    tail = lines[-8:]
    lower_tail = " ".join(tail).casefold()
    if any(phrase in lower_tail for phrase in _CODEX_BLOCKERS):
        return False
    return any(line.startswith(("›", ">")) for line in tail)


async def wait_codex_composer_ready(adapter) -> bool:
    """Wait via PTY change events until Codex's composer is actually ready for input."""
    while (
        adapter.alive()
        and not getattr(adapter, "_stopping", False)
        and getattr(adapter, "_ready_result", None) is not False
    ):
        if codex_composer_ready(adapter.screen_text()):
            return True
        await adapter.wait_for_change()
    return False


def _truncated_head(content: str) -> str:
    body = content.lstrip()
    if body.startswith(_USER_REQUEST_OPEN):
        body = body[len(_USER_REQUEST_OPEN):]
    match = _TRUNCATION_MARKER.search(body)
    return "" if match is None else " ".join(body[:match.start()].split())


def paste_payload_matches(
    observed: str,
    marker: str,
    digest: str,
    *,
    truncated: bool = False,
    raw_text: str = "",
) -> bool:
    """Require payload evidence (never marker-only) to prove a JSONL paste receipt."""
    if marker not in observed:
        return False
    if digest in observed:
        return True
    if not truncated or not digest:
        return False
    head = _truncated_head(raw_text)
    if len(head) < MIN_TRUNCATED_PREFIX:
        return False
    return f"{marker} {digest}".startswith(head)
