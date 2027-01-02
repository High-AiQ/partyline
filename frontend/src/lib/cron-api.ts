/** REST client and schemas for scheduled cron jobs, run history, and cron approvals. */
import { z } from "zod";
import { OkResultSchema } from "./contracts";
import { request } from "./http";

export const CronWakeCaptainSchema = z.enum(["always", "on_warning_or_fail", "on_change", "never"]);
export type CronWakeCaptain = z.infer<typeof CronWakeCaptainSchema>;

export const CronNotifyOnSchema = z.enum(["all", "warnings_and_errors", "errors_only", "on_change", "never"]);
export type CronNotifyOn = z.infer<typeof CronNotifyOnSchema>;

export const CronRunStatusSchema = z.enum([
  "queued",
  "running",
  "success",
  "warning",
  "fail",
  "timed_out",
  "interrupted",
  "cancelled",
  "skipped_overlap",
]);
export type CronRunStatus = z.infer<typeof CronRunStatusSchema>;

export const CronJobSchema = z
  .object({
    id: z.string(),
    parent_conv_id: z.string().optional(),
    subline_conv_id: z.string().nullish(),
    name: z.string(),
    schedule: z.string(),
    timezone: z.string().default("UTC"),
    preset: z.string().default(""),
    command: z.string().nullish(),
    cwd: z.string().nullish(),
    instructions: z.string().default(""),
    enabled: z.boolean().default(true),
    approved: z.boolean().default(true),
    include_global_prose: z.boolean().default(true),
    include_parent_notes: z.boolean().default(true),
    desktop_enabled: z.boolean().default(false),
    wake_captain: CronWakeCaptainSchema.default("always"),
    notify_on: CronNotifyOnSchema.default("all"),
    timeout_seconds: z.number().int().default(600),
    max_retries: z.number().int().default(1),
    overlap_policy: z.string().default("skip"),
    last_run_id: z.string().nullish(),
    last_run_status: z.string().nullish(),
    last_success_at: z.number().nullish(),
    last_report_path: z.string().nullish(),
    consecutive_failures: z.number().int().default(0),
    next_run_at: z.number().nullish(),
  })
  .loose();
export type CronJob = z.infer<typeof CronJobSchema>;

export const CronToggleResponseSchema = z.object({ enabled: z.boolean() }).loose();
export type CronToggleResponse = z.infer<typeof CronToggleResponseSchema>;

export const CronRunSchema = z
  .object({
    id: z.string(),
    job_id: z.string().optional(),
    trigger: z.string().default("schedule"),
    dry_run: z.boolean().default(false),
    attempt: z.number().int().default(1),
    status: z.string(),
    previous_status: z.string().nullish(),
    summary: z.string().nullish(),
    report_path: z.string().nullish(),
    notified: z.boolean().default(false),
    scheduled_at: z.number().nullish(),
    started_at: z.number().nullish(),
    finished_at: z.number().nullish(),
    error_reason: z.string().nullish(),
  })
  .loose();
export type CronRun = z.infer<typeof CronRunSchema>;

export const CronApprovalSchema = z
  .object({
    id: z.string(),
    parent_conv_id: z.string().optional(),
    job_id: z.string().nullish(),
    action: z.string(),
    requester: z.string(),
    payload: z.record(z.string(), z.unknown()).default({}),
    diff_text: z.string().default(""),
    created_at: z.number().nullish(),
  })
  .loose();
export type CronApproval = z.infer<typeof CronApprovalSchema>;

export const CronListResponseSchema = z.object({
  has_captain: z.boolean(),
  default_timezone: z.string().default("UTC"),
  jobs: z.array(CronJobSchema).default([]),
  pending_approvals: z.array(CronApprovalSchema).default([]),
});
export type CronListResponse = z.infer<typeof CronListResponseSchema>;

export const CronPreviewResponseSchema = z.object({
  valid: z.boolean(),
  next_runs: z.array(z.number()).default([]),
  error: z.string().nullish(),
});
export type CronPreviewResponse = z.infer<typeof CronPreviewResponseSchema>;

export const CronImportResponseSchema = z
  .object({
    job: z.record(z.string(), z.unknown()).optional(),
    parsed: z.record(z.string(), z.unknown()).optional(),
  })
  .loose();
export type CronImportResponse = z.infer<typeof CronImportResponseSchema>;

