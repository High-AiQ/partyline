"""A cron subline belongs to its job: captains only read it, and its process only reports."""

import os
import subprocess
import unittest
from types import SimpleNamespace
from typing import get_args
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException

from partyline import conversation_purge, cron_subline, fence, fence_paths, retirement
from partyline.approval_bubble import pending_approvals
from partyline.contracts import ApprovalsChangedEvent
from partyline.cron_scope import deny_desktop, deny_relink
from partyline.cron_service import toggle
from partyline.hierarchy import create_child_conversation
from partyline.line_rows import erase_line_rows
from partyline.machine_scope import Capability, allows, capability_state
from partyline.mention_relay import resolve_elsewhere
from partyline.restart_scope import skip_reason
from tests.cron_fixture import CronFixture
from tests.orchestrator_fixture import git
from tests.test_fence import BWRAP_SKIP_REASON, FakeAdapter


WORKER = {"read", "write", "upload", "cron_report"}  # an upload goes to its own line


class CronIsolationTest(CronFixture):
    def allowed(self, principal, conv_id):
        return {name for name in get_args(Capability) if allows(self.db, principal, conv_id, name)}

    async def test_capabilities_on_each_side(self):
        job, _run, worker = await self.running()
        line = job["subline_conv_id"]
        self.assertEqual(self.allowed(self.captain, line), {"read"})
        self.assertEqual(self.allowed(worker, line), WORKER)
        self.assertEqual(self.allowed(worker, "root"), set())
        at_home = self.allowed(self.captain, "root")
        self.assertIn("cron_manage", at_home)
        self.assertIn("attach", at_home)
        self.assertNotIn("cron_report", at_home)
        people = self.allowed(self.human, line)
        self.assertLessEqual({"read", "write", "close", "archive"}, people)
        self.assertNotIn("cron_report", people)

    async def test_cron_manage_needs_a_captain_on_its_own_line(self):
        create_child_conversation(self.db, "root", "kid", "Kid")
        self.assertFalse(allows(self.db, self.captain, "kid", "cron_manage"))
        helper = SimpleNamespace(**vars(self.captain) | {"is_lead": False})
        self.assertFalse(allows(self.db, helper, "root", "cron_manage"))
        row = await self.create()
        self.assertFalse(allows(self.db, self.captain, row["conv_id"], "cron_manage"))
        self.assertFalse(allows(self.db, self.worker, row["conv_id"], "cron_manage"))

    async def test_a_lead_flag_on_the_subline_grants_nothing(self):
        job, _run, worker = await self.running()
        boosted = SimpleNamespace(**vars(worker) | {"is_lead": True})
        self.assertEqual(self.allowed(boosted, job["subline_conv_id"]), WORKER)

    async def test_a_captain_closing_its_tree_leaves_the_run_alone(self):
        _job, _run, worker = await self.running()
        self.actor = self.captain
        closed = self.client.post("/api/conversations/root/attachments/close").json()
        self.assertEqual(closed["stopped"], [])
        self.assertIn(worker.attachment_id, self.runtime.live)
        self.captain_leaves()
        self.actor = self.human
        closed = self.client.post("/api/conversations/root/attachments/close").json()
        self.assertIn(worker.name, closed["stopped"])

    async def test_a_cron_line_is_not_child_work_and_cannot_be_relinked(self):
        job = await self.job()
        create_child_conversation(self.db, "root", "kid", "Kid")
        for child, parent in ((job["subline_conv_id"], "kid"), ("kid", job["subline_conv_id"])):
            with self.assertRaises(HTTPException) as caught:
                deny_relink(self.db, child, parent)
            self.assertEqual(caught.exception.status_code, 409)

    async def test_mentions_do_not_cross_a_cron_line(self):
        job, _run, worker = await self.running()
        down, _ = resolve_elsewhere(self.db, "root", {worker.name}, crossing=True)
        up, _ = resolve_elsewhere(self.db, job["subline_conv_id"], {"captain"}, crossing=True)
        self.assertEqual((down, up), ([], []))

    async def test_a_restart_does_not_bring_a_run_back(self):
        _job, _run, worker = await self.running()
        att = self.db.get_attachment(worker.attachment_id)
        self.assertEqual(skip_reason(self.db, att), "scheduled cron run")

    async def test_desktop_needs_the_jobs_switch(self):
        job, _run, worker = await self.running()
        line = job["subline_conv_id"]
        with self.assertRaises(HTTPException) as caught:
            deny_desktop(self.db, line)
        self.assertEqual(caught.exception.status_code, 403)
        self.assertTrue(capability_state(self.db, worker, None)["desktop_blocked"])
        self.db._exec("UPDATE cron_jobs SET desktop_enabled=1 WHERE id=?", (job["id"],))
        deny_desktop(self.db, line)
        self.assertFalse(capability_state(self.db, worker, None)["desktop_blocked"])
        deny_desktop(self.db, "root")

    async def test_only_the_reports_folder_is_writable(self):
        job, _run, worker = await self.running()
        att = dict(self.db.get_attachment(worker.attachment_id), write_grants=[self.repo])
        cron_subline.wire(self.db, att)
        reports = str(cron_subline.reports_dir(self.db, job["id"]))
        self.assertEqual(att["cron_reports_dir"], reports)
        self.assertEqual([path for _source, path, _directory in fence_paths.write_set(att)], [reports])
        self.assertIn(self.repo, att["protected_roots"])
        self.assertTrue(reports.startswith(self.directory.name))
        ordinary = dict(self.db.get_attachment("captain"), write_grants=[self.repo])
        cron_subline.wire(self.db, ordinary)
        self.assertNotIn("cron_reports_dir", ordinary)
        self.assertEqual(ordinary["write_grants"], [self.repo])

    def bind_modes(self, att):
        """A lookup of the bind that decides each path: the last one over it."""
        with patch.object(fence, "bwrap_available", return_value=True):
            argv = fence._bwrap_argv(att, ["cli"])
        binds = [(argv[i], argv[i + 2]) for i, word in enumerate(argv)
                 if word in ("--bind", "--bind-try", "--ro-bind", "--ro-bind-try")]
        return lambda path: [kind for kind, target in binds
                             if target == "/" or path == target or path.startswith(target + "/")][-1]

    async def test_a_folder_inside_an_outside_worktree_protects_that_whole_worktree(self):
        checkout = os.path.join(os.path.realpath(self.directory.name), "elsewhere")
        git(self.repo, "worktree", "add", "-q", "-b", "side", checkout)
        nested = os.path.join(checkout, "jobs", "nightly")
        os.makedirs(nested)
        job, _run, worker = await self.running(cwd=nested)
        att = dict(self.db.get_attachment(worker.attachment_id))
        self.assertEqual(att["cwd"], nested)
        cron_subline.wire(self.db, att)
        mode = self.bind_modes(att)
        for blocked in (nested, checkout, f"{checkout}/.git", f"{checkout}/other", f"{self.repo}/.git"):
            self.assertTrue(mode(blocked).startswith("--ro-bind"), blocked)
        self.assertTrue(mode(str(cron_subline.reports_dir(self.db, job["id"]))).startswith("--bind"))

    async def test_the_last_bind_over_each_path_decides_what_a_run_writes(self):
        """The same claim as the real run below, for hosts where bubblewrap cannot start."""
        job, _run, worker = await self.running()
        att = dict(self.db.get_attachment(worker.attachment_id), write_grants=[self.repo])
        cron_subline.wire(self.db, att)
        other = str(cron_subline.reports_dir(self.db, "other-job", create=True))
        mode = self.bind_modes(att)
        self.assertTrue(mode(str(cron_subline.reports_dir(self.db, job["id"]))).startswith("--bind"))
        for blocked in (self.repo, f"{self.repo}/.git", f"{self.repo}/.git/refs", other):
            self.assertTrue(mode(blocked).startswith("--ro-bind"), blocked)

    @unittest.skipUnless(BWRAP_SKIP_REASON is None, BWRAP_SKIP_REASON or "")
    async def test_a_real_fenced_run_writes_its_reports_and_not_its_checkout(self):
        job, _run, worker = await self.running()
        att = dict(self.db.get_attachment(worker.attachment_id), write_grants=[self.repo])
        cron_subline.wire(self.db, att)
        other = cron_subline.reports_dir(self.db, "other-job", create=True)

        def touch(path):
            argv = fence.launch_argv(FakeAdapter(att, ["touch", str(path)]))
            return subprocess.run(argv, capture_output=True, cwd=self.repo).returncode == 0

        reports = cron_subline.reports_dir(self.db, job["id"])
        self.assertTrue(touch(reports / "ok.md"))
        for blocked in (f"{self.repo}/x", f"{self.repo}/.git/x", other / "x"):
            self.assertFalse(touch(blocked), blocked)


