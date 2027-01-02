<script lang="ts">
  /** Structured fields for creating or editing a cron job, including live schedule preview. */
  import { cronApi } from "../../lib/cron-api";
  import {
    CRON_SCHEDULE_PRESETS,
    NOTIFY_ON_OPTIONS,
    WAKE_CAPTAIN_OPTIONS,
    formatCronTime,
    type CronJobDraft,
  } from "../../lib/cron-form";
  import type { Preset } from "../../lib/preset-contracts";

  interface Props {
    convId: string;
    draft: CronJobDraft;
    presets: Preset[];
    busy: boolean;
  }

  let { convId, draft, presets, busy }: Props = $props();
  let previewLoading = $state(false);
  let previewValid = $state<boolean | null>(null);
  let previewRuns = $state<number[]>([]);
  let previewError = $state("");

  $effect(() => {
    const schedule = draft.schedule.trim();
    const timezone = draft.timezone.trim();
    if (!schedule) {
      previewValid = null;
      previewRuns = [];
      previewError = "";
      return;
    }
    let cancelled = false;
    // no-poll (b): one-shot debounce after schedule input
    const timer = setTimeout(() => {
      previewLoading = true;
      const body = timezone ? { schedule, timezone, count: 3 } : { schedule, count: 3 };
      void cronApi
        .preview(convId, body)
        .then((res) => {
          if (cancelled) return;
          previewValid = res.valid;
          previewRuns = res.next_runs;
          previewError = res.error ?? "";
        })
        .catch(() => {
          if (cancelled) return;
          previewValid = null;
          previewRuns = [];
          previewError = "Could not preview schedule";
        })
        .finally(() => {
          if (!cancelled) previewLoading = false;
        });
    }, 250);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  });
</script>

<div class="grid grid-cols-1 gap-3 min-[640px]:grid-cols-2">
  <div class="flex flex-col gap-1">
    <label for="cronName" class="text-[11px] text-cream-faint">Job name</label>
    <input
      id="cronName"
      type="text"
      bind:value={draft.name}
      placeholder="Morning health check"
      disabled={busy}
      class="rounded border border-line bg-ink-3 px-2.5 py-1.5 text-[12.5px] text-cream"
    />
  </div>
  <div class="flex flex-col gap-1">
    <label for="cronTimezone" class="text-[11px] text-cream-faint">Timezone (IANA)</label>
    <input
      id="cronTimezone"
      type="text"
      bind:value={draft.timezone}
      placeholder="UTC"
      disabled={busy}
      class="rounded border border-line bg-ink-3 px-2.5 py-1.5 font-mono text-[12px] text-cream"
    />
  </div>
</div>

