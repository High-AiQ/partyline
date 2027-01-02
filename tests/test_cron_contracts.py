"""Unit tests for cron Pydantic contracts and YAML/JSON config import/export."""

import json
import math
import unittest

from pydantic import ValidationError

from partyline.cron_contracts import (
    INFRA_FAILURE_STATUSES,
    MAX_INSTRUCTIONS_CHARS,
    MAX_JSON_PAYLOAD_BYTES,
    MAX_NAME_CHARS,
    MAX_SUMMARY_CHARS,
    TERMINAL_RUN_STATUSES,
    CronApprovalResponse,
    CronFinding,
    CronJobIn,
    CronJobPatch,
    CronJobResponse,
    CronReportIn,
    CronRunResponse,
    export_job_config,
    import_job_config,
)


def _valid_job(**overrides):
    base = {
        "name": "daily-check",
        "schedule": "0 9 * * MON-FRI",
        "timezone": "UTC",
        "preset": "worker",
        "instructions": "# Check\n\n  - keep indented\n",
    }
    base.update(overrides)
    return base


class CronContractsTest(unittest.TestCase):
    def test_status_sets(self):
        self.assertIn("fail", TERMINAL_RUN_STATUSES)
        self.assertIn("skipped_overlap", TERMINAL_RUN_STATUSES)
        self.assertNotIn("queued", TERMINAL_RUN_STATUSES)
        self.assertNotIn("running", TERMINAL_RUN_STATUSES)
        self.assertEqual(INFRA_FAILURE_STATUSES, frozenset({"timed_out", "interrupted"}))
        self.assertNotIn("fail", INFRA_FAILURE_STATUSES)

    def test_job_in_defaults_and_whitespace_handling(self):
        job = CronJobIn(**_valid_job(name="  daily-check  ", command="   ", cwd=" /tmp/work "))
        self.assertEqual(job.name, "daily-check")
        self.assertIsNone(job.command)
        self.assertEqual(job.cwd, "/tmp/work")
        self.assertEqual(job.instructions, "# Check\n\n  - keep indented\n")
        self.assertTrue(job.enabled)
        self.assertTrue(job.include_global_prose)
        self.assertTrue(job.include_parent_notes)
        self.assertFalse(job.desktop_enabled)
        self.assertEqual(job.wake_captain, "always")
        self.assertEqual(job.notify_on, "all")
        self.assertEqual(job.timeout_seconds, 600)
        self.assertEqual(job.max_retries, 1)
        self.assertEqual(job.overlap_policy, "skip")

    def test_job_in_validation_errors(self):
        bad_cases = [
            {"name": "   "},
            {"name": "a" * (MAX_NAME_CHARS + 1)},
            {"schedule": "invalid cron"},
            {"timezone": "Nowhere/Unknown"},
            {"preset": ""},
            {"instructions": " \n\t "},
            {"instructions": "x" * (MAX_INSTRUCTIONS_CHARS + 1)},
            {"timeout_seconds": 59},
            {"timeout_seconds": 3601},
            {"max_retries": -1},
            {"max_retries": 4},
            {"wake_captain": "sometimes"},
            {"notify_on": "everything"},
            {"overlap_policy": "queue"},
            {"unknown_field": 123},
        ]
        for override in bad_cases:
            with self.subTest(override=override):
                with self.assertRaises(ValidationError):
                    CronJobIn(**_valid_job(**override))

    def test_job_patch_partial_updates(self):
        patch = CronJobPatch(schedule="*/30 * * * *", command="  ")
        dumped = patch.model_dump(exclude_unset=True)
        self.assertEqual(dumped, {"schedule": "*/30 * * * *", "command": None})

        with self.assertRaises(ValidationError):
            CronJobPatch(schedule="bad")
        with self.assertRaises(ValidationError):
            CronJobPatch(timeout_seconds=10)

    def test_report_in_validation(self):
        report = CronReportIn(
            status="warning",
            summary="  found one warning  ",
            report_path="  reports/out.md ",
            data={"count": 1},
            findings=[CronFinding(id="f1", severity="warning", title="Disk low")],
            state={"cursor": "abc"},
            notify=False,
        )
        self.assertEqual(report.summary, "found one warning")
        self.assertEqual(report.report_path, "reports/out.md")
        self.assertFalse(report.notify)

        with self.assertRaises(ValidationError):
            CronReportIn(status="success", summary="   ")
        with self.assertRaises(ValidationError):
            CronReportIn(status="success", summary="x" * (MAX_SUMMARY_CHARS + 1))
        with self.assertRaises(ValidationError):
            CronReportIn(status="timed_out", summary="bad status")  # type: ignore[arg-type]
        with self.assertRaises(ValidationError):
            CronReportIn(status="fail", summary="nan", data={"x": math.nan})
        with self.assertRaises(ValidationError):
            CronReportIn(status="fail", summary="big", data={"blob": "a" * MAX_JSON_PAYLOAD_BYTES})
        with self.assertRaises(ValidationError):
            CronReportIn(status="fail", summary="big", state={"blob": "a" * MAX_JSON_PAYLOAD_BYTES})
        with self.assertRaises(ValidationError):
            CronFinding(id=" ", severity="info", title="ok")

    def test_response_models(self):
        job_resp = CronJobResponse(
            id="j1",
            parent_conv_id="p1",
            subline_conv_id="s1",
            name="check",
            schedule="@daily",
            timezone="UTC",
            preset="worker",
            instructions="run",
            enabled=True,
            approved=True,
            include_global_prose=True,
            include_parent_notes=True,
            desktop_enabled=False,
            wake_captain="always",
            notify_on="all",
            timeout_seconds=600,
            max_retries=1,
            overlap_policy="skip",
            created_by="human",
            created_at=1.0,
            updated_at=2.0,
        )
        self.assertEqual(job_resp.state, {})

        run_resp = CronRunResponse(
            id="r1",
            job_id="j1",
            parent_conv_id="p1",
            subline_conv_id="s1",
            trigger="schedule",
            dry_run=False,
            attempt=1,
            status="success",
            scheduled_at=10.0,
        )
        self.assertFalse(run_resp.notified)

        app_resp = CronApprovalResponse(
            id="a1",
            parent_conv_id="p1",
            action="create",
            requester="agent",
            payload={"name": "check"},
            diff_text="+ name: 'check'",
            created_at=5.0,
        )
        self.assertEqual(app_resp.action, "create")

    def test_export_and_import_yaml_json_roundtrip(self):
        db_row = {
            **_valid_job(),
            "id": "ignored-id",
            "state_json": "{}",
            "enabled": 1,
            "include_global_prose": 0,
            "include_parent_notes": 1,
            "desktop_enabled": 1,
            "wake_captain": "on_change",
            "notify_on": "warnings_and_errors",
            "timeout_seconds": 300,
            "max_retries": 2,
            "overlap_policy": "skip",
        }
        yaml_text = export_job_config(db_row, fmt="yaml")
        self.assertNotIn("ignored-id", yaml_text)
        imported_yaml = import_job_config(yaml_text, fmt="auto")
        self.assertEqual(imported_yaml.name, "daily-check")
        self.assertFalse(imported_yaml.include_global_prose)
        self.assertTrue(imported_yaml.desktop_enabled)
        self.assertEqual(imported_yaml.wake_captain, "on_change")

        json_text = export_job_config(db_row, fmt="json")
        self.assertEqual(json.loads(json_text)["timeout_seconds"], 300)
        imported_json = import_job_config(json_text, fmt="auto")
        self.assertEqual(imported_json, imported_yaml)

        # Explicit format checks, YAML flow mapping in auto mode, and bad inputs.
        self.assertEqual(import_job_config(yaml_text, fmt="yaml"), imported_yaml)
        self.assertEqual(import_job_config(json_text, fmt="json"), imported_json)
        flow_yaml = '{name: Backup, schedule: "@daily", timezone: UTC, preset: worker, instructions: Run}'
        parsed_flow = import_job_config(flow_yaml, fmt="auto")
        self.assertEqual(parsed_flow.name, "Backup")
        self.assertEqual(parsed_flow, import_job_config(flow_yaml, fmt="yaml"))
        with self.assertRaises(ValueError):
            export_job_config(db_row, fmt="toml")  # type: ignore[arg-type]
        for bad in ("", "   ", "[1, 2, 3]", "{not valid json", "name: [unclosed"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    import_job_config(bad)
        with self.assertRaises(ValueError):
            import_job_config(yaml_text, fmt="xml")  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
