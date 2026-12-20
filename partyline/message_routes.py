"""Conversation detail, paginated human-history reads, and reliable REST send."""

import asyncio

from fastapi import APIRouter, HTTPException, Query, Request

from .attachment_view import attach_bridge, attach_memory_usage, attachment_response
from .auth_guard import request_principal
from .contracts import MessageResponse
from .hierarchy_contracts import MessageIn
from .idempotent_posts import principal_identity
from .machine_scope import deny_unless, is_human, sibling_messaging
from .message_contracts import AroundMessageResponse, MessagePageResponse
from .message_queries import select_message_by_id
from .message_routing import post_identified
from .parent_post_refusal import deny_parent_post
from .reaction_store import attach


async def conversation_detail_response(
    runtime, presence, media, conv_id: str, principal=None, *, include_git=True,
) -> dict:
    conversation = runtime.db.get_conversation(conv_id)
    if conversation is None:
        raise HTTPException(404)
    messages, has_more = runtime.db.message_page(conv_id)
    attachments = runtime.db.list_attachments(conv_id)
    if include_git:
        attachments = await asyncio.gather(*(_attachment_response(runtime, att) for att in attachments))
    else:
        attachments = [_attachment_without_git(runtime, att) for att in attachments]
    return {
        "conversation": conversation,
        "messages": attach(runtime.db, media.attach(messages), principal),
        "has_more_messages": has_more,
        "attachments": attachments,
        "working": presence.working_ids(conv_id),
        "presence": presence.snapshot(conv_id),
    }


def _attachment_without_git(runtime, attachment):
    from .attachment_contracts import AttachmentResponse

    payload = AttachmentResponse.model_validate(attachment).model_dump()
    return attach_bridge(attach_memory_usage(payload, runtime.memory_usage.get(attachment["id"])), runtime.db)


async def _attachment_response(runtime, attachment):
    return attach_bridge(attach_memory_usage(
        await attachment_response(attachment), runtime.memory_usage.get(attachment["id"])
    ), runtime.db)


def message_router(runtime, media) -> APIRouter:
    router = APIRouter()

    @router.get(
        "/api/conversations/{conv_id}/messages",
        response_model=MessagePageResponse,
    )
    async def messages(
        request: Request,
        conv_id: str,
        before_id: int | None = Query(default=None, ge=1),
        after_id: int | None = Query(default=None, ge=0),
        limit: int = Query(default=20, ge=1, le=100),
    ):
        if runtime.db.get_conversation(conv_id) is None:
            raise HTTPException(404)
        principal = request_principal(request)
        deny_unless(runtime.db, principal, conv_id, "read")
        try:
            rows, has_more = runtime.db.message_page(
                conv_id, before_id=before_id, after_id=after_id, limit=limit
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"messages": attach(runtime.db, media.attach(rows), principal), "has_more": has_more}

    @router.get(
        "/api/conversations/{conv_id}/messages/around",
        response_model=AroundMessageResponse,
    )
    async def messages_around(
        request: Request,
        conv_id: str,
        message_id: int = Query(ge=1),
        limit: int = Query(default=10),
    ):
        if runtime.db.get_conversation(conv_id) is None:
            raise HTTPException(404)
        principal = request_principal(request)
        deny_unless(runtime.db, principal, conv_id, "read")
        limit = max(1, min(limit, 50))
        target = select_message_by_id(runtime.db._exec, conv_id, message_id, visible=True)
        if target is None:
            raise HTTPException(404, "message not found on this line")
        before, has_before = runtime.db.message_page(
            conv_id, before_id=message_id, limit=limit
        )
        after, has_after = runtime.db.message_page(
            conv_id, after_id=message_id, limit=limit
        )
        rows = [*before, target, *after]
        return {
            "messages": attach(runtime.db, media.attach(rows), principal),
            "has_more_before": has_before,
            "has_more_after": has_after,
        }

    @router.post(
        "/api/conversations/{conv_id}/messages",
        response_model=MessageResponse,
    )
    async def post_message(request: Request, conv_id: str, body: MessageIn):
        principal = request_principal(request)
        capability = (
            "write" if principal.conv_id == conv_id or is_human(principal) else "assign"
        )
        # A sibling captain's post is allowed here and nowhere else: the
        # stamp below marks it with its own line, so the transcript reads
        # "via «its line»" — attribution for free (5.11).
        if not sibling_messaging(runtime.db, principal, conv_id):
            deny_parent_post(runtime.db, principal, conv_id)
            deny_unless(runtime.db, principal, conv_id, capability)
        if body.reply_to_message_id is not None:
            # Posting permission alone cannot confer access to quoted history.
            deny_unless(runtime.db, principal, conv_id, "read")
        if is_human(principal) and not any(
            attachment["status"] in ("starting", "running")
            for attachment in runtime.db.list_attachments(conv_id)
        ):
            raise HTTPException(409, "attach a process to this line before sending")
        hub = getattr(request.app.state, "screen_hub", None)
        share = hub.shares.get(conv_id) if hub else None
        latest_ts = share.frames[-1].ts_ms if share and share.frames else None
        result = await post_identified(
            runtime, conv_id, principal, body.body, client_key=body.client_key,
            reply_to_message_id=body.reply_to_message_id,
        )
        if share and latest_ts is not None and not result.get("replayed"):
            share.last_message_ts[principal_identity(principal) or principal.name] = latest_ts
        return result

    return router
