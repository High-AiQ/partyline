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
_INTERRUPTED_BANNER = re.compile(
    r"^(?:[■▪•⚠!]\s*)?(?:conversation|session|turn)\s+interrupted\b",
    re.IGNORECASE,
)
_SECURITY_OR_MENU_DIALOG = re.compile(
    r"\b(?:trust\s+this\s+(?:directory|folder)|sign\s+in|log\s+in|"
    r"update\s+available|use\s+(?:arrow|↑|↓)|esc\s+to\s+(?:cancel|interrupt)|"
    r"choose\s+an?\s+action|select\s+an?\s+option)\b",
    re.IGNORECASE,
)
_SELECTION_LINE = re.compile(r"^(?:[>❯]\s*\S|\d+[.)]\s+\S)")
_EMPTY_COMPOSER_LINE = re.compile(r"^›\s*$")
_CODEX_STATUS_FOOTER = re.compile(
    r"(?:\?\s*for\s+shortcuts|\d+%\s+left|context\s+left)",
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
_TRUNCATION_MARKER = re.compile(r"<truncated (\d+) bytes>")
_USER_REQUEST_OPEN = "<USER_REQUEST>"
_USER_REQUEST_CLOSE = "</USER_REQUEST>"
MIN_TRUNCATED_PREFIX = 512
TRUNCATED_LENGTH_UNDER_TOLERANCE = 256
TRUNCATED_LENGTH_OVER_TOLERANCE = 512


def codex_interrupted_banner(screen: str) -> bool:
    """Whether Codex's dismissible interrupted-turn banner has focus (never a menu)."""
    lines = [line.strip() for line in screen.splitlines() if line.strip()]
    if not lines:
        return False
    tail = lines[-6:]
    if _SECURITY_OR_MENU_DIALOG.search(" ".join(tail)):
        return False
    if any(_SELECTION_LINE.match(line) for line in tail):
        return False
    banner_idx = None
    for idx in range(len(tail) - 1, -1, -1):
        line = tail[idx]
        match = _COMPOSER_LINE.match(line)
        if match and (body := (match.group("body") or "").strip()) and _MENU_OPTION_BODY.match(body):
            return False
        if banner_idx is None and _INTERRUPTED_BANNER.match(line):
            banner_idx = idx
    if banner_idx is None:
        return False
    # Affirmative focus check: the complete bottom widget frame (both an empty `›`
    # composer and Codex's status footer, with no other widget rows) must be drawn
    # below the banner so a partial redraw before a menu never receives Enter.
    after = tail[banner_idx + 1:]
    if not after:
        return False
    has_composer = any(_EMPTY_COMPOSER_LINE.match(line) for line in after)
    has_footer = any(_CODEX_STATUS_FOOTER.search(line) for line in after)
    only_frame_chrome = all(
        _EMPTY_COMPOSER_LINE.match(line) or _CODEX_STATUS_FOOTER.search(line)
        for line in after
    )
    return has_composer and has_footer and only_frame_chrome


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
    """Wait via PTY change events until Codex's composer is ready for input.

    A resumed Codex session can show an interrupted-turn banner that eats the
    first Enter (docs/lessons.md). Dismiss that banner once with a bare CR so
    deferred continuation recovers without operator input, while never
    auto-confirming trust, login, update, or selection menus.
    """
    dismissed_banner = False
    while (
        adapter.alive()
        and not getattr(adapter, "_stopping", False)
        and getattr(adapter, "_ready_result", None) is not False
    ):
        screen = adapter.screen_text()
        if codex_composer_ready(screen):
            return True
        if not dismissed_banner and codex_interrupted_banner(screen):
            dismissed_banner = True
            await adapter._write_all(b"\r")
        await adapter.wait_for_change()
    return False


def matches_truncated_payload(
    raw_text: str,
    expected_normalized: str,
    *,
    expected_bytes: int | None = None,
    under_tolerance: int = TRUNCATED_LENGTH_UNDER_TOLERANCE,
    over_tolerance: int = TRUNCATED_LENGTH_OVER_TOLERANCE,
) -> bool:
    """Verify a declared-truncated record against the rightmost real truncation boundary."""
    body = raw_text.lstrip()
    if body.startswith(_USER_REQUEST_OPEN):
        body = body[len(_USER_REQUEST_OPEN):]
    for match in reversed(list(_TRUNCATION_MARKER.finditer(body))):
        head_raw = body[:match.start()]
        head = " ".join(head_raw.split())
        if len(head) < MIN_TRUNCATED_PREFIX or not expected_normalized.startswith(head):
            continue
        if expected_bytes is not None:
            omitted = int(match.group(1))
            tail_raw = body[match.end():].split(_USER_REQUEST_CLOSE, 1)[0]
            reconstructed = (
                len(head_raw.strip().encode("utf-8"))
                + omitted
                + len(tail_raw.strip().encode("utf-8"))
            )
            if not (expected_bytes - under_tolerance <= reconstructed <= expected_bytes + over_tolerance):
                continue
        return True
    return False


def paste_payload_matches(
    observed: str,
    marker: str,
    digest: str,
    *,
    truncated: bool = False,
    raw_text: str = "",
    expected_bytes: int | None = None,
) -> bool:
    """Require payload evidence (never marker-only) to prove a JSONL paste receipt."""
    if marker not in observed:
        return False
    if digest in observed:
        return True
    if not truncated or not digest:
        return False
    return matches_truncated_payload(
        raw_text, f"{marker} {digest}", expected_bytes=expected_bytes,
    )
