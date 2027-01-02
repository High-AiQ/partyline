"""The cron REST surface: people act at once, captains file what a person then decides."""

import os
from pathlib import Path
from unittest.mock import patch

from partyline import cron_subline
from partyline.approval_bubble import pending_approval_rows, pending_approvals
from partyline.cron_run_queue import get_run, queue_run
from partyline.cron_scope import cron_lines
from partyline.cron_store import list_approvals, list_jobs
from tests.cron_fixture import JOB, CronFixture


class CronJobRoutesTest(CronFixture):
    def post(self, path="", body=None, **kwargs):
        return self.client.post(self.url + path, json=body, **kwargs)

    async def test_a_person_creates_a_job_with_its_own_line(self):
        created = self.post(body=JOB)
        self.assertEqual(created.status_code, 201, created.text)
        job = created.json()
        line = self.db.get_conversation(job["subline_conv_id"])
        self.assertEqual((line["parent_id"], line["cron_job_id"], line["name"]),
                         ("root", job["id"], "Nightly check"))
        self.assertEqual((bool(line["cron_enabled"]), line["cron_last_status"]), (True, None))
        self.assertTrue(cron_subline.reports_dir(self.db, job["id"]).is_dir())
        listing = self.client.get(self.url).json()
        self.assertEqual((listing["has_captain"], [item["id"] for item in listing["jobs"]],
                          listing["pending_approvals"]), (True, [job["id"]], []))
        self.assertTrue(listing["default_timezone"])

    async def test_refusals_leave_nothing_behind(self):
        self.assertEqual(self.post(body=JOB | {"preset": "missing"}).status_code, 422)
        self.assertEqual(self.post(body=JOB | {"schedule": "nonsense"}).status_code, 422)
        self.assertEqual(self.post(body=JOB | {"cwd": "/no/such/folder"}).status_code, 422)
        self.assertEqual(self.post(body=JOB).status_code, 201)
        self.assertEqual(self.post(body=JOB).status_code, 409)
        self.db._exec("UPDATE attachments SET is_lead=0")
        self.assertEqual(self.post(body=JOB | {"name": "Other"}).status_code, 409)
        self.assertEqual((len(cron_lines(self.db)), len(list_jobs(self.db, "root"))), (1, 1))

    async def test_a_reports_folder_that_cannot_be_made_leaves_no_line(self):
        self.actor = self.captain
        ident = self.post(body=JOB).json()["pending_approval"]["id"]
        self.actor = self.human
        with patch("partyline.cron_subline.Path.mkdir", side_effect=OSError(28, "No space left on device")):
            refused = [self.post(body=JOB | {"name": "Other"}), self.post(f"/approvals/{ident}/approve")]
        self.assertEqual([item.status_code for item in refused], [503, 503])
        self.assertIn("No space left", refused[0].text)
        self.assertEqual((cron_lines(self.db), list_jobs(self.db, "root")), (set(), []))
        self.assertEqual([row["id"] for row in list_approvals(self.db, "root")], [ident])
        self.assertEqual(self.post(f"/approvals/{ident}/approve").status_code, 200)

    async def test_a_captains_job_waits_for_a_person(self):
        self.actor = self.captain
        self.assertEqual(self.post(body=JOB | {"command": "fake --flag"}).status_code, 403)
        self.assertEqual(self.post(body=JOB | {"cwd": self.directory.name}).status_code, 403)
        filed = self.post(body=JOB)
        self.assertEqual((filed.status_code, filed.json()["status"]), (202, "pending_approval"))
        ident = filed.json()["pending_approval"]["id"]
        self.assertEqual(list_jobs(self.db, "root"), [])
        row = next(item for item in pending_approval_rows(self.db, "root") if item["kind"] == "cron")
        self.assertEqual(
            [row[key] for key in ("conv_id", "request_id", "requester", "human_only", "approve", "decline")],
            ["root", ident, "captain", True, f"{self.url}/approvals/{ident}/approve",
             f"{self.url}/approvals/{ident}"])
        self.assertIn("Read the config", row["diff"])
        self.assertTrue(pending_approvals(self.db, "root"))
        approve = f"/approvals/{ident}/approve"
        self.assertEqual(self.post(approve).status_code, 403)
        self.assertEqual(self.client.delete(f"{self.url}/approvals/{ident}").status_code, 403)
        self.actor = self.human
        approved = self.post(approve)
        self.assertEqual((approved.status_code, approved.json()["approved"]), (200, True), approved.text)
        self.assertEqual(approved.json()["job"]["created_by"], "captain")
        self.assertEqual(list_approvals(self.db, "root"), [])
        self.assertEqual(self.post(approve).status_code, 404)
        self.assertEqual(len(list_jobs(self.db, "root")), 1)

    async def test_an_update_shows_its_diff_and_a_stale_one_is_refiled(self):
        job = await self.job()
        self.actor = self.captain
        url = f"{self.url}/{job['id']}"
        self.assertEqual(self.client.put(url, json={"command": "fake x"}).status_code, 403)
        self.assertEqual(self.client.put(url, json={"schedule": JOB["schedule"]}).status_code, 422)
        filed = self.client.put(url, json={"schedule": "0 4 * * *"}).json()["pending_approval"]
        self.assertIn("+", filed["diff_text"])
        self.assertEqual(self.fresh(job)["schedule"], JOB["schedule"])
        self.actor = self.human
        renamed = self.client.put(url, json={"schedule": "0 5 * * *", "name": "Renamed"})
        self.assertEqual(renamed.status_code, 200, renamed.text)
        self.assertEqual(self.db.get_conversation(job["subline_conv_id"])["name"], "Renamed")
        approve = f"/approvals/{filed['id']}/approve"
        self.assertEqual(self.post(approve).status_code, 409)
        self.assertEqual(self.post(approve).status_code, 200)
        self.assertEqual(self.fresh(job)["schedule"], "0 4 * * *")

    async def test_declining_changes_nothing(self):
        self.actor = self.captain
        ident = self.post(body=JOB).json()["pending_approval"]["id"]
        self.actor = self.human
        declined = self.client.delete(f"{self.url}/approvals/{ident}")
        self.assertEqual(declined.json(), {"ok": True, "declined": True})
        self.assertEqual(list_jobs(self.db, "root"), [])

    async def test_import_export_and_preview(self):
        job = await self.job()
        exported = self.client.get(f"{self.url}/{job['id']}/export?format=yaml").json()
        self.assertEqual(exported["format"], "yaml")
        parsed = self.post("/import", {"raw": exported["content"]}).json()["job"]
        self.assertEqual(parsed["instructions"], JOB["instructions"])
        raw = exported["content"].replace("Nightly check", "Imported")
        made = self.post("/import", {"raw": raw, "create": True}).json()["job"]
        self.assertEqual(made["name"], "Imported")
        self.assertEqual(self.post("/import", {"raw": "a: [", "format": "yaml"}).status_code, 422)
        good = self.post("/preview", {"schedule": "0 3 * * *", "timezone": "UTC", "count": 3}).json()
        self.assertEqual((good["valid"], len(good["next_runs"]), good["error"]), (True, 3, None))
        self.assertEqual(self.post("/preview", {"schedule": "61 * * * *"}).json()["valid"], False)
        self.actor = self.captain
        self.assertEqual(self.post("/import", {"raw": raw}).status_code, 403)

    async def test_ids_from_another_line_read_as_missing(self):
        job = await self.job()
        self.db.create_conversation("other", "Other")
        other = f"/api/conversations/other/crons/{job['id']}"
        self.assertEqual(self.client.delete(other).status_code, 404)
        self.assertEqual(self.client.get(f"{other}/runs").status_code, 404)
        self.assertEqual(self.client.put(other, json={"name": "x"}).status_code, 404)

    async def test_deleting_a_job_stops_its_run_and_archives_its_line(self):
        job, run, worker = await self.running()
        self.actor = self.captain
        self.assertEqual(self.client.delete(f"{self.url}/{job['id']}").status_code, 403)
        self.actor = self.human
        self.assertEqual(self.client.delete(f"{self.url}/{job['id']}").json(), {"ok": True})
        self.assertIsNone(self.fresh(job))
        self.assertTrue(self.db.get_conversation(job["subline_conv_id"])["archived_at"])
        self.assertNotIn(worker.attachment_id, self.runtime.live)
        self.assertEqual(self.pushes, [])


