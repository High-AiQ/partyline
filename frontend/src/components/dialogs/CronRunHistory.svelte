<script lang="ts">
  /** Run history list for a single cron job with expandable reports and Stop control for live runs. */
  import { cronApi, type CronJob, type CronRun } from "../../lib/cron-api";
  import { cronStatusTone, formatCronTime, formatDuration, runDurationSeconds } from "../../lib/cron-form";
  import { ApiError } from "../../lib/http";

  interface Props {
    convId: string;
    job: CronJob;
    onback: () => void;
  }

  let { convId, job, onback }: Props = $props();
  let runs = $state<CronRun[]>([]);
  let loading = $state(true);
  let error = $state("");
  let expandedRunId = $state<string | null>(null);
  let reportText = $state<Record<string, string>>({});
  let loadingReportId = $state<string | null>(null);
  let stoppingId = $state<string | null>(null);

  function errText(failure: unknown, fallback: string): string {
    return failure instanceof ApiError
      ? failure.message
      : failure instanceof Error
        ? failure.message
        : fallback;
  }

  async function loadRuns(): Promise<void> {
    loading = true;
    error = "";
    try {
      const response = await cronApi.listRuns(convId, job.id, 25);
      runs = response.runs;
    } catch (failure: unknown) {
      error = errText(failure, "could not load run history");
    } finally {
      loading = false;
    }
  }

  $effect(() => {
    void job.id;
    void loadRuns();
  });

  async function toggleReport(run: CronRun): Promise<void> {
    if (expandedRunId === run.id) {
      expandedRunId = null;
      return;
    }
    expandedRunId = run.id;
    if (run.id in reportText) return;
    loadingReportId = run.id;
    try {
      const detail = await cronApi.getRun(convId, job.id, run.id);
      reportText = { ...reportText, [run.id]: detail.report_content ?? "" };
    } catch (failure: unknown) {
      error = errText(failure, "could not load run report");
    } finally {
      loadingReportId = null;
    }
  }

  async function stopRun(run: CronRun): Promise<void> {
    stoppingId = run.id;
    error = "";
    try {
      const res = await cronApi.stopRun(convId, job.id, run.id);
      runs = runs.map((row) => (row.id === res.run.id ? res.run : row));
    } catch (failure: unknown) {
      error = errText(failure, "could not stop run");
    } finally {
      stoppingId = null;
    }
  }
</script>

<section class="flex flex-col gap-3" aria-label="Run history for {job.name}">
  <header class="flex flex-wrap items-center justify-between gap-2 border-b border-dashed border-line pb-2">
    <div>
      <h3 class="font-serif text-[18px] font-normal italic text-cream">History · {job.name}</h3>
      <p class="text-[11px] text-cream-faint">Latest 25 runs for this job</p>
    </div>
    <div class="flex gap-1.5">
      <button type="button" disabled={loading} onclick={() => void loadRuns()}>Refresh</button>
      <button type="button" onclick={onback}>Back to jobs</button>
    </div>
  </header>

  {#if error}
    <p class="line-status error" aria-live="polite">{error}</p>
  {/if}

  {#if loading}
    <p class="py-4 text-[12px] text-cream-faint">Loading run history…</p>
  {:else if runs.length === 0}
    <p class="py-4 text-[12px] text-cream-faint">No runs recorded for this job yet.</p>
  {:else}
    <div class="flex flex-col gap-2">
      {#each runs as run (run.id)}
        <article class="rounded-md border border-line bg-ink-3/50 p-3" data-run-row={run.id}>
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex flex-wrap items-center gap-1.5">
              <span class="rounded border px-1.5 py-0.5 text-[10px] uppercase {cronStatusTone(run.status)}">
                {run.status}
              </span>
              <span class="rounded border border-line px-1.5 py-0.5 text-[10px] text-cream-dim">
                {run.trigger}
              </span>
              {#if run.dry_run}
                <span class="rounded border border-sky/50 bg-sky/10 px-1.5 py-0.5 text-[10px] text-sky">
                  dry run
                </span>
              {/if}
              {#if run.notified}
                <span
                  class="rounded border border-copper/50 bg-copper/10 px-1.5 py-0.5 text-[10px] text-copper-hot"
                >
                  notified
                </span>
              {/if}
            </div>
            <span class="font-mono text-[10.5px] text-cream-faint">
              {formatCronTime(run.started_at ?? run.scheduled_at)} · {formatDuration(runDurationSeconds(run))}
            </span>
          </div>

          {#if run.summary}
            <p class="mt-1.5 text-[12px] text-cream-dim">{run.summary}</p>
          {/if}

          <div class="mt-2 flex flex-wrap gap-1.5">
            <button
              type="button"
              aria-expanded={expandedRunId === run.id}
              onclick={() => void toggleReport(run)}
            >
              {expandedRunId === run.id ? "Hide report" : "View report"}
            </button>
            {#if run.status === "running"}
              <button
                type="button"
                class="danger"
                disabled={stoppingId === run.id}
                onclick={() => void stopRun(run)}
              >
                {stoppingId === run.id ? "Stopping…" : "Stop"}
              </button>
            {/if}
          </div>

          {#if expandedRunId === run.id}
            <div class="mt-2 rounded border border-line bg-ink p-2.5" data-run-report={run.id}>
              {#if loadingReportId === run.id}
                <p class="text-[11px] text-cream-faint">Loading report…</p>
              {:else if reportText[run.id]}
                <pre
                  class="max-h-64 overflow-auto font-mono text-[11px] whitespace-pre-wrap text-cream">{reportText[
                    run.id
                  ]}</pre>
              {:else}
                <p class="text-[11px] text-cream-faint italic">No report content recorded.</p>
              {/if}
            </div>
          {/if}
        </article>
      {/each}
    </div>
  {/if}
</section>
