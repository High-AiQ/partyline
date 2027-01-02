"""REST command for detaching every live process from one line."""

import asyncio
import logging
import sys

from fastapi import FastAPI, HTTPException, Request

from .adapters.process_shutdown import process_group_alive
from .contracts import MessageEvent, MessageResponse
from .auth_guard import request_principal
from .attachment_lifecycle import detach_lock, expire_unowned_attachment
from .docker_workloads import announce_survivors
from .line_process_selection import (
    live_attachments, mid_turn_blocker as mid_turn_blocker, stoppable_by_captain)
from .memory_requests import expire_memory_requests
from .line_process_contracts import CloseProcessesResponse
from .machine_scope import deny_unless, is_human
from .resource_leases import release_attachment_leases
from .attachment_tmp import reap_tmp_dir
from .attachment_stop_audit import actor, direct_stop
from .self_detach import asked_self_detach as asked_self_detach, own
from .stale_live import LIVE, adapter_for_detach

DETACH_STOP_TIMEOUT = 2.5
DETACH_LOCK_TIMEOUT = 0.5
DETACH_DB_TIMEOUT = 0.5
DETACH_BROADCAST_TIMEOUT = 0.5
DETACH_CONFIRM_TIMEOUT = 3.0
logger = logging.getLogger(__name__)


def _revive_hint(db, att_id: str) -> str:
    """A task line's implementer or reviewer is staffed by the server; say how to bring it back."""
    from .orchestrator_store import attachment_task
    from .orchestrator_revive import staffed_by_preset
    row = attachment_task(db, att_id)
    if not row:
        return ""
    if row['implementer_id'] == att_id:
        return ('; revive it with captain(op="restart_implementer")'
                if row['status'] in ('implementing', 'idle', 'blocked') else "")
    return ('; revive it with captain(op="restart_reviewer")'
            if row['status'] == 'in_review' and staffed_by_preset(row) else "")


async def _await_confirmation(probe, db=None) -> bool:
    """Give an in-flight stop its single confirmation deadline."""
    if db is not None:
        with db.events.subscribe('attachments') as events:
            deadline = asyncio.get_running_loop().time() + DETACH_CONFIRM_TIMEOUT
            while not probe():
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    return False
                await events.wait(remaining)
            return True
    if probe():
        return True
    # no-poll (b): one final check at the stop deadline, never a retry loop.
    await asyncio.sleep(DETACH_CONFIRM_TIMEOUT)
    return probe()


async def _stop_confirmed(adapter, stop_error) -> bool:
    """A failed stop still counts once the signalled group is observed dead."""
    return stop_error is None or await _await_confirmation(
        lambda: _process_group_stopped(adapter)
    )