class CronRunRoutesTest(CronFixture):
    async def test_run_now_skips_while_a_run_is_active(self):
        job = await self.job()
        self.actor = self.captain
        url = f"{self.url}/{job['id']}"
        first = self.client.post(f"{url}/run", json={"dry_run": True}).json()["run"]
        self.assertEqual((first["status"], first["trigger"], first["dry_run"]), ("queued", "manual", True))
        second = self.client.post(f"{url}/run").json()["run"]
        self.assertEqual(second["status"], "skipped_overlap")
        runs = self.client.get(f"{url}/runs?limit=1").json()["runs"]
        self.assertEqual(len(runs), 1)
        self.assertFalse(self.client.post(f"{url}/toggle", json={"enabled": False}).json()["enabled"])

    async def test_only_a_person_stops_a_run(self):
        job, run, worker = await self.running()
        url = f"{self.url}/{job['id']}/runs/{run['id']}/stop"
        self.actor = self.captain
        self.assertEqual(self.client.post(url).status_code, 403)
        self.actor = self.human
        self.assertEqual(self.client.post(url).json()["run"]["status"], "cancelled")
        self.assertEqual(self.client.post(url).status_code, 409)
        self.assertNotIn(worker.attachment_id, self.runtime.live)
        self.assertEqual(self.pushes, [])

    async def test_a_report_is_recorded_read_back_and_ends_the_process(self):
        job, run, worker = await self.running()
        folder = cron_subline.reports_dir(self.db, job["id"])
        Path(folder, "today.md").write_text("# Fine\n")
        url = f"/api/conversations/{job['subline_conv_id']}/cron-report"
        body = {"status": "success", "summary": "fine", "report_path": "today.md"}
        for actor in (self.human, self.captain):
            self.actor = actor
            self.assertEqual(self.client.post(url, json=body).status_code, 403)
        self.actor = worker
        sent = self.client.post(url, json=body)
        self.assertEqual(sent.status_code, 200, sent.text)
        self.assertEqual((sent.json()["run"]["status"], sent.json()["notified"], sent.json()["woke_captain"]),
                         ("success", True, True))
        self.assertNotIn(worker.attachment_id, self.runtime.live)
        self.assertEqual(self.client.post(url, json=body).status_code, 409)
        self.actor = self.captain
        detail = self.client.get(f"{self.url}/{job['id']}/runs/{run['id']}").json()
        self.assertEqual(detail["report_content"], "# Fine\n")

    async def test_a_report_path_outside_the_folder_or_through_a_link_is_refused(self):
        job, run, worker = await self.running()
        secret = Path(self.directory.name, "secret.txt")
        secret.write_text("key")
        folder = cron_subline.reports_dir(self.db, job["id"])
        os.symlink(secret, folder / "link.md")
        self.actor = worker
        url = f"/api/conversations/{job['subline_conv_id']}/cron-report"
        for path in (str(secret), "../../secret.txt", "link.md", "missing.md"):
            sent = self.client.post(url, json={"status": "success", "summary": "x", "report_path": path})
            self.assertEqual(sent.status_code, 422, path)
        self.assertEqual(get_run(self.db, run["id"])["status"], "running")
        self.assertIsNone(cron_subline.read_report(self.db, job["id"], "link.md"))
        Path(folder, "big.md").write_text("x" * 40_000)
        self.assertLess(len(cron_subline.read_report(self.db, job["id"], "big.md")), 33_000)

    async def test_an_old_process_cannot_report_for_a_newer_run(self):
        job, run, worker = await self.running()
        self.actor = self.human
        self.client.post(f"{self.url}/{job['id']}/runs/{run['id']}/stop")
        queue_run(self.db, job["id"], now=self.now + 1)
        await self.settle()
        self.actor = worker
        sent = self.client.post(f"/api/conversations/{job['subline_conv_id']}/cron-report",
                                json={"status": "success", "summary": "x"})
        self.assertEqual(sent.status_code, 409)
        self.assertEqual(self.latest(job)["status"], "running")
