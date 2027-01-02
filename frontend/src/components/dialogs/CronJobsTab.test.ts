import { mount, unmount } from "svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import CronJobsTab from "./CronJobsTab.svelte";
import { cronApi, type CronJob, type CronRun } from "../../lib/cron-api";
import { presetApi } from "../../lib/preset-api";
import type { Conversation } from "../../lib/contracts";

const baseLine: Conversation = {
  id: "line-1",
  name: "Operations",
  topic: "",
  created_at: 1,
  archived_at: null,
  live_count: 1,
};

function makeJob(overrides: Partial<CronJob> = {}): CronJob {
  return {
    id: "job-1",
    name: "Daily Digest",
    schedule: "0 8 * * *",
    timezone: "UTC",
    enabled: true,
    preset_id: "preset-1",
    command: null,
    cwd: null,
    instructions: "# Check status\nReport **warnings**.",
    timeout_s: 600,
    max_retries: 1,
    wake_captain: "on_warning_or_fail",
    notify_on: "warnings_and_errors",
    include_global_prose: true,
    include_parent_notes: true,
    desktop_enabled: false,
    next_run_at: 1800000000,
    last_status: "success",
    subline_conv_id: "cron-sub-1",
    ...overrides,
  };
}

function buttonByText(label: string, root: ParentNode = document): HTMLButtonElement {
  const found = [...root.querySelectorAll("button")].find((btn) => btn.textContent.trim() === label);
  if (!found) throw new Error(`button not found: ${label}`);
  return found;
}

beforeEach(() => {
  vi.spyOn(presetApi, "presets").mockResolvedValue([
    {
      id: "preset-1",
      title: "Worker",
      name: "worker",
      adapter: "codex",
      command: "codex",
      created_at: 1,
      reads_images: false,
      can_manage: false,
      implements: true,
      emitter: false,
    },
  ]);
});

afterEach(() => {
  vi.restoreAllMocks();
  document.body.replaceChildren();
});

