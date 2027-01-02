"""The MQTT publisher against a small broker on a loopback socket."""

import asyncio
import json
import struct
import unittest
from contextlib import asynccontextmanager
from unittest.mock import patch

from pydantic import ValidationError

from partyline import notification_mqtt as mqtt
from partyline.notification_mqtt import MqttConfig, MqttProvider, encode_length
from partyline.notification_types import NotificationEvent

SECRET = "PARTYLINE_SECRET_BROKER"


class Broker:
    """Answers one publisher; each reply can be replaced, or None to hang up instead."""

    def __init__(self, connack=b"\x20\x02\x00\x00", puback=None, hang_up_on_publish=False):
        self.connack, self.puback, self.hang_up = connack, puback, hang_up_on_publish
        self.packets = []
        self.finished = asyncio.Event()

    async def packet(self, reader):
        header = (await reader.readexactly(1))[0]
        length = shift = 0
        while True:
            digit = (await reader.readexactly(1))[0]
            length |= (digit & 0x7F) << shift
            shift += 7
            if not digit & 0x80:
                break
        body = await reader.readexactly(length)
        self.packets.append((header, body))
        return header, body

    async def serve(self, reader, writer):
        try:
            await self.packet(reader)
            if self.connack is None:
                return
            writer.write(self.connack)
            header, body = await self.packet(reader)
            if self.hang_up:
                return
            if header & 0x06:
                topic_end = 2 + struct.unpack("!H", body[:2])[0]
                writer.write(self.puback or b"\x40\x02" + body[topic_end:topic_end + 2])
            await self.packet(reader)
        except asyncio.IncompleteReadError:
            pass
        finally:
            writer.close()
            self.finished.set()

    def published(self):
        header, body = self.packets[1]
        end = 2 + struct.unpack("!H", body[:2])[0]
        start = end + (2 if header & 0x06 else 0)
        return header, body[2:end].decode(), json.loads(body[start:])


@asynccontextmanager
async def running(broker):
    server = await asyncio.start_server(broker.serve, "127.0.0.1", 0)
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        server.close()
        await server.wait_closed()


def provider(port, **config):
    return MqttProvider("p1", "Broker", MqttConfig(host="127.0.0.1", port=port, **config))


EVENT = NotificationEvent(title="Título", message="done", line="My Line", conv_id="c1",
                          data={"n": 1}, timestamp=12.5)


