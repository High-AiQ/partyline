"""Cut a hallucinated next turn off the end of an Antigravity reply.

In long or resumed sessions the model sometimes misses its stop token and keeps
writing the prompt format it has been reading: a ``user`` line, then a
``<USER_REQUEST>`` block and its ``<ADDITIONAL_METADATA>``. Everything from that
boundary on was invented by the model, so none of it is speech.
"""

from __future__ import annotations

import logging
import re

logger = logging.getLogger(__name__)

_MARKER = re.compile(r"\s*\[partyline-(?:paste|claim):")
# A `user` line names a turn by itself. Without one, the tag must end its line or
# be followed by something only a submission carries, so prose can start with it.
_REQUEST = re.compile(
    r"^[ \t]*(?:(user\s*\n[ \t]*)<USER_REQUEST>|<USER_REQUEST>(?="
    r"[ \t]*(?:\r?$|\[partyline-(?:paste|claim):|</USER_REQUEST>|<ADDITIONAL_METADATA>)"
    r"|[^\n]*</USER_REQUEST>[ \t]*\r?$"
    r"|(?:(?!<USER_REQUEST>)[\s\S])*?</USER_REQUEST>\s*<ADDITIONAL_METADATA>))",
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


def _open_fence(text: str, *, paired: bool = False) -> str:
    """The code fence still open at the end of `text`, or an empty string.

    With `paired`, a fence that seems to open inside another of its kind counts
    as never closed: the fences before it were paired from the wrong one.
    """
    fence = ""
    for line in text.splitlines():
        if fence and _closes(line, fence):
            fence = ""
        elif match := _FENCE.match(line):
            if fence:
                if paired and match[1].startswith(fence):
                    return fence
            elif not (match[1][0] == "`" and "`" in match[2]):
                fence = match[1]
    return fence


def _turn_end(text: str, start: int, later: list[re.Match]) -> re.Match | None:
    """The end of the turn whose request text begins at `start`.

    The request may itself quote the tags in a fence. An opening tag outside
    such a fence belongs to another turn, so this one was never closed.
    """
    first = None
    for block in _BLOCK_END.finditer(text, start):
        inner = [tag.start() for tag in later if tag.start() < block.start()]
        if any(not _open_fence(text[start:tag]) for tag in inner):
            break
        if not _open_fence(text[start:block.start()], paired=True):
            return block
        if not inner:
            first = first or block
    return first


def _leaked_in_fence(text: str, match: re.Match, later: list[re.Match], fence: str) -> bool:
    """Whether a tag inside `fence` is a leak rather than a quoted example."""
    rest = match.end()
    marked = _MARKER.match(text, rest)
    if (marked or match[1]) and (block := _turn_end(text, rest, later)):
        if marked and match[1] and block[1]:
            return True  # a whole turn: `user`, marker, request and metadata
        rest = block.end()  # fences in the invented message are not the reply's
    elif not marked and not _CLOSER.search(text, rest, later[0].start() if later else len(text)):
        return False
    return not any(_closes(line, fence) for line in text[rest:].splitlines())


def _leak_start(text: str) -> int | None:
    matches = list(_REQUEST.finditer(text))
    for index, match in enumerate(matches, 1):
        fence = _open_fence(text[: match.start()])
        if not fence or _leaked_in_fence(text, match, matches[index:], fence):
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
