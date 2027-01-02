"""Which cron tools a process is offered, and the request each one makes."""

import unittest

from partyline.mcp import catalog, tools_cron
from partyline.mcp.client import ApiError

CAPTAIN = {"kind": "machine", "role": "lead", "is_lead": True, "parent_id": None,
           "actions": ["read", "write", "assign", "cron_manage"]}
WORKER = {"kind": "machine", "role": "attachment", "is_lead": False, "parent_id": "root",
          "actions": ["read", "write", "cron_report"], "desktop_blocked": True}
PLAIN = WORKER | {"actions": ["read", "write"], "desktop_blocked": False}


class Client:
    home = "line/1"

    def __init__(self):
        self.sent = []

    def request(self, method, path, body=None):
        self.sent.append((method, path, body))
        return {"ok": True}


class CronMcpTest(unittest.TestCase):
    def names(self, state):
        return {tool["name"] for tool in catalog.listed(state)}

    def test_each_role_is_offered_only_its_own_tools(self):
        self.assertIn("cron_report", self.names(WORKER))
        self.assertIsNone(catalog.guide_entry(WORKER, "desktop_request"))
        self.assertIsNotNone(catalog.guide_entry(PLAIN, "desktop_request"))
        self.assertNotIn("cron_report", self.names(PLAIN) | self.names(CAPTAIN))
        door = next(tool for tool in catalog.listed(CAPTAIN) if tool["name"] == "captain")
        for name in tools_cron.OPERATIONS:
            self.assertIn(name, door["description"])
            self.assertIsNone(catalog.guide_entry(WORKER, name))
            with self.assertRaises(ApiError):
                tools_cron.call(Client(), name, {}, WORKER)

    def test_instructions_are_named_as_markdown(self):
        for name in ("cron_create", "cron_update"):
            tool = catalog.guide_entry(CAPTAIN, name)
            self.assertIn("instructions must be Markdown", tool["description"])
            self.assertIn("Markdown", tool["inputSchema"]["properties"]["instructions"]["description"])
            self.assertNotIn("command", tool["inputSchema"]["properties"])

    def test_requests(self):
        create = {"name": "n", "schedule": "@daily", "preset": "p", "instructions": "# Do"}
        base = "/api/conversations/line%2F1/crons"
        for op, args, expected in (
                ("cron_list", {}, ("GET", base, None)),
                ("cron_create", create, ("POST", base, create)),
                ("cron_update", {"job_id": "j", "schedule": "@hourly"},
                 ("PUT", f"{base}/j", {"schedule": "@hourly"})),
                ("cron_toggle", {"job_id": "j", "enabled": False},
                 ("POST", f"{base}/j/toggle", {"enabled": False})),
                ("cron_run_now", {"job_id": "j"}, ("POST", f"{base}/j/run", {"dry_run": False})),
                ("cron_runs", {"job_id": "j"}, ("GET", f"{base}/j/runs?limit=25", None)),
                ("cron_get_report", {"job_id": "j", "run_id": "r"}, ("GET", f"{base}/j/runs/r", None))):
            with self.subTest(op=op):
                client = Client()
                catalog.dispatch(client, "captain", {"op": op, "args": args}, CAPTAIN)
                self.assertEqual(client.sent, [expected])
        client = Client()
        report = {"status": "success", "summary": "ok"}
        catalog.dispatch(client, "cron_report", report, WORKER)
        self.assertEqual(client.sent, [("POST", "/api/conversations/line%2F1/cron-report", report)])

    def test_a_captain_cannot_pass_a_command(self):
        with self.assertRaises(ValueError):
            tools_cron.call(Client(), "cron_update", {"job_id": "j", "command": "x"}, CAPTAIN)