async def detach_attachment(runtime, att_id: str, *, survivors: bool = True, hint: bool = False,
                            expire: bool = True, self_detach: bool = False,
                            source: str | None = None, caller: str | None = None,
                            notice: str | None = None, _lock_held: bool = False) -> dict:
    """Run the one-jack detach transaction used by both REST commands."""
    if source is None:
        frame = sys._getframe(1)
        source = f"{frame.f_globals.get('__name__', '?')}.{frame.f_code.co_name}"
    logger.info("attachment detach requested attachment=%s source=%s caller=%s self_detach=%s",
                att_id, source, actor(caller), self_detach)
    async with detach_lock(runtime, att_id, DETACH_LOCK_TIMEOUT, already_held=_lock_held):
        att = runtime.db.get_attachment(att_id)
        if not att:
            raise HTTPException(404)
        adapter = await adapter_for_detach(runtime, att, source)
        if adapter is None and att["status"] in LIVE:
            initial_owner = att["runtime_owner"]

            def settled():
                row = runtime.db.get_attachment(att_id)
                return (row is None or row["status"] not in LIVE
                        or row["runtime_owner"] != initial_owner or runtime.live.get(att_id) is not None)

            await _await_confirmation(settled, runtime.db)
            att = runtime.db.get_attachment(att_id)
            if att is None:
                return {"ok": True}
            adapter = await adapter_for_detach(runtime, att, source)
            # A concurrent stop leaves this request to post the notice and release leases.
            if adapter is None and att["runtime_owner"] != initial_owner:
                if att["status"] not in LIVE:
                    return {"ok": True}
                raise HTTPException(409, "attachment ownership changed; refresh and retry")
        runtime_owner = adapter.att.get("runtime_owner") if adapter else att.get("runtime_owner")
        if adapter is None and att["status"] in LIVE:
            body = (
                f"@{att['name']} detach failed: no local adapter owns the running record; "
                "process stop is unconfirmed"
            )
            try:
                message = await asyncio.wait_for(
                    expire_unowned_attachment(runtime.db, att_id, runtime_owner, body),
                    timeout=DETACH_DB_TIMEOUT,
                )
            except TimeoutError as exc:
                raise HTTPException(503, "attachment ownership is busy; retry detach") from exc
            if message is None:
                raise HTTPException(409, "attachment ownership changed; refresh and retry")
            await _bounded_broadcast(runtime.broadcast_attachment(att["conv_id"], att_id))
            await _broadcast_message(runtime, att["conv_id"], message)
            raise HTTPException(500, "no local adapter owns the running record; stop unconfirmed")
        stop_error = None
        if adapter:
            from .tmp_owners import record
            await asyncio.to_thread(record, att_id, adapter)
            # Partyline sends this stop: its exit is attributed to this source and caller.
            direct_stop(att_id, source, caller)
            from .orchestrator_revive import ordered_detach
            try:
                with ordered_detach(runtime, att_id):
                    await asyncio.wait_for(adapter.stop(), timeout=DETACH_STOP_TIMEOUT)
            except (Exception, asyncio.CancelledError) as exc:
                stop_error = exc
        if stop_error is not None and not await _stop_confirmed(adapter, stop_error):
            await _report_stop_failure(
                runtime, att, adapter, "process stop was not confirmed",
                stop_confirmed=False,
            )
            raise HTTPException(500, "process stop was not confirmed; attachment remains live")
        if stop_error is not None:
            # stop may have killed the process but timed out in its status
            # callback; make the row inactive before the atomic notice.
            try:
                await asyncio.wait_for(
                    runtime.db.set_attachment_status_async(att_id, "exited", runtime_owner),
                    timeout=DETACH_DB_TIMEOUT,
                )
            except TimeoutError as exc:
                await _report_stop_failure(
                    runtime, att, adapter, "process stopped but status update was busy",
                    stop_confirmed=True,
                )
                raise HTTPException(
                    503, "attachment status update is busy; retry detach"
                ) from exc
        revive = _revive_hint(runtime.db, att_id) if hint else ""
        try:
            message = await asyncio.wait_for(
                runtime.db.detach_attachment_with_message_async(
                    att_id, runtime_owner, notice or f"@{att['name']} detached{revive}",
                    self_detach=self_detach,
                ),
                timeout=DETACH_DB_TIMEOUT,
            )
        except TimeoutError as exc:
            if adapter:
                stop_confirmed = await _stop_confirmed(adapter, stop_error)
                detail = (
                    "process stopped but detach transaction was busy"
                    if stop_confirmed
                    else "process stop was not confirmed"
                )
                await _report_stop_failure(
                    runtime, att, adapter, detail, stop_confirmed=stop_confirmed
                )
            raise HTTPException(503, "detach transaction is busy; retry detach") from exc
        if message is None:
            raise HTTPException(
                409,
                "the attachment became live in another server generation; refresh and try again",
            )
        logger.info("attachment detach committed attachment=%s source=%s caller=%s",
                    att_id, source, actor(caller))
        await _broadcast_message(runtime, att["conv_id"], message)
        release_attachment_leases(runtime.db, att_id)
        await expire_memory_requests(runtime, att_id) if expire else None
        from .storage_cleanup import automatic
        await automatic(runtime.db, attachment_id=att_id)
        if adapter is not None and runtime.live.get(att_id) is adapter:
            runtime.live.pop(att_id, None)
        runtime.memory_usage.pop(att_id, None)
        if survivors:
            await announce_survivors(runtime, att["conv_id"])
        return {"ok": True}


