"""Sequential process reattachment after a deliberate dogfood restart."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from .contracts import (
    ReattachCommand, ReattachDecisionEvent, ReattachOfferEvent,
    RestartPlanRequest, RestartPlanResponse,
)
from .db import RestartPlan
from .reattach_queue import clear_reattaching
from .reattach_sequence import (
    ReattachResult, ReattachRuntime, ResumeAttachment,
    ResumedAttachment as ResumedAttachment, run_sequence,
)
from .restart_capabilities import adapter_can_restart
from .restart_lease import narrow_restart_plan, run_automatic_restart_plan
from .restart_response import restart_plan_response
from .restart_scope import planned_conversation_ids, select_attachment_ids

READY_TIMEOUT_SECONDS = 90.0
MAX_AUTOMATIC_ATTEMPTS = 2


class ContinuationDeliveryPending(RuntimeError):
    """Automatic recovery stayed live but did not confirm every continuation."""


@dataclass(frozen=True)
class RestartPlanError(Exception):
    status_code: int
    detail: str


def create_restart_plan(
    runtime: ReattachRuntime,
    adapter_metadata: Mapping[str, Mapping[str, object]],
    body: RestartPlanRequest,
) -> RestartPlanResponse:
    conversation = runtime.db.get_conversation(body.conversation_id)
    if conversation is None or conversation["archived_at"]:
        raise RestartPlanError(404, "the requesting line is not available")
    if body.scope == "all" and body.mode != "automatic":
        raise RestartPlanError(
            409, "a manual offer is shown to one tab; plan every line automatically"
        )
    attachment_ids = select_attachment_ids(
        runtime.db,
        runtime.live,
        lambda adapter: adapter_can_restart(adapter_metadata.get(adapter, {})),
        planned_conversation_ids(runtime.db, body.conversation_id, body.scope),
    )
    if not attachment_ids:
        raise RestartPlanError(409, "there are no resumable live processes to plan")
    plan = runtime.db.save_restart_plan(
        body.conversation_id,
        attachment_ids,
        body.debrief.strip(),
        body.mode,
    )
    return restart_plan_response(runtime.db, plan)


class ReattachCoordinator:
    """Resume and wake one attachment fully before starting the next."""

    def __init__(
        self,
        runtime: ReattachRuntime,
        resume_attachment: ResumeAttachment,
        ready_timeout: float = READY_TIMEOUT_SECONDS,
    ):
        self.runtime = runtime
        self.resume_attachment = resume_attachment
        self.ready_timeout = ready_timeout

    def offer(self, conv_id: str) -> ReattachOfferEvent | None:
        plan = self.runtime.db.get_restart_plan()
        if (
            plan is None
            or plan["mode"] != "offer"
            or plan["conversation_id"] != conv_id
        ):
            return None
        response = restart_plan_response(self.runtime.db, plan)
        if not response.attachments:
            return None
        return ReattachOfferEvent(
            conversation_id=conv_id,
            token=plan["token"],
            attachments=response.attachments,
            debrief=plan["debrief"],
        )

    async def choose(self, conv_id: str, data: object, accepted_by: str) -> str | None:
        """Consume an exact offer, returning user-facing validation text on refusal."""
        try:
            command = ReattachCommand.model_validate(data)
        except ValueError:
            return "invalid reattachment choice"
        plan = self.runtime.db.take_restart_plan(conv_id, command.token, "offer")
        if plan is None:
            return "that reattachment offer is no longer available"

        action = "started" if command.action == "accept" else "cancelled"
        accepting = command.action == "accept"
        if accepting:
            # The offer row is already consumed; protect the acceptance
            # broadcast gap before run() installs its ordered-plan marker.
            self.runtime.restart_plan_order = list(plan["attachment_ids"])
        try:
            await self.runtime.broadcast(
                conv_id,
                ReattachDecisionEvent(
                    conversation_id=conv_id,
                    token=command.token,
                    action=action,
                ),
            )
        except BaseException:
            if accepting:
                self.runtime.restart_plan_order = []
            raise
        if command.action == "accept":
            try:
                await self.run(plan, accepted_by)
            finally:
                self.runtime.restart_plan_order = []
        else:
            await self.runtime.post_message(
                conv_id,
                "system",
                "system",
                f"☏ @{accepted_by} declined process reattachment after restart",
            )
        return None

    async def run_automatic(self) -> ReattachResult | None:
        """Run a trusted automatic plan under recoverable, exclusive ownership."""
        async def operation(plan: RestartPlan, guard: Callable[[], None]) -> ReattachResult:
            try:
                result = await self.run(plan, None, guard)
            finally:
                # Only unconfirmed attachments stay in the recovery queue.
                self.runtime.restart_plan_order = []
            if result.unconfirmed:
                names = ", ".join(result.unconfirmed)
                if plan["attempt_count"] < MAX_AUTOMATIC_ATTEMPTS:
                    narrow_restart_plan(self.runtime.db, plan, result.unconfirmed_ids)
                    raise ContinuationDeliveryPending(
                        f"continuation delivery remains unconfirmed for {names}; "
                        "the automatic plan was preserved for one retry"
                    )
                mentions = ", ".join(f"@{name}" for name in result.unconfirmed)
                debrief = (
                    plan["debrief"].strip()
                    or "Continue the work that was interrupted by the restart."
                )
                first_line = debrief.splitlines()[0]
                await self.runtime.post_message(
                    plan["conversation_id"],
                    "system",
                    "system",
                    f"⚠ automatic continuation abandoned after "
                    f"{plan['attempt_count']} attempts for {mentions}. "
                    "Unconfirmed attachments with a live current-generation adapter were "
                    f"left active; plan-owned attachments without one were marked exited. "
                    f"Debrief: {first_line}",
                )
                clear_reattaching(self.runtime, *plan["attachment_ids"])
            return result
        return await run_automatic_restart_plan(self.runtime.db, operation)

    async def run(
        self,
        plan: RestartPlan, accepted_by: str | None,
        ensure_owned: Callable[[], None] | None = None,
    ) -> ReattachResult:
        return await run_sequence(
            self.runtime, self.resume_attachment, self.ready_timeout, plan, accepted_by, ensure_owned
        )
