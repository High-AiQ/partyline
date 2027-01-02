"""``notify`` belongs to a captain on its own line, and to nobody else's process."""

import tempfile
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

from partyline.auth_guard import Principal
from partyline.db import Db
from partyline.hierarchy import set_parent
from partyline.machine_scope import allows, capability_state
from partyline.mcp import catalog, telemetry
from tests.orchestrator_fixture import TaskFixture

CAPTAIN = {"kind": "machine", "role": "lead", "is_lead": True, "actions": ["read", "write", "push_notify"]}
WORKER = {"kind": "machine", "role": "implementer", "is_lead": False, "actions": ["read", "write", "notify"]}


class CapabilityTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Db(f"{directory.name}/test.db")
        self.addCleanup(self.db.close)
        for name in ("root", "child"):
            self.db.create_conversation(name, name)
        set_parent(self.db, "child", "root")

    def test_people_and_the_lines_own_captain(self):
        captain = Principal("machine", "captain", conv_id="root", attachment_id="a", is_lead=True)
        worker = Principal("machine", "worker", conv_id="root", attachment_id="b")
        child = Principal("machine", "sub", conv_id="child", attachment_id="c", is_lead=True)
        self.assertTrue(allows(self.db, Principal("user", "person"), "child", "push_notify"))
        self.assertTrue(allows(self.db, captain, "root", "push_notify"))
        self.assertTrue(allows(self.db, child, "child", "push_notify"))
        self.assertFalse(allows(self.db, captain, "child", "push_notify"))
        self.assertFalse(allows(self.db, child, "root", "push_notify"))
        self.assertFalse(allows(self.db, worker, "root", "push_notify"))
        self.assertIn("push_notify", capability_state(self.db, captain)["actions"])
        self.assertFalse(allows(self.db, captain, "root", "notify"))  # reports: child lines only


class TaskLineTest(TaskFixture):
    async def test_a_task_line_never_pushes(self):
        await self.create()
        lead = replace(self.worker, is_lead=True)
        self.assertFalse(allows(self.db, lead, self.conv_id, "push_notify"))
        self.assertFalse(allows(self.db, self.captain, self.conv_id, "push_notify"))
        self.assertTrue(allows(self.db, self.captain, "root", "push_notify"))


class NotifyToolTest(unittest.TestCase):
    def test_listed_for_captains_only(self):
        self.assertIn("notify", {tool["name"] for tool in catalog.listed(CAPTAIN)})
        self.assertIsNone(catalog.door("notify", CAPTAIN))
        self.assertNotIn("notify", {tool["name"] for tool in catalog.every_tool(WORKER)})
        with self.assertRaisesRegex(ValueError, "not currently available"):
            catalog.dispatch(SimpleNamespace(home="line"), "notify", {"title": "t", "message": "m"}, WORKER)

    def test_its_calls_are_counted_by_name(self):
        self.assertIn("notify", telemetry.operation_names())

    def test_it_pushes_on_the_home_line(self):
        client = SimpleNamespace(home="line/1", request=Mock(return_value={"notified": True}))
        args = {"title": "t", "message": "m", "severity": "error", "data": {"n": 1}, "cooldown_minutes": 5}
        self.assertEqual(catalog.dispatch(client, "notify", args, CAPTAIN), {"notified": True})
        client.request.assert_called_once_with(
            "POST", "/api/conversations/line%2F1/notifications/push", args)
        for bad in ({"title": "t"}, {"title": "t", "message": "m", "severity": "loud"},
                    {"title": "t", "message": "m", "conv_id": "other"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                catalog.dispatch(client, "notify", bad, CAPTAIN)


if __name__ == "__main__":
    unittest.main()
