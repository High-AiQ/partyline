"""Live chat state and behavior underneath the HTTP/WebSocket routes."""

import asyncio
import logging
import re

from fastapi import HTTPException, WebSocket, WebSocketDisconnect

from .preset_traits import is_emitter
from .op_timing import pushed
from .adapter_capabilities import claims_transcript, transcript_claimed
from .adapters import Adapter
from .attachment_broadcast import broadcast_attachment_state
from .bridge_delivery import stamp_outbound
from .bridge_service import close_for_attachment
from .contracts import ErrorEvent, Event, MessageEvent, MessageResponse
from .capability_versions import CapabilityVersions
from .browser_snapshots import hello_payload
from .db import Db
from .delivery_hooks import delivery_hooks
from .delivery_credit_accounting import confirm_reserved
from .delivery_reservation import reserve_delivery
from .message_routing import post_human_message, route_message
from .notice_policy import digest_candidates
from .reattach import ReattachCoordinator
from .settled_mail import drop_settled
from .ws_push import push_event, push_all
from .runtime_delivery_credit import DeliveryCreditMixin
from .task_privacy import hidden_from_people
from .attachment_stop_audit import status_update

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$")
RESERVED_NAMES = {"all", "system"}  # @all rings everyone; system is the notice sender
logger = logging.getLogger(__name__)


def handle_error(handle: str) -> str | None:
    """Return a user-facing validation error, or ``None`` for a valid handle."""
    if not NAME_RE.match(handle):
        return "handle must be alphanumeric ([A-Za-z0-9_.-], max 32)"
    if handle.lower() in RESERVED_NAMES:
        return f"'{handle}' is a reserved handle"
    return None


