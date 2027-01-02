"""What every notification provider shares: the event, the result and the wire payload."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Literal, Protocol

from .line_worktree import slug

Severity = Literal["info", "warning", "error"]
SEVERITY_RANK = {"info": 0, "warning": 1, "error": 2}
DEFAULT_TOPIC_PREFIX = "partyline"
MAX_TOPIC = 512
# An MCP call waits 30 seconds for the server; a provider must answer well before that.
MAX_TIMEOUT_S = 20.0
PAYLOAD_FIELDS = ("title", "message", "severity", "line", "conv_id", "source", "status",
                  "group", "deep_link", "data", "timestamp")


@dataclass(frozen=True)
class NotificationEvent:
    title: str
    message: str
    severity: Severity = "info"
    line: str = ""
    conv_id: str = ""
    source: str = "captain"
    status: str | None = None
    topic: str | None = None
    group: str | None = None
    deep_link: str | None = None
    data: dict | None = None
    timestamp: float = field(default_factory=time.time)
    dedupe_key: str | None = None
    cooldown_minutes: int = 0


@dataclass(frozen=True)
class DeliveryResult:
    """``target`` and ``detail`` are shown to captains: never a secret or a full URL."""

    ok: bool
    provider_id: str
    provider_name: str
    kind: str
    target: str
    detail: str = ""


class NotificationProvider(Protocol):
    async def send(self, event: NotificationEvent) -> DeliveryResult: ...

    async def test(self) -> DeliveryResult: ...


class ProviderError(Exception):
    """A delivery failure whose text is safe to show to people and captains."""


def payload(event: NotificationEvent) -> bytes:
    """The one UTF-8 JSON body every provider sends."""
    body = {name: getattr(event, name) for name in PAYLOAD_FIELDS}
    return json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")


def ping_event(topic: str | None = None) -> NotificationEvent:
    """The ping a person sends from settings to see that a provider works."""
    return NotificationEvent(title="Partyline test", message="This notification provider works.",
                             source="test", topic=topic)


def clean_topic(value: str) -> str:
    """A topic one can publish to. Wildcards belong to subscriptions only.

    Slashes stay as typed: ``/a`` and ``a`` are different topics to every subscriber.
    """
    topic = value.strip()
    if not topic:
        raise ValueError("a topic cannot be empty")
    if any(char in "+#" or ord(char) < 32 or ord(char) == 127 for char in topic):
        raise ValueError("a topic cannot contain +, # or control characters")
    if len(topic.encode("utf-8")) > MAX_TOPIC:
        raise ValueError(f"a topic is capped at {MAX_TOPIC} bytes")
    return topic


def default_topic(line: str, prefix: str = DEFAULT_TOPIC_PREFIX) -> str:
    return f"{prefix}/{slug(line)}/notify"