<div class="flex flex-col gap-1.5">
  <div class="flex flex-wrap items-center justify-between gap-2">
    <label for="cronSchedule" class="text-[11px] text-cream-faint">Schedule (5-field cron)</label>
    <div class="flex flex-wrap gap-1">
      {#each CRON_SCHEDULE_PRESETS as chip (chip.schedule)}
        <button
          type="button"
          class="rounded border border-line bg-ink-3 px-2 py-0.5 text-[10.5px] text-cream-dim hover:border-copper hover:text-cream"
          disabled={busy}
          onclick={() => {
            draft.schedule = chip.schedule;
          }}
        >
          {chip.label}
        </button>
      {/each}
    </div>
  </div>
  <input
    id="cronSchedule"
    type="text"
    bind:value={draft.schedule}
    placeholder="0 8 * * *"
    disabled={busy}
    class="rounded border border-line bg-ink-3 px-2.5 py-1.5 font-mono text-[12.5px] text-cream"
  />
  <div class="min-h-[16px] text-[10.5px]" aria-live="polite" data-cron-preview>
    {#if previewLoading}
      <span class="text-cream-faint">Checking schedule…</span>
    {:else if previewValid === false || previewError}
      <span class="text-red">{previewError || "Invalid cron expression"}</span>
    {:else if previewValid && previewRuns.length > 0}
      <span class="text-green">
        Next: {previewRuns.map((ts) => formatCronTime(ts)).join(" · ")}
      </span>
    {/if}
  </div>
</div>

<div class="grid grid-cols-1 gap-3 min-[640px]:grid-cols-3">
  <div class="flex flex-col gap-1">
    <label for="cronPreset" class="text-[11px] text-cream-faint">Preset</label>
    <select
      id="cronPreset"
      bind:value={draft.preset}
      disabled={busy}
      class="rounded border border-line bg-ink-3 px-2.5 py-1.5 text-[12.5px] text-cream"
    >
      <option value="">Select a preset</option>
      {#each presets as preset (preset.id)}
        <option value={preset.name}>{preset.title} ({preset.name})</option>
      {/each}
    </select>
  </div>
  <div class="flex flex-col gap-1">
    <label for="cronTimeout" class="text-[11px] text-cream-faint">Timeout (seconds)</label>
    <input
      id="cronTimeout"
      type="number"
      min="60"
      max="3600"
      bind:value={draft.timeout_seconds}
      disabled={busy}
      class="rounded border border-line bg-ink-3 px-2.5 py-1.5 text-[12.5px] text-cream"
    />
  </div>
  <div class="flex flex-col gap-1">
    <label for="cronRetries" class="text-[11px] text-cream-faint">Max retries</label>
    <input
      id="cronRetries"
      type="number"
      min="0"
      max="3"
      bind:value={draft.max_retries}
      disabled={busy}
      class="rounded border border-line bg-ink-3 px-2.5 py-1.5 text-[12.5px] text-cream"
    />
  </div>
</div>

<div class="grid grid-cols-1 gap-3 min-[640px]:grid-cols-2">
  <div class="flex flex-col gap-1">
    <label for="cronCommand" class="text-[11px] text-cream-faint">Command override (optional)</label>
    <input
      id="cronCommand"
      type="text"
      bind:value={draft.command}
      placeholder="uses preset command"
      disabled={busy}
      class="rounded border border-line bg-ink-3 px-2.5 py-1.5 font-mono text-[12px] text-cream"
    />
  </div>
  <div class="flex flex-col gap-1">
    <label for="cronCwd" class="text-[11px] text-cream-faint">Working directory (optional)</label>
    <input
      id="cronCwd"
      type="text"
      bind:value={draft.cwd}
      placeholder="line default"
      disabled={busy}
      class="rounded border border-line bg-ink-3 px-2.5 py-1.5 font-mono text-[12px] text-cream"
    />
  </div>
</div>

<div class="grid grid-cols-1 gap-3 min-[640px]:grid-cols-2">
  <div class="flex flex-col gap-1">
    <label for="cronWakeCaptain" class="text-[11px] text-cream-faint">Wake captain</label>
    <select
      id="cronWakeCaptain"
      bind:value={draft.wake_captain}
      disabled={busy}
      class="rounded border border-line bg-ink-3 px-2.5 py-1.5 text-[12.5px] text-cream"
    >
      {#each WAKE_CAPTAIN_OPTIONS as opt (opt.value)}
        <option value={opt.value}>{opt.label}</option>
      {/each}
    </select>
  </div>
  <div class="flex flex-col gap-1">
    <label for="cronNotifyOn" class="text-[11px] text-cream-faint">Notify on</label>
    <select
      id="cronNotifyOn"
      bind:value={draft.notify_on}
      disabled={busy}
      class="rounded border border-line bg-ink-3 px-2.5 py-1.5 text-[12.5px] text-cream"
    >
      {#each NOTIFY_ON_OPTIONS as opt (opt.value)}
        <option value={opt.value}>{opt.label}</option>
      {/each}
    </select>
  </div>
</div>

<div class="flex flex-wrap gap-x-5 gap-y-2 text-[12px] text-cream-dim">
  <label class="flex items-center gap-2">
    <input type="checkbox" bind:checked={draft.enabled} disabled={busy} />
    Enabled
  </label>
  <label class="flex items-center gap-2">
    <input type="checkbox" bind:checked={draft.include_global_prose} disabled={busy} />
    Include global prose
  </label>
  <label class="flex items-center gap-2">
    <input type="checkbox" bind:checked={draft.include_parent_notes} disabled={busy} />
    Include parent notes
  </label>
  <label class="flex items-center gap-2">
    <input type="checkbox" bind:checked={draft.desktop_enabled} disabled={busy} />
    Desktop control enabled
  </label>
</div>
