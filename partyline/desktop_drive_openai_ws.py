"""Persistent Responses API WebSocket transport for desktop planning."""

from __future__ import annotations

import logging
import asyncio
import base64
import json
from contextlib import aclosing, suppress

import websockets
from websockets.exceptions import ConnectionClosed
from websockets.protocol import State

from .desktop_drive_stream_parser import StreamParser

OPENAI_RESPONSES_WS_URL = "wss://api.openai.com/v1/responses"


logger = logging.getLogger(__name__)


class OpenAIWebSocketError(RuntimeError):
    """A Responses WebSocket turn failed."""


def build_user_content(prompt: str, image_b64: str, *, zoom_b64: str | None = None,
                       zoom_caption: str | None = None) -> list[dict]:
    content = [{"type": "input_text", "text": prompt},
               {"type": "input_image", "image_url": "data:image/jpeg;base64," + image_b64}]
    if zoom_b64:
        content.extend([
            {"type": "input_text", "text": zoom_caption or (
                "Zoomed high-resolution crop. Still use full-screen pixel coordinates for all actions.")},
            {"type": "input_image", "image_url": "data:image/jpeg;base64," + zoom_b64},
        ])
    return content


def _reasoning_error(event: dict) -> bool:
    error = event.get("error") or event
    if not isinstance(error, dict):
        return False
    return any("reasoning" in str(error.get(key, "")).lower() for key in ("param", "code", "message"))


class OpenAIResponsesSocket:
    def __init__(self, api_key: str, url: str = OPENAI_RESPONSES_WS_URL):
        self.api_key, self.url = api_key, url
        self.last_response_id: str | None = None
        self.closed: bool = False
        self.ws = None
        self._no_reasoning = False
        self._lock = asyncio.Lock()

    async def _connect(self):
        if self.ws is not None and getattr(self.ws, "state", State.OPEN) == State.OPEN:
            return
        if self.ws is not None:
            await self.close()
        self.ws = await websockets.connect(
            self.url, additional_headers={"Authorization": f"Bearer {self.api_key}"},
            open_timeout=10, close_timeout=5, max_size=8 * 1024 * 1024,
        )
        self.closed = False
        self._no_reasoning = False
        self.last_response_id = None

    async def close(self) -> None:
        ws, self.ws = self.ws, None
        self.closed = True
        self.last_response_id = None
        self._no_reasoning = False
        if ws is not None:
            with suppress(Exception):
                await ws.close()

    async def stream_turn(self, *, model: str, instructions: str, user_content: list[dict],
                          tools: list[dict], tool_choice: str = "required", max_output_tokens: int = 1024,
                          reasoning_effort: str | None = "low", chain: bool = False,
                          on_usage=None, timeout: float = 30.0):
        async with self._lock:
            parser = StreamParser("openai", tools_enabled=True)
            completed = False
            yielded = False
            try:
                # Count time spent on socket operations, not time spent by the consumer.
                remaining = timeout

                async def io(awaitable):
                    nonlocal remaining
                    start = asyncio.get_running_loop().time()
                    try:
                        async with asyncio.timeout(max(0, remaining)):
                            return await awaitable
                    finally:
                        remaining -= asyncio.get_running_loop().time() - start

                await io(self._connect())
                body = {"type": "response.create", "model": model, "store": False,
                        "instructions": instructions, "max_output_tokens": max_output_tokens,
                        "tools": tools, "tool_choice": tool_choice,
                        "input": [{"role": "user", "content": user_content}]}
                if reasoning_effort and not self._no_reasoning:
                    body["reasoning"] = {"effort": reasoning_effort}
                if chain and self.last_response_id:
                    body["previous_response_id"] = self.last_response_id
                response_id = None
                reconnected = False
                for attempt in range(2):
                    try:
                        await io(self.ws.send(json.dumps(body)))
                    except ConnectionClosed:
                        if reconnected or attempt:
                            raise
                        reconnected = True
                        await self.close()
                        await io(self._connect())
                        body.pop("previous_response_id", None)
                        if reasoning_effort:
                            body["reasoning"] = {"effort": reasoning_effort}
                        await io(self.ws.send(json.dumps(body)))
                    while True:
                        event = json.loads(await io(self.ws.recv()))
                        kind = event.get("type")
                        if (kind == "error" and attempt == 0 and not yielded
                                and "reasoning" in body and _reasoning_error(event)):
                            self._no_reasoning = True
                            body.pop("reasoning")
                            parser = StreamParser("openai", tools_enabled=True)
                            response_id = None
                            break
                        if kind in ("response.created", "response.completed"):
                            response_id = (event.get("response") or {}).get("id") or response_id
                        candidates = ([event.get("item") or {}] if kind == "response.output_item.done"
                                      else (event.get("response") or {}).get("output", [])
                                      if kind == "response.completed" else [])
                        if any(item.get("type") == "function_call"
                               and item.get("status") in ("incomplete", "in_progress")
                               for item in candidates):
                            raise ValueError("incomplete function call")
                        items, done = parser.feed(event)
                        # The parser deduplicates completed calls but buffers them in ready.
                        if not done and parser.ready:
                            items.extend(parser.ready)
                            parser.ready.clear()
                        if done:
                            self.last_response_id = response_id
                            completed = True
                        for item in items:
                            yielded = True
                            yield item
                        if done:
                            return
            except Exception as exc:
                await self.close()
                if yielded:
                    raise
                raise OpenAIWebSocketError("Responses WebSocket turn failed") from exc
            finally:
                if not completed:
                    await self.close()
                if on_usage is not None:
                    with suppress(Exception):
                        on_usage(parser.usage_dict() or {})


class MotorSocket:
    """One persistent Responses socket for a real-time motor run, with seamless HTTPS fallback."""

    def __init__(self, api_key: str):
        self.socket, self.disabled = OpenAIResponsesSocket(api_key), False

    @classmethod
    def for_run(cls, settings, plan_fn) -> MotorSocket | None:
        """A socket only for an OpenAI planner with a key and the production HTTPS planner, else None."""
        from . import desktop_drive_providers as providers
        from .desktop_drive_settings import key_for

        if settings.planner_model.split(":", 1)[0] != "openai" or plan_fn is not providers.stream_plan:
            return None
        key = key_for("openai")
        return cls(key) if key else None

    async def stream(self, settings, prompt: str, jpeg: bytes, https, *, instructions: str, tools: list[dict],
                     on_usage=None):
        """Stream one motor tick over the socket; a failure before any item switches this run to https()."""
        if not self.disabled:
            usage: list[dict] = []
            content = build_user_content(prompt, base64.b64encode(jpeg).decode("ascii"))
            try:
                async with aclosing(self.socket.stream_turn(
                        model=settings.planner_model.split(":", 1)[1], instructions=instructions,
                        tools=tools, user_content=content, max_output_tokens=256,
                        reasoning_effort="none", on_usage=usage.append)) as turn:
                    async for item in turn:
                        yield item
                return
            except OpenAIWebSocketError as exc:
                logger.warning("desktop drive motor ws fallback to https: %s", exc.__cause__ or exc)
                self.disabled = True
                await self.close()
            finally:
                if on_usage is not None and not self.disabled:
                    for record in usage:
                        on_usage(record)
        async with aclosing(https()) as fallback:
            async for item in fallback:
                yield item

    async def close(self) -> None:
        await self.socket.close()
