"""Parse process mentions from chat message text.

``@name`` is an ordinary mention. ``@!name`` is the same mention carrying a
request to interrupt whatever that process is doing first — a deliberate
"stop and read this", never the routine path. Both forms name the same
handle, so a message is delivered either way; the bang only adds the
interrupt, and only when a human wrote it.
"""

import re
import unicodedata

from .cron_scope import mentionable_above, mentionable_below
from .hierarchy import tree_live_name_conflict

MENTION_RE = re.compile(r"(?<![A-Za-z0-9_])@(!?)([A-Za-z0-9][A-Za-z0-9_.-]*)")
# A dot then a letters-only label at the end: ``example.com``, ``docs.dev``.
_DOMAIN_TAIL_RE = re.compile(r"\.[A-Za-z]{2,}$")


def domain_shaped(name: str) -> bool:
    """Whether a token after ``@`` reads as an email or web domain, not a handle.

    Only a name no member or handle on the line answers to may be dropped as
    prose; callers check the line first, so a real dotted handle still rings.
    """
    return bool(_DOMAIN_TAIL_RE.search(name.rstrip(".-_").lower()))


def _normalized(body: str) -> str:
    """Body with Unicode formatting characters after ``@`` removed.

    Copied mentions can carry a zero-width joiner between the sigil and the
    name; a reader sees ``@name`` and the router must too. The bang is part
    of the sigil, so the same skip has to survive it.
    """
    text: list[str] = []
    after_sigil = False
    for char in body:
        if after_sigil and unicodedata.category(char) == "Cf":
            continue
        text.append(char)
        after_sigil = char in "@!" if (after_sigil or char == "@") else False
    return "".join(text)


def _found(body: str) -> list[tuple[str, str]]:
    return MENTION_RE.findall(_normalized(body))


def _handles(name: str) -> set[str]:
    # Trailing punctuation belongs to the sentence, not the handle: "@sol."
    # names sol. Both spellings are offered so either can match.
    return {name.lower(), name.rstrip(".-_").lower()} - {""}


def mentioned_names(body: str) -> set[str]:
    """Every handle this message addresses, with or without the bang."""
    names: set[str] = set()
    for _, name in _found(body):
        names |= _handles(name)
    return names


# A fenced block, or an inline span on one line.
_CODE_RE = re.compile(r"```.*?(?:```|\Z)|`[^`\n]*`", re.S)


def quoted_names(body: str) -> set[str]:
    """Handles that appear only inside code: ``@dataclass``, or a handle quoted in backticks.

    Delivery ignores this — a real handle in backticks still rings — but a
    name nobody wears that was only ever written as code is not a failed
    hand-off, and reporting it wakes the speaker over its own prose.
    """
    return mentioned_names(body) - mentioned_names(_CODE_RE.sub(" ", body))


def known_mention_names(db, conv_id: str, names: set[str]) -> set[str]:
    """Names that have a person or process meaning from this line.

    Local attachment rows count in every status so an absent colleague is
    still addressed. Related processes count only when a human could relay to
    them: any live process below this line, or a live captain above it.
    """
    wanted = {name.lower() for name in names}
    if not wanted:
        return set()
    known = {
        att["name"].lower()
        for att in db.list_attachments(conv_id)
    }
    known.update(
        str(row["handle"]).lower()
        for row in db._exec("SELECT handle FROM users").fetchall()
    )
    known.add("all")

    below = mentionable_below(db, conv_id)
    above = mentionable_above(db, conv_id)
    for name in wanted - known:
        target = tree_live_name_conflict(db, conv_id, name)
        if target is None:
            continue
        target_line = target["conv_id"]
        if target_line in below or (target_line in above and target.get("is_lead")):
            known.add(name)
    return wanted & known


def interrupt_names(body: str) -> set[str]:
    """Handles addressed as ``@!name`` — an explicit interrupt-and-send.

    ``@all`` is deliberately not interruptible in this form: ``@!all`` names
    the reserved handle like any other and rings the room, but stopping every
    process at once is a blast radius nobody asked for, so the bang is
    dropped there rather than multiplied.
    """
    names: set[str] = set()
    for bang, name in _found(body):
        if bang:
            names |= _handles(name)
    names.discard("all")
    return names


# What may sit between the mentions of a leading run: "@a, @b and @c:".
_RUN_SEPARATOR = re.compile(r"^(?:[\s,;:&—–-]|and\b)+")


def addressees(body: str) -> set[str]:
    """The handles a message is *for*, as distinct from those it talks about.

    ``@lead please have @worker build it`` is for lead; worker is a reference.
    The rule: mentions in the leading run — before the first word that is
    not a mention or a separator — are the addressees. A message with no
    leading run (``Done. @lead please review``) addresses every mention, so
    a hand-off at the end of a sentence still counts.
    """
    text = _normalized(body).lstrip()
    found: set[str] = set()
    while True:
        match = MENTION_RE.match(text)
        if match is None:
            break
        found |= _handles(match.group(2))
        text = _RUN_SEPARATOR.sub("", text[match.end():])
    return found or mentioned_names(body)


# ``handle:`` or ``handle,`` at the start of a line — how a weak model addresses
# a colleague when it forgets the sigil. Only meaningful once matched against
# the live handles on a line, so callers filter; "Status: green" names nobody.
_LINE_ADDRESS_RE = re.compile(r"(?m)^[ \t]*@?([A-Za-z0-9][A-Za-z0-9_.-]*)[ \t]*[:,](?=\s)")


def line_addressed(body: str) -> set[str]:
    """Handles written as ``name:`` at the start of a line, lower-cased."""
    names: set[str] = set()
    for name in _LINE_ADDRESS_RE.findall(_normalized(body)):
        names |= _handles(name)
    return names


def addresses(name: str, messages: list[dict]) -> bool:
    """Whether any message in the batch @mentions this handle or @all."""
    handle = name.lower()
    for message in messages:
        names = mentioned_names(str(message.get("body") or ""))
        if "all" in names or handle in names:
            return True
    return False
