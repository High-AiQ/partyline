"""The bridge asks the server for capabilities only when something may have changed."""
import asyncio
import io
import json
import unittest
from types import SimpleNamespace

from partyline.mcp.client import ApiError, PartylineClient
from partyline.mcp.server import MCPServer
from partyline.screen_frames import ShareBuffer
from partyline.screen_requests import end_share
from partyline.screen_standing import update_mirror
from tests.test_mcp import FakeClient
from tests.window_grant_fixtures import WindowGrantFixture


class Versioned(FakeClient):
    """A server whose revision moves only when a test says so."""

    def __init__(self):
        super().__init__(actions=("read", "write"))
        self.version = 1
        self.refuse = None

    def capabilities(self, conv_id=None):
        self.requests.append(("CAP", conv_id))
        return {**self.state, "capability_version": f"e:{self.version}"}

    def request(self, method, path, payload=None):
        if self.refuse:
            raise ApiError(self.refuse)
        return super().request(method, path, payload)

    def stream(self, *versions):
        def capability_stream():
            yield from versions
        self.capability_stream = capability_stream


def call(server, ident):
    server.handle({"jsonrpc": "2.0", "id": ident, "method": "tools/call",
                   "params": {"name": "read_messages", "arguments": {"conv_id": "home"}}})