class CronRetirementTest(CronFixture):
    def setUp(self):
        super().setUp()
        relay = patch("partyline.line_subtree.docker_relay.stop", AsyncMock())
        relay.start()
        self.addCleanup(relay.stop)

    def codes(self, **flags):
        return {item["code"] for item in retirement.archive_blockers(
            self.db, "root", include_children=False, discard=True, strict=True, **flags)}

    async def test_an_active_run_blocks_unless_processes_may_be_stopped(self):
        await self.running()
        self.assertIn("cron_run_active", self.codes(ignore_live_processes=False))
        self.assertFalse({"cron_run_active", "child_lines"} & self.codes(ignore_live_processes=True))

    async def test_archiving_the_parent_switches_its_jobs_off(self):
        job, run, worker = await self.running()
        self.captain_leaves()
        refused = self.client.delete("/api/conversations/root")
        self.assertEqual(refused.status_code, 409)
        done = self.client.delete("/api/conversations/root?stop_processes=true&clear_goal=true&discard=true")
        self.assertEqual(done.status_code, 200, done.text)
        self.assertTrue(self.db.get_conversation(job["subline_conv_id"])["archived_at"])
        self.assertFalse(self.fresh(job)["enabled"])
        self.assertEqual(self.latest(job)["status"], "cancelled")
        self.assertNotIn(worker.attachment_id, self.runtime.live)
        with self.assertRaises(HTTPException):
            await toggle(self.runtime, self.fresh(job), True)
        self.db.restore_conversation("root")
        self.assertTrue((await toggle(self.runtime, self.fresh(job), True))["enabled"])
        self.assertFalse(self.db.get_conversation(job["subline_conv_id"])["archived_at"])

    async def test_a_captain_cannot_archive_a_cron_line(self):
        job = await self.job()
        self.actor = self.captain
        refused = self.client.delete(f"/api/conversations/{job['subline_conv_id']}")
        self.assertEqual(refused.status_code, 403)
        self.assertTrue(self.fresh(job)["enabled"])

    async def test_erasing_a_line_takes_its_cron_rows(self):
        job, _run, _worker = await self.running()
        kept = await self.job(name="Kept")
        self.actor = self.captain
        filed = {item["id"]: self.client.put(f"{self.url}/{item['id']}", json={"schedule": "0 4 * * *"})
                 for item in (job, kept)}
        self.assertEqual({item.status_code for item in filed.values()}, {202})
        erase_line_rows(self.db, job["subline_conv_id"])
        for table, column in (("cron_jobs", "id"), ("cron_runs", "job_id"), ("cron_approvals", "job_id")):
            left = {row[0] for row in self.db._exec(f"SELECT {column} FROM {table}").fetchall()}
            self.assertEqual(left, set() if table == "cron_runs" else {kept["id"]}, table)

    async def test_purging_a_cron_line_clears_its_approval_from_the_parents_banner(self):
        job = await self.job()
        self.actor = self.captain
        self.client.put(f"{self.url}/{job['id']}", json={"schedule": "0 4 * * *"})
        line = self.db.get_conversation(job["subline_conv_id"])
        with (patch.object(self.runtime, "broadcast", AsyncMock()) as told,
              patch.object(conversation_purge, "request_sweep"),
              patch.object(conversation_purge, "automatic", AsyncMock(return_value={"skipped": []}))):
            await conversation_purge.execute_purge(self.runtime, MagicMock(), self.db, line)
        self.assertIn(("root", ApprovalsChangedEvent()), [call.args for call in told.await_args_list])
        self.assertFalse(pending_approvals(self.db, "root"))