class ChatRuntime(DeliveryCreditMixin):
    """Own process-local chat state and the behavior that operates on it."""

    def __init__(self, db: Db, media=None):
        self.db = db
        self.media = media
        self.capability_versions = CapabilityVersions(db)
        self.sockets: dict[str, set] = {}
        self.human_handles: dict[str, dict[WebSocket, tuple[str, str]]] = {}
        self.live: dict[str, Adapter] = {}
        self.resume_locks: dict[str, asyncio.Lock] = {}
        self.reattaching: set[str] = set()  # queued behind the durable cursor
        self.unconfirmed_reattaching: set[str] = set()  # continuation timed out
        # Ids of the restart plan being worked, in order; see reattach_queue.
        self.restart_plan_order: list[str] = []
        self.uncredited: dict[str, dict] = {}
        self.unclaimed_noticed: set[str] = set()
        self.memory_usage: dict[str, dict] = {}
        self.first_hello_pending: set[str] = set()
        self.stopping = False  # shutdown in progress: a restart must not close bridges

    @staticmethod
    def activation_matches(adapter: Adapter, attachment: dict) -> bool:
        """Whether this process-local adapter owns the shared attachment row."""
        return adapter.att.get("runtime_owner") == attachment.get("runtime_owner")

    def running_processes(self) -> list[dict]:
        """List all live attachments newest first, including every line a stop affects."""
        found = []
        for conv in self.db.list_conversations():
            for att in self.db.list_attachments(conv["id"]):
                adapter = self.live.get(att["id"])
                if (
                    adapter is not None
                    and self.activation_matches(adapter, att)
                    and att["status"] in ("starting", "running")
                ):
                    found.append({"name": att["name"], "adapter": att["adapter"],
                                  "conversation": conv["name"], "emitter": is_emitter(att)})
        return found

    async def shutdown(self):
        from .restart_scope import shutdown_runtime

        await shutdown_runtime(self)

    async def broadcast(self, conv_id: str, event: Event):
        if hidden_from_people(self.db, conv_id, event):
            return  # bridge traffic and a task exchange's root side (message_visibility)
        await push_event(self, conv_id, event.model_dump(exclude_none=True))

    async def broadcast_all(self, event: Event) -> None:
        await push_all(self, event)

    async def post_message(self, conv_id: str, sender: str, sender_type: str, body: str,
                           reply_to_message_id: int | None = None):
        msg = self.db.add_message(conv_id, sender, sender_type, body, reply_to_message_id)
        if sender_type == "human":
            hub = getattr(self, "screen_hub", None)
            share = hub.shares.get(conv_id) if hub else None
            if share and share.frames:
                user = self.db._exec(
                    "SELECT id FROM users WHERE lower(handle)=lower(?)", (sender,)).fetchone()
                key = f"user:{user['id']}" if user else sender
                share.last_message_ts[key] = share.frames[-1].ts_ms
        await self.broadcast(conv_id, MessageEvent(message=MessageResponse.model_validate(msg)))
        await self.route_mentions(conv_id, msg)
        return msg

    async def broadcast_attachment(self, conv_id: str, att_id: str) -> None:
        """Broadcast live attachment presentation without blocking the event loop."""
        await broadcast_attachment_state(self, conv_id, att_id)

    async def deliver_pending(self, conv_id: str, att: dict, adapter: Adapter) -> bool:
        """Deliver from the durable cursor, advancing it only after a paste.

        An unclaimed transcript adapter may paste to claim its session, but
        that proves identity only. An unadvanced ``last_seen`` is the durable
        record of any paste that has not received its own ingestion proof.
        """
        await self._credit_claimed(att, adapter)
        runtime_owner = adapter.att.get("runtime_owner")
        async with reserve_delivery(self.db, adapter, att["id"], runtime_owner) as reserved:
            if not reserved:
                return False
            current = self.db.get_attachment(att["id"])
            if current is None or current.get("runtime_owner") != runtime_owner:
                return False
            att = current
            pending = digest_candidates(
                self.db, conv_id, att["last_seen"], att["name"], att["id"]
            )
            ours = self._live_uncredited(att["id"], runtime_owner)
            pending = drop_settled(self.db, att, [m for m in pending if m["id"] not in (ours or ())], self)
            if not pending:
                return not bool(ours)
            pasted = await adapter.deliver(pending)
            metadata = adapter.att.get("adapter_metadata") or {}
            proof = metadata.get("delivery_proof")
            if proof == "transcript-user-record" and pasted is not False:
                pasted = False  # a successful pty write is never transcript evidence
            if proof in {"none-with-reason", "receipt-boundary"} and not getattr(
                adapter, "credit_on_write", False
            ):
                if not getattr(adapter, "_delivery_proof_warning_logged", False):
                    adapter._delivery_proof_warning_logged = True
                    logger.warning(
                        "delivery has no user-record proof; waiting for turn-end boundary: "
                        "attachment=%s adapter=%s ids=%s reason=%s",
                        att["id"], att.get("adapter", "unknown"),
                        [message["id"] for message in pending],
                        metadata.get("delivery_proof_reason", "unspecified"),
                    )
                pasted = False
            if pasted is False:
                if claims_transcript(adapter.att) or proof in {"none-with-reason", "receipt-boundary"}:
                    self._record_unproved(att, adapter, pending)
                    if claims_transcript(adapter.att) and not transcript_claimed(adapter):
                        await self._hold_credit(conv_id, att, adapter, pending)
                return False
            if claims_transcript(adapter.att) and not transcript_claimed(adapter):
                await self._hold_credit(conv_id, att, adapter, pending)
                return True
            if ours:
                self._record_unproved(att, adapter, pending)
                confirm_reserved(self, att["id"], [m["id"] for m in pending], runtime_owner)
            elif not self.db.set_last_seen(att["id"], pending[-1]["id"], runtime_owner):
                raise RuntimeError("attachment ownership changed during mention delivery")
            else:
                self.db.clear_queued_delivery_ids(att["id"], [m["id"] for m in pending])
        return True

    def held_wake_hooks(self, conv_id: str, att_id: str, name: str):
        """Persist and flush exact held batches without re-running mention routing."""
        return delivery_hooks(self, conv_id, att_id)

    async def route_mentions(self, conv_id: str, msg: dict, *, force: bool = False):
        await route_message(self, conv_id, msg, force=force)

    def status_callback(self, att_id: str, conv_id: str, runtime_owner: str):
        async def on_status(status: str):
            if status == "detached" and att_id in getattr(self, "_shutdown_resume", set()):
                status = "exited"
            if not await status_update(self.db, att_id, status, runtime_owner):
                return
            if status in ("exited", "detached"):
                adapter = self.live.get(att_id)
                if (
                    adapter is not None
                    and adapter.att.get("runtime_owner") == runtime_owner
                ):
                    self.live.pop(att_id, None)
            if status in ("exited", "detached"):
                await close_for_attachment(self, att_id, f"ambassador {status}")
                from .storage_cleanup import automatic
                await automatic(self.db, attachment_id=att_id)
            await self.broadcast_attachment(conv_id, att_id)

        return on_status
    def post_callback(self, att_id: str, conv_id: str, runtime_owner: str, *, route: bool = True):
        async def post(sender: str, sender_type: str, body: str):
            msg = self.db.add_owned_message(att_id, runtime_owner, conv_id, sender, sender_type, body)
            if msg is None:
                return
            if sender_type == "agent" and self.media is not None:
                from .media_inline import convert_safely
                await convert_safely(self, att_id, conv_id, runtime_owner, msg)
            msg = stamp_outbound(self.db, conv_id, msg)
            await self.broadcast(
                conv_id, MessageEvent(message=MessageResponse.model_validate(msg))
            )
            if route:
                await self.route_mentions(conv_id, msg)
            if sender_type == "agent" and not msg.get("bridge_id"):
                from .first_hello import deliver_pending_first_hello

                await deliver_pending_first_hello(self, att_id, sender, msg["body"])

        return post

    async def stop_attachments(self, conv_id: str) -> list[str]:
        """Kill every live process on a line. Returns the handles actually stopped."""
        from .line_process_stop import stop_attachments
        return await stop_attachments(self, conv_id)

    async def websocket(
        self,
        ws: WebSocket,
        conv_id: str,
        handle: str,
        frontend_build: str,
        server_version: str,
        instance_name: str | None = None,
        reattacher: ReattachCoordinator | None = None,
    ):
        """Use the authenticated handle for all tabs, ignoring any client-supplied sender."""
        await ws.accept()
        self.sockets.setdefault(conv_id, set()).add(ws)
        claimed_handle = None
        claimed_client = None
        try:
            while True:
                data = await ws.receive_json()
                if not isinstance(data, dict):
                    await pushed("chat", ws.send_json(
                        ErrorEvent(
                            conversation_id=conv_id,
                            message="WebSocket commands must be JSON objects",
                        ).model_dump()
                    ))
                    continue
                if data.get("type") == "hello":
                    client_id = str(data.get("client_id", "")).strip()
                    conv = self.db.get_conversation(conv_id)
                    if conv is None or conv["archived_at"]:
                        await pushed("chat", ws.send_json(ErrorEvent(
                            conversation_id=conv_id,
                            message="this line is archived — restore it to talk here",
                        ).model_dump()))
                        continue
                    # A reconnect can arrive before a half-open old socket times
                    # out. Its durable client id proves it is the same browser, so
                    claims = self.human_handles.setdefault(conv_id, {})
                    if client_id:
                        for other, (_, client) in list(claims.items()):
                            if other is not ws and client == client_id:
                                claims.pop(other)
                                self.sockets.get(conv_id, set()).discard(other)
                                try:
                                    await other.close(code=1000, reason="superseded by reconnect")
                                except Exception:
                                    pass  # a half-open socket cannot be closed cleanly
                    claims[ws] = (handle, client_id)
                    claimed_handle, claimed_client = handle, client_id
                    await pushed("chat", ws.send_json(await hello_payload(
                        self, conv_id, handle, frontend_build, server_version, instance_name
                    )))
                    from .screen_snapshot import send_snapshot
                    await send_snapshot(self, ws, conv_id)
                    from .docker_workloads import inventory  # after hello: its push never precedes it
                    inventory.kick(self)
                    if reattacher is not None and (offer := reattacher.offer(conv_id)):
                        await pushed("chat", ws.send_json(offer.model_dump()))
                    continue

                # Preserve the useful archived-line error even for an old client
                # which has not yet learned the hello handshake.
                conv = self.db.get_conversation(conv_id)
                if conv is None or conv["archived_at"]:
                    await pushed("chat", ws.send_json(
                        ErrorEvent(
                            conversation_id=conv_id,
                            message="this line is archived — restore it to talk here",
                        ).model_dump()
                    ))
                    continue
                if claimed_handle is None:
                    await pushed("chat", ws.send_json(
                        ErrorEvent(
                            conversation_id=conv_id,
                            message="say hello before sending messages",
                        ).model_dump()
                    ))
                    continue
                if self.human_handles.get(conv_id, {}).get(ws) != (claimed_handle, claimed_client):
                    await pushed("chat", ws.send_json(
                        ErrorEvent(
                            conversation_id=conv_id,
                            message="this connection was superseded; reconnect to continue",
                        ).model_dump()
                    ))
                    continue
                if data.get("type") == "reattach":
                    if reattacher is None:
                        await pushed("chat", ws.send_json(
                            ErrorEvent(
                                conversation_id=conv_id,
                                message="reattachment is not available on this server",
                            ).model_dump()
                        ))
                        continue
                    error = await reattacher.choose(conv_id, data, claimed_handle)
                    if error is None:
                        from .bridge_service import reconcile_after_restart

                        await reconcile_after_restart(self)
                    if error is not None:
                        await pushed("chat", ws.send_json(
                            ErrorEvent(
                                conversation_id=conv_id,
                                message=error,
                            ).model_dump()
                        ))
                    continue
                body = str(data.get("body", "")).strip()
                if not body:
                    continue
                try:
                    await post_human_message(self, conv_id, claimed_handle, body,
                                             reply_to_message_id=data.get("reply_to_message_id"))
                except HTTPException as exc:
                    error = ErrorEvent(conversation_id=conv_id, message=exc.detail)
                    await pushed("chat", ws.send_json(error.model_dump()))
        except WebSocketDisconnect:
            pass
        finally:
            self.sockets.get(conv_id, set()).discard(ws)
            self.human_handles.get(conv_id, {}).pop(ws, None)
            if not self.human_handles.get(conv_id):
                self.human_handles.pop(conv_id, None)