class BridgeCacheTests(unittest.TestCase):
    def bridge(self, client):
        server = MCPServer(client, io.StringIO())
        server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        return server

    def fetches(self, client):
        return client.requests.count(("CAP", None))

    def live(self, server, version="e:1"):
        server._pushed_version, server._stream_live = version, True

    def test_calls_make_no_request_while_the_stream_reports_no_change(self):
        client = Versioned()
        server = self.bridge(client)
        self.live(server)
        for ident in range(2, 12):
            call(server, ident)
            server.handle({"jsonrpc": "2.0", "id": 50 + ident, "method": "tools/list"})
        self.assertEqual(self.fetches(client), 1)  # the first listing only

    def test_without_a_live_stream_every_call_asks_the_server(self):
        client = Versioned()
        server = self.bridge(client)
        for ident in range(2, 5):
            call(server, ident)
        self.assertEqual(self.fetches(client), 4)

    def test_a_pushed_version_costs_exactly_one_read(self):
        client = Versioned()
        server = self.bridge(client)
        client.version = 2
        client.stream("e:1", "e:2", "e:2")
        server._follow_stream()
        self.assertEqual(self.fetches(client), 2)  # e:1 was already read; e:2 once
        server._stream_live = True  # the follower re-arms while its stream is up
        call(server, 2)
        call(server, 3)
        self.assertEqual(self.fetches(client), 2)

    def test_losing_the_stream_ends_the_cache_until_a_reconnect_delivers(self):
        client = Versioned()
        server = self.bridge(client)
        client.stream("e:1")
        server._follow_stream()  # delivered one line, then the stream ended
        self.assertFalse(server._stream_live)
        call(server, 2)
        self.assertEqual(self.fetches(client), 2)
        # The reconnect's first line is the revision just read: nothing to fetch.
        seen = []

        def capability_stream():
            yield "e:1"
            seen.append(self.fetches(client))
            call(server, 3)
            yield "e:1"

        client.capability_stream = capability_stream
        server._follow_stream()
        self.assertEqual(seen, [2])
        self.assertEqual(self.fetches(client), 2)

    def test_the_watcher_and_a_call_share_one_read_of_a_pushed_revision(self):
        import threading
        client = Versioned()
        server = self.bridge(client)
        client.version = 2
        server._pushed_version, server._stream_live = "e:2", True
        entered, release = threading.Event(), threading.Event()
        real = client.capabilities

        def held(conv_id=None):
            entered.set()
            release.wait(5)
            return real(conv_id)

        client.capabilities = held
        call_thread = threading.Thread(target=call, args=(server, 2))
        call_thread.start()
        self.assertTrue(entered.wait(5))  # the call is reading e:2
        watcher = threading.Thread(target=server._refresh_signature)
        watcher.start()  # the watcher wants the same revision and must wait for that read
        release.set()
        call_thread.join(5)
        watcher.join(5)
        self.assertEqual(self.fetches(client), 2)  # the listing, then one read of e:2

    def test_a_refused_operation_makes_the_next_call_ask_again(self):
        client = Versioned()
        server = self.bridge(client)
        self.live(server)
        client.refuse = "Partyline HTTP 403"
        call(server, 2)
        self.assertIsNone(server._valid_version())
        client.refuse = None
        call(server, 3)
        self.assertEqual(self.fetches(client), 2)

    def test_a_401_marks_the_credential_revoked(self):
        client = Versioned()
        server = self.bridge(client)
        self.live(server)
        client.refuse = "Partyline HTTP 401"
        call(server, 2)
        self.assertTrue(server._revoked)
        call(server, 3)
        self.assertEqual(self.fetches(client), 1)
        self.assertTrue(json.loads(server.output.getvalue().splitlines()[-1])["result"]["isError"])

    def test_another_lines_capabilities_are_kept_for_one_revision(self):
        client = PartylineClient.__new__(PartylineClient)
        client.connection = {"conversation_id": "home"}
        version, asked = ["e:1"], []

        def request(method, path, payload=None, timeout=30):
            asked.append(path)
            return {"capability_version": version[0], "target_conv_id": "child", "actions": ["read"]}

        client.request, client.watch_version = request, lambda _conv=None: version[0]
        client.watch_live = lambda: True
        for _ in range(3):
            self.assertEqual(client.capabilities("child")["actions"], ["read"])
        self.assertEqual(len(asked), 1)
        version[0] = "e:2"
        client.capabilities("child")
        self.assertEqual(len(asked), 2)
        client.watch_version = lambda _conv=None: None  # no live stream: never trusted
        client.watch_live = lambda: False
        client.capabilities("child")
        client.capabilities("child")
        self.assertEqual(len(asked), 4)

    def test_a_ref_is_never_kept(self):
        client = PartylineClient.__new__(PartylineClient)
        client.connection = {"conversation_id": "home"}
        asked = []

        def request(method, path, payload=None, timeout=30):
            asked.append(path)
            return {"capability_version": "e:1", "target_conv_id": "line-id", "actions": []}

        client.request, client.watch_version = request, lambda _conv=None: "e:1"
        client.capabilities("task-tag")
        client.capabilities("task-tag")
        self.assertEqual(len(asked), 2)

    def test_a_server_epoch_change_drops_other_line_cache_entries(self):
        client = PartylineClient.__new__(PartylineClient)
        client.connection = {"conversation_id": "home"}
        epoch = ["old"]
        target_versions = {}
        target_requests = []
        old_state = {"capability_version": "old:denial", "target_conv_id": "child", "actions": []}
        new_state = {"capability_version": "new:grant", "target_conv_id": "child", "actions": ["read"]}
        home_state = {"capability_version": "new:home", "target_conv_id": "home", "actions": []}

        def request(method, path, payload=None, timeout=30):
            if "conv_id=child" in path:
                target_requests.append(path)
                return old_state if epoch[0] == "old" else new_state
            return {**home_state, "capability_version": f"{epoch[0]}:home"}

        client.request = request
        def watch_version(conv_id=None):
            return target_versions.get(conv_id) if conv_id else f"{epoch[0]}:home"
        client.watch_version = watch_version
        client.watch_live = lambda: True
        client.watch_epoch = lambda: epoch[0]
        bridge = MCPServer(client, io.StringIO())
        bridge._capability_version = "old:home"
        self.assertTrue(bridge._accept_capability_update({"version": "old:home", "targets": {}}))
        self.assertEqual(client.capabilities("child")["actions"], [])
        for _ in range(2):
            client.capabilities("child")
        self.assertEqual(len(target_requests), 1)

        epoch[0] = "new"
        self.assertTrue(bridge._accept_capability_update({"version": "new:home", "targets": {}}))
        self.assertEqual(client.capabilities("child")["actions"], ["read"])
        for _ in range(2):
            client.capabilities("child")
        self.assertEqual(len(target_requests), 2)

    def test_a_target_response_in_flight_across_epoch_change_is_not_cached(self):
        client = PartylineClient.__new__(PartylineClient)
        client.connection = {"conversation_id": "home"}
        epoch = ["old"]
        target_requests = []
        old_state = {"capability_version": "old:denial", "target_conv_id": "child", "actions": []}
        new_state = {"capability_version": "new:grant", "target_conv_id": "child", "actions": ["read"]}

        def request(method, path, payload=None, timeout=30):
            target_requests.append(path)
            if len(target_requests) == 1:
                epoch[0] = "new"  # reconnect while the old target GET is returning
                return old_state
            return new_state

        client.request = request
        client.watch_version = lambda _conv=None: None
        client.watch_live = lambda: True
        client.watch_epoch = lambda: epoch[0]
        stale = client.capabilities("child")
        self.assertEqual(stale["actions"], [])
        self.assertEqual(client.capabilities("child")["actions"], ["read"])
        self.assertEqual(client.capabilities("child")["actions"], ["read"])
        self.assertEqual(len(target_requests), 2)


