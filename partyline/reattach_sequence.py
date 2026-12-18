"""Run a restart plan in order and record each attachment's outcome."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from . import turn_marker
from .adapters import Adapter, ADAPTER_METADATA
from .contracts import Event
from .continuation_delivery import track_continuation, track_staged_receipt
from .db import Db, RestartPlan
from .reattach_liveness import (mark_unlive_exited, report_live, report_reattach_failure,
                                report_timeout_exit)
from .reattach_queue import clear_reattaching, post_finish_notices, post_start_notices
from .resource_budget import clear_stale_restart_rows
from .restart_capabilities import adapter_listens
from .restart_scope import covered_conversation_ids, skip_reason
from .restart_summary import format_summary
from .resume_backlog import addressed_backlog
from .resume_replay import for_resume
from .role_delivery import announce_restored


class ReattachRuntime(Protocol):
    """The narrow runtime edge used by the restart coordinator."""

    db: Db
    live: dict[str, Adapter]
    reattaching: set[str]
    unconfirmed_reattaching: set[str]
    restart_plan_order: list[str]

    async def post_message(
        self, conv_id: str, sender: str, sender_type: str, body: str
    ) -> dict: ...

    async def broadcast(self, conv_id: str, event: Event) -> None: ...


@dataclass(frozen=True)
class ResumedAttachment:
    adapter: Adapter
    startup_delivery_staged: bool


ResumeAttachment = Callable[[str, list[dict]], Awaitable[ResumedAttachment]]


@dataclass(frozen=True)
class ReattachResult:
    ready: tuple[str, ...]
    failed: tuple[str, ...]
    # Resumed, alive, and still settling when we stopped waiting. Not a failure:
    # the process is on the line and will finish claiming its session on its own
    # schedule. Counted separately so a run that was merely slow cannot be read
    # as a run that lost processes.
    slow: tuple[str, ...] = ()
    unconfirmed: tuple[str, ...] = ()
    unconfirmed_ids: tuple[str, ...] = ()


async def run_sequence(
    runtime: ReattachRuntime,
    resume_attachment: ResumeAttachment,
    ready_timeout: float,
    plan: RestartPlan,
    accepted_by: str | None,
    ensure_owned: Callable[[], None] | None,
) -> ReattachResult:
    conv_id = plan["conversation_id"]
    debrief = plan["debrief"].strip() or "Continue the work that was interrupted by the restart."
    start = (
        f"@{accepted_by} accepted sequential reattachment"
        if accepted_by is not None
        else "the restart plan started automatic sequential reattachment"
    )
    attachment_ids = plan["attachment_ids"]
    if ensure_owned is not None:
        ensure_owned()
    clear_reattaching(runtime, *attachment_ids)
    runtime.reattaching.update(attachment_ids)
    runtime.restart_plan_order = list(attachment_ids)
    # A line whose processes are recovering hears about it on that line,
    # even when another line asked for the restart.
    covered = covered_conversation_ids(runtime.db, attachment_ids) or [conv_id]
    try:
        restart_notice_ids, queued_lines = await post_start_notices(
            runtime, covered, conv_id,
            f"☏ {start} after the dogfood restart\n\nContinuation debrief: {debrief}",
        )
    except BaseException:
        clear_reattaching(runtime, *attachment_ids)
        runtime.restart_plan_order = []
        raise
    ready: list[str] = []
    failed: list[str] = []
    slow: list[str] = []
    unconfirmed: dict[str, str] = {}
    expected_owners: dict[str, str | None] = {}
    skipped = list(plan.get("skipped", []))
    failure_details: list[str] = []
    try:
        await clear_stale_restart_rows(runtime, attachment_ids)
        for attachment_id in attachment_ids:
            if ensure_owned is not None:
                ensure_owned()
            attachment = runtime.db.get_attachment(attachment_id)
            if attachment is None:
                failed.append(attachment_id)
                failure_details.append(f"{attachment_id}: attachment missing")
                clear_reattaching(runtime, attachment_id)
                continue
            reason = skip_reason(runtime.db, attachment, plan["created_at"])
            if reason:
                skipped.append(reason)
                clear_reattaching(runtime, attachment_id)
                continue
            expected_owners[attachment_id] = attachment["runtime_owner"]
            line, name = attachment["conv_id"], attachment["name"]
            if await report_live(runtime, attachment_id, line, name):
                ready.append(name)
                continue
            adapter = None
            continuation_confirmed = False
            try:
                cut = turn_marker.was_interrupted(runtime.db, attachment_id)
                await turn_marker.announce_if_interrupted(runtime, attachment)
                await announce_restored(runtime, attachment)
                # A captain must learn of the queue even when idle.
                captain_queue = attachment.get("is_lead") and line in queued_lines
                notice_ids = (restart_notice_ids[line],) if cut or captain_queue or (
                    plan["debrief"].strip() and line == conv_id
                ) else ()
                pending = await for_resume(runtime, attachment, addressed_backlog(
                    runtime, attachment, include_message_ids=notice_ids))
                if not adapter_listens(ADAPTER_METADATA.get(attachment["adapter"], {})):
                    pending = []
                resumed = await resume_attachment(attachment_id, pending)
                adapter = resumed.adapter
                expected_owners[attachment_id] = adapter.att.get("runtime_owner")
                continuation_confirmed = not pending
                if pending:
                    if resumed.startup_delivery_staged:
                        delivery = track_staged_receipt(runtime, adapter, attachment_id, pending)
                    else:
                        delivery = track_continuation(
                            runtime, adapter, attachment_id, pending, ready_timeout
                        )
                    # Leave the delivery running. Check the task itself so a
                    # receipt coinciding with the deadline can still settle.
                    await asyncio.wait({delivery}, timeout=ready_timeout)
                    if not delivery.done():
                        raise TimeoutError
                    if not delivery.result():
                        if resumed.startup_delivery_staged:
                            raise RuntimeError("the continuation was not credited to this activation")
                        raise RuntimeError("the process exited before claiming its session")
                    continuation_confirmed = True
                if (not pending or resumed.startup_delivery_staged) and adapter_listens(
                    ADAPTER_METADATA.get(attachment["adapter"], {})
                ):
                    if not await asyncio.wait_for(adapter.wait_ready(), timeout=ready_timeout):
                        raise RuntimeError("the process exited before claiming its session")
                clear_reattaching(runtime, attachment_id)
            except TimeoutError:
                if detail := await report_timeout_exit(runtime, adapter, attachment_id, line, name):
                    failed.append(name)
                    failure_details.append(detail)
                    continue
                # A healthy adapter may create its transcript long after the
                # readiness deadline. Leave it running and advance the queue.
                if continuation_confirmed:
                    slow.append(name)
                    detail = "still settling"
                else:
                    unconfirmed[attachment_id] = name
                    if (adapter is not None and runtime.live.get(attachment_id) is adapter
                            and attachment_id in runtime.reattaching):
                        runtime.unconfirmed_reattaching.add(attachment_id)
                    detail = "running but its continuation is still unconfirmed"
                await runtime.post_message(
                    line,
                    "system",
                    "system",
                    f"☏ @{name} is back but {detail} after {ready_timeout:g}s — "
                    f"left running, advancing to the next process",
                )
                continue
            except Exception as exc:
                outcome = await report_reattach_failure(
                    runtime, exc, attachment_id, line, name
                )
                if outcome == "ready":
                    ready.append(name)
                    continue
                failed.append(name)
                detail = getattr(exc, "detail", None) or str(exc) or type(exc).__name__
                failure_details.append(f"{name}: {detail}")
                continue

            ready.append(name)
            await runtime.post_message(
                line,
                "system",
                "system",
                f"☏ @{name} is ready after restart; advancing to the next process",
            )
    finally:
        # Keep unconfirmed processes queued to avoid routing to an unready
        # pty; automatic plans remain durable and retry on restart.
        clear_reattaching(runtime, *(ident for ident in attachment_ids if ident not in unconfirmed))

    await mark_unlive_exited(runtime, list(expected_owners), expected_owners)

    summary = format_summary(ready, failed, slow, unconfirmed.values(), skipped, failure_details)
    await post_finish_notices(
        runtime, covered, queued_lines, f"☏ sequential reattachment finished — {summary}"
    )
    return ReattachResult(
        tuple(ready), tuple(failed), tuple(slow), tuple(unconfirmed.values()), tuple(unconfirmed)
    )