async def close_attachment(runtime, att_id: str, *, self_detach: bool = False,
                           source: str = "close_attachment", caller: str | None = None) -> dict:
    """Detach and reap the temp directory; other detach paths preserve it."""
    response = await detach_attachment(runtime, att_id, hint=True, self_detach=self_detach,
                                       source=source, caller=caller)
    await asyncio.to_thread(reap_tmp_dir, att_id)
    return response


async def _report_stop_failure(
    runtime, att: dict, adapter, detail: str, *, stop_confirmed: bool | None = None
) -> None:
    """Reconcile memory with the current owner and confirmed process state."""
    runtime_owner = adapter.att.get("runtime_owner")
    current = runtime.db.get_attachment(att["id"])
    owned = current is not None and current.get("runtime_owner") == runtime_owner
    stopped = _process_group_stopped(adapter) if stop_confirmed is None else stop_confirmed
    if owned:
        desired = (
            "exited" if stopped and current["status"] in LIVE
            else "running" if not stopped
            else current["status"]
        )
        if current["status"] != desired:
            try:
                await asyncio.wait_for(
                    runtime.db.set_attachment_status_async(
                        att["id"], desired, runtime_owner
                    ),
                    timeout=DETACH_DB_TIMEOUT,
                )
            except TimeoutError:
                pass
            current = runtime.db.get_attachment(att["id"])
            owned = current is not None and current.get("runtime_owner") == runtime_owner
        if owned and (not stopped or current["status"] in LIVE):
            runtime.live[att["id"]] = adapter
        elif runtime.live.get(att["id"]) is adapter:
            runtime.live.pop(att["id"], None)
        await _bounded_broadcast(runtime.broadcast_attachment(att["conv_id"], att["id"]))
    elif runtime.live.get(att["id"]) is adapter:
        runtime.live.pop(att["id"], None)
    body = f"@{att['name']} detach failed: {detail}"
    notice = runtime.db.add_message(att["conv_id"], "system", "system", body)
    await _broadcast_message(runtime, att["conv_id"], notice)


async def _broadcast_message(runtime, conv_id: str, message: dict) -> None:
    await _bounded_broadcast(runtime.broadcast(
        conv_id, MessageEvent(message=MessageResponse.model_validate(message))
    ))


async def _bounded_broadcast(awaitable) -> None:
    """Do not let a slow websocket hold the durable detach response open."""
    try:
        await asyncio.wait_for(awaitable, timeout=DETACH_BROADCAST_TIMEOUT)
    except TimeoutError:
        logger.warning("detach broadcast timed out after its DB change committed")
    except Exception:
        logger.exception("detach broadcast failed after its DB change committed")


def _process_group_stopped(adapter) -> bool:
    """Confirm the adapter's owned session ended even if stop raised or timed out."""
    proc = getattr(adapter, "proc", None)
    if proc is None:
        return False
    poll = getattr(proc, "poll", None)
    if poll is not None:  # reap an exited leader: its zombie is not a live group
        poll()
    return not process_group_alive(proc.pid)


def register_line_process_routes(app: FastAPI, runtime) -> None:
    @app.post(
        "/api/conversations/{conv_id}/attachments/close",
        response_model=CloseProcessesResponse,
    )
    async def close_line_processes(
        request: Request, conv_id: str, include_children: bool = True
    ):
        conversation = runtime.db.get_conversation(conv_id)
        if conversation is None:
            raise HTTPException(404)
        principal = request_principal(request)
        deny_unless(runtime.db, principal, conv_id, "close")
        if conversation["archived_at"] is not None:
            raise HTTPException(409, "restore the line before closing its processes")
        # A captain clearing its tree stays attached itself (``self_detach``).
        live = [attachment for attachment in live_attachments(runtime.db, conv_id, include_children)
                if not own(principal, attachment["id"])]
        if not is_human(principal):
            live = stoppable_by_captain(runtime.db, live)
        for attachment in live:
            await detach_attachment(runtime, attachment["id"], hint=True,
                                    source="api.close_line_processes",
                                    caller=principal.attachment_id or f"{principal.kind}:{principal.user_id}")
        return {"ok": True, "stopped": [attachment["name"] for attachment in live]}
