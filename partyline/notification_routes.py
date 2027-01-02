"""REST routes for push notifications: providers, a line's settings, and a push."""

from __future__ import annotations

import json
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from . import notification_store as store
from .auth_guard import request_principal
from .machine_scope import deny_unless, is_human
from .notification_providers import NotificationEvent, parse_config
from .notification_types import DEFAULT_TOPIC_PREFIX, Severity, clean_topic, default_topic
from .notifications import dispatch_notification, test_provider
from .secret_env import available_secret_envs

MAX_DATA_BYTES = 16_384
WEEK_MINUTES = 7 * 24 * 60
RETRY_MINUTES = 5  # how long an idempotency_key protects a retry when no cooldown is given

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
Key = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


def _optional_topic(value: str | None) -> str | None:
    return clean_topic(value) if value and value.strip() else None


def _bounded(value: dict | None) -> dict | None:
    if value is not None:
        try:
            size = len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8"))
        except (ValueError, RecursionError):
            raise ValueError("data must be plain JSON") from None
        if size > MAX_DATA_BYTES:
            raise ValueError(f"data is capped at {MAX_DATA_BYTES} bytes")
    return value


Topic = Annotated[str | None, AfterValidator(_optional_topic)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProviderIn(Strict):
    name: Name
    kind: str
    enabled: bool = True
    config: dict[str, Any] = Field(default_factory=dict)


class ProviderPatch(Strict):
    """Fields left out keep their value; ``config`` is replaced whole."""

    name: Name = ""
    kind: str = ""
    enabled: bool = True
    config: dict[str, Any] = Field(default_factory=dict)


class LineNotificationsIn(Strict):
    """Fields left out keep their value; a null provider or topic returns to the default."""

    enabled: bool = False
    provider_id: str | None = None
    topic: Topic = None
    rate_limit_per_hour: int = Field(default=store.DEFAULT_RATE_LIMIT, ge=0, le=1000)


class PushIn(Strict):
    title: Title
    message: Text
    severity: Severity = "info"
    topic: Topic = None
    group: Key | None = None
    data: Annotated[dict[str, Any] | None, AfterValidator(_bounded)] = None
    dedupe_key: Key | None = None
    idempotency_key: Key | None = None
    cooldown_minutes: int = Field(default=0, ge=0, le=WEEK_MINUTES)


def _require_human(request: Request) -> None:
    if not is_human(request_principal(request)):
        raise HTTPException(403, "only people can change notification settings")


def _line_name(db, conv_id: str) -> str:
    conv = db.get_conversation(conv_id)
    if conv is None:  # erased after the permission check
        raise HTTPException(404)
    return conv["name"]


def notification_router(runtime) -> APIRouter:
    router = APIRouter()
    db = runtime.db
    settings = "/api/settings/notification-providers"
    line = "/api/conversations/{conv_id}/notifications"

    @router.get(settings)
    def list_providers(request: Request):
        _require_human(request)
        return {"providers": [store.provider_view(row) for row in store.provider_rows(db)],
                "available_secret_envs": available_secret_envs()}

    @router.post(settings)
    def create_provider(request: Request, body: ProviderIn):
        _require_human(request)
        config = parse_config(body.kind, body.config).model_dump()
        return store.provider_view(store.save_provider(
            db, name=body.name, kind=body.kind, enabled=body.enabled, config=config))

    @router.put(settings + "/{provider_id}")
    def update_provider(request: Request, provider_id: str, body: ProviderPatch):
        _require_human(request)
        row = store.provider_row(db, provider_id)
        current = {"name": row["name"], "kind": row["kind"], "enabled": bool(row["enabled"]),
                   "config": json.loads(row["config_json"])}
        merged = current | body.model_dump(exclude_unset=True)
        merged["config"] = parse_config(merged["kind"], merged["config"]).model_dump()
        return store.provider_view(store.save_provider(db, provider_id=provider_id, **merged))

    @router.delete(settings + "/{provider_id}")
    def delete_provider(request: Request, provider_id: str):
        _require_human(request)
        store.delete_provider(db, provider_id)
        return {"ok": True}

    @router.post(settings + "/{provider_id}/test")
    async def test(request: Request, provider_id: str):
        _require_human(request)
        return await test_provider(db, provider_id)

    def line_view(conv_id: str) -> dict:
        config = store.line_config(db, conv_id)
        serving = store.line_provider(db, config)
        stored = json.loads(serving["config_json"]) if serving else {}
        name = _line_name(db, conv_id)
        # Captains read this: providers by name only, never where they point.
        return {"config": config,
                "default_topic": default_topic(name, stored.get("topic_prefix") or DEFAULT_TOPIC_PREFIX),
                "providers": [{"id": row["id"], "name": row["name"], "kind": row["kind"],
                               "enabled": bool(row["enabled"])} for row in store.provider_rows(db)],
                "deliveries": store.recent_deliveries(db, conv_id)}

    @router.get(line)
    def get_line(request: Request, conv_id: str):
        principal = request_principal(request)
        deny_unless(db, principal, conv_id, "read")
        if not is_human(principal) and not principal.is_lead:
            raise HTTPException(403, "only people and captains can read notification settings")
        return line_view(conv_id)

    @router.put(line)
    def put_line(request: Request, conv_id: str, body: LineNotificationsIn):
        _require_human(request)
        deny_unless(db, request_principal(request), conv_id, "write")
        store.save_line_config(db, conv_id, body.model_dump(exclude_unset=True))
        return line_view(conv_id)

    @router.post(line + "/push")
    async def push(request: Request, conv_id: str, body: PushIn):
        principal = request_principal(request)
        deny_unless(db, principal, conv_id, "push_notify")
        retry = body.dedupe_key is None and body.idempotency_key is not None
        event = NotificationEvent(
            title=body.title, message=body.message, severity=body.severity, topic=body.topic,
            group=body.group, data=body.data, dedupe_key=body.dedupe_key or body.idempotency_key,
            cooldown_minutes=body.cooldown_minutes or (RETRY_MINUTES if retry else 0), conv_id=conv_id,
            line=_line_name(db, conv_id), deep_link=f"/#/c/{conv_id}",
            source="human" if is_human(principal) else "captain")
        return await dispatch_notification(db, conv_id, event)

    return router
