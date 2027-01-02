/** Form state, presets, and formatting helpers for cron jobs and run history. */
import type { CronJob, CronNotifyOn, CronRun, CronWakeCaptain } from "./cron-api";

export interface CronJobDraft {
  name: string;
  schedule: string;
  timezone: string;
  preset: string;
  command: string;
  cwd: string;
  instructions: string;
  timeout_seconds: string;
  max_retries: string;
  wake_captain: CronWakeCaptain;
  notify_on: CronNotifyOn;
  enabled: boolean;
  include_global_prose: boolean;
  include_parent_notes: boolean;
  desktop_enabled: boolean;
}

export const CRON_SCHEDULE_PRESETS: readonly { label: string; schedule: string }[] = [
  { label: "Daily 08:00", schedule: "0 8 * * *" },
  { label: "Every 6h", schedule: "0 */6 * * *" },
  { label: "Weekdays 09:00", schedule: "0 9 * * 1-5" },
];

export const WAKE_CAPTAIN_OPTIONS: readonly { value: CronWakeCaptain; label: string }[] = [
  { value: "always", label: "Always" },
  { value: "on_warning_or_fail", label: "On warning or fail" },
  { value: "on_change", label: "On change" },
  { value: "never", label: "Never" },
];

export const NOTIFY_ON_OPTIONS: readonly { value: CronNotifyOn; label: string }[] = [
  { value: "all", label: "All runs" },
  { value: "warnings_and_errors", label: "Warnings and errors" },
  { value: "errors_only", label: "Errors only" },
  { value: "on_change", label: "On change" },
  { value: "never", label: "Never" },
];

export function emptyCronDraft(defaultTimezone = "UTC"): CronJobDraft {
  return {
    name: "",
    schedule: "0 8 * * *",
    timezone: defaultTimezone || "UTC",
    preset: "",
    command: "",
    cwd: "",
    instructions: "",
    timeout_seconds: "600",
    max_retries: "1",
    wake_captain: "always",
    notify_on: "all",
    enabled: true,
    include_global_prose: true,
    include_parent_notes: true,
    desktop_enabled: false,
  };
}

export function draftFromCronJob(job: CronJob): CronJobDraft {
  return {
    name: job.name,
    schedule: job.schedule,
    timezone: job.timezone || "UTC",
    preset: job.preset,
    command: job.command ?? "",
    cwd: job.cwd ?? "",
    instructions: job.instructions,
    timeout_seconds: String(job.timeout_seconds),
    max_retries: String(job.max_retries),
    wake_captain: job.wake_captain,
    notify_on: job.notify_on,
    enabled: job.enabled,
    include_global_prose: job.include_global_prose,
    include_parent_notes: job.include_parent_notes,
    desktop_enabled: job.desktop_enabled,
  };
}

export function applyImportedToDraft(base: CronJobDraft, data: Record<string, unknown>): CronJobDraft {
  const source =
    data.job && typeof data.job === "object" && !Array.isArray(data.job)
      ? (data.job as Record<string, unknown>)
      : data.parsed && typeof data.parsed === "object" && !Array.isArray(data.parsed)
        ? (data.parsed as Record<string, unknown>)
        : data;
  const str = (key: string, fallback: string): string => {
    const val = source[key];
    return typeof val === "string" ? val : typeof val === "number" ? String(val) : fallback;
  };
  const bool = (key: string, fallback: boolean): boolean =>
    typeof source[key] === "boolean" ? source[key] : fallback;
  const wakeRaw = source.wake_captain;
  const wake = WAKE_CAPTAIN_OPTIONS.some((o) => o.value === wakeRaw)
    ? (wakeRaw as CronWakeCaptain)
    : base.wake_captain;
  const notifyRaw = source.notify_on;
  const notify = NOTIFY_ON_OPTIONS.some((o) => o.value === notifyRaw)
    ? (notifyRaw as CronNotifyOn)
    : base.notify_on;
  return {
    name: str("name", base.name),
    schedule: str("schedule", base.schedule),
    timezone: str("timezone", base.timezone),
    preset: str("preset", base.preset),
    command: str("command", base.command),
    cwd: str("cwd", base.cwd),
    instructions: str("instructions", base.instructions),
    timeout_seconds: str("timeout_seconds", base.timeout_seconds),
    max_retries: str("max_retries", base.max_retries),
    wake_captain: wake,
    notify_on: notify,
    enabled: bool("enabled", base.enabled),
    include_global_prose: bool("include_global_prose", base.include_global_prose),
    include_parent_notes: bool("include_parent_notes", base.include_parent_notes),
    desktop_enabled: bool("desktop_enabled", base.desktop_enabled),
  };
}

export function draftToCronPayload(draft: CronJobDraft): Record<string, unknown> {
  const timeout = Number(draft.timeout_seconds);
  const retries = Number(draft.max_retries);
  return {
    name: draft.name.trim(),
    schedule: draft.schedule.trim(),
    timezone: draft.timezone.trim() || "UTC",
    preset: draft.preset.trim(),
    command: draft.command.trim() || null,
    cwd: draft.cwd.trim() || null,
    instructions: draft.instructions,
    timeout_seconds: Number.isInteger(timeout) && timeout >= 60 && timeout <= 3600 ? timeout : 600,
    max_retries: Number.isInteger(retries) && retries >= 0 && retries <= 3 ? retries : 1,
    wake_captain: draft.wake_captain,
    notify_on: draft.notify_on,
    enabled: draft.enabled,
    include_global_prose: draft.include_global_prose,
    include_parent_notes: draft.include_parent_notes,
    desktop_enabled: draft.desktop_enabled,
    overlap_policy: "skip",
  };
}

export function formatCronTime(epochSeconds: number | null | undefined): string {
  if (epochSeconds == null || !Number.isFinite(epochSeconds)) return "—";
  return new Date(epochSeconds * 1000).toLocaleString();
}

export function runDurationSeconds(run: Pick<CronRun, "started_at" | "finished_at">): number | null {
  if (run.started_at == null || run.finished_at == null) return null;
  if (!Number.isFinite(run.started_at) || !Number.isFinite(run.finished_at)) return null;
  return Math.max(0, run.finished_at - run.started_at);
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds)) return "—";
  if (seconds < 60) return `${seconds.toFixed(1)}s`;
  const mins = Math.floor(seconds / 60);
  const rem = Math.round(seconds % 60);
  return `${String(mins)}m ${String(rem)}s`;
}

export function cronStatusTone(status: string | null | undefined): string {
  switch (status) {
    case "success":
      return "border-green/50 bg-green/10 text-green";
    case "warning":
      return "border-gold/50 bg-gold/10 text-gold";
    case "fail":
    case "timed_out":
    case "interrupted":
      return "border-red/50 bg-red/10 text-red";
    case "running":
    case "queued":
      return "border-copper/50 bg-copper/15 text-copper-hot";
    default:
      return "border-line bg-ink-3 text-cream-dim";
  }
}
