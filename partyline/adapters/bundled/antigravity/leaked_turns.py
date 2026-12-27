"""Cut a hallucinated next turn off the end of an Antigravity reply.

In long or resumed sessions the model sometimes misses its stop token and keeps
writing the prompt format it has been reading: a ``user`` line, then a
``<USER_REQUEST>`` block and its ``<ADDITIONAL_METADATA>``. Everything from that
boundary on was invented by the model, so none of it is speech.
"""

from __future__ import annotations

import logging
import re
from itertools import zip_longest

logger = logging.getLogger(__name__)

_MARKER = re.compile(r"\s*\[partyline-(?:paste|claim):")
_REQUEST = re.compile(
    r"^[ \t]*(user\s*\n[ \t]*)?<USER_REQUEST>"
    r"(?=[ \t]*(?:\r?$|\[partyline-(?:paste|claim):|</USER_REQUEST>|<ADDITIONAL_METADATA>))",
    re.MULTILINE,
)
_CLOSER = re.compile(r"</USER_REQUEST>|<ADDITIONAL_METADATA>")
_BLOCK_END = re.compile(
    r"^[ \t]*</USER_REQUEST>[ \t]*(?:\r?$|(?=<ADDITIONAL_METADATA>))"
    r"(\s*<ADDITIONAL_METADATA>(?:[\s\S]*?</ADDITIONAL_METADATA>)?)?",
    re.MULTILINE,
)
_TRAILING_METADATA = re.compile(
    r"<ADDITIONAL_METADATA>(?:(?!<ADDITIONAL_METADATA>)[\s\S])*?</ADDITIONAL_METADATA>\s*\Z"
)
_FENCE = re.compile(r"^ {0,3}(?:[-*+>] |\d+[.)] )*[ \t]*(`{3,}|~{3,})(.*)$")


def _closes(line: str, fence: str) -> bool:
    match = _FENCE.match(line)
    return bool(match and match[1].startswith(fence) and not match[2].strip())


def _open_fence(text: str) -> str:
    """The code fence still open at the end of `text`, or an empty string."""
    fence = ""
    for line in text.splitlines():
        if fence:
            fence = "" if _closes(line, fence) else fence
        elif (match := _FENCE.match(line)) and not (match[1][0] == "`" and "`" in match[2]):
            fence = match[1]
    return fence


def _leaked_in_fence(text: str, match: re.Match, limit: int, fence: str) -> bool:
    """Whether a tag inside `fence` is a leak rather than a quoted example.

    Only text before `limit`, the next opening tag, can vouch for this one.
    """
    rest = match.end()
    if _MARKER.match(text, rest, limit):
        if block := _BLOCK_END.search(text, rest, limit):
            if match[1] and block[1]:
                return True  # a whole turn: `user`, marker, request and metadata
            rest = block.end()  # fences in the invented message are not the reply's
    elif not _CLOSER.search(text, rest, limit):
        return False
    return not any(_closes(line, fence) for line in text[rest:].splitlines())


def _leak_start(text: str) -> int | None:
    matches = list(_REQUEST.finditer(text))
    for match, following in zip_longest(matches, matches[1:]):
        limit = following.start() if following else len(text)
        fence = _open_fence(text[: match.start()])
        if not fence or _leaked_in_fence(text, match, limit, fence):
            return match.start()
    match = _TRAILING_METADATA.search(text)
    if match and not _open_fence(text[: match.start()]):
        return match.start()
    return None


def strip_leaked_turn(text: str, name: str) -> str:
    """`text` without a leaked turn; a clean reply comes back unchanged."""
    start = _leak_start(text)
    if start is None:
        return text
    logger.warning(
        "%s: cut %d characters of a leaked Antigravity turn from a reply",
        name, len(text) - start,
    )
    return text[:start].rstrip()
