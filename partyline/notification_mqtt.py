"""The ``mqtt`` provider: one MQTT 3.1.1 publish per connection, on the standard library.

Only what a publisher needs: CONNECT/CONNACK, PUBLISH at QoS 0 or 1 (with its PUBACK) and
DISCONNECT. There is no subscription, so the broker's next packet is always the awaited one.
"""

from __future__ import annotations

import asyncio
import secrets
import socket
import ssl
import struct
from contextlib import suppress
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .notification_types import (
    DEFAULT_TOPIC_PREFIX, MAX_TIMEOUT_S, DeliveryResult, NotificationEvent, ProviderError,
    ping_event, clean_topic, default_topic, payload,
)
from .secret_env import resolve_server_secret

CONNACK, PUBACK = 0x20, 0x40
DISCONNECT = b"\xe0\x00"
KEEPALIVE_S = 60
CLOSE_TIMEOUT_S = 1.0
REFUSALS = {1: "unacceptable protocol version", 2: "client identifier rejected",
            3: "server unavailable", 4: "bad user name or password", 5: "not authorized"}


class MqttConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host: str = Field(min_length=1, max_length=253, pattern=r"^[^\s/@]+$")
    port: int = Field(default=1883, ge=1, le=65535)
    username: str = Field(default="", max_length=256)
    password_env: str = Field(default="", max_length=256)
    topic_prefix: str = DEFAULT_TOPIC_PREFIX
    qos: Literal[0, 1] = 1
    retain: bool = False
    tls: bool = False
    timeout_s: float = Field(default=5.0, gt=0, le=MAX_TIMEOUT_S)

    @field_validator("topic_prefix")
    @classmethod
    def _publishable(cls, value: str) -> str:
        return clean_topic(value.strip().rstrip("/"))  # a slash follows it in every topic

    @model_validator(mode="after")
    def _password_has_a_user(self):
        if self.password_env and not self.username:
            raise ValueError("MQTT 3.1.1 does not allow a password without a username")
        return self


def encode_length(length: int) -> bytes:
    """The fixed header's remaining length: base 128, least significant first."""
    if not 0 <= length <= 268_435_455:
        raise ProviderError("the message is too large for MQTT")
    out = bytearray()
    while True:
        length, digit = divmod(length, 128)
        out.append(digit | (0x80 if length else 0))
        if not length:
            return bytes(out)


def encode_string(value: str) -> bytes:
    raw = value.encode("utf-8")
    if len(raw) > 65535:
        raise ProviderError("a value is too long for MQTT")
    return struct.pack("!H", len(raw)) + raw


def _packet(header: int, body: bytes) -> bytes:
    return bytes([header]) + encode_length(len(body)) + body


def connect_packet(client_id: str, username: str = "", password: str | None = None) -> bytes:
    flags = 0x02  # clean session: nothing is kept between publishes
    body = encode_string(client_id)
    if username:
        flags |= 0x80
        body += encode_string(username)
        if password is not None:
            flags |= 0x40
            body += encode_string(password)
    return _packet(0x10, encode_string("MQTT") + bytes([4, flags])
                   + struct.pack("!H", KEEPALIVE_S) + body)


def publish_packet(topic: str, body: bytes, *, qos: int, retain: bool, packet_id: int) -> bytes:
    ident = struct.pack("!H", packet_id) if qos else b""
    return _packet(0x30 | (qos << 1) | int(retain), encode_string(topic) + ident + body)


async def _reply(reader: asyncio.StreamReader, expected: int, name: str) -> bytes:
    """The two-byte body shared by CONNACK and PUBACK; anything else is a protocol error."""
    header = await reader.readexactly(2)
    if header != bytes([expected, 2]):
        raise ProviderError(f"the broker sent an unexpected reply instead of {name}")
    return await reader.readexactly(2)


async def _finish(writer: asyncio.StreamWriter) -> None:
    """Say goodbye. The message is already out, so nothing here may fail the delivery."""
    with suppress(OSError, TimeoutError):
        async with asyncio.timeout(CLOSE_TIMEOUT_S):
            try:
                writer.write(DISCONNECT)
                await writer.drain()
            finally:
                writer.close()
            await writer.wait_closed()


def describe(exc: BaseException, timeout_s: float) -> str:
    """A failure in words, without the address the operating system puts in its own text."""
    if isinstance(exc, ProviderError):
        return str(exc)
    if isinstance(exc, TimeoutError):
        return f"timed out after {timeout_s:g} seconds"
    if isinstance(exc, asyncio.IncompleteReadError):
        return "the broker closed the connection"
    if isinstance(exc, ssl.SSLError):
        return "the TLS handshake failed"
    if isinstance(exc, socket.gaierror):
        return "the broker's host name was not found"
    if isinstance(exc, ConnectionRefusedError):
        return "the broker refused the connection"
    return f"could not reach the broker ({type(exc).__name__})"


@dataclass(frozen=True)
class MqttProvider:
    provider_id: str
    name: str
    config: MqttConfig
    kind = "mqtt"

    async def send(self, event: NotificationEvent) -> DeliveryResult:
        config = self.config
        topic = event.topic or default_topic(event.line, config.topic_prefix)
        try:
            topic, body = clean_topic(topic), payload(event)
        except ValueError:
            return self._result(False, topic, "the topic or the data cannot be sent")
        try:
            async with asyncio.timeout(config.timeout_s):
                writer = await self._publish(topic, body)
        except (OSError, EOFError, ProviderError, ValueError) as exc:
            return self._result(False, topic, describe(exc, config.timeout_s))
        await _finish(writer)
        return self._result(True, topic, "acknowledged by the broker" if config.qos else "sent")

    async def test(self) -> DeliveryResult:
        return await self.send(ping_event(f"{self.config.topic_prefix}/test"))

    async def _publish(self, topic: str, body: bytes) -> asyncio.StreamWriter:
        """Connect and publish; the returned connection still has to be closed."""
        config = self.config
        password = resolve_server_secret(config.password_env)
        if config.password_env and not password:
            raise ProviderError("the configured password variable is not set on the server")
        reader, writer = await asyncio.open_connection(
            config.host, config.port, ssl=ssl.create_default_context() if config.tls else None)
        try:
            # 3.1.1 brokers must accept up to 23 letters and digits.
            writer.write(connect_packet("partyline" + secrets.token_hex(7), config.username, password))
            await writer.drain()
            code = (await _reply(reader, CONNACK, "CONNACK"))[1]
            if code:
                raise ProviderError(f"the broker refused the login: {REFUSALS.get(code, f'code {code}')}")
            packet_id = 1
            writer.write(publish_packet(topic, body, qos=config.qos, retain=config.retain,
                                        packet_id=packet_id))
            await writer.drain()
            if config.qos and await _reply(reader, PUBACK, "PUBACK") != struct.pack("!H", packet_id):
                raise ProviderError("the broker acknowledged a different message")
        except BaseException:
            writer.close()
            raise
        return writer

    def _result(self, ok: bool, target: str, detail: str) -> DeliveryResult:
        return DeliveryResult(ok, self.provider_id, self.name, self.kind, target, detail)
