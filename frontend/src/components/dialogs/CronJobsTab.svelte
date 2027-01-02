<script lang="ts">
  /** Cron Jobs tab inside ManagementDialog: job list, pending approvals, editor, and run history. */
  import CronApprovalsPanel from "./CronApprovalsPanel.svelte";
  import CronJobEditor from "./CronJobEditor.svelte";
  import CronRunHistory from "./CronRunHistory.svelte";
  import { cronApi, type CronApproval, type CronJob } from "../../lib/cron-api";
  import { cronStatusTone, formatCronTime } from "../../lib/cron-form";
  import type { Conversation } from "../../lib/contracts";
  import { ApiError } from "../../lib/http";

  interface Props {
    conversation: Conversation;
    close: () => void;
  }

  let { conversation, close }: Props = $props();
  let loading = $state(true);
  let hasCaptain = $state(false);
  let defaultTimezone = $state("UTC");
  let jobs = $state<CronJob[]>([]);
  let approvals = $state<CronApproval[]>([]);
  let error = $state("");
  let notice = $state("");
  let busyId = $state<string | null>(null);
  let confirmingDelete = $state<string | null>(null);
  let view = $state<{ mode: "list" | "edit" | "history"; job: CronJob | null; importOpen?: boolean }>({
    mode: "list",
    job: null,
  });

  const restrictedLine = $derived(Boolean(conversation.task_status) || Boolean(conversation.cron_job_id));

  function errText(failure: unknown, fallback: string): string {
    return failure instanceof ApiError
      ? failure.message
      : failure instanceof Error
        ? failure.message
        : fallback;
  }

  const approvalKey = (item: CronApproval): string => item.id;

  async function load(): Promise<void> {
    loading = true;
    error = "";
    try {
      const res = await cronApi.list(conversation.id);
      hasCaptain = res.has_captain;
      defaultTimezone = res.default_timezone || "UTC";
      jobs = res.jobs;
      approvals = res.pending_approvals;
    } catch (failure: unknown) {
      error = errText(failure, "could not load cron jobs");
    } finally {
      loading = false;
    }
  }

  $effect(() => {
    void conversation.id;
    void load();
  });

  async function toggleJob(job: CronJob): Promise<void> {
    busyId = job.id;
    error = "";
    notice = "";
    try {
      const res = await cronApi.toggle(conversation.id, job.id, !job.enabled);
      jobs = jobs.map((row) => (row.id === job.id ? { ...row, enabled: res.enabled } : row));
    } catch (failure: unknown) {
      error = errText(failure, "could not toggle cron job");
    } finally {
      busyId = null;
    }
  }

  async function runNow(job: CronJob, dryRun: boolean): Promise<void> {
    busyId = job.id;
    error = "";
    notice = "";
    try {
      await cronApi.run(conversation.id, job.id, dryRun);
      notice = dryRun ? `Started dry run for "${job.name}"` : `Started "${job.name}"`;
      await load();
    } catch (failure: unknown) {
      error = errText(failure, "could not start cron run");
    } finally {
      busyId = null;
    }
  }

  async function deleteJob(job: CronJob): Promise<void> {
    busyId = job.id;
    error = "";
    notice = "";
    try {
      await cronApi.remove(conversation.id, job.id);
      jobs = jobs.filter((row) => row.id !== job.id);
      confirmingDelete = null;
      notice = `Deleted "${job.name}"`;
    } catch (failure: unknown) {
      error = errText(failure, "could not delete cron job");
    } finally {
      busyId = null;
    }
  }

  async function decideApproval(item: CronApproval, approve: boolean): Promise<void> {
    const id = approvalKey(item);
    if (!id) return;
    busyId = id;
    error = "";
    try {
      if (approve) await cronApi.approve(conversation.id, id);
      else await cronApi.decline(conversation.id, id);
      await load();
    } catch (failure: unknown) {
      error = errText(failure, approve ? "could not approve cron change" : "could not decline cron change");
    } finally {
      busyId = null;
    }
  }
</script>