describe("CronJobsTab", () => {
  it("explains how to unlock cron jobs when no captain is appointed", async () => {
    vi.spyOn(cronApi, "list").mockResolvedValue({
      has_captain: false,
      default_timezone: "UTC",
      jobs: [],
      pending_approvals: [],
    });
    const comp = mount(CronJobsTab, {
      target: document.body,
      props: { conversation: baseLine, close: vi.fn() },
    });
    try {
      await vi.waitFor(() => {
        expect(document.body.textContent).toContain(
          "Appoint a captain on the General tab to configure scheduled cron jobs for this line.",
        );
      });
    } finally {
      await unmount(comp);
    }
  });

  it("renders jobs, approvals with diff, toggle, and run controls", async () => {
    const job = makeJob();
    vi.spyOn(cronApi, "list").mockResolvedValue({
      has_captain: true,
      default_timezone: "UTC",
      jobs: [job],
      pending_approvals: [
        {
          id: "apr-1",
          action: "update",
          requester: "captain",
          detail: "adjust schedule",
          diff: "- 0 8 * * *\n+ 0 9 * * *",
        },
      ],
    });
    const toggleSpy = vi.spyOn(cronApi, "toggle").mockResolvedValue(makeJob({ enabled: false }));
    const runSpy = vi.spyOn(cronApi, "run").mockResolvedValue({
      run: { id: "run-new", status: "queued", trigger: "manual", dry_run: true, notified: false },
    });

    const comp = mount(CronJobsTab, {
      target: document.body,
      props: { conversation: baseLine, close: vi.fn() },
    });
    try {
      await vi.waitFor(() => {
        expect(document.querySelector("[data-cron-job='job-1']")).not.toBeNull();
      });
      const sublineLink = document.querySelector<HTMLAnchorElement>("a[href='#/c/cron-sub-1']");
      expect(sublineLink?.textContent.trim()).toBe("Open subline");

      buttonByText("Diff").click();
      await vi.waitFor(() => {
        expect(document.body.textContent).toContain("+ 0 9 * * *");
      });

      document.querySelector<HTMLButtonElement>("button[role='switch']")?.click();
      await vi.waitFor(() => {
        expect(toggleSpy).toHaveBeenCalledWith("line-1", "job-1", false);
        expect(document.querySelector("button[role='switch']")?.getAttribute("aria-checked")).toBe("false");
        expect(buttonByText("Dry run").disabled).toBe(false);
      });

      buttonByText("Dry run").click();
      await vi.waitFor(() => {
        expect(runSpy).toHaveBeenCalledWith("line-1", "job-1", true);
      });
    } finally {
      await unmount(comp);
    }
  });

  it("supports editor markdown preview, schedule presets, import, and export", async () => {
    vi.spyOn(cronApi, "list").mockResolvedValue({
      has_captain: true,
      default_timezone: "UTC",
      jobs: [makeJob()],
      pending_approvals: [],
    });
    vi.spyOn(cronApi, "preview").mockResolvedValue({
      valid: true,
      next_runs: [1800000000],
      error: null,
    });
    const importSpy = vi.spyOn(cronApi, "importJob").mockResolvedValue({
      parsed: { name: "Imported Check", schedule: "0 */6 * * *", instructions: "**Hello** preview" },
    });
    const exportSpy = vi.spyOn(cronApi, "exportJob").mockResolvedValue({
      format: "yaml",
      content: "name: Daily Digest\nschedule: 0 8 * * *",
    });

    const comp = mount(CronJobsTab, {
      target: document.body,
      props: { conversation: baseLine, close: vi.fn() },
    });
    try {
      await vi.waitFor(() => {
        expect(document.querySelector("[data-cron-job='job-1']")).not.toBeNull();
      });
      buttonByText("Edit").click();
      await vi.waitFor(() => {
        expect(document.querySelector("#cronInstructions")).not.toBeNull();
      });

      buttonByText("Import YAML/JSON").click();
      const raw = await vi.waitFor(() => {
        const el = document.querySelector<HTMLTextAreaElement>("#cronImportRaw");
        if (!el) throw new Error("missing import textarea");
        return el;
      });
      raw.value = "name: Imported Check\nschedule: 0 */6 * * *";
      raw.dispatchEvent(new Event("input", { bubbles: true }));
      await vi.waitFor(() => {
        expect(buttonByText("Load into form").disabled).toBe(false);
      });
      buttonByText("Load into form").click();

      await vi.waitFor(() => {
        expect(importSpy).toHaveBeenCalledWith("line-1", {
          raw: "name: Imported Check\nschedule: 0 */6 * * *",
          format: "yaml",
          create: false,
        });
        expect(document.querySelector<HTMLInputElement>("#cronName")?.value).toBe("Imported Check");
      });

      buttonByText("Preview").click();
      await vi.waitFor(() => {
        expect(document.querySelector("[data-instructions-preview] strong")?.textContent).toBe("Hello");
      });

      buttonByText("Export YAML").click();
      await vi.waitFor(() => {
        expect(exportSpy).toHaveBeenCalledWith("line-1", "job-1", "yaml");
        expect(document.querySelector("[data-export-box]")?.textContent).toContain("name: Daily Digest");
      });
    } finally {
      await unmount(comp);
    }
  });

  it("shows run history, expands reports, and stops active runs", async () => {
    const runningRun: CronRun = {
      id: "run-1",
      status: "running",
      trigger: "manual",
      dry_run: false,
      started_at: 1800000000,
      duration_s: 12.5,
      notified: true,
      summary: "Inspecting logs",
    };
    vi.spyOn(cronApi, "list").mockResolvedValue({
      has_captain: true,
      default_timezone: "UTC",
      jobs: [makeJob()],
      pending_approvals: [],
    });
    vi.spyOn(cronApi, "listRuns").mockResolvedValue({ runs: [runningRun] });
    const getRunSpy = vi.spyOn(cronApi, "getRun").mockResolvedValue({
      run: runningRun,
      report_content: "Full run output here",
    });
    const stopSpy = vi.spyOn(cronApi, "stopRun").mockResolvedValue({
      run: { ...runningRun, status: "cancelled" },
    });

    const comp = mount(CronJobsTab, {
      target: document.body,
      props: { conversation: baseLine, close: vi.fn() },
    });
    try {
      await vi.waitFor(() => {
        expect(document.querySelector("[data-cron-job='job-1']")).not.toBeNull();
      });
      buttonByText("History").click();
      await vi.waitFor(() => {
        expect(document.querySelector("[data-run-row='run-1']")).not.toBeNull();
      });
      expect(document.body.textContent).toContain("notified");

      buttonByText("View report").click();
      await vi.waitFor(() => {
        expect(getRunSpy).toHaveBeenCalledWith("line-1", "job-1", "run-1");
        expect(document.querySelector("[data-run-report='run-1']")?.textContent).toContain(
          "Full run output here",
        );
      });

      buttonByText("Stop").click();
      await vi.waitFor(() => {
        expect(stopSpy).toHaveBeenCalledWith("line-1", "job-1", "run-1");
        expect(document.querySelector("[data-run-row='run-1']")?.textContent).toContain("cancelled");
      });
    } finally {
      await unmount(comp);
    }
  });
});
