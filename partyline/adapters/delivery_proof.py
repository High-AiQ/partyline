"""Composer readiness and payload-verified paste matching for deferred delivery."""

from __future__ import annotations

import re

_COMPOSER_LINE = re.compile(r"^›(?:\s+(?P<body>.*))?$")
_MENU_OPTION_BODY = re.compile(
    r"^(?:\d+[.)]\s+|(?:yes|no|cancel|exit|skip|approve|deny|allow|reject|continue|retry)\b)",
    re.IGNORECASE,
)
_MODAL_FOOTER = re.compile(
    r"\b(?:press\s+enter|enter\s+to\s+(?:confirm|continue|select)|"
    r"esc\s+to\s+(?:cancel|interrupt)|use\s+(?:arrow|↑|↓)|"
    r"trust\s+this\s+(?:directory|folder)|sign\s+in|log\s+in|update\s+available)\b",
    re.IGNORECASE,
)
_ABOVE_CHROME_BLOCKER = re.compile(
    r"^(?:[■▪•⚠!]\s*)?(?:"
    r"(?:conversation|session|turn)\s+interrupted\b|"
    r"working\b.*\besc\s+to\s+interrupt\b|"
    r"press\s+enter\b|"
    r"(?:do\s+you\s+)?trust\s+this\s+(?:directory|folder)\b|"
    r"update\s+available\b"
    r")",
    re.IGNORECASE,
)
_TRUNCATION_MARKER = re.compile(r"<truncated \d+ bytes>")
_USER_REQUEST_OPEN = "<USER_REQUEST>"
MIN_TRUNCATED_PREFIX = 512


def codex_composer_ready(screen: str) -> bool:
    """Whether Codex's ``›`` input composer widget is visible and unblocked."""
    lines = [line.strip() for line in screen.splitlines() if line.strip()]
    if not lines:
        return False
    tail = lines[-4:]
    composer_idx = None
    for idx in range(len(tail) - 1, -1, -1):
        match = _COMPOSER_LINE.match(tail[idx])
        if match is None:
            continue
        body = (match.group("body") or "").strip()
        if body and _MENU_OPTION_BODY.match(body):
            return False
        composer_idx = idx
        break
    if composer_idx is None:
        return False
    footer = " ".join(tail[composer_idx:])
    if _MODAL_FOOTER.search(footer):
        return False
    return not any(_ABOVE_CHROME_BLOCKER.match(line) for line in tail[:composer_idx])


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
