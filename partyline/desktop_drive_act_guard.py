"""Stop a direct `desktop_act` batch when the screen diverges between two of its queued steps.

A frame that barely changed costs one local comparison; only a large shift asks the Decision Model
whether the remaining steps still fit the screen. Every failure lets the batch continue.
"""

import asyncio
import logging
from contextlib import suppress

import httpx

from .desktop_drive_decision_local import frame_divergence
from .desktop_drive_decisions import evaluate_step
from .desktop_drive_settings import DriveSettings

ACT_DIVERGENCE_THRESHOLD = 0.035
ACT_SETTLE_S = 0.06  # how long a step may take to repaint; a stationary screen sends no frame
MAX_STEP_CHECKS = 3  # approvals in a row before a constantly moving screen stops holding up a step
_NON_INPUT_VERBS = frozenset({"overlay", "clear", "say", "wait"})
_INSTRUCTION = ("Execute the queued UI action batch safely without acting over unexpected dialogs "
                "or wrong screens.")
logger = logging.getLogger(__name__)


class ActBatchGuard:
    """Watches one batch; use as an async context manager so a lazily opened client is closed."""

    def __init__(self, session, steps, result, *, enabled, seq, jpeg):
        self.session, self.steps, self.result = session, steps, result
        self.enabled = enabled and len(steps) > 1
        self.checked_seq, self.ref_jpeg = seq, jpeg  # the frame the caller planned the batch on
        self.settings = self.client = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        if self.client is not None:
            await self.client.aclose()

    def _applies(self, index):
        return (self.enabled and index + 1 < len(self.steps)
                and self.steps[index][0] not in _NON_INPUT_VERBS
                and self.steps[index + 1][0] != "wait_for")  # it expects the screen to change

    async def _settled_frame(self):
        session = self.session
        if session.latest is not None and session.latest[0].seq <= getattr(session, "dispatch_seq", -1):
            with suppress(TimeoutError):
                await asyncio.wait_for(session.changed.wait(), ACT_SETTLE_S)
        return session.latest

    async def _judge(self, index, jpeg):
        """The Decision Model's verdict, or None when it could not be asked."""
        session = self.session
        try:
            if self.client is None:
                self.settings = DriveSettings.load(session.db, session.device["owner_id"])
                self.client = httpx.AsyncClient(timeout=15)
            return await evaluate_step(
                self.client, self.settings, instruction=_INSTRUCTION, actions=self.result.actions[-8:],
                remaining=[{"verb": verb, "args": args} for verb, args in self.steps[index + 1:]],
                jpeg=jpeg, prev_jpeg=self.ref_jpeg, include_step_done=False, include_replan=True,
                on_usage=session.record_usage)
        except Exception as exc:
            logger.warning("desktop act divergence check failed: %s", type(exc).__name__)
            return None

    async def diverged(self, index):
        """True, with the result filled in, when the steps after `index` must not run."""
        if not self._applies(index):
            return False
        latest = await self._settled_frame()
        for _ in range(MAX_STEP_CHECKS):
            if latest is None or latest[0].seq <= self.checked_seq:
                return False
            self.checked_seq, jpeg = latest[0].seq, latest[1]
            divergence = frame_divergence(self.ref_jpeg, jpeg)
            if divergence is None or divergence < ACT_DIVERGENCE_THRESHOLD:
                return False  # the baseline stays, so slow drift still adds up
            verdict = await self._judge(index, jpeg)
            if verdict is None or not verdict.replan_checked:
                return False
            if verdict.replan:
                return self._abort()
            self.ref_jpeg = jpeg
            latest = self.session.latest  # the verdict covers one frame; the screen may have moved on
        return False

    def _abort(self):
        result = self.result
        result.ok, result.status = False, "diverged"
        result.summary = (f"Aborted after {len(result.actions)} of {len(self.steps)} actions: unexpected "
                          "screen change before next queued step; inspect returned controls.")
        return True
