"""Send one notification for a line, or say why none was sent.

Callers (a captain's tool, a scheduled job) never have to guard this: a line with
notifications off, no provider, a repeat, a flood or an unreachable service are all
ordinary answers. Every attempt past the settings check leaves a delivery row.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, replace
from weakref import WeakValueDictionary

from fastapi import HTTPException

from .notification_providers import (
    DeliveryResult, NotificationEvent, NotificationProvider, build_provider,
)
from .notification_store import (
    delivered_count, delivered_severities, line_config, line_provider, log_delivery, provider_row,
)
from .notification_types import SEVERITY_RANK

logger = logging.getLogger(__name__)

RATE_WINDOW_S = 3600
DEFAULT_COOLDOWN_S = 300
# Checking, sending and logging are one step per line: two pushes at once must not both
# find the key unused or the last free slot of the hour.
_line_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()


def _skipped(reason: str) -> dict:
    return {"delivered": 0, "skipped": reason, "notified": False}


def _repeats(db, conv_id: str, event: NotificationEvent, now: float) -> bool:
    """Whether this key was already delivered in its cooldown at this severity or a higher one."""
    if not event.dedupe_key:
        return False
    cooldown = event.cooldown_minutes * 60 if event.cooldown_minutes > 0 else DEFAULT_COOLDOWN_S
    sent = delivered_severities(db, conv_id, event.dedupe_key, now - cooldown)
    return bool(sent) and SEVERITY_RANK[event.severity] <= max(SEVERITY_RANK[item] for item in sent)


async def _attempt(row: dict, call: Callable[[NotificationProvider], Awaitable[DeliveryResult]]
                   ) -> DeliveryResult:
    """One delivery. A provider that breaks is a failed delivery, never an exception."""
    try:
        return await call(build_provider(row))
    except HTTPException as exc:  # a stored configuration that no longer passes its checks
        detail = str(exc.detail)
    except Exception as exc:
        logger.exception("notification provider %s failed", row["id"])
        detail = f"the provider failed ({type(exc).__name__})"
    return DeliveryResult(False, row["id"], row["name"], row["kind"], "", detail)


async def dispatch_notification(db, conv_id: str, event: NotificationEvent, *,
                                enforce_rate_limit: bool = True, now: float | None = None) -> dict:
    lock = _line_locks.setdefault(conv_id, asyncio.Lock())
    async with lock:
        now = time.time() if now is None else now
        config = line_config(db, conv_id)
        if not config["enabled"]:
            return _skipped("disabled")
        row = line_provider(db, config)
        if row is None:
            return _skipped("no_provider")

        def log(status: str, detail: str) -> None:
            log_delivery(db, conv_id, event, status, provider_id=row["id"], detail=detail, now=now)

        if _repeats(db, conv_id, event, now):
            log("deduped", "already delivered within its cooldown")
            return _skipped("deduped")
        limit = config["rate_limit_per_hour"]
        if (enforce_rate_limit and limit > 0
                and delivered_count(db, conv_id, now - RATE_WINDOW_S) >= limit):
            log("rate_limited", f"the line's limit is {limit} an hour")
            return _skipped("rate_limited")

        addressed = replace(event, topic=event.topic or config["topic"])
        result = await _attempt(row, lambda provider: provider.send(addressed))
        log("delivered" if result.ok else "failed", result.detail)
        return {"delivered": int(result.ok), "notified": result.ok, "provider": result.provider_name,
                "kind": result.kind, "target": result.target, "detail": result.detail,
                **({} if result.ok else {"error": result.detail})}


async def test_provider(db, provider_id: str) -> dict:
    """Send a real ping through one provider, enabled or not."""
    return asdict(await _attempt(provider_row(db, provider_id), lambda provider: provider.test()))