<div class="flex flex-col gap-3">
  {#if loading}
    <p class="py-5 text-cream-faint">loading cron jobs…</p>
  {:else if restrictedLine || !hasCaptain}
    <div class="rounded-md border border-dashed border-line bg-ink-3/40 p-5 text-[12.5px] text-cream-dim">
      {#if conversation.cron_job_id}
        This line is already a scheduled cron subline. Configure jobs on its parent line instead.
      {:else if conversation.task_status}
        Scheduled cron jobs cannot be attached to a task subline. Configure jobs on its parent line instead.
      {:else}
        Appoint a captain on the General tab to configure scheduled cron jobs for this line.
      {/if}
    </div>
  {:else if view.mode === "edit"}
    <CronJobEditor
      convId={conversation.id}
      job={view.job}
      {defaultTimezone}
      startImportOpen={Boolean(view.importOpen)}
      onsaved={(saved: CronJob) => {
        const exists = jobs.some((row) => row.id === saved.id);
        jobs = exists ? jobs.map((row) => (row.id === saved.id ? saved : row)) : [...jobs, saved];
        notice = exists ? `Updated "${saved.name}"` : `Created "${saved.name}"`;
        view = { mode: "list", job: null };
      }}
      oncancel={() => {
        view = { mode: "list", job: null };
      }}
    />
  {:else if view.mode === "history" && view.job}
    <CronRunHistory
      convId={conversation.id}
      job={view.job}
      onback={() => {
        view = { mode: "list", job: null };
      }}
    />
  {:else}
    <div class="flex flex-wrap items-center justify-between gap-2">
      <p class="dialog-note">Schedule recurring agent runs for this line.</p>
      <div class="flex flex-wrap gap-1.5">
        <button type="button" onclick={() => (view = { mode: "edit", job: null, importOpen: true })}>
          Import YAML/JSON
        </button>
        <button type="button" class="primary" onclick={() => (view = { mode: "edit", job: null })}>
          New cron job
        </button>
      </div>
    </div>

    <div class="line-status" class:error={Boolean(error)} aria-live="polite">{error || notice}</div>

    <CronApprovalsPanel
      {approvals}
      {busyId}
      ondecide={(item: CronApproval, approve: boolean) => {
        void decideApproval(item, approve);
      }}
    />

    {#if jobs.length === 0}
      <p class="py-4 text-[12px] text-cream-faint">No cron jobs scheduled on this line yet.</p>
    {:else}
      <div class="flex flex-col gap-2.5">
        {#each jobs as job (job.id)}
          <article
            class="flex flex-col gap-2 rounded-md border border-line bg-ink-3/50 p-3"
            data-cron-job={job.id}
          >
            <header class="flex flex-wrap items-center justify-between gap-2">
              <div class="flex flex-wrap items-center gap-2">
                <h4 class="text-[13px] font-normal text-cream">{job.name}</h4>
                <span class="rounded border border-line px-1.5 py-0.5 font-mono text-[10.5px] text-cream-dim">
                  {job.schedule} · {job.timezone}
                </span>
                {#if job.last_run_status}
                  <span
                    class="rounded border px-1.5 py-0.5 text-[10px] uppercase {cronStatusTone(
                      job.last_run_status,
                    )}"
                  >
                    {job.last_run_status}
                  </span>
                {/if}
              </div>
              <button
                type="button"
                role="switch"
                aria-checked={job.enabled}
                aria-label="Enable {job.name}"
                disabled={busyId === job.id}
                class="rounded border px-2 py-0.5 text-[10.5px] {job.enabled
                  ? 'border-green/50 bg-green/15 text-green'
                  : 'border-line bg-ink-2 text-cream-faint'}"
                onclick={() => void toggleJob(job)}
              >
                {job.enabled ? "Enabled" : "Paused"}
              </button>
            </header>

            <p class="text-[11px] text-cream-faint">
              Next run: <span class="text-cream-dim">{formatCronTime(job.next_run_at)}</span>
            </p>

            <div class="line-actions !justify-start flex-wrap !gap-1.5">
              <button type="button" disabled={busyId === job.id} onclick={() => void runNow(job, false)}>
                Run now
              </button>
              <button type="button" disabled={busyId === job.id} onclick={() => void runNow(job, true)}>
                Dry run
              </button>
              <button type="button" onclick={() => (view = { mode: "history", job })}>History</button>
              <button type="button" onclick={() => (view = { mode: "edit", job })}>Edit</button>
              {#if job.subline_conv_id}
                <a
                  href="#/c/{job.subline_conv_id}"
                  onclick={close}
                  class="inline-flex items-center rounded border border-line bg-ink-2 px-2 py-1 text-[11px] text-copper-hot no-underline hover:border-copper"
                >
                  Open subline
                </a>
              {/if}
              {#if confirmingDelete === job.id}
                <button
                  type="button"
                  class="danger"
                  disabled={busyId === job.id}
                  onclick={() => void deleteJob(job)}
                >
                  Confirm delete
                </button>
                <button type="button" onclick={() => (confirmingDelete = null)}>Cancel</button>
              {:else}
                <button type="button" onclick={() => (confirmingDelete = job.id)}>Delete</button>
              {/if}
            </div>
          </article>
        {/each}
      </div>
    {/if}
  {/if}
</div>
