"""Reported SHAs must exist on the task's branches before they are believed.

A worker's blocked findings once claimed commit ``568b2db`` that never
existed — the files were only staged — and the report reached the captain
unchallenged. Every hex token a worker quotes in ``request_review``,
``blocked``, ``review_verdict`` or a stall escalation is checked with
``git cat-file -e`` in the task's worktrees, and a token that is no commit
is flagged, visibly, in the report the captain reads. Tokens that name
another kind of hash — a model revision, a file digest, an id partyline
minted for one of its own requests or hand-overs — are not commit claims
and are passed over. The report is never rejected: an ambiguous token
(a colour code, a hash) may still name real work, and the captain decides.
"""

from __future__ import annotations

import re

from . import reports
from .git_fence import mirror_store
from .hierarchy import lead_attachment
from .line_worktree import rev
from .mention_relay import live_manager, post_private
from .task_workspaces import workspaces

# 7-40 hex characters, not letter-prefixed: git hashes are bare hex, and a
# style token like B007 must not be read as a claimed commit. A token made only
# of decimal digits ("1000000", a byte limit or a count) is not a commit claim
# either: suspected() skips it. The cost is a missed warning for an all-digit
# short SHA, which is rare; a real full SHA is still checked.
TOKEN = re.compile(r"(?<![0-9A-Za-z])[0-9a-f]{7,40}(?![0-9A-Za-z])")
# A full UUID (8-4-4-4-12 hex, either case) is an id — a media item, a line —
# never a commit; a hyphen is not alphanumeric, so TOKEN would otherwise match
# each of its hex groups on its own.
UUID = re.compile(r"(?<![0-9A-Za-z])[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}(?![0-9A-Za-z])")
# Words that name another kind of hash or version when they come just before a
# token: a model revision, a weights checksum, a file digest — and the ids
# partyline mints for its own requests and hand-overs, which are bare hex too,
# and a test or CI run id ("run 02a21d74") quoted in a finding.
OTHER_KIND = re.compile(
    r"\b(?:revision|rev|HF|hugging face|weights|model|checkpoint|sha256|md5|"
    r"checksum|digest|hash of a file|blob|etag|tag|request|handover|run id|run)\b",
    re.IGNORECASE)
SENTENCE_END = re.compile(r"[.!?;\n]")
WINDOW = 30  # characters before a token that may name its kind


def _named_other(text: str, start: int) -> bool:
    """Whether the words just before the token, in its sentence, name another hash."""
    before = text[max(0, start - WINDOW):start]
    return OTHER_KIND.search(SENTENCE_END.split(before)[-1]) is not None


def _in_url_or_path(text: str, start: int, end: int) -> bool:
    """Whether the whitespace-delimited word around the token has a slash in it."""
    word = re.search(r"\S*$", text[:start]).group() + re.match(r"\S*", text[end:]).group()
    return "/" in word


def suspected(text: str) -> list[str]:
    """Bare hex tokens that may be a commit hash, in order, unique.

    A token is skipped when another kind of hash is named just before it —
    including a request or hand-over id — when it sits inside a URL or path,
    when it is made only of decimal digits (see TOKEN), or when it lies inside
    a full UUID. A hyphenated hex word that is not UUID-shaped is still checked.
    """
    text = text or ""
    uuids = [match.span() for match in UUID.finditer(text)]
    found = []
    for match in TOKEN.finditer(text):
        token = match.group()
        if any(start <= match.start() and match.end() <= end for start, end in uuids):
            continue
        if token.isdecimal() or token in found or _named_other(text, match.start()):
            continue
        if _in_url_or_path(text, match.start(), match.end()):
            continue
        found.append(token)
    return found


def places(db, conv_id: str) -> list[str]:
    """The task's worktrees and the clones they are cut from, both objects."""
    spaces = workspaces(db, conv_id)
    return list(dict.fromkeys([item["path"] for item in spaces]
                              + [item["repository"] for item in spaces]))


def stores(db, conv_id: str) -> list[str]:
    """The line's fence mirror of each task repository's Git directory, where one exists."""
    repos = dict.fromkeys(item["repository"] for item in workspaces(db, conv_id))
    return [mirror for repo in repos if (mirror := mirror_store(repo, conv_id))]


