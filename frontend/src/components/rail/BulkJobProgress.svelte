<script lang="ts">
  /**
   * The background bulk archive/purge, in the rail.
   *
   * Sits above the new-line form so it stays visible with the archive drawer
   * shut. While a batch runs it shows the count, the line in hand and a cancel
   * button; a batch that failed or was cut short stays as a summary until it is
   * dismissed, so nobody misses which lines did not go through.
   */
  import { bulkJobs } from "../../state/bulk-jobs.svelte";

  const verb = $derived(bulkJobs.kind === "archive" ? "Archiving" : "Purging");
  const percent = $derived(bulkJobs.total ? Math.round((bulkJobs.completed / bulkJobs.total) * 100) : 0);
  const cancelling = $derived(bulkJobs.status === "cancelling");
</script>

{#if bulkJobs.active || bulkJobs.finished}
  <div
    id="bulkJob"
    class="border-t border-dashed border-line px-5 py-2.5 text-[11px] text-cream-dim"
    role="status"
    aria-live="polite"
  >
    {#if bulkJobs.active}
      <div class="flex items-center justify-between gap-2">
        <span class="bulk-title min-w-0 flex-1 leading-snug">
          {cancelling
            ? "Cancelling after current line…"
            : `${verb} ${String(bulkJobs.completed)} / ${String(bulkJobs.total)} lines…`}
        </span>
        <button
          type="button"
          class="bulk-cancel-job shrink-0 px-2 py-0.5 text-[10px] disabled:cursor-not-allowed disabled:opacity-40"
          disabled={cancelling}
          onclick={() => {
            bulkJobs.cancel();
          }}>{cancelling ? "cancelling…" : "cancel"}</button
        >
      </div>
      <div class="bulk-current mt-1 truncate text-[10px] text-cream-faint">{bulkJobs.currentName}</div>
      <div
        class="mt-1.5 h-1 overflow-hidden rounded bg-ink-3"
        role="progressbar"
        aria-label="{verb} progress"
        aria-valuemin="0"
        aria-valuemax={bulkJobs.total}
        aria-valuenow={bulkJobs.completed}
      >
        <div class="bulk-bar h-full bg-copper transition-[width]" style:width="{String(percent)}%"></div>
      </div>
    {:else}
      <div class="flex items-center justify-between gap-2">
        <span class="bulk-summary min-w-0 flex-1" class:text-red={bulkJobs.failed.length > 0}>
          {bulkJobs.summary}
        </span>
        <button
          type="button"
          class="bulk-dismiss shrink-0 px-2 py-0.5 text-[10px]"
          onclick={() => {
            bulkJobs.dismiss();
          }}>dismiss</button
        >
      </div>
      {#if bulkJobs.failed.length}
        <details class="bulk-failures mt-1 text-[10px] text-cream-faint">
          <summary class="cursor-pointer">details</summary>
          <ul class="mt-1 max-h-24 overflow-y-auto">
            {#each bulkJobs.failed as failure, index (index)}
              <li class="break-words py-0.5">{failure}</li>
            {/each}
          </ul>
        </details>
      {/if}
    {/if}
  </div>
{/if}
