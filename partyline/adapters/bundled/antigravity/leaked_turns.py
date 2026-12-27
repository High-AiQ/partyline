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

_REQUEST = re.compile(
    r"^[ \t]*(?:user\s*\n[ \t]*)?<USER_REQUEST>"
    r"(?=[ \t]*(?:\r?$|\[partyline-(?:paste|claim):))",
    re.MULTILINE,
)
# What a real submission carries and a passing mention of the tag does not.
_SIGNATURE = re.compile(r"\s*\[partyline-(?:paste|claim):|[\s\S]*?(?:</USER_REQUEST>|<ADDITIONAL_METADATA>)")
_BLOCK_END = re.compile(r"</USER_REQUEST>(?:\s*<ADDITIONAL_METADATA>[\s\S]*?</ADDITIONAL_METADATA>)?")
_TRAILING_METADATA = re.compile(
    r"<ADDITIONAL_METADATA>(?:(?!<ADDITIONAL_METADATA>)[\s\S])*?</ADDITIONAL_METADATA>\s*\Z"
)
_FENCE = re.compile(r"^ {0,3}(?:[-*+>] |\d+[.)] )*[ \t]*(`{3,}|~{3,})(.*)$")


def _fence_after(text: str, fence: str = "") -> str:
    """The code fence still open at the end of `text`, or an empty string."""
    for line in text.splitlines():
        if not (match := _FENCE.match(line)):
            continue
        mark, info = match.groups()
        if not fence:
            fence = "" if mark[0] == "`" and "`" in info else mark
        elif mark.startswith(fence) and not info.strip():
            fence = ""
    return fence


def _leak_start(text: str) -> int | None:
    for match in _REQUEST.finditer(text):
        fence = _fence_after(text[: match.start()])
        if not fence:
            return match.start()
        # A quoted example is closed after its block; a leak that followed an
        # unclosed fence runs to the end of the reply.
        block = _BLOCK_END.search(text, match.end())
        rest = text[block.end() if block else match.end():]
        if _SIGNATURE.match(text, match.end()) and _fence_after(rest, fence):
            return match.start()
    if match := _TRAILING_METADATA.search(text):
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
