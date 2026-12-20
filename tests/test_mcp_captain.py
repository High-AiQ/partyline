import io
import json
import unittest
from unittest.mock import Mock

from partyline.mcp.client import ApiError, PartylineClient
from partyline.mcp.server import MCPServer
from partyline.mcp import tools_captain
from partyline.mcp.captain_schemas import validate as validate_captain_args


class Client:
    def __init__(self):
        self.home = "home"
        self.connection = {"api": "http://127.0.0.1", "attachment_id": "att"}
        self.state = {"kind": "machine", "role": "lead", "is_lead": True,
                      "conv_id": "home", "attachment_id": "att",
                      "actions": ["read", "assign", "write", "attach", "close",
                                  "create_child", "appoint_lead", "archive", "accept",
                                  "read_reports", "chapter"]}
        self.target = {**self.state, "conv_id": "child"}
        self.calls = []

    def capabilities(self, conv_id=None):
        if conv_id and conv_id != self.home:
            return self.target
        return self.state

    def request(self, method, path, payload=None):
        self.calls.append((method, path, payload))
        if path.endswith("/children"):
            return [{"id": "child"}]
        return {"ok": True}


class CaptainToolTests(unittest.TestCase):
    def test_request_write_set_mcp_schema_accepts_a_path_list(self):
        args = {"conv_id": "child", "paths": ["/repo/a", "/repo/b"]}
        self.assertEqual(validate_captain_args("request_write_set", args), args)
        with self.assertRaisesRegex(ValueError, "none of these paths were filed"):
            validate_captain_args("request_write_set", {
                "conv_id": "child", "paths": [f"/repo/{n}" for n in range(33)]})
        with self.assertRaisesRegex(ValueError, "provide paths"):
            validate_captain_args("request_write_set", {"conv_id": "child"})

    def test_dispatcher_is_always_listed_and_named_tools_follow_live_lead(self):
        client = Client()
        self.assertIn("captain", {tool["name"] for tool in tools_captain.tool_list(client.state)})
        self.assertIn("attach_worker", {tool["name"] for tool in tools_captain.tool_list(client.state)})
        worker = {**client.state, "role": "implementer", "is_lead": False}
        self.assertEqual([tool["name"] for tool in tools_captain.tool_list(worker)], ["captain"])

    def test_attach_worker_forwards_raw_count_flag(self):
        client = Client()
        client.target["actions"] = ["attach_emitter", "close"]
        for value in (True, False):
            tools_captain.call(client, "attach_worker", {
                "conv_id": "child", "name": "helper", "adapter": "raw",
                "command": "cat", "counts_toward_total": value}, client.state)
            self.assertEqual(client.calls[-1], (
                "POST", "/api/conversations/child/attachments",
                {"name": "helper", "adapter": "raw", "command": "cat",
                 "counts_toward_total": value}))

    def test_emitter_operations_are_available_when_ordinary_staffing_is_unavailable(self):
        client = Client()
        client.target["actions"] = ["attach_emitter", "close"]
        self.assertIn("attach_worker", tools_captain.permitted(client.target))
        client.request = Mock(side_effect=[
            [{"name": "monitor", "adapter": "fake", "command": "run", "emitter": True}],
            {"id": "aux", "emitter": True, "command": ["run"]},
            {"attachments": [{"id": "aux", "status": "detached", "emitter": True}]},
            {"id": "aux", "emitter": True, "command": ["run"]},
        ])
        attach = tools_captain.call(client, "attach_worker", {
            "conv_id": "child", "name": "events", "adapter": "fake", "preset_name": "monitor",
            "staffing_role": "emitter",
        }, client.state)
        self.assertEqual(attach, {"id": "aux", "emitter": True})
        resumed = tools_captain.call(client, "captain", {"op": "resume_worker", "args": {
            "conv_id": "child", "attachment_id": "aux",
        }}, client.state)
        self.assertEqual(resumed, attach)
        client.request.assert_called_with("POST", "/api/attachments/aux/resume")

    def test_resume_worker_checks_target_scope_and_roster_before_resuming(self):
        client = Client()
        client.target["actions"] = ["read"]
        args = {"op": "resume_worker", "args": {"conv_id": "child", "attachment_id": "other-line-id"}}
        with self.assertRaisesRegex(ApiError, "not authorized for that target line"):
            tools_captain.call(client, "captain", args, client.state)
        self.assertEqual(client.calls, [])

        client.target["actions"] = ["read", "close", "attach_emitter"]
        client.request = Mock(return_value={"attachments": [{"id": "child-id", "emitter": True}]})
        with self.assertRaisesRegex(ApiError, "attachment id is not on the target line"):
            tools_captain.call(client, "captain", args, client.state)
        client.request.assert_called_once_with("GET", "/api/conversations/child")

    def test_new_chapter_runs_through_the_captain_door_on_the_home_line(self):
        client = Client()
        self.assertIn("new_chapter", {t["name"] for t in tools_captain.tool_list(client.state)})
        tools_captain.call(client, "captain", {"op": "new_chapter", "args": {
            "conv_id": "home", "name": "Next act"}}, client.state)
        self.assertEqual(client.calls[-1],
                         ("POST", "/api/conversations/home/chapter", {"name": "Next act"}))
        tools_captain.call(client, "new_chapter", {"conv_id": "home"}, client.state)
        self.assertEqual(client.calls[-1], ("POST", "/api/conversations/home/chapter", {}))
        client.target["actions"] = ["read"]  # another line, no chapter right there
        with self.assertRaisesRegex(Exception, "not authorized"):
            tools_captain.call(client, "new_chapter", {"conv_id": "child"}, client.state)
        lacking = {**client.state, "actions": [a for a in client.state["actions"] if a != "chapter"]}
        self.assertNotIn("new_chapter", {t["name"] for t in tools_captain.tool_list(lacking)})

    def test_attach_worker_forwards_preset_overrides(self):
        client = Client()
        original = client.request

        def request(method, path, payload=None):
            if path == '/api/presets':
                return [{'name': 'luna', 'adapter': 'codex', 'command': 'wrapper'}]
            return original(method, path, payload)

        client.request = request
        tools_captain.call(client, 'attach_worker', {
            'conv_id': 'child', 'name': 'worker', 'adapter': 'codex', 'preset_name': 'luna',
            'model': 'new', 'effort': 'medium'}, client.state)
        self.assertEqual(client.calls[-1], ('POST', '/api/conversations/child/attachments', {
            'name': 'worker', 'adapter': 'codex', 'command': 'wrapper', 'preset_name': 'luna',
            'model': 'new', 'effort': 'medium'}))

    def test_attach_worker_forwards_successor(self):
        client = Client()
        tools_captain.call(client, "attach_worker", {
            "conv_id": "home", "name": "next", "adapter": "raw", "successor": True}, client.state)
        self.assertTrue(client.calls[-1][2]["successor"])

    def test_unknown_dispatch_is_rejected_without_api_call(self):
        client = Client()
        with self.assertRaisesRegex(ValueError, "unknown captain"):
            tools_captain.call(client, "captain", {"op": "DELETE", "args": {
                "path": "/api/conversations/home"}}, client.state)
        self.assertEqual(client.calls, [])

    def test_dispatcher_reaches_task_operations_a_client_that_never_relists_cannot_see(self):
        client = Client()
        root = {**client.state, "actions": [*client.state["actions"], "create_task", "tasks"]}
        fallback = tools_captain.guide(root)["fallback"]["inputSchema"]
        self.assertIn("create_task", fallback["properties"]["op"]["enum"])
        tools_captain.call(client, "captain", {"op": "create_task", "args": {
            "name": "slice", "goal": "build it", "implementer": "builder"}}, root)
        self.assertEqual(client.calls[-1][:2], ("POST", "/api/conversations/home/tasks"))
        with self.assertRaisesRegex(ApiError, "available to the root captain"):
            tools_captain.call(client, "captain", {"op": "create_task", "args": {
                "name": "slice", "goal": "build it", "implementer": "builder"}}, client.state)

    def test_share_ref_schema_authorization_and_fixed_route(self):
        client = Client()
        root = {**client.state, "actions": [*client.state["actions"], "message_task"]}
        self.assertIn("share_ref", {tool["name"] for tool in tools_captain.tool_list(root)})
        self.assertNotIn("share_ref", {tool["name"] for tool in tools_captain.tool_list(client.state)})
        tools_captain.call(client, "share_ref", {
            "conv_id": "task id", "ref_or_sha": "captain-saved", "name": "rescued",
            "repository": "/work/backend", "replace": True}, root)
        self.assertEqual(client.calls[-1], (
            "POST", "/api/conversations/task%20id/task/share-ref",
            {"ref_or_sha": "captain-saved", "name": "rescued",
             "repository": "/work/backend", "replace": True}))
        client.target = {**client.target, "actions": ["read"]}
        with self.assertRaisesRegex(ApiError, "not authorized"):
            tools_captain.call(client, "share_ref", {
                "conv_id": "child", "ref_or_sha": "HEAD", "name": "saved"}, root)
        with self.assertRaisesRegex(ValueError, "missing required field.*name"):
            tools_captain.call(client, "share_ref", {
                "conv_id": "child", "ref_or_sha": "HEAD"}, root)
        self.assertEqual(len(client.calls), 1)

    def test_dispatcher_denies_non_lead_and_target_line_authorization(self):
        client = Client()
        worker = {**client.state, "role": "implementer", "is_lead": False}
        with self.assertRaisesRegex(ApiError, "not a line captain"):
            tools_captain.call(client, "captain", {"op": "set_goal", "args": {
                "conv_id": "home", "goal": "x"}}, worker)
        client.target = {**client.target, "actions": ["read"]}
        with self.assertRaisesRegex(ApiError, "not authorized"):
            tools_captain.call(client, "captain", {"op": "set_goal", "args": {
                "conv_id": "child", "goal": "x"}}, client.state)
        self.assertEqual(client.calls, [])

    def test_docs_read_remains_captain_only_when_workers_use_guide(self):
        client = Client()
        worker = {**client.state, "role": "implementer", "is_lead": False}
        with self.assertRaisesRegex(ApiError, "not a line captain"):
            tools_captain.call(client, "captain", {"op": "docs_read", "args": {
                "category": "captaining"}}, worker)
        self.assertEqual(client.calls, [])

    def test_demoted_cached_named_tool_is_denied_without_side_effect(self):
        client = Client()
        out = io.StringIO()
        server = MCPServer(client, out)
        client.state = {**client.state, "role": "implementer", "is_lead": False}
        server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "captain", "arguments": {"op": "set_goal", "args": {
                "conv_id": "home", "goal": "no"}}}})
        answer = json.loads(out.getvalue())["result"]
        self.assertTrue(answer["isError"])
        self.assertEqual(client.calls, [])

    def test_revoked_credential_while_connected_blocks_dispatch(self):
        client = Client()
        out = io.StringIO()
        server = MCPServer(client, out)
        client.capabilities = lambda *_args: (_ for _ in ()).throw(ApiError("Partyline HTTP 401"))
        server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "captain", "arguments": {"op": "set_goal", "args": {
                "conv_id": "home", "goal": "no"}}}})
        self.assertTrue(server._revoked)
        self.assertEqual(client.calls, [])

    def test_reports_use_lead_dispatcher_with_live_scope_and_schema(self):
        client = Client()
        client.state["actions"].append("notify")
        names = [tool["name"] for tool in tools_captain.tool_list(client.state)]
        self.assertEqual(names.count("reports"), 1)
        tools_captain.call(client, "captain", {"op": "reports", "args": {
            "operation": "list"}}, client.state)
        tools_captain.call(client, "reports", {"operation": "post", "body": "status",
            "notify": True}, client.state)
        self.assertEqual(client.calls[-2:], [
            ("GET", "/api/conversations/home/reports", None),
            ("POST", "/api/conversations/home/reports", {"body": "status", "notify": True}),
        ])
        with self.assertRaisesRegex(ValueError, "allowed length"):
            tools_captain.call(client, "captain", {"op": "reports", "args": {
                "operation": "post", "body": "x" * 2001}}, client.state)
        denied = {**client.state, "actions": ["read", "report"]}
        with self.assertRaisesRegex(ApiError, "cannot read"):
            tools_captain.call(client, "captain", {"op": "reports", "args": {
                "operation": "list"}}, denied)
        with self.assertRaisesRegex(ApiError, "cannot post"):
            tools_captain.call(client, "captain", {"op": "reports", "args": {
                "operation": "post", "body": "status", "notify": True}}, denied)

    def test_reports_get_and_paged_list_reach_fixed_routes(self):
        client = Client()
        tools_captain.call(client, "captain", {"op": "reports", "args": {
            "operation": "list", "limit": 5, "before_id": 9}}, client.state)
        tools_captain.call(client, "reports", {"operation": "get", "report_id": 7}, client.state)
        self.assertEqual(client.calls[-2:], [
            ("GET", "/api/conversations/home/reports?limit=5&before_id=9", None),
            ("GET", "/api/conversations/home/reports/7", None),
        ])
        with self.assertRaisesRegex(ValueError, "report_id is required"):
            tools_captain.call(client, "reports", {"operation": "get"}, client.state)

    def test_ack_report_accepts_own_and_captained_child_conv_ids(self):
        client = Client()
        tools_captain.call(client, "captain", {"op": "ack_report", "args": {
            "conv_id": "home", "report_id": 4, "revision": 2}}, client.state)
        tools_captain.call(client, "ack_report", {
            "conv_id": "child", "report_id": 4, "revision": 2}, client.state)
        self.assertEqual(client.calls, [
            ("POST", "/api/conversations/home/reports/4/ack", {"revision": 2}),
            ("POST", "/api/conversations/home/reports/4/ack", {"revision": 2}),
        ])
        client.target = {**client.target, "actions": ["read", "write"]}
        client.calls.clear()
        with self.assertRaisesRegex(ApiError, "not authorized for that target line"):
            tools_captain.call(client, "ack_report", {
                "conv_id": "child", "report_id": 4, "revision": 2}, client.state)
        self.assertEqual(client.calls, [])

    def test_ack_report_accepts_task_refs_up_to_120_characters_and_rejects_121(self):
        for size in (81, 120):
            client = Client()
            ref = "t" * size
            tools_captain.call(client, "ack_report", {
                "conv_id": ref, "report_id": 4, "revision": 2}, client.state)
            self.assertEqual(client.calls, [
                ("POST", "/api/conversations/home/reports/4/ack", {"revision": 2})])
        client = Client()
        seen = []
        capabilities = client.capabilities
        client.capabilities = lambda conv_id=None: (seen.append(conv_id), capabilities(conv_id))[1]
        tools_captain.call(client, "ack_report", {
            "conv_id": "n" * 120, "report_id": 4, "revision": 2}, client.state)
        self.assertEqual(seen, ["n" * 120])
        with self.assertRaisesRegex(ValueError, "conv_id exceeds its allowed length"):
            tools_captain.call(client, "ack_report", {
                "conv_id": "t" * 121, "report_id": 4, "revision": 2}, client.state)
        self.assertEqual(len(client.calls), 1)

    def test_validation_errors_name_the_operation_and_fields(self):
        client = Client()
        with self.assertRaisesRegex(
                ValueError, r"captain op 'accept': unknown field\(s\) findings_text; "
                r"missing required field\(s\) sha; accepted fields: conv_id, sha, allow_descendant, "
                "findings, run_gates"):
            tools_captain.call(client, "captain", {"op": "accept", "args": {
                "conv_id": "c", "findings_text": "x"}}, client.state)
        with self.assertRaisesRegex(ValueError, r"captain op 'accept': missing required field\(s\) sha;"):
            tools_captain.call(client, "captain", {"op": "accept", "args": {"conv_id": "c"}}, client.state)
        with self.assertRaisesRegex(ValueError, r"captain op 'accept': unknown field\(s\) extra;"):
            tools_captain.call(client, "captain", {"op": "accept", "args": {
                "conv_id": "c", "sha": "abcd", "extra": 1}}, client.state)
        with self.assertRaisesRegex(ValueError, "captain op 'accept': sha exceeds"):
            tools_captain.call(client, "captain", {"op": "accept", "args": {
                "conv_id": "c", "sha": "x" * 65}}, client.state)

    def test_reports_fallback_is_denied_after_demotion_and_revocation(self):
        client = Client()
        output = io.StringIO()
        server = MCPServer(client, output)
        client.state = {**client.state, "role": "implementer", "is_lead": False}
        server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "captain", "arguments": {"op": "reports", "args": {
                "operation": "list"}}}})
        self.assertTrue(json.loads(output.getvalue())["result"]["isError"])
        self.assertEqual(client.calls, [])
        client.capabilities = lambda *_args: (_ for _ in ()).throw(ApiError("Partyline HTTP 401"))
        server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
            "name": "captain", "arguments": {"op": "reports", "args": {
                "operation": "list"}}}})
        self.assertTrue(server._revoked)
        self.assertEqual(client.calls, [])

    def test_guide_only_suggests_creating_lines_when_permitted(self):
        state = Client().state
        state["actions"].extend(["create_task", "reopen_task"])

        def suggestions():
            decisions = tools_captain.guide(state)["goal_decisions"]
            return {entry["operation"].split("(")[0] for entry in decisions}

        for op in ("create_task", "create_child"):
            self.assertIn(op, suggestions())
            state["actions"].remove(op)
            self.assertNotIn(op, suggestions())
        self.assertIn("reopen_task", suggestions())

    def test_guide_only_returns_current_operations_and_schemas(self):
        client = Client()
        guide = tools_captain.guide(client.state)
        names = {row["name"] for row in guide["operations"]}
        self.assertIn("set_goal", names)
        self.assertNotIn("purge", names)
        self.assertEqual(guide["fallback"]["name"], "captain")
        self.assertNotIn("path", guide["fallback"]["inputSchema"]["properties"])

    def test_retire_child_is_limited_to_direct_child_and_one_line(self):
        client = Client()
        client.target = {**client.state, "actions": ["archive"]}
        tools_captain.call(client, "captain", {"op": "retire_child", "args": {
            "conv_id": "child", "stop_processes": True}}, client.state)
        self.assertEqual(client.calls[-1], ("DELETE", "/api/conversations/child?stop_processes=true", None))
        client.calls.clear()
        with self.assertRaisesRegex(ApiError, "direct child"):
            tools_captain.call(client, "captain", {"op": "retire_child", "args": {
                "conv_id": "outside"}}, client.state)
        self.assertEqual(len(client.calls), 1)

    def test_root_retirement_preview_and_explicit_force_fields(self):
        client = Client()
        client.state["parent_id"] = None
        tools_captain.call(client, "retirement_preview", {
            "conv_id": "grandchild", "include_children": True}, client.state)
        self.assertEqual(client.calls[-1], (
            "GET", "/api/conversations/grandchild/retirement-preview?include_children=true", None))
        tools_captain.call(client, "retire_child", {"conv_id": "grandchild", "force_discard": True,
            "include_children": True, "clear_goal": True, "preview_token": "abc"}, client.state)
        method, path, _ = client.calls[-1]
        self.assertEqual(method, "DELETE")
        self.assertIn("force_discard=true", path)
        self.assertIn("preview_token=abc", path)
        self.assertIn("clear_goal=true", path)

    def test_retire_child_preserves_a_409_detail_through_mcp(self):
        client = Client()
        detail = ("retirement failed for line child during worktree removal or registration: "
                  "Read-only file system; remaining lines retained")
        request = client.request

        def failing_delete(method, path, payload=None):
            if method == "DELETE":
                raise PartylineClient._error(409, json.dumps({"detail": detail}).encode())
            return request(method, path, payload)

        client.request = failing_delete
        with self.assertRaises(ApiError) as caught:
            tools_captain.call(client, "retire_child", {
                "conv_id": "child", "force_discard": True, "preview_token": "abc"}, client.state)
        self.assertEqual(str(caught.exception), f"Partyline HTTP 409: {detail}")

    def test_retirement_tool_descriptions_explain_discard_and_recovery(self):
        tools = {tool["name"]: tool for tool in tools_captain.tool_list(Client().state)}
        self.assertIn("Ignored files are lost", tools["retire_child"]["description"])
        self.assertIn("principal-bound", tools["retirement_preview"]["description"])

    def test_write_set_requests_lists_pending_and_bounded_grants(self):
        client = Client()
        pending = {"request": {"id": "req-1", "path": "/work", "requester": "worker"}}
        grants = [{"path": f"/grant/{n}", "granted_by": "person", "granted_at": n,
                   "docker_mode": "managed", "extra": "not exposed"}
                  for n in range(75)]

        def request(method, path, payload=None):
            client.calls.append((method, path, payload))
            return pending if path.endswith("/write-set/request") else grants

        client.request = request
        result = tools_captain.call(client, "write_set_requests", {"conv_id": "child"},
                                    client.state)
        self.assertEqual(result["request"], pending["request"])
        self.assertEqual(len(result["grants"]), 50)
        self.assertTrue(result["grants_truncated"])
        self.assertNotIn("extra", result["grants"][0])
        self.assertEqual(client.calls, [
            ("GET", "/api/conversations/child/write-set/request", None),
            ("GET", "/api/conversations/child/write-set", None),
        ])
        self.assertIn("write_set_requests", {tool["name"]
                                             for tool in tools_captain.tool_list(client.state)})
        self.assertIn("write_set_requests", {row["name"]
                                             for row in tools_captain.guide(client.state)["operations"]})
        dispatched = tools_captain.call(client, "captain", {"op": "write_set_requests",
                                      "args": {"conv_id": "child"}}, client.state)
        self.assertEqual(dispatched["request"], pending["request"])

    def test_write_set_requests_requires_target_read_and_lead_dispatcher(self):
        client = Client()
        client.target = {**client.target, "actions": []}
        with self.assertRaisesRegex(ApiError, "not authorized"):
            tools_captain.call(client, "write_set_requests", {"conv_id": "child"}, client.state)
        worker = {**client.state, "role": "implementer", "is_lead": False}
        with self.assertRaisesRegex(ApiError, "not a line captain"):
            tools_captain.call(client, "captain", {"op": "write_set_requests", "args": {
                "conv_id": "home"}}, worker)
        self.assertEqual(client.calls, [])


if __name__ == "__main__":
    unittest.main()
