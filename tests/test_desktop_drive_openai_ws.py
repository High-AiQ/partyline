import json
import unittest
from unittest.mock import AsyncMock, patch

from websockets.exceptions import ConnectionClosed
from websockets.protocol import State

from partyline.desktop_drive_openai_ws import (
    OPENAI_RESPONSES_WS_URL,
    MotorSocket,
    OpenAIResponsesSocket,
    OpenAIWebSocketError,
    build_user_content,
)


def event(kind, **kwargs):
    return json.dumps({"type": kind, **kwargs})


class FakeSocket:
    def __init__(self, events):
        self.events = list(events)
        self.sent = []
        self.state = State.OPEN
        self.close_count = 0

    async def send(self, body):
        self.sent.append(json.loads(body))

    async def recv(self):
        value = self.events.pop(0)
        if isinstance(value, Exception):
            raise value
        return value

    async def close(self):
        self.state = State.CLOSED
        self.close_count += 1


class SocketTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.fake = FakeSocket([])
        self.connect = AsyncMock(return_value=self.fake)
        self.patcher = patch("partyline.desktop_drive_openai_ws.websockets.connect", self.connect)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.client = OpenAIResponsesSocket("secret")
        self.args = dict(model="model", instructions="rules",
                         user_content=[{"type": "input_text", "text": "hi"}], tools=[])

    async def collect(self, **kwargs):
        return [item async for item in self.client.stream_turn(**self.args, **kwargs)]

    async def test_payload_reuse_chain_usage(self):
        self.fake.events = [event("response.created", response={"id": "r1"}),
                            event("response.completed", response={"id": "r1", "usage": {
                                "input_tokens": 5, "output_tokens": 2}}),
                            event("response.completed", response={"id": "r2"})]
        usage = []
        await self.collect(on_usage=usage.append)
        await self.collect(chain=True)
        self.connect.assert_awaited_once_with(OPENAI_RESPONSES_WS_URL,
            additional_headers={"Authorization": "Bearer secret"}, open_timeout=10,
            close_timeout=5, max_size=8 * 1024 * 1024)
        self.assertEqual(self.fake.sent[0], {"type": "response.create", "model": "model", "store": False,
            "instructions": "rules", "max_output_tokens": 1024, "tools": [], "tool_choice": "required",
            "input": [{"role": "user", "content": self.args["user_content"]}],
            "reasoning": {"effort": "low"}})
        self.assertEqual(self.fake.sent[1]["previous_response_id"], "r1")
        self.assertEqual(self.client.last_response_id, "r2")
        self.assertEqual(usage[0]["input_tokens"], 5)

    async def test_immediate_tool_no_duplicate(self):
        item = {"type": "function_call", "id": "a", "name": "click", "arguments": '{"x":1}'}
        self.fake.events = [event("response.output_item.done", item=item),
                            event("response.completed", response={"id": "r", "output": [item]})]
        stream = self.client.stream_turn(**self.args)
        tool = await anext(stream)
        self.assertEqual(tool.name, "click")
        self.assertEqual(len(self.fake.events), 1)
        self.assertEqual([x async for x in stream], [])

    async def test_reasoning_retry_sticky(self):
        self.fake.events = [event("error", error={"param": "reasoning", "message": "unsupported"}),
                            event("response.completed", response={"id": "r"}),
                            event("response.completed", response={"id": "s"})]
        await self.collect()
        await self.collect()
        self.assertIn("reasoning", self.fake.sent[0])
        self.assertNotIn("reasoning", self.fake.sent[1])
        self.assertNotIn("reasoning", self.fake.sent[2])

    async def test_error_and_disconnect_cleanup(self):
        for failure in (event("error", error={"message": "bad"}), OSError("disconnected")):
            self.fake.events = [failure]
            self.client.last_response_id = "old"
            with self.assertRaises(OpenAIWebSocketError):
                await self.collect()
            self.assertTrue(self.client.closed)
            self.assertIsNone(self.client.last_response_id)
        self.assertEqual(self.fake.close_count, 2)

    async def test_close_and_reconnect(self):
        self.fake.events = [event("response.completed", response={"id": "r"})]
        await self.collect()
        await self.client.close()
        await self.client.close()
        self.assertEqual(self.fake.close_count, 1)
        self.assertIsNone(self.client.ws)

    async def test_timeout_scope_excludes_consumer(self):
        active = []

        class TimeoutScope:
            async def __aenter__(self):
                active.append(True)

            async def __aexit__(self, *args):
                active.pop()

        item = {"type": "function_call", "id": "a", "name": "click", "arguments": "{}"}
        self.fake.events = [event("response.output_item.done", item=item),
                            event("response.completed", response={"id": "r", "output": [item]})]
        with patch("partyline.desktop_drive_openai_ws.asyncio.timeout", side_effect=lambda _: TimeoutScope()):
            stream = self.client.stream_turn(**self.args)
            await anext(stream)
            self.assertEqual(active, [])
            self.assertEqual([x async for x in stream], [])

    async def test_incomplete_tool_is_not_dispatched(self):
        item = {"type": "function_call", "id": "a", "name": "click", "arguments": "{}",
                "status": "incomplete"}
        self.fake.events = [event("response.output_item.done", item=item)]
        with self.assertRaises(OpenAIWebSocketError):
            await self.collect()
        self.assertTrue(self.client.closed)

    async def test_closed_during_send_reconnects_without_chain(self):
        self.fake.events = [event("response.completed", response={"id": "old"})]
        await self.collect()
        replacement = FakeSocket([event("response.completed", response={"id": "new"})])
        self.fake.send = AsyncMock(side_effect=ConnectionClosed(None, None))
        self.connect.return_value = replacement
        await self.collect(chain=True)
        self.assertEqual(self.connect.await_count, 2)
        self.assertNotIn("previous_response_id", replacement.sent[0])
        self.assertEqual(self.client.last_response_id, "new")

    def test_content(self):
        content = build_user_content("prompt", "abc", zoom_b64="def", zoom_caption="crop")
        self.assertEqual(content[0], {"type": "input_text", "text": "prompt"})
        self.assertEqual(content[1]["image_url"], "data:image/jpeg;base64,abc")
        self.assertEqual(content[2]["text"], "crop")
        self.assertEqual(content[3]["image_url"], "data:image/jpeg;base64,def")


class MotorSocketTests(unittest.TestCase):
    def test_only_an_openai_planner_with_a_key_and_the_production_planner_gets_a_socket(self):
        from types import SimpleNamespace

        from partyline import desktop_drive_providers as providers

        openai, gemini = SimpleNamespace(planner_model="openai:m"), SimpleNamespace(planner_model="gemini:m")
        with patch.dict("os.environ", {"OPENAI_API_KEY": "sk"}, clear=True):
            sock = MotorSocket.for_run(openai, providers.stream_plan)
            self.assertEqual(sock.socket.api_key, "sk")
            self.assertIsNone(MotorSocket.for_run(openai, object()))
            self.assertIsNone(MotorSocket.for_run(gemini, providers.stream_plan))
        with patch.dict("os.environ", {}, clear=True):
            self.assertIsNone(MotorSocket.for_run(openai, providers.stream_plan))
