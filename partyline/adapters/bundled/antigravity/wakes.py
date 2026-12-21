"""Settlement of pasted wakes against evidence the CLI provides.

A pasted wake is an instruction, and partyline must not credit it as
delivered until the harness shows it acted — or retry when the harness
shows it did not. Two channels give evidence, of unequal strength:

- The pinned log's ``HandleUserInput`` line proves bytes entered the input
  loop. It is our own paste echoed back, so for a wake pasted *mid-turn*
  it proves nothing about ingestion: antigravity accepts mid-turn
  submissions and silently drops them (2026-08-24: two @gemini-flash
  mentions vanished this way). An echo may only settle a wake that was
  pasted while the CLI was idle.
- A transcript ``USER_INPUT`` record containing the digest proves a turn
  began from it. This is the only channel that may settle a wake pasted
  mid-turn.

A turn end is the last court: a wake still outstanding then never began a
turn. After a short grace — a queued submission may land its record just
after the boundary — it repools for redelivery while the CLI is idle.
Resending into a busy TUI is the bit bucket the wake was just lost in, so
no path here ever writes to a mid-turn process.
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass
from datetime import datetime

from partyline.adapters.bundled.antigravity import logparse
from partyline.adapters.delivery_proof import matches_truncated_payload

# Antigravity records at most about 4 KB of submitted input. Past that it keeps
# a verbatim head, replaces the middle with this marker, re-appends a
# well-formed closing envelope — so the record reads as intact — and declares
# the loss in ``truncated_fields``. Whole-digest containment therefore cannot
# settle any wake over that size, however cleanly it was delivered.
TRUNCATION_MARKER = re.compile(r"<truncated \d+ bytes>")
USER_REQUEST_OPEN = "<USER_REQUEST>"

# How much verbatim head a truncated record must keep before it is allowed to
# settle anything. A prefix short enough to be shared by two different digests
# is not evidence about either; this is far longer than any wake preamble.
MIN_TRUNCATED_PREFIX = 512

# Between a turn ending and a queued submission landing its transcript
# record there is a race; repooling inside it would double-deliver.
REPOOL_GRACE = 10.0

MAX_RESENDS = 2


@dataclass(eq=False)
class Wake:
    digest: str
    message_ids: tuple[int, ...]
    mid_turn: bool
    attempts: list[tuple[str, float]]

    def payload(self, marker: str) -> str:
        return f"{marker}\n\n{self.digest}"

    @property
    def paste(self) -> str:
        return self.payload(self.attempts[-1][0])

    @property
    def pasted_at(self) -> float:
        return self.attempts[-1][1]


def _timestamp(created_at) -> float | None:
    """When the record was written, or None if it carries no usable stamp."""
    if not created_at:
        return None
    try:
        return datetime.fromisoformat(str(created_at).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


class WakeSettlement:
    """Mixin for PartylineAdapter: how pasted wakes are proven or retried."""

    def _with_claim(self, text: str) -> str:
        """Place the activation claim at the head so 4 KB transcript truncation cannot strip it."""
        if not self.pastes_claim() or self._claim_proven or not text.strip():
            return text
        return f"{self._claim_token}\n\n{text}"

    def _contains(self, content: str, probe: str) -> bool:
        """Whitespace-normalized containment: the TUI may reflow a long paste,
        so a digest matches the submitted input up to whitespace runs."""
        return bool(probe) and " ".join(probe.split()) in " ".join(content.split())

    def _truncated_head(self, content: str) -> str:
        """The part of a declared-truncated record that is still verbatim.

        No marker means no known boundary, so nothing is returned rather than
        the whole body: a declaration we cannot locate the cut in is a record
        we cannot trust any part of.
        """
        body = content.lstrip()
        if body.startswith(USER_REQUEST_OPEN):
            body = body[len(USER_REQUEST_OPEN):]
        match = TRUNCATION_MARKER.search(body)
        return "" if match is None else body[: match.start()]

    def _evidences(self, content: str, digest: str, *, truncated: bool = False) -> bool:
        """Does this record prove the CLI was given `digest`?

        Untruncated records keep the old rule exactly: the whole digest must
        be there. For a record the CLI has *declared* truncated, the surviving
        head is still verbatim, so it is matched as an exact prefix of the
        digest — the part that exists is compared in full, and the part the
        vendor removed is not silently forgiven. A head too short to identify
        one digest from another proves nothing and settles nothing.

        This is not a relaxation of matching. It is refusing to demand
        evidence the recorder is documented not to keep.
        """
        if self._contains(content, digest):
            return True
        if not truncated or not digest.strip():
            return False
        expected_bytes = len(digest.encode("utf-8"))
        return matches_truncated_payload(
            content,
            " ".join(digest.split()),
            expected_bytes=expected_bytes,
            under_tolerance=max(1024, expected_bytes // 8),
        )

    async def _settle_user_input_record(self, record: dict, content: str) -> None:
        """Judge one transcript USER_INPUT record, truncation included."""
        truncated = "content" in (record.get("truncated_fields") or ())
        await self._note_user_input(
            content, record.get("created_at"), truncated=truncated
        )
        prompt = getattr(self, "_startup_prompt", "")
        if prompt and self._evidences(content, prompt, truncated=truncated):
            self.mark_startup_delivery_received()

    async def _deliver_with_wake_receipt(self, messages: list[dict], digest: str, marker: str):
        """Register before the pty write so a fast transcript can settle it."""
        wake = None
        if digest.strip() and self.alive():
            ids = tuple(message["id"] for message in messages if isinstance(message.get("id"), int))
            wake = Wake(digest, ids, self._turn_open, [(marker, time.time())])
            self._outstanding.append(wake)
        try:
            return await super().deliver(messages, text=digest)
        except BaseException:
            if wake is not None:
                self._outstanding = [item for item in self._outstanding if item is not wake]
            self._pending_paste_marker = None
            raise

    async def _note_user_input(
        self, content: str, created_at, *, transcript: bool = True, truncated: bool = False
    ):
        """Settle outstanding wakes against one submitted-input record.

        A record may only judge wakes pasted before it was written: a
        mention delivered mid-turn pastes a wake that an already-written
        record cannot contain, and judging it anyway would call a healthy
        paste skipped. Contained wakes are verified — unless the record is
        a log echo of a mid-turn paste, which is not evidence of anything.
        An uncontained wake pasted while idle is re-sent up to
        ``MAX_RESENDS`` times; a wake touched by a busy CLI holds for the
        turn-end settlement instead of being re-fed to the bit bucket.
        """
        created = _timestamp(created_at)
        for wake in self._outstanding.copy():
            if wake not in self._outstanding:
                continue
            if any(
                (created is None or pasted_at < created)
                and self._evidences(content, wake.payload(marker), truncated=truncated)
                for marker, pasted_at in wake.attempts
            ):
                if transcript or not wake.mid_turn:
                    self._outstanding.remove(wake)
                    self._notices = 0
                continue
            if wake.mid_turn or self._turn_open or (created is not None and wake.pasted_at >= created):
                continue
            if len(wake.attempts) <= MAX_RESENDS:
                await self._resend(wake)
            else:
                self._outstanding.remove(wake)
                await self._repool(list(wake.message_ids))
                if self._notices < self.MAX_NOTICES:
                    self._notices += 1
                    await self.post(
                        "system", "system",
                        f"{self.att['name']}: the CLI submitted other input after "
                        "this wake was pasted — wake queued for next turn-end",
                    )

    async def _resend(self, wake: Wake) -> None:
        original_marker = wake.attempts[0][0]
        marker = self._new_paste_marker()
        attempt = (marker, time.time())
        wake.attempts.append(attempt)
        try:
            with self._jsonl_paste_retry(original_marker, marker):
                await self.send_keys(wake.paste)
        except BaseException:
            wake.attempts.remove(attempt)
            raise

    async def _note_log_line(self, line: str) -> None:
        """Settle outstanding wakes against a logged submission.

        The pinned log's HandleUserInput line is written at submit time, so
        it judges minutes before the transcript can — but only for wakes
        pasted while idle. A line without a parseable timestamp cannot
        judge — degraded evidence is not a verdict.
        """
        if parsed := logparse.submission(line):
            await self._note_user_input(*parsed, transcript=False)

    async def _settle_turn_end(self) -> None:
        """Repool wakes a finished turn proves were never ingested."""
        if not self._outstanding or not self.alive():
            return
        doomed = set(self._outstanding)
        await asyncio.sleep(REPOOL_GRACE)
        survivors = [wake for wake in self._outstanding if wake in doomed]
        self._outstanding = [wake for wake in self._outstanding if wake not in doomed]
        if not survivors:
            return
        ids = [message_id for wake in survivors for message_id in wake.message_ids]
        await self._repool(ids)
        if self._notices < self.MAX_NOTICES:
            self._notices += 1
            await self.post(
                "system", "system",
                f"{self.att['name']}: a wake accepted mid-turn never began a "
                "turn — re-delivering while the CLI is idle",
            )

    async def _repool(self, message_ids: list[int]) -> None:
        repool = self.att.get("repool_message_ids")
        if repool is not None and message_ids:
            await repool(message_ids)
