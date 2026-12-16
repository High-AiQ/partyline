"""Who is working right now, told by the server rather than by the process.
A mentioned process is working from the moment it is woken, but nothing it
writes reaches the line until its turn ends. For an evening's worst
failures — a lead reassigning work mid-build, two agents writing the same
files — the room could not tell thinking from dead.
A process cannot post its own liveness: that would be forgeable (`docs/lessons.md`).
Speech never ends a turn; only the harness or process exit does.
Those receipts come in pairs: ``began`` when the CLI starts a turn, ``ended`` when it finishes.
Pairing makes them robust to a CLI that folds two digests into one turn — one pair, not two — so
the badge neither wedges on nor flickers between turns. A harness that reports them arms only on
``began``: a swallowed paste never started a turn, and arming on the write is the stuck
"working…" a silent paste produces. A harness with no such receipt still arms on the pasted wake
and never self-clears; a guess about when a turn ended is a new way to be wrong.
The turn boundary is also where the return path (`turn_return.py`) decides whether it answered.
"""
from __future__ import annotations
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from . import turn_marker
from .activity import ActivityThrottle, safe_activity_label
from .solo_line import addressed
from .presence_contracts import WorkingEvent
from .presence_queue import DeliveryQueue
from .presence_delivery import credit_at_turn_end
from .speech_echo import is_api_echo
from .turn_return import ReturnPath
from .compaction_rotation import turn_ended
from .goal_stall import GoalStallGuard
from .orchestrator_revive import on_status as reviewer_gone
WORKING = "working"
SPEAKING = "speaking"
IDLE = "idle"
RECEIPT = "receipt"
NONE = "none"
@dataclass
class Turn:
    """One attachment's open turn, on one line."""
    conv_id: str
    since: float
    turn: int
    phase: str
    open: int = 0
    owner: str | None = None