class SnapshotTests(unittest.TestCase):
    def test_a_read_labels_the_live_role_not_the_one_the_middleware_saw(self):
        import tempfile
        from partyline.auth_guard import Principal
        from partyline.capability_versions import CapabilityVersions
        from partyline.db import Db
        from partyline.machine_scope import capability_state
        from partyline.screen_capabilities import for_request
        with tempfile.TemporaryDirectory() as directory:
            db = Db(f"{directory}/caps.db")
            db.create_conversation("line", "Line")
            db.add_attachment("att", "line", "worker", "fake", ["fake"], directory, "owner")
            runtime = SimpleNamespace(db=db, capability_versions=CapabilityVersions(db))
            stale = Principal(kind="machine", name="worker", conv_id="line", attachment_id="att",
                              is_lead=False)
            db._exec("UPDATE attachments SET is_lead=1 WHERE id='att'")  # a handover after the guard ran
            request = SimpleNamespace(state=SimpleNamespace(principal=stale))
            state = for_request(runtime, db, request, None, capability_state)
            self.assertTrue(state["is_lead"])
            self.assertEqual(state["role"], "lead")
            db.close()


class RevisionTests(unittest.TestCase):
    def test_a_task_status_or_reviewer_change_pushes_a_revision_but_other_task_writes_do_not(self):
        from partyline.capability_versions import CapabilityVersions
        versions = CapabilityVersions()
        for statement, moves in (
                ("UPDATE task_reviews SET status='in_review' WHERE conv_id='a'", True),
                ("UPDATE task_reviews SET reviewer_id='r',sha='x' WHERE conv_id='a'", True),
                ("UPDATE task_reviews SET status_pre_idle='x' WHERE conv_id='a'", False),
                ("UPDATE task_reviews SET reviewer_nudged=1 WHERE conv_id='a'", False)):
            before = versions.current("att")
            versions.changed_by_sql(statement)
            self.assertEqual(versions.current("att") != before, moves, statement)