export const CronExportResponseSchema = z.object({
  format: z.string(),
  content: z.string(),
});
export type CronExportResponse = z.infer<typeof CronExportResponseSchema>;

export const CronRunResponseSchema = z.object({ run: CronRunSchema });
export const CronRunsResponseSchema = z.object({ runs: z.array(CronRunSchema).default([]) });
export const CronRunDetailResponseSchema = z.object({
  run: CronRunSchema,
  report_content: z.string().nullish(),
});

const base = (convId: string): string => `/api/conversations/${encodeURIComponent(convId)}/crons`;

export const cronApi = {
  list: (convId: string): Promise<CronListResponse> =>
    request(base(convId), {
      schema: CronListResponseSchema,
      fallback: "could not load cron jobs",
    }),

  create: (convId: string, body: Record<string, unknown>): Promise<CronJob> =>
    request(base(convId), {
      method: "POST",
      body,
      schema: CronJobSchema,
      fallback: "could not create cron job",
    }),

  update: (convId: string, jobId: string, body: Record<string, unknown>): Promise<CronJob> =>
    request(`${base(convId)}/${encodeURIComponent(jobId)}`, {
      method: "PUT",
      body,
      schema: CronJobSchema,
      fallback: "could not update cron job",
    }),

  toggle: (convId: string, jobId: string, enabled: boolean): Promise<CronToggleResponse> =>
    request(`${base(convId)}/${encodeURIComponent(jobId)}/toggle`, {
      method: "POST",
      body: { enabled },
      schema: CronToggleResponseSchema,
      fallback: "could not toggle cron job",
    }),

  remove: (convId: string, jobId: string) =>
    request(`${base(convId)}/${encodeURIComponent(jobId)}`, {
      method: "DELETE",
      schema: OkResultSchema,
      fallback: "could not delete cron job",
    }),

  preview: (
    convId: string,
    body: { schedule: string; timezone?: string; count?: number },
  ): Promise<CronPreviewResponse> =>
    request(`${base(convId)}/preview`, {
      method: "POST",
      body,
      schema: CronPreviewResponseSchema,
      fallback: "could not preview schedule",
    }),

  importJob: (
    convId: string,
    body: { raw: string; format: "yaml" | "json"; create: boolean },
  ): Promise<CronImportResponse> =>
    request(`${base(convId)}/import`, {
      method: "POST",
      body,
      schema: CronImportResponseSchema,
      fallback: "could not import cron job",
    }),

  exportJob: (convId: string, jobId: string, format: "yaml" | "json"): Promise<CronExportResponse> =>
    request(`${base(convId)}/${encodeURIComponent(jobId)}/export?format=${format}`, {
      schema: CronExportResponseSchema,
      fallback: "could not export cron job",
    }),

  run: (convId: string, jobId: string, dryRun: boolean) =>
    request(`${base(convId)}/${encodeURIComponent(jobId)}/run`, {
      method: "POST",
      body: { dry_run: dryRun },
      schema: CronRunResponseSchema,
      fallback: "could not start cron run",
    }),

  listRuns: (convId: string, jobId: string, limit = 25) =>
    request(`${base(convId)}/${encodeURIComponent(jobId)}/runs?limit=${String(limit)}`, {
      schema: CronRunsResponseSchema,
      fallback: "could not load run history",
    }),

  getRun: (convId: string, jobId: string, runId: string) =>
    request(`${base(convId)}/${encodeURIComponent(jobId)}/runs/${encodeURIComponent(runId)}`, {
      schema: CronRunDetailResponseSchema,
      fallback: "could not load run report",
    }),

  stopRun: (convId: string, jobId: string, runId: string) =>
    request(`${base(convId)}/${encodeURIComponent(jobId)}/runs/${encodeURIComponent(runId)}/stop`, {
      method: "POST",
      schema: CronRunResponseSchema,
      fallback: "could not stop run",
    }),

  approve: (convId: string, approvalId: string) =>
    request(`${base(convId)}/approvals/${encodeURIComponent(approvalId)}/approve`, {
      method: "POST",
      schema: z.unknown(),
      fallback: "could not approve cron change",
    }),

  decline: (convId: string, approvalId: string) =>
    request(`${base(convId)}/approvals/${encodeURIComponent(approvalId)}`, {
      method: "DELETE",
      schema: z.unknown(),
      fallback: "could not decline cron change",
    }),
};
