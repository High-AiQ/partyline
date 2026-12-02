"""The MCP tool-list watcher is a pushed stream: no request waits out a timer."""

import asyncio
import io
import json
import queue
import socket
import tempfile
import threading
import unittest
import unittest.mock
from types import SimpleNamespace
from unittest.mock import patch

import uvicorn
from fastapi import FastAPI

from partyline import auth_store, auth_tokens
from partyline.auth_guard import install_auth_guard
from partyline.bind import StreamClosingServer
from partyline.capability_version_routes import router_for
from partyline.capability_versions import CapabilityVersions
from partyline.db import Db
from partyline.mcp.client import ApiError, PartylineClient
from partyline.mcp.server import MCPServer
from partyline.runtime import ChatRuntime

from tests.test_mcp import FakeClient


class CapabilityVersionsTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_waiter_is_woken_by_a_change_and_never_by_a_clock(self):
        versions = CapabilityVersions()
        since = versions.current("att-1")
        waiting = asyncio.create_task(versions.wait_for_change("att-1", since))
        await asyncio.sleep(0)
        self.assertFalse(waiting.done())
        versions.bump_all()
        self.assertNotEqual(await waiting, since)
        self.assertEqual(versions._waiters, {})

    async def test_a_stream_gives_the_current_revision_then_each_change_and_ends_on_close(self):
        versions = CapabilityVersions()
        stream = versions.changes("att-1")
        first = await anext(stream)
        self.assertEqual(first, versions.current("att-1"))
        pending = asyncio.create_task(anext(stream))
        await asyncio.sleep(0)
        versions.bump_all()
        second = await pending
        self.assertNotEqual(second, first)
        pending = asyncio.create_task(anext(stream))
        await asyncio.sleep(0)
        versions.close()
        with self.assertRaises(StopAsyncIteration):
            await pending
        self.assertIsNone(await versions.wait_for_change("att-1", None))

    async def test_a_cancelled_waiter_leaves_nothing_behind(self):
        versions = CapabilityVersions()
        waiting = asyncio.create_task(versions.wait_for_change("att-1", versions.current("att-1")))
        await asyncio.sleep(0)
        waiting.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiting
        self.assertEqual(versions._waiters, {})

    async def test_waking_a_waiter_never_reads_the_database_on_its_event_loop(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Db(f"{directory}/waiter.db")
            db.create_conversation("line", "Line")
            db.add_attachment("att", "line", "worker", "fake", ["fake"], directory, "owner")
            versions = CapabilityVersions(db)
            loop_thread = threading.get_ident()
            get_attachment = db.get_attachment

            def off_loop(attachment_id):
                if threading.get_ident() == loop_thread:
                    raise AssertionError("SQLite read ran on the event loop")
                return get_attachment(attachment_id)

            db.get_attachment = off_loop
            since = versions.generation("att")
            waiting = asyncio.create_task(versions.wait_for_change("att", since))
            await asyncio.sleep(0)
            versions.bump_all()
            self.assertNotEqual(await waiting, since)
            db.close()


class StreamFollowerTests(unittest.TestCase):
    """The bridge's side: apply pushed revisions, reconnect only after a break."""

    class Stop:
        def __init__(self, waits):
            self.waits, self.delays = waits, []

        def is_set(self):
            return False

        def wait(self, delay):
            self.delays.append(delay)
            return len(self.delays) >= self.waits

    def server(self, client):
        client.state.update(dynamic_screen_tools=True, screen_read=False,
                            screen_control=False, screen_windows=False)
        output = io.StringIO()
        server = MCPServer(client, output)
        server._state_signature = server._signature(client.state)
        server._capability_version = "epoch:1"
        server._watch_ready.set()
        return server, output

    def test_a_pushed_revision_refreshes_the_tool_list_once(self):
        client = FakeClient(actions=("read", "write"))
        streams = []

        def capability_stream():
            streams.append(len(streams))
            if len(streams) == 1:
                raise ConnectionRefusedError("temporary outage")
            yield "epoch:1"  # what the listing already recorded: nothing to fetch
            client.state.update(screen_read=True, capability_version="epoch:2")
            yield "epoch:2"
            yield "epoch:2"

        client.capability_stream = capability_stream
        server, output = self.server(client)
        server._poll_stop = self.Stop(waits=2)
        with self.assertLogs("partyline.mcp.server", "WARNING"):
            server._poll_capabilities()
        self.assertEqual(len(streams), 2)
        self.assertEqual(client.requests.count(("CAP", None)), 1)
        self.assertEqual(output.getvalue().count("notifications/tools/list_changed"), 1)
        # A broken stream backs off; one that served revisions reconnects at the floor.
        self.assertEqual(server._poll_stop.delays, [1.0, 0.5])

    def test_backoff_doubles_to_a_cap_while_the_server_is_away(self):
        client = FakeClient()

        def capability_stream():
            raise ConnectionRefusedError("restarting")
            yield  # pragma: no cover - makes this a generator

        client.capability_stream = capability_stream
        server, _ = self.server(client)
        server._poll_stop = self.Stop(waits=6)
        with self.assertLogs("partyline.mcp.server", "WARNING"):
            server._poll_capabilities()
        self.assertEqual(server._poll_stop.delays, [1.0, 2.0, 4.0, 8.0, 10, 10])

    def test_a_revoked_credential_stops_the_watcher_for_good(self):
        client = FakeClient()
        streams = []

        def capability_stream():
            streams.append(1)
            yield "epoch:2"

        def refused(conv_id=None):
            raise ApiError("Partyline HTTP 401")

        client.capability_stream, client.capabilities = capability_stream, refused
        server, _ = self.server(client)
        server._poll_stop = self.Stop(waits=99)
        server._poll_capabilities()
        self.assertTrue(server._revoked)
        self.assertEqual((len(streams), server._poll_stop.delays), (1, []))


class StreamRevocationTests(StreamFollowerTests):
    def test_a_401_on_the_stream_itself_ends_the_watcher_without_a_traceback_a_retry(self):
        client = FakeClient()
        streams = []

        def capability_stream():
            streams.append(1)
            raise ApiError("Partyline HTTP 401")
            yield  # pragma: no cover - makes this a generator

        client.capability_stream = capability_stream
        server, _ = self.server(client)
        server._poll_stop = self.Stop(waits=99)
        with self.assertNoLogs("partyline.mcp.server", "WARNING"):
            server._poll_capabilities()
        self.assertTrue(server._revoked)
        self.assertEqual((len(streams), server._poll_stop.delays), (1, []))


class StreamParsingTests(unittest.TestCase):
    def test_a_line_that_is_not_a_revision_breaks_the_stream_rather_than_being_guessed_at(self):
        class Response:
            status = 200

            def __init__(self, lines):
                self.lines = iter(lines)

            def readline(self, _limit):
                return next(self.lines, b"")

        class Connection:
            def __init__(self, lines):
                self.sock, self.response, self.closed = unittest.mock.Mock(), Response(lines), False

            def connect(self):
                pass

            def request(self, *args, **kwargs):
                pass

            def getresponse(self):
                return self.response

            def close(self):
                self.closed = True

        for garbage in (b"not json\n", b"[1]\n", b'{"version": 7}\n'):
            client = PartylineClient.__new__(PartylineClient)
            client.connection = {"api": "http://127.0.0.1:1", "token": "secret"}
            client._active_lock, client._active_connections = threading.Lock(), set()
            client._interrupted = False
            connection = Connection([b'{"version": "epoch:1"}\n', garbage])
            client._origin = lambda connection=connection: connection
            stream = client.capability_stream()
            self.assertEqual(next(stream), "epoch:1")
            with self.subTest(garbage=garbage), self.assertRaisesRegex(ApiError, "invalid capability"):
                next(stream)
            self.assertTrue(connection.closed)
            self.assertEqual(client._active_connections, set())

    def test_a_target_revision_map_is_preserved_by_the_stream_client(self):
        class Response:
            status = 200

            def __init__(self):
                self.sent = False

            def readline(self, _limit):
                if self.sent:
                    return b""
                self.sent = True
                return b'{"version":"home:1","targets":{"line:1":"target:2"}}\n'

        class Connection:
            def __init__(self):
                self.sock, self.response = unittest.mock.Mock(), Response()

            def connect(self):
                pass

            def request(self, *args, **kwargs):
                pass

            def getresponse(self):
                return self.response

            def close(self):
                pass

        client = PartylineClient.__new__(PartylineClient)
        client.connection = {"api": "http://127.0.0.1:1", "token": "secret"}
        client._active_lock, client._active_connections = threading.Lock(), set()
        client._interrupted = False
        connection = Connection()
        client._origin = lambda: connection
        stream = client.capability_stream()
        self.assertEqual(next(stream), {"version": "home:1", "targets": {"line:1": "target:2"}})
        stream.close()
        self.assertEqual(client._active_connections, set())


class CapabilityStreamRoundtripTests(unittest.TestCase):
    """The real bridge client against the real route, server and shutdown path."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.db = Db(f"{self.directory.name}/stream.db")
        self.runtime = ChatRuntime(self.db)
        self.versions = self.runtime.capability_versions
        app = FastAPI()
        install_auth_guard(app, self.db)
        app.include_router(router_for(self.runtime))
        self.db.create_conversation("line", "Line")
        self.db.add_attachment("att-a", "line", "worker", "fake", ["fake"],
                               self.directory.name, "owner")
        self.db.set_attachment_status("att-a", "running", "owner")
        self.token = auth_store.ensure_api_token(self.db, "att-a")
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        self.port = listener.getsockname()[1]
        self.server = StreamClosingServer(uvicorn.Config(
            app, host="127.0.0.1", port=self.port, log_level="error"), self.versions.close)
        self.stopping = threading.Event()

        async def main_loop():
            await asyncio.to_thread(self.stopping.wait)

        self.server.main_loop = main_loop
        real_shutdown, real_sleep = self.server.shutdown, asyncio.sleep

        async def shutdown(sockets=None):
            # uvicorn's own drain loop sleeps 100 ms a pass; here each pass only yields.
            with patch("uvicorn.server.asyncio.sleep", new=lambda _seconds: real_sleep(0)):
                await real_shutdown(sockets=sockets)

        self.server.shutdown = shutdown
        started, real_startup = threading.Event(), self.server.startup

        async def startup(sockets=None):
            await real_startup(sockets=sockets)
            started.set()

        self.server.startup = startup
        self.thread = threading.Thread(
            target=self.server.run, kwargs={"sockets": [listener]}, daemon=True)
        self.thread.start()
        self.assertTrue(started.wait(5), "stream server did not start")

    def stop(self):
        self.server.should_exit = True
        self.stopping.set()
        self.thread.join(timeout=5)
        self.assertFalse(self.thread.is_alive(), "an open stream held the shutdown")

    def tearDown(self):
        self.stop()
        self.db.close()
        self.directory.cleanup()

    def client(self, token):
        client = PartylineClient.__new__(PartylineClient)
        client.connection = {"api": f"http://127.0.0.1:{self.port}", "token": token,
                             "conversation_id": "line"}
        client._active_lock = threading.Lock()
        client._active_connections = set()
        client._interrupted = False
        return client

    def follow(self, client):
        """Read the stream on a thread; a missing line fails the test instead of hanging it."""
        lines = queue.Queue()

        def read():
            try:
                for version in client.capability_stream():
                    lines.put(version)
                lines.put(StopIteration)
            except Exception as exc:
                lines.put(exc)

        threading.Thread(target=read, daemon=True).start()
        return lambda: lines.get(timeout=5)

    def test_revisions_are_pushed_and_a_stopping_server_ends_the_stream(self):
        following = self.follow(self.client(self.token))
        first = following()
        self.assertEqual(first["version"], self.versions.current("att-a"))
        self.db._exec("UPDATE attachments SET is_lead=1 WHERE id='att-a'")
        second = following()
        self.assertEqual(second["version"], self.versions.current("att-a"))
        self.assertNotEqual(second, first)
        self.stop()  # the stream is still open; shutdown must end it, not wait on it
        while (line := following()) is not StopIteration:
            self.assertIsInstance(line, dict)  # a revision pushed before the stop

    def test_the_stream_of_a_process_that_was_detached_ends(self):
        following = self.follow(self.client(self.token))
        self.assertIsInstance(following(), dict)
        self.db.set_attachment_status("att-a", "detached", "owner")
        while (line := following()) is not StopIteration:
            self.assertIsInstance(line, dict)
        self.assertEqual(self.versions._waiters, {})

    def test_the_bridge_can_abandon_an_idle_stream(self):
        client = self.client(self.token)
        following = self.follow(client)
        following()
        client.interrupt()
        self.assertIsNot(following(), None)
        with self.assertRaisesRegex(OSError, "shutting down"):
            next(client.capability_stream())

    def test_a_person_has_no_capability_stream(self):
        user = auth_store.create_user(
            self.db, "person@example.com", "person", auth_tokens.hash_password("test-password"))
        token = auth_tokens.create_access_token(auth_tokens.signing_secret(self.db), user["id"])
        outcome = self.follow(self.client(token))()
        self.assertIsInstance(outcome, ApiError)
        self.assertIn("403", str(outcome))


class CapabilityStreamDedupeTests(unittest.IsolatedAsyncioTestCase):
    """Streams publish only when the matching capabilities endpoint changes."""

    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.db = Db(f"{self.directory.name}/dedupe.db")
        self.runtime = ChatRuntime(self.db)
        self.versions = self.runtime.capability_versions
        self.db.create_conversation("root", "Root")
        self.db.create_conversation("alpha", "Alpha")
        self.db._exec("UPDATE conversations SET parent_id='root' WHERE id='alpha'")
        self.db.create_conversation("beta", "Beta")
        self.db.add_attachment("captain", "alpha", "captain", "fake", ["fake"],
                               self.directory.name, "owner")
        self.db._exec("UPDATE attachments SET is_lead=1 WHERE id='captain'")
        self.db.add_attachment("root-captain", "root", "root-captain", "fake", ["fake"],
                               self.directory.name, "owner")
        self.db._exec("UPDATE attachments SET is_lead=1 WHERE id='root-captain'")
        self.db.add_attachment("observer", "alpha", "observer", "fake", ["fake"],
                               self.directory.name, "owner", successor=True)
        self.db.add_attachment("unrelated", "beta", "unrelated", "fake", ["fake"],
                               self.directory.name, "owner")
        self._endpoint = router_for(self.runtime).routes[0].endpoint
        self.streams = {}
        self.initial_payloads = {}

    async def asyncTearDown(self):
        self.versions.close()
        self.db.close()
        self.directory.cleanup()

    async def open_stream(self, attachment_id, line, stream_key=None):
        from partyline.auth_guard import Principal
        request = SimpleNamespace(state=SimpleNamespace(principal=Principal(
            kind="machine", name=attachment_id, conv_id=line,
            attachment_id=attachment_id,
            is_lead=attachment_id in {"captain", "root-captain"})))
        response = await self._endpoint(request)
        iterator = response.body_iterator
        key = stream_key or attachment_id
        payload = json.loads(await anext(iterator))
        self.streams[key] = iterator
        self.initial_payloads[key] = payload
        return payload["version"]

    async def open_stream_payload(self, attachment_id, line, stream_key=None):
        await self.open_stream(attachment_id, line, stream_key)
        return self.initial_payloads[stream_key or attachment_id]

    async def test_starting_worker_pushes_only_to_capabilities_that_change(self):
        first = {ident: await self.open_stream(ident, line) for ident, line in (
            ("captain", "alpha"), ("observer", "alpha"), ("unrelated", "beta"))}
        reads = {ident: asyncio.create_task(anext(stream))
                 for ident, stream in self.streams.items()}

        self.db.add_attachment("worker", "alpha", "worker", "fake", ["fake"],
                               self.directory.name, "owner")

        captain_line = json.loads(await reads["captain"])
        self.assertNotEqual(captain_line["version"], first["captain"])
        await asyncio.sleep(0)  # let no-op streams consume the bump and re-arm
        self.assertFalse(reads["observer"].done())
        self.assertFalse(reads["unrelated"].done())
        reads["observer"].cancel()
        reads["unrelated"].cancel()
        await asyncio.gather(reads["observer"], reads["unrelated"], return_exceptions=True)

    async def test_detach_reaches_the_affected_captain_but_not_unrelated_lines(self):
        self.db.add_attachment("worker", "alpha", "worker", "fake", ["fake"],
                               self.directory.name, "owner")
        await self.open_stream("captain", "alpha")
        await self.open_stream("worker", "alpha")
        await self.open_stream("unrelated", "beta")
        captain_next = asyncio.create_task(anext(self.streams["captain"]))
        worker_next = asyncio.create_task(anext(self.streams["worker"]))
        unrelated_next = asyncio.create_task(anext(self.streams["unrelated"]))

        self.db.set_attachment_status("worker", "detached", "owner")
        captain = json.loads(await captain_next)
        self.assertEqual(captain["version"], self.versions.current("captain"))
        await asyncio.sleep(0)
        with self.assertRaises(StopAsyncIteration):
            await worker_next
        self.assertFalse(unrelated_next.done())
        unrelated_next.cancel()
        await asyncio.gather(unrelated_next, return_exceptions=True)

    async def test_captain_role_change_reaches_that_attachment(self):
        before = await self.open_stream("unrelated", "beta")
        waiting = asyncio.create_task(anext(self.streams["unrelated"]))
        self.db._exec("UPDATE attachments SET is_lead=1 WHERE id='unrelated'")
        pushed = json.loads(await waiting)
        self.assertNotEqual(pushed["version"], before)

    async def test_task_review_status_change_reaches_the_implementer(self):
        self.db.add_attachment("implementer", "alpha", "implementer", "fake", ["fake"],
                               self.directory.name, "owner")
        self.db._exec(
            "INSERT INTO task_reviews(conv_id,root_id,implementer_id,implementer_preset,policy,created_at) "
            "VALUES('alpha','root','implementer','fake','captain',0)")
        await self.open_stream("implementer", "alpha")
        waiting = asyncio.create_task(anext(self.streams["implementer"]))
        self.db._exec("UPDATE task_reviews SET status='in_review' WHERE conv_id='alpha'")
        pushed = json.loads(await waiting)
        self.assertEqual(pushed["version"], self.versions.current("implementer"))

    async def test_open_bridge_change_reaches_its_ambassador(self):
        await self.open_stream("unrelated", "beta")
        waiting = asyncio.create_task(anext(self.streams["unrelated"]))
        self.db._exec(
            "INSERT INTO line_bridges(id,a_conv_id,a_attachment_id,b_conv_id,b_attachment_id,"
            "opened_at,opened_by) VALUES('bridge','alpha','captain','beta','unrelated',0,'owner')")
        pushed = json.loads(await waiting)
        self.assertEqual(pushed["version"], self.versions.current("unrelated"))

    async def test_write_grant_noop_is_filtered_from_capability_stream(self):
        await self.open_stream("unrelated", "beta")
        waiting = asyncio.create_task(anext(self.streams["unrelated"]))
        self.db._exec("INSERT INTO conversation_write_grants(conv_id,path,granted_by,granted_at) "
                      "VALUES('beta','/tmp','owner',0)")
        await asyncio.sleep(0)
        self.assertFalse(waiting.done())  # the endpoint response does not include filesystem grants
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)

    async def test_target_line_permission_change_reaches_home_stream(self):
        from partyline.auth_guard import Principal
        from partyline.orchestrator_handles import capabilities_for
        from partyline.screen_capabilities import for_request
        request = SimpleNamespace(state=SimpleNamespace(principal=Principal(
            kind="machine", name="root-captain", conv_id="root",
            attachment_id="root-captain", is_lead=True)))
        before = for_request(self.runtime, self.db, request, "beta", capabilities_for)
        self.assertNotIn("read", before["actions"])
        await self.open_stream("root-captain", "root")
        waiting = asyncio.create_task(anext(self.streams["root-captain"]))

        self.db._exec("UPDATE conversations SET parent_id='root' WHERE id='beta'")

        pushed = json.loads(await waiting)
        after = for_request(self.runtime, self.db, request, "beta", capabilities_for)
        self.assertIn("read", after["actions"])
        self.assertEqual(after["capability_version"], pushed["targets"]["beta"])

    async def test_target_cache_uses_its_own_stream_revision(self):
        from partyline.auth_guard import Principal
        from partyline.mcp.client import PartylineClient
        from partyline.mcp.server import MCPServer
        from partyline.orchestrator_handles import capabilities_for
        from partyline.screen_capabilities import for_request
        from urllib.parse import parse_qs, urlsplit
        import partyline.capability_version_routes as routes

        request = SimpleNamespace(state=SimpleNamespace(principal=Principal(
            kind="machine", name="root-captain", conv_id="root",
            attachment_id="root-captain", is_lead=True)))
        home_state = for_request(self.runtime, self.db, request, None, capabilities_for)
        first = await self.open_stream_payload("root-captain", "root", "root-stream-1")
        second = await self.open_stream_payload("root-captain", "root", "root-stream-2")
        self.assertEqual(first, second)
        self.assertEqual(first["version"], home_state["capability_version"])

        client = PartylineClient.__new__(PartylineClient)
        client.connection = {"conversation_id": "root"}
        requests = []

        def fetch(method, path, payload=None, timeout=30):
            requests.append(path)
            conv_id = parse_qs(urlsplit(path).query).get("conv_id", [None])[0]
            return for_request(self.runtime, self.db, request, conv_id, capabilities_for)

        client.request = fetch
        bridge = MCPServer(client, io.StringIO())
        bridge._capability_version = home_state["capability_version"]
        bridge._state_signature = bridge._signature(home_state)
        self.assertTrue(bridge._accept_capability_update(first))
        self.assertIsNone(client.watch_version("beta"))  # first lookup is not yet in the stream map

        initial_target = client.capabilities("beta")
        self.assertNotIn("read", initial_target["actions"])
        for _ in range(3):
            client.capabilities("beta")
        self.assertEqual(len(requests), 1)  # four identical lookups, one HTTP request
        self.assertEqual(self.versions.current("root-captain"), first["version"])

        loop = asyncio.get_running_loop()
        snapshot_done = asyncio.Queue()
        original_snapshot = routes._capability_snapshot

        def counted_snapshot(*args):
            result = original_snapshot(*args)
            loop.call_soon_threadsafe(snapshot_done.put_nowait, True)
            return result

        with patch.object(routes, "_capability_snapshot", counted_snapshot):
            waits = [asyncio.create_task(anext(self.streams[key]))
                     for key in ("root-stream-1", "root-stream-2")]
            await asyncio.sleep(0)
            self.db._exec("INSERT INTO conversations(id,name,created_at,parent_id) "
                          "VALUES('unrelated','Unrelated',0,NULL)")
            await snapshot_done.get()
            await snapshot_done.get()
            await asyncio.sleep(0)
            self.assertFalse(any(wait.done() for wait in waits))
            for _ in range(3):
                client.capabilities("beta")
            self.assertEqual(len(requests), 1)

            self.db._exec("UPDATE conversations SET parent_id='root' WHERE id='beta'")
            updates = [json.loads(await wait) for wait in waits]
        self.assertEqual(updates[0]["version"], first["version"])
        self.assertEqual(updates[0]["targets"]["beta"], updates[1]["targets"]["beta"])
        self.assertNotEqual(updates[0]["targets"]["beta"], initial_target["capability_version"])
        self.assertTrue(bridge._accept_capability_update(updates[0]))
        refreshed = client.capabilities("beta")
        self.assertIn("read", refreshed["actions"])
        self.assertEqual(len(requests), 2)
        client.capabilities("beta")
        self.assertEqual(len(requests), 2)

    async def test_noop_bump_between_push_and_fetch_keeps_the_pushed_token(self):
        from partyline.auth_guard import Principal
        from partyline.orchestrator_handles import capabilities_for
        from partyline.screen_capabilities import for_request
        first = await self.open_stream("captain", "alpha")
        waiting = asyncio.create_task(anext(self.streams["captain"]))
        self.db.add_attachment("worker", "alpha", "worker", "fake", ["fake"],
                               self.directory.name, "owner")
        pushed = json.loads(await waiting)["version"]
        self.assertNotEqual(pushed, first)

        self.versions.bump_all()  # a second SQL invalidation with no capability change
        request = SimpleNamespace(state=SimpleNamespace(principal=Principal(
            kind="machine", name="captain", conv_id="alpha",
            attachment_id="captain", is_lead=True)))
        fetched = await asyncio.to_thread(
            for_request, self.runtime, self.db, request, None, capabilities_for)
        self.assertEqual(fetched["capability_version"], pushed)
        target_state = await asyncio.to_thread(
            for_request, self.runtime, self.db, request, "beta", capabilities_for)
        requests = []
        client = PartylineClient.__new__(PartylineClient)
        client.connection = {"conversation_id": "alpha"}
        client.watch_version = lambda _conv=None: target_state["capability_version"]
        client.watch_live = lambda: True
        client.request = lambda method, path: requests.append(path) or target_state
        for _ in range(4):
            client.capabilities("beta")
        self.assertEqual(len(requests), 1)

    async def test_each_stream_for_an_attachment_sends_a_real_change(self):
        first = await self.open_stream("captain", "alpha", "captain-1")
        second = await self.open_stream("captain", "alpha", "captain-2")
        self.assertEqual(first, second)
        waits = [asyncio.create_task(anext(self.streams[key]))
                 for key in ("captain-1", "captain-2")]
        self.db._exec("UPDATE attachments SET is_lead=0 WHERE id='captain'")
        pushed = [json.loads(await task)["version"] for task in waits]
        self.assertEqual(pushed[0], pushed[1])
        self.assertNotEqual(pushed[0], first)

    async def test_snapshot_ignores_archived_and_unfetched_lines(self):
        for index in range(60):
            ident = f"archived-{index}"
            self.db.create_conversation(ident, ident)
            self.db._exec("UPDATE conversations SET archived_at=1 WHERE id=?", (ident,))
        self.db.create_conversation("unfetched", "Unfetched")
        import partyline.capability_version_routes as routes
        loop = asyncio.get_running_loop()
        completed = asyncio.Event()
        original_snapshot, original_exec = routes._capability_snapshot, self.db._exec
        selects = []

        def counted_exec(statement, *args, **kwargs):
            if statement.lstrip().lower().startswith("select"):
                selects.append(statement)
            return original_exec(statement, *args, **kwargs)

        def counted_snapshot(runtime, request):
            result = original_snapshot(runtime, request)
            loop.call_soon_threadsafe(completed.set)
            return result

        self.db._exec = counted_exec
        with patch.object(routes, "_capability_snapshot", counted_snapshot):
            await self.open_stream("captain", "alpha")
            self.assertLess(len(selects), 250)
            completed.clear()
            waiting = asyncio.create_task(anext(self.streams["captain"]))
            await asyncio.sleep(0)  # arm the stream waiter before the write
            self.db._exec("DELETE FROM conversations WHERE id='unfetched'")
            await completed.wait()
            self.assertFalse(waiting.done())
            waiting.cancel()
            await asyncio.gather(waiting, return_exceptions=True)

    async def test_a_target_deleted_during_snapshot_is_reported_as_a_change(self):
        from partyline.auth_guard import Principal
        from partyline.orchestrator_handles import capabilities_for
        from partyline.screen_capabilities import for_request
        import partyline.capability_version_routes as routes

        request = SimpleNamespace(state=SimpleNamespace(principal=Principal(
            kind="machine", name="root-captain", conv_id="root",
            attachment_id="root-captain", is_lead=True)))
        for_request(self.runtime, self.db, request, "beta", capabilities_for)
        await self.open_stream("root-captain", "root")
        waiting = asyncio.create_task(anext(self.streams["root-captain"]))
        resolver = routes.capabilities_for
        removed = []

        def delete_before_resolve(db, actor, target):
            if target == "beta" and not removed:
                removed.append(target)
                self.db._exec("DELETE FROM conversations WHERE id='beta'")
            return resolver(db, actor, target)

        with patch.object(routes, "capabilities_for", delete_before_resolve):
            self.versions.bump_all()
            pushed = json.loads(await waiting)["targets"]["beta"]
        self.assertEqual(removed, ["beta"])
        self.assertNotEqual(pushed, self.initial_payloads["root-captain"]["targets"]["beta"])


if __name__ == "__main__":
    unittest.main()