class LineScopedBumpTests(WindowGrantFixture, unittest.IsolatedAsyncioTestCase):
    def revisions(self):
        versions = self.runtime.capability_versions
        for ident in ("a", "peer", "b"):
            versions._remember_attachment(ident)
        return {ident: versions.generation(ident) for ident in ("a", "peer", "b")}

    def active_share(self, conv_id):
        share = ShareBuffer("share-" + conv_id, conv_id, self.device["id"], self.owner["id"], "person",
                            {"x": 0, "y": 0, "width": 1, "height": 1}, status="active")
        self.hub.shares[conv_id] = share
        return share

    async def test_one_screen_event_wakes_only_that_lines_streams(self):
        versions = self.runtime.capability_versions
        before = self.revisions()
        waiting = {ident: asyncio.create_task(versions.wait_for_change(ident, before[ident]))
                   for ident in before}
        await asyncio.sleep(0)
        end_share(self.hub, self.active_share("alpha"))
        await asyncio.gather(waiting["a"], waiting["peer"])
        self.assertTrue(waiting["a"].done() and waiting["peer"].done())  # both on line alpha
        self.assertFalse(waiting["b"].done())  # line beta heard nothing
        after = self.revisions()
        self.assertEqual(after["b"], before["b"])
        self.assertNotEqual(after["a"], before["a"])
        waiting["b"].cancel()

    async def test_attachment_insert_scopes_to_its_line_and_ancestor_lines(self):
        self.db._exec("UPDATE conversations SET parent_id='paired' WHERE id='alpha'")
        self.db.add_attachment("parent", "paired", "parent", "raw", ["shell"], "/tmp", "activation-parent")
        self.runtime.capability_versions._remember_attachment("parent")
        before = {**self.revisions(), "parent": self.runtime.capability_versions.generation("parent")}
        self.db.add_attachment("new", "alpha", "new", "raw", ["shell"], "/tmp", "activation-new")
        after = {**self.revisions(), "parent": self.runtime.capability_versions.generation("parent")}
        self.assertNotEqual(after["a"], before["a"])
        self.assertNotEqual(after["peer"], before["peer"])
        self.assertNotEqual(after["parent"], before["parent"])
        self.assertEqual(after["b"], before["b"])

    async def test_conversation_insert_scopes_to_the_parent_subtree(self):
        before = self.revisions()
        self.db._exec("INSERT INTO conversations(id,name,created_at,parent_id) "
                      "VALUES('child','Child',0,'alpha')")
        after = self.revisions()
        self.assertNotEqual(after["a"], before["a"])
        self.assertNotEqual(after["peer"], before["peer"])
        self.assertEqual(after["b"], before["b"])

    async def test_write_grant_change_scopes_to_its_line(self):
        before = self.revisions()
        self.db._exec("INSERT INTO conversation_write_grants(conv_id,path,granted_by,granted_at) "
                      "VALUES('alpha','/tmp','owner',0)")
        after = self.revisions()
        self.assertNotEqual(after["a"], before["a"])
        self.assertNotEqual(after["peer"], before["peer"])
        self.assertEqual(after["b"], before["b"])

    async def test_or_scoped_attachment_update_bumps_every_affected_attachment(self):
        versions = self.runtime.capability_versions
        versions._remember_attachment("a")
        versions._remember_attachment("b")
        before = {ident: versions.generation(ident) for ident in ("a", "b")}
        self.db._exec("UPDATE attachments SET is_lead=1 WHERE id='a' OR id='b'")
        after = {ident: versions.generation(ident) for ident in ("a", "b")}
        self.assertNotEqual(after["a"], before["a"])
        self.assertNotEqual(after["b"], before["b"])

    async def test_multirow_attachment_insert_bumps_every_affected_line(self):
        before = self.revisions()
        self.db._exec(
            "INSERT INTO attachments(id,conv_id,name,adapter,command,cwd,status,runtime_owner,"
            "last_seen,created_at) VALUES('new-a','alpha','new-a','raw','[]','/tmp','starting','a',0,0),"
            "('new-b','beta','new-b','raw','[]','/tmp','starting','b',0,0)")
        after = self.revisions()
        self.assertNotEqual(after["a"], before["a"])
        self.assertNotEqual(after["b"], before["b"])

    async def test_attachment_upsert_bumps_broadly_when_it_can_move_lines(self):
        before = self.revisions()
        self.db._exec(
            "INSERT INTO attachments(id,conv_id,name,adapter,command,cwd,status,runtime_owner,"
            "last_seen,created_at) VALUES('a','beta','a','fake','[]','/tmp','running','owner',0,0) "
            "ON CONFLICT(id) DO UPDATE SET conv_id=excluded.conv_id")
        after = self.revisions()
        self.assertNotEqual(after["a"], before["a"])
        self.assertNotEqual(after["b"], before["b"])

    async def test_the_share_is_gone_before_its_revision_is_published(self):
        from unittest.mock import patch
        seen = []

        def publish(runtime, conv_ids):
            seen.append(("alpha" in self.hub.shares, share.status))

        share = self.active_share("alpha")
        with patch("partyline.capability_scope.bump_lines", publish):
            end_share(self.hub, share)
        self.assertEqual(seen, [(False, "stopped")])

    async def test_a_share_that_never_went_active_wakes_nobody(self):
        before = self.revisions()
        share = self.active_share("alpha")
        share.status = "waiting"
        end_share(self.hub, share)
        self.assertEqual(self.revisions(), before)

    async def test_an_unchanged_window_access_report_wakes_nobody(self):
        before = self.revisions()
        await update_mirror(self.hub, self.device, {"type": "window_access_changed", "enabled": True})
        self.assertEqual(self.revisions(), before)

    async def test_a_window_access_change_wakes_the_devices_lines_only(self):
        before = self.revisions()
        await update_mirror(self.hub, self.device, {"type": "window_access_changed", "enabled": False})
        after = self.revisions()
        self.assertNotEqual(after["a"], before["a"])
        self.assertEqual(after["b"], before["b"])

    async def test_a_reconnect_changing_nothing_wakes_nobody_but_a_connection_wakes_its_lines(self):
        from partyline.capability_scope import device_moved
        before = self.revisions()
        device_moved(self.hub, self.device, dict(self.device))
        self.assertEqual(self.revisions(), before)
        device_moved(self.hub, self.device)
        after = self.revisions()
        self.assertNotEqual(after["a"], before["a"])
        self.assertEqual(after["b"], before["b"])

    async def test_revoking_a_standing_computer_wakes_the_lines_it_served(self):
        from unittest.mock import AsyncMock
        self.device["socket"].close = AsyncMock()
        before = self.revisions()
        response = await self.client.delete(f"/api/screen/devices/{self.device['id']}",
                                            headers=self.human(self.owner))
        self.assertEqual(response.status_code, 200, response.text)
        after = self.revisions()
        self.assertNotEqual(after["a"], before["a"])  # its scope was read before it was revoked
        self.assertEqual(after["b"], before["b"])


if __name__ == "__main__":
    unittest.main()