class Presence:
    """Which attachments are mid-turn, and the broadcasts that say so."""
    def __init__(self, runtime):
        self.runtime = runtime
        runtime.presence = self
        self.turns: dict[str, Turn] = {}
        self.revisions: dict[str, int] = {}
        self.counts: dict[str, int] = {}
        self.lines: dict[str, str] = {}
        self.completions: dict[str, str] = {}
        self.activity: dict[str, tuple[int, str]] = {}
        self.activity_throttle = ActivityThrottle()
        self.queue = DeliveryQueue()
        self.goal_stall = GoalStallGuard(runtime, self)
        runtime.returns = self.returns = ReturnPath(runtime, self)
    def register(self, att_id: str, completion: str) -> None:
        """Record how this attachment's harness reports the end of a turn."""
        self.completions[att_id] = completion
    def completion(self, att_id: str) -> str:
        return self.completions.get(att_id, NONE)
    def is_working(self, att_id: str) -> bool:
        return att_id in self.turns
    def phase(self, att_id: str) -> str:
        turn = self.turns.get(att_id)
        return turn.phase if turn else IDLE
    def working_ids(self, conv_id: str) -> list[str]:
        """Which attachments are mid-turn *on this line*."""
        return sorted(
            att_id for att_id, turn in self.turns.items() if turn.conv_id == conv_id
        )
    def snapshot(self, conv_id: str) -> list[dict]:
        """Every attachment's presence on this line, open turns and finished."""
        return [
            {
                "id": att_id,
                "phase": turn.phase if (turn := self.turns.get(att_id)) else IDLE,
                "completion": self.completion(att_id),
                "since": turn.since if turn else 0.0,
                "turn": self.counts.get(att_id, 0),
                "revision": self.revisions.get(att_id, 0),
                "held": self.queue.held_count(att_id),
                "activity_steps": self.activity.get(att_id, (0, ""))[0],
                "activity_label": self.activity.get(att_id, (0, ""))[1],
            }
            for att_id, line in sorted(self.lines.items())
            if line == conv_id
        ]
    async def _announce(self, conv_id: str, att_id: str, phase: str) -> None:
        revision = self.revisions.get(att_id, 0) + 1
        self.revisions[att_id] = revision
        turn_marker.note_phase(getattr(self.runtime, "db", None), att_id, phase)
        open_turn = self.turns.get(att_id)
        await self.runtime.broadcast(
            conv_id,
            WorkingEvent(
                attachment_id=att_id,
                working=phase in (WORKING, SPEAKING),
                phase=phase,
                completion=self.completion(att_id),
                since=open_turn.since if open_turn else 0.0,
                turn=self.counts.get(att_id, 0),
                revision=revision,
                held=self.queue.held_count(att_id),
                activity_steps=self.activity.get(att_id, (0, ""))[0],
                activity_label=self.activity.get(att_id, (0, ""))[1],
            ),
        )
    def _current(self, att_id: str, owner: str | None, turn: int | None) -> Turn | None:
        """The open turn a receipt may act on, if it may act at all.
        A receipt naming a turn or an owner must name *this* one, which closes
        the two ways a stale signal could clear a live badge: a hook fired by
        a previous server generation, and a completion for a superseded turn.
        """
        open_turn = self.turns.get(att_id)
        if open_turn is None:
            return None
        if turn is not None and turn != open_turn.turn:
            return None
        if owner is not None and open_turn.owner is not None and owner != open_turn.owner:
            return None
        return open_turn
    async def started(self, conv_id: str, att_id: str, owner: str | None = None) -> None:
        """A wake reached the terminal: arm the badge (the CLI has not read it
        yet). A second wake mid-turn is not a new turn."""
        if att_id in self.turns:
            return
        self.returns.cancel_check(att_id)
        self.goal_stall.activity(conv_id, att_id)
        self.activity[att_id] = (0, "")
        self.activity_throttle.forget(att_id)
        self.counts[att_id] = self.counts.get(att_id, 0) + 1
        self.lines[att_id] = conv_id
        self.turns[att_id] = Turn(
            conv_id=conv_id, since=time.time(), turn=self.counts[att_id], phase=WORKING, owner=owner
        )
        await self._announce(conv_id, att_id, WORKING)
    async def began(
        self, conv_id: str, att_id: str, owner: str | None = None, turn: int | None = None
    ) -> None:
        """The harness reports a begun turn. Arms the badge if a delivery has
        not; a began while a turn is open replaces the aborted one."""
        open_turn = self._current(att_id, owner, turn)
        if open_turn is None:
            if turn is not None or att_id in self.turns:
                return  # a receipt for a turn that is not the open one
            await self.started(conv_id, att_id, owner)
            return
        open_turn.open = 1
        open_turn.since = time.time()
        had_activity = self.activity.get(att_id, (0, "")) != (0, "")
        self.activity[att_id] = (0, "")
        self.activity_throttle.forget(att_id)
        changed = open_turn.phase != WORKING or had_activity
        open_turn.phase = WORKING
        if changed:
            await self._announce(conv_id, att_id, WORKING)

    async def ended(
        self, conv_id: str, att_id: str, owner: str | None = None, turn: int | None = None
    ) -> None:
        """Close a harness turn, refresh cwd identity, and flush queued deliveries."""
        open_turn = self._current(att_id, owner, turn)
        if open_turn is None:
            return
        open_turn.open = max(0, open_turn.open - 1)
        if open_turn.open == 0:
            await credit_at_turn_end(self.runtime, att_id, open_turn.owner)
            turn_marker.clear(getattr(self.runtime, "db", None), att_id)
            await self.finished(conv_id, att_id)
            await self.runtime.broadcast_attachment(conv_id, att_id)
            await self.returns.turn_ended(att_id)
            if await turn_ended(self.runtime, self, att_id, open_turn.owner):
                return  # being replaced: its held wakes go to the fresh instance
            await self.queue.flush(att_id, turn_ended=True)
            await self.goal_stall.check_tree(conv_id)

    async def spoke(self, conv_id: str, att_id: str) -> None:
        """The process said something. It is still working, just audible.

        The transition the badge used to get wrong. It exists so the client
        can tell thinking from mid-reply, and so a test can pin that an ack
        changes the phase and nothing else.
        """
        open_turn = self.turns.get(att_id)
        if open_turn is None or open_turn.phase == SPEAKING:
            return
        open_turn.phase = SPEAKING
        await self._announce(conv_id, att_id, SPEAKING)

    async def finished(self, conv_id: str, att_id: str) -> None:
        """The turn is over: the harness said so, or the process is gone."""
        if self.turns.pop(att_id, None) is None:
            return  # not working: say nothing rather than announce a non-event
        self.activity[att_id] = (0, "")
        self.activity_throttle.forget(att_id)
        await self._announce(conv_id, att_id, IDLE)

    def forget(self, att_id: str) -> None:
        """Drop state without broadcasting — for a line that is going away."""
        for table in (self.turns, self.lines, self.completions, self.revisions, self.counts, self.activity):
            table.pop(att_id, None)
        self.activity_throttle.forget(att_id)
        self.queue.unregister(att_id)
        self.returns.forget(att_id)

    def watch(
        self, adapter, conv_id: str, att_id: str, completion: str = NONE,
        flush_held: Callable[[list[int]], Awaitable[bool]] | None = None,
        persisted_ids: Callable[[], list[int]] | None = None,
        persist_ids: Callable[[list[int]], Awaitable[bool]] | None = None,
        confirm_ids: Callable[[list[int]], Awaitable[bool]] | None = None,
        credit_boundary: Callable[[], Awaitable[None]] | None = None,
    ):
        """Wrap deliver so a receipt fires only after the digest reaches the pty."""
        deliver = adapter.deliver
        att = getattr(adapter, "att", None) or {}
        att.setdefault("id", att_id)
        owner = att.get("runtime_owner")
        self.register(att_id, completion)
        self.queue.register_deliver(
            att_id, flush_held, getattr(adapter, "post", None), persisted_ids, persist_ids
        )
        att["repool_message_ids"] = lambda ids: self.queue.repool(
            att_id, ids, lambda: self.is_working(att_id),
            lambda: self._announce(conv_id, att_id, self.phase(att_id)),
        )
        att.update(confirm_delivery_ids=confirm_ids, credit_delivery_boundary=credit_boundary)
        att["on_activity"] = lambda label, steps=1: self.note_activity(conv_id, att_id, label, steps)
        att["on_transcript_claimed"] = lambda: self.runtime.transcript_claimed(att_id, owner)
        if getattr(adapter, "_ready_result", None) is True:
            att["on_transcript_claimed"]()

        async def delivering(messages):
            holding = self.completions.get(att_id) == RECEIPT and self.is_working(att_id)
            if holding and not addressed(getattr(self.runtime, "db", None), att, messages):
                self.queue.hold(att_id, messages)
                await self._announce(conv_id, att_id, self.phase(att_id))
                return False
            delivered = await deliver(messages)
            self.queue.release(att_id, messages)
            self.returns.note_delivered(att_id, messages)
            if self.completions.get(att_id) != RECEIPT:
                await self.started(conv_id, att_id, owner)
            return delivered is not False

        adapter.deliver = delivering
        return adapter

    async def note_activity(self, conv_id: str, att_id: str, label: str, steps: int = 1) -> None:
        """Record one structured transcript action and announce it when useful."""
        if not self.is_working(att_id) or steps <= 0:
            return
        clean = safe_activity_label(label)
        if not clean:
            return
        count = self.activity.get(att_id, (0, ""))[0] + steps
        self.activity[att_id] = (count, clean)
        if self.activity_throttle.should_broadcast(att_id, clean):
            await self._announce(conv_id, att_id, self.phase(att_id))

    def posting(self, conv_id: str, att_id: str, post: Callable[..., Awaitable[None]]):
        """Wrap the runtime's post callback so speech is *reported*, not obeyed."""
        async def posted(sender: str, sender_type: str, body: str):
            db = getattr(self.runtime, "db", None)
            if sender_type == "agent" and db is not None and is_api_echo(db, att_id, conv_id, body):
                return  # already posted through the API; the tail's twin is not a second event
            await post(sender, sender_type, body)
            reset_activity = (
                sender_type == "agent" and body.strip()
                and self.activity.get(att_id, (0, "")) != (0, "")
            )
            if reset_activity:
                self.activity[att_id] = (0, "")
                self.activity_throttle.forget(att_id)
            if sender_type == "agent":
                self.returns.note_spoke(att_id, body)
                phase_before = self.phase(att_id)
                await self.spoke(conv_id, att_id)
                if reset_activity and self.is_working(att_id) and phase_before == SPEAKING:
                    await self._announce(conv_id, att_id, SPEAKING)

        return posted

    def statusing(
        self, conv_id: str, att_id: str, on_status: Callable[[str], Awaitable[None]], name: str = "",
    ):
        """Wrap the status callback so a stopped process stops looking busy."""

        async def status(value: str):
            await on_status(value)
            if value in ("exited", "detached"):
                await self.finished(conv_id, att_id)
                await self.queue.discard_on_exit(att_id, name, value)
                reviewer_gone(self.runtime, att_id, value)

        return status