def _commit(name: str, found: list[str], mirrors: list[str]) -> bool:
    # `cat-file -t` prints the type on success; `-e` prints nothing, which rev() reads as failure.
    return (any(rev(where, "cat-file", "-t", name) == "commit" for where in found)
            or any(rev(mirror, f"--git-dir={mirror}", "cat-file", "-t", name) == "commit"
                   for mirror in mirrors))


def _minted(db) -> set[str]:
    """Hex ids partyline minted for its own requests and hand-overs.

    A worker's findings may quote one beside a commit; none of them can name
    one. Only rows still on record are caught here — a decided request's row
    is deleted — so OTHER_KIND covers the phrasing once the row is gone.
    """
    ids = set()
    for query in ("SELECT id FROM memory_limit_requests",
                  "SELECT id FROM conversation_write_grant_requests",
                  "SELECT id FROM captain_handovers",
                  "SELECT request_id FROM operator_restart_approvals"):
        ids.update(row[0] for row in db._exec(query))
    return ids


def quoted(db, conv_id: str, *texts: str) -> list[str]:
    """The commits actually missing from the task's worktrees, clones and mirrors."""
    names = suspected(" ".join(text for text in texts if text))
    known = _minted(db) if names else set()
    found = places(db, conv_id)
    mirrors = stores(db, conv_id)
    return [name for name in names
            if name not in known and found and not _commit(name, found, mirrors)]


def flagged(db, row) -> list[str]:
    """Missing SHAs to print with a terminal report: the hand-off's, then the round's."""
    if row.get("mode") == "express":
        return []  # an express task names no commits, so there is nothing to verify
    texts = [row.get("what"), row.get("findings"), row.get("previous_findings")]
    return quoted(db, row["conv_id"], *(text for text in texts if text))


ELLIPSIS = ' …'
TRUNCATED = ' …[truncated; full text via tasks]'
CUT = ' …[cut]… '
UNVERIFIED = '⚠ unverified SHAs (not a commit in this task\'s worktrees or their clones): '
# The warning line a report adds for SHAs no worktree holds. The server writes it, on one
# line, so a wake can lift it out of a report whole, wherever worker text put the rest.
WARNING = re.compile(re.escape(UNVERIFIED) + r'[^\n]+')


def clip(text: str, budget: int, mark: str = ELLIPSIS) -> str:
    """The longest prefix of *text* within *budget*, cut at a word boundary.

    A cut is never silent — the visible *mark* says so — and never lands
    inside a word: the whole word the cut opened is given up, which is what
    kept a report from ending like ``…before shippin``.
    """
    text = text or ''
    if len(text) <= budget:
        return text
    if budget <= len(mark):
        return mark[:max(0, budget)]
    cut = text[:budget - len(mark)]
    if re.search(r'\S$', cut) and re.match(r'\S', text[len(cut)]):
        cut = re.sub(r'\S*$', '', cut)
    return cut.rstrip() + mark