class MqttProviderTest(unittest.IsolatedAsyncioTestCase):
    async def publish(self, broker, event=EVENT, **config):
        async with running(broker) as port:
            result = await provider(port, **config).send(event)
            await broker.finished.wait()
        return result

    async def test_qos_1_publishes_the_payload_and_disconnects(self):
        broker = Broker()
        result = await self.publish(broker)
        self.assertEqual((result.ok, result.kind, result.target), (True, "mqtt", "partyline/my-line/notify"))
        header, topic, body = broker.published()
        self.assertEqual((header, topic), (0x32, "partyline/my-line/notify"))
        self.assertEqual(body, {
            "title": "Título", "message": "done", "severity": "info", "line": "My Line", "conv_id": "c1",
            "source": "captain", "status": None, "group": None, "deep_link": None, "data": {"n": 1},
            "timestamp": 12.5})
        self.assertEqual(broker.packets[2], (0xE0, b""))
        connect = broker.packets[0][1]
        self.assertEqual(connect[:8], b"\x00\x04MQTT\x04\x02")
        self.assertLessEqual(struct.unpack("!H", connect[10:12])[0], 23)

    async def test_qos_0_with_retain_needs_no_acknowledgement(self):
        broker = Broker()
        result = await self.publish(broker, qos=0, retain=True, topic_prefix="home/alerts/")
        self.assertTrue(result.ok, result.detail)
        self.assertEqual(broker.published()[:2], (0x31, "home/alerts/my-line/notify"))

    async def test_a_large_message_uses_a_multi_byte_length(self):
        broker = Broker()
        event = NotificationEvent(title="t", message="x" * 20_000, topic="/explicit/topic")
        self.assertTrue((await self.publish(broker, event)).ok)
        self.assertEqual(broker.published()[1], "/explicit/topic")
        self.assertEqual(len(broker.published()[2]["message"]), 20_000)
        self.assertEqual([encode_length(n) for n in (0, 127, 128, 16_384)],
                         [b"\x00", b"\x7f", b"\x80\x01", b"\x80\x80\x01"])

    async def test_login_sends_the_password_from_the_server_environment(self):
        broker = Broker()
        with patch.dict("os.environ", {SECRET: "hunter2"}):
            result = await self.publish(broker, username="user", password_env=SECRET)
        self.assertTrue(result.ok)
        connect = broker.packets[0][1]
        self.assertEqual(connect[7], 0xC2)
        self.assertTrue(connect.endswith(b"\x00\x04user\x00\x07hunter2"))

    async def test_an_unset_password_never_connects_without_one(self):
        with patch.dict("os.environ", {}, clear=True), \
                patch.object(mqtt.asyncio, "open_connection") as connect:
            result = await provider(1, username="user", password_env=SECRET).send(EVENT)
        connect.assert_not_called()
        self.assertEqual((result.ok, result.detail),
                         (False, "the configured password variable is not set on the server"))

    async def test_failures_are_results_in_plain_words(self):
        cases = {
            "not authorized": Broker(connack=b"\x20\x02\x00\x05"),
            "code 9": Broker(connack=b"\x20\x02\x00\x09"),
            "instead of CONNACK": Broker(connack=b"HTTP/1.1 400"),
            "closed the connection": Broker(connack=None),
            "acknowledged a different message": Broker(puback=b"\x40\x02\x00\x63"),
            "instead of PUBACK": Broker(puback=b"\xd0\x00\x00\x00"),
        }
        for text, broker in cases.items():
            with self.subTest(text=text):
                result = await self.publish(broker)
                self.assertFalse(result.ok)
                self.assertIn(text, result.detail)
        result = await self.publish(Broker(hang_up_on_publish=True))
        self.assertFalse(result.ok)

    async def test_a_refused_connection_does_not_name_the_address(self):
        async with running(Broker()) as port:
            pass
        result = await provider(port).send(EVENT)
        self.assertEqual((result.ok, result.detail), (False, "the broker refused the connection"))

    async def test_a_silent_broker_times_out(self):
        real = asyncio.timeout
        with patch.object(mqtt.asyncio, "timeout", lambda _seconds: real(0)):
            result = await provider(9).send(EVENT)
        self.assertEqual((result.ok, result.detail), (False, "timed out after 5 seconds"))

    async def test_a_failed_goodbye_does_not_undo_an_acknowledged_message(self):
        broker = Broker()
        with patch.object(asyncio.StreamWriter, "wait_closed", side_effect=ConnectionResetError):
            self.assertTrue((await self.publish(broker)).ok)

    async def test_the_test_ping_uses_its_own_topic(self):
        broker = Broker()
        async with running(broker) as port:
            result = await provider(port).test()
        self.assertEqual((result.ok, result.target), (True, "partyline/test"))

    def test_tls_uses_a_verifying_context(self):
        async def run():
            with patch.object(mqtt.asyncio, "open_connection", side_effect=OSError) as connect:
                await provider(8883, tls=True).send(EVENT)
                return connect.call_args.kwargs["ssl"]
        self.assertTrue(asyncio.run(run()).check_hostname)

    def test_configuration_is_checked(self):
        for bad in ({"host": ""}, {"host": "a", "qos": 2}, {"host": "a", "topic_prefix": "a/#"},
                    {"host": "a", "password_env": SECRET}, {"host": "a", "timeout_s": 60},
                    {"host": "a", "password": "typed"}):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                MqttConfig(**bad)


if __name__ == "__main__":
    unittest.main()
