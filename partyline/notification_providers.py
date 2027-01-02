"""The provider registry, and the ``webhook`` provider.

A provider kind is one ``Kind`` entry: the model that checks its configuration, the class
that delivers, and the configuration key naming its secret. Adding a service means adding
an entry; the routes, the dispatcher and the settings listing do not change.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .notification_mqtt import MqttConfig, MqttProvider
from .notification_types import (  # noqa: F401  (the public names of the provider layer)
    MAX_TIMEOUT_S, DeliveryResult, NotificationEvent, NotificationProvider, ProviderError,
    ping_event, payload,
)
from .secret_env import resolve_server_secret

HEADER_NAME = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
CREDENTIAL_HEADERS = {"authorization", "proxy-authorization", "cookie"}


class WebhookConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(min_length=1, max_length=2048)
    secret_env: str = Field(default="", max_length=256)
    auth_header: str = Field(default="Authorization", max_length=128)
    headers: dict[str, str] = Field(default_factory=dict, max_length=32)
    timeout_s: float = Field(default=5.0, gt=0, le=MAX_TIMEOUT_S)

    @field_validator("url")
    @classmethod
    def _reachable(cls, value: str) -> str:
        try:
            httpx.URL(value)
            parts = urlsplit(value)
            valid = parts.scheme in ("http", "https") and bool(parts.hostname) and parts.port != 0
        except (httpx.InvalidURL, ValueError):
            valid = False
        if not valid:
            raise ValueError("url must be a full http or https address")
        return value

    @model_validator(mode="after")
    def _plain_headers(self):
        if not HEADER_NAME.match(self.auth_header):
            raise ValueError("auth_header is not a valid header name")
        secret = CREDENTIAL_HEADERS | {self.auth_header.lower()}
        for name, value in self.headers.items():
            if not HEADER_NAME.match(name):
                raise ValueError("headers contains an invalid header name")
            if not value.isascii() or not value.isprintable():
                raise ValueError("a header value must be printable ASCII")
            if name.lower() in secret:
                raise ValueError("a credential header is set with secret_env, not in headers")
        return self


@dataclass(frozen=True)
class WebhookProvider:
    provider_id: str
    name: str
    config: WebhookConfig
    kind = "webhook"

    async def send(self, event: NotificationEvent) -> DeliveryResult:
        try:
            async with asyncio.timeout(self.config.timeout_s):
                async with httpx.AsyncClient(timeout=self.config.timeout_s) as client:
                    response = await client.post(self.config.url, content=payload(event),
                                                 headers=self._headers())
        except ProviderError as exc:
            return self._result(False, str(exc))
        except (TimeoutError, httpx.TimeoutException):
            return self._result(False, f"timed out after {self.config.timeout_s:g} seconds")
        except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError) as exc:
            # The library's own text can quote the address, and addresses often carry a token.
            return self._result(False, f"the request failed ({type(exc).__name__})")
        return self._result(response.is_success, f"HTTP {response.status_code}")

    async def test(self) -> DeliveryResult:
        return await self.send(ping_event())

    def _headers(self) -> httpx.Headers:
        config = self.config
        headers = httpx.Headers({"Content-Type": "application/json"})
        headers.update(config.headers)
        if config.secret_env:
            secret = resolve_server_secret(config.secret_env)
            if not secret:
                raise ProviderError("the configured secret variable is not set on the server")
            # A service with its own key header expects the bare key.
            bearer = config.auth_header.lower() == "authorization"
            headers[config.auth_header] = f"Bearer {secret}" if bearer else secret
        return headers

    def _result(self, ok: bool, detail: str) -> DeliveryResult:
        parts = urlsplit(self.config.url)
        host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
        target = f"{parts.scheme}://{host}" + (f":{parts.port}" if parts.port else "")
        return DeliveryResult(ok, self.provider_id, self.name, self.kind, target, detail)


@dataclass(frozen=True)
class Kind:
    config: type[BaseModel]
    build: Callable[[str, str, BaseModel], NotificationProvider]
    secret_key: str


KINDS: dict[str, Kind] = {
    "mqtt": Kind(MqttConfig, MqttProvider, "password_env"),
    "webhook": Kind(WebhookConfig, WebhookProvider, "secret_env"),
}


def _kind(kind: str) -> Kind:
    if kind not in KINDS:
        raise HTTPException(422, f"kind must be one of {', '.join(sorted(KINDS))}")
    return KINDS[kind]


def parse_config(kind: str, raw: dict) -> BaseModel:
    """The checked configuration, or a 422 that names the field and not what was typed in it."""
    entry = _kind(kind)
    try:
        config = entry.config.model_validate(raw)
    except ValidationError as exc:
        problems = "; ".join(
            ".".join(["config", *map(str, error["loc"][:1])]) + f": {error['msg']}"
            for error in exc.errors(include_input=False, include_url=False))
        raise HTTPException(422, problems) from None
    resolve_server_secret(getattr(config, entry.secret_key))
    return config


def secret_env_of(kind: str, config: dict) -> str:
    """The name of the variable holding this provider's secret, or ''."""
    return str(config.get(KINDS[kind].secret_key) or "") if kind in KINDS else ""


def build_provider(row: dict) -> NotificationProvider:
    """The provider a ``notification_providers`` row describes."""
    config = parse_config(row["kind"], json.loads(row["config_json"]))
    return _kind(row["kind"]).build(row["id"], row["name"], config)