def sides(text: str, budget: int) -> str:
    """The start and the end of *text* within *budget*, the gap between them marked.

    A report keeps different things at its two ends — what was done opens it, a
    reviewer's findings or a released lease closes it — so a wake that showed
    only the longest prefix lost the end every time. Half the room goes to each
    end, neither opens or closes inside a word, and the visible *CUT* says what
    went.
    """
    text = text or ''
    if len(text) <= budget:
        return text
    if budget < len(CUT) + 16:
        return clip(text, budget)
    tail = text[len(text) - (budget - len(CUT)) // 2:]
    if re.match(r'\S', tail) and re.search(r'\S$', text[:-len(tail)]):
        tail = re.sub(r'^\S*', '', tail).lstrip()
    if not tail:
        half = (budget - len(CUT)) // 2
        head = clip(text, budget - len(CUT) - half, '').rstrip()
        return (head or text[:half]) + CUT + text[-half:]
    head = clip(text, budget - len(CUT) - len(tail), '').rstrip()
    return (head + CUT + tail) if head else (CUT.lstrip() + tail)


def status(row) -> str:
    """The word a report uses for the task's state: ``stalled`` once that was reported."""
    return "stalled" if row["stall_stage"] == 3 else row["status"]


def lead(row) -> list[str]:
    """The fields that open a task report, in the order ``report_text`` writes them.

    The wake the root captain is read shows these same fields, so it repeats the
    stored report's own head instead of deriving a state from report text.
    """
    state, mode = status(row), row.get('mode')
    if row['status'] == 'blocked':
        return [f"{mode + ' ' if mode in ('express', 'suite') else ''}{state}"]
    commits = [f"{item['repository']} {item['sha']}" for item in row["repositories"]]
    if mode == 'express':
        return [f"express {state}"]
    if mode == 'suite':
        return [f"suite {state}", f"SHA {row['sha']}", *commits]
    held = (f"review held: captain changes after {row['review_hold_sha'][:7]}"
            if row.get('review_hold_sha') else None)
    sha = f"SHA {row['sha']}" + (f" {'; '.join(commits)}" if len(commits) > 1 else '')
    return [state, *([held] if held else []), f"round {row['round']}", sha,
            f"review {row['review_worktree']}"]


def report_text(db, row) -> str:
    """The captain's report body, within reports.MAX_BODY without a blind cut.

    The header and any unverified-SHA warning are kept whole, and the warning
    sits before the findings so it is never the part lost. ``what`` and then
    ``location`` are shortened first, visibly, to make room; findings that
    still cannot fit are cut at a word boundary behind an explicit marker.
    If the fixed parts alone overflow the cap — many repositories in the
    header, many unverified SHAs in the warning — the whole body is clipped
    behind that marker rather than stored over the cap and refused.
    """
    opening = f"Task {row['conv_id']}: " + "; ".join(lead(row))
    if row['status'] == 'blocked':
        text = f"{opening}; Reason: {row['findings']}"
        missing = flagged(db, row)
        if missing:
            text += '\n' + UNVERIFIED + ', '.join(missing)
        return clip(text, reports.MAX_BODY, TRUNCATED)
    if row.get("mode") == "express":
        return clip(f"{opening}; {row['what'] or ''} — "
                    f"{row['location'] or ''}\n{row['findings'] or ''}".rstrip(),
                    reports.MAX_BODY, TRUNCATED)
    if row.get("mode") == "suite":
        return clip(f"{opening}; "
                    f"{row['findings']}\n{row['what']} — {row['location']}", reports.MAX_BODY, TRUNCATED)
    head = opening + "; "
    missing = flagged(db, row)
    warning = (UNVERIFIED + ', '.join(missing)) if missing else ''
    what, location, findings = row['what'] or '', row['location'] or '', row['findings'] or ''
    # Everything except the three flexible fields: the head, the ' — ', and
    # the newlines that separate the parts, one of them only when warned.
    room = reports.MAX_BODY - len(head) - len(warning) - 4 - (1 if warning else 0)
    if len(what) + len(location) + len(findings) > room:
        # The findings matter most: give up `what` first, then `location`.
        what = clip(what, room - len(location) - len(findings))
        location = clip(location, room - len(what) - len(findings))
        findings = clip(findings, room - len(what) - len(location), TRUNCATED)
    parts = [f"{head}{what} — {location}"]
    if warning:
        parts.append(warning)
    repins = db._exec('SELECT old,new FROM task_review_repins WHERE conv_id=? ORDER BY rowid',
                      (row['conv_id'],)).fetchall()
    parts.extend(f"Review re-pinned from {item['old']} to {item['new']}" for item in repins)
    parts.append(findings)
    result = '\n'.join(parts)
    if len(result) > reports.MAX_BODY:
        # The fixed parts alone overflowed and the flexible fields are spent:
        # the whole body still gives way, visibly, rather than being refused.
        return clip(result, reports.MAX_BODY, TRUNCATED)
    return result


async def flag(runtime, row, text) -> None:
    """One message to the root captain naming SHAs that do not exist.

    Raised after the structured attempt has been recorded, so the call itself
    succeeds: the flag is a finding for the captain, never a rejection.
    """
    missing = [] if row.get("mode") == "express" else quoted(runtime.db, row["conv_id"], text)
    if not missing:
        return
    captain = lead_attachment(runtime.db, row["root_id"])
    if captain and live_manager(runtime, row["root_id"]) is None:
        return  # no process could be woken; the report still carries the flag
    await post_private(
        runtime, row["root_id"], "system", "system",
        f"⚠ task {row['conv_id']} reported SHAs that are not commits in its worktrees: "
        + ", ".join(missing),
        audience=captain["id"] if captain else None,
        source=(row["implementer_id"], row["conv_id"]))
