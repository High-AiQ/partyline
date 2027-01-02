<script lang="ts">
  /** Create/edit view for a cron job: fields, Markdown prompt editor, and YAML/JSON import & export. */
  import { onMount, untrack } from "svelte";
  import CronJobFields from "./CronJobFields.svelte";
  import { cronApi, type CronJob } from "../../lib/cron-api";
  import {
    applyImportedToDraft,
    draftFromCronJob,
    draftToCronPayload,
    emptyCronDraft,
    type CronJobDraft,
  } from "../../lib/cron-form";
  import { ApiError } from "../../lib/http";
  import { presetApi } from "../../lib/preset-api";
  import type { Preset } from "../../lib/preset-contracts";
  import { renderMessage } from "../../lib/markdown";
  import { copyText } from "../../lib/clipboard";

  interface Props {
    convId: string;
    job: CronJob | null;
    defaultTimezone: string;
    startImportOpen?: boolean;
    onsaved: (job: CronJob) => void;
    oncancel: () => void;
  }

  let { convId, job, defaultTimezone, startImportOpen = false, onsaved, oncancel }: Props = $props();
  let draft = $state<CronJobDraft>(
    untrack(() => (job ? draftFromCronJob(job) : emptyCronDraft(defaultTimezone))),
  );
  let presets = $state<Preset[]>([]);
  let instructionsMode = $state<"write" | "preview">("write");
  let showImport = $state(untrack(() => startImportOpen));
  let importFormat = $state<"yaml" | "json">("yaml");
  let importRaw = $state("");
  let importing = $state(false);
  let exported = $state<{ format: "yaml" | "json"; content: string } | null>(null);
  let copied = $state(false);
  let saving = $state(false);
  let error = $state("");

  onMount(() => {
    void presetApi
      .presets()
      .then((list) => {
        presets = list;
        if (!draft.preset && list[0]) draft.preset = list[0].name;
      })
      .catch(() => {
        presets = [];
      });
  });

  function errText(failure: unknown, fallback: string): string {
    return failure instanceof ApiError
      ? failure.message
      : failure instanceof Error
        ? failure.message
        : fallback;
  }

  async function save(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    if (!draft.name.trim()) {
      error = "Job name is required.";
      return;
    }
    if (!draft.schedule.trim()) {
      error = "Cron schedule is required.";
      return;
    }
    if (!draft.preset.trim()) {
      error = "Preset is required.";
      return;
    }
    if (!draft.instructions.trim()) {
      error = "Instructions are required.";
      return;
    }
    saving = true;
    error = "";
    try {
      const payload = draftToCronPayload(draft);
      const saved = job
        ? await cronApi.update(convId, job.id, payload)
        : await cronApi.create(convId, payload);
      onsaved(saved);
    } catch (failure: unknown) {
      error = errText(failure, "could not save cron job");
    } finally {
      saving = false;
    }
  }

  async function runImport(): Promise<void> {
    if (!importRaw.trim()) return;
    importing = true;
    error = "";
    try {
      const result = await cronApi.importJob(convId, {
        raw: importRaw,
        format: importFormat,
        create: false,
      });
      draft = applyImportedToDraft(draft, result);
      showImport = false;
      importRaw = "";
    } catch (failure: unknown) {
      error = errText(failure, "could not parse imported cron definition");
    } finally {
      importing = false;
    }
  }

  async function runExport(format: "yaml" | "json"): Promise<void> {
    if (!job) return;
    error = "";
    copied = false;
    try {
      const result = await cronApi.exportJob(convId, job.id, format);
      exported = { format, content: result.content };
    } catch (failure: unknown) {
      error = errText(failure, "could not export cron job");
    }
  }

  async function copyExport(): Promise<void> {
    if (!exported) return;
    copied = await copyText(exported.content);
  }
</script>

<form class="flex flex-col gap-3" onsubmit={save} aria-label={job ? "Edit cron job" : "Create cron job"}>
  <header class="flex flex-wrap items-center justify-between gap-2 border-b border-dashed border-line pb-2">
    <h3 class="font-serif text-[18px] font-normal italic text-cream">
      {job ? `Edit · ${job.name}` : "New cron job"}
    </h3>
    <div class="flex flex-wrap gap-1.5">
      <button type="button" onclick={() => (showImport = !showImport)}>
        {showImport ? "Hide import" : "Import YAML/JSON"}
      </button>
      {#if job}
        <button type="button" onclick={() => void runExport("yaml")}>Export YAML</button>
        <button type="button" onclick={() => void runExport("json")}>Export JSON</button>
      {/if}
    </div>
  </header>

  {#if showImport}
    <div class="flex flex-col gap-2 rounded border border-copper/40 bg-ink-3/70 p-3" data-import-drawer>
      <div class="flex flex-wrap items-center gap-2">
        <label for="cronImportFormat" class="text-[11px] text-cream-faint">Format</label>
        <select
          id="cronImportFormat"
          bind:value={importFormat}
          class="rounded border border-line bg-ink-2 px-2 py-1 text-[12px] text-cream"
        >
          <option value="yaml">YAML</option>
          <option value="json">JSON</option>
        </select>
      </div>
      <textarea
        id="cronImportRaw"
        rows={5}
        bind:value={importRaw}
        placeholder="Paste cron job YAML or JSON…"
        class="w-full rounded border border-line bg-ink-2 p-2 font-mono text-[11.5px] text-cream"></textarea>
      <div class="line-actions !justify-start">
        <button
          type="button"
          class="primary"
          disabled={importing || !importRaw.trim()}
          onclick={() => void runImport()}
        >
          {importing ? "Parsing…" : "Load into form"}
        </button>
        <button type="button" onclick={() => (showImport = false)}>Cancel</button>
      </div>
    </div>
  {/if}

  {#if exported}
    <div class="flex flex-col gap-2 rounded border border-line bg-ink-3/70 p-3" data-export-box>
      <div class="flex items-center justify-between gap-2">
        <span class="text-[11px] uppercase tracking-[0.06em] text-cream-faint">
          Exported {exported.format}
        </span>
        <div class="flex gap-1.5">
          <button type="button" onclick={() => void copyExport()}>{copied ? "Copied" : "Copy"}</button>
          <button type="button" onclick={() => (exported = null)}>Close</button>
        </div>
      </div>
      <pre
        class="max-h-48 overflow-auto rounded border border-line bg-ink p-2.5 font-mono text-[11px] text-cream">{exported.content}</pre>
    </div>
  {/if}

  <CronJobFields {convId} {draft} {presets} busy={saving} />

  <div class="flex flex-col gap-1.5">
    <div class="flex items-center justify-between gap-2">
      <label for="cronInstructions" class="text-[11px] text-cream-faint">
        Instructions (Markdown prompt)
      </label>
      <div class="flex gap-1" role="group" aria-label="Instructions editor mode">
        <button
          type="button"
          class={instructionsMode === "write" ? "primary" : ""}
          aria-pressed={instructionsMode === "write"}
          onclick={() => (instructionsMode = "write")}
        >
          Write
        </button>
        <button
          type="button"
          class={instructionsMode === "preview" ? "primary" : ""}
          aria-pressed={instructionsMode === "preview"}
          onclick={() => (instructionsMode = "preview")}
        >
          Preview
        </button>
      </div>
    </div>
    {#if instructionsMode === "write"}
      <textarea
        id="cronInstructions"
        rows={8}
        bind:value={draft.instructions}
        disabled={saving}
        placeholder="Describe what the scheduled process should inspect and report…"
        class="w-full rounded border border-line bg-ink-3 p-2.5 font-mono text-[12px] leading-[1.5] text-cream"
      ></textarea>
    {:else}
      <div
        class="body min-h-[160px] max-h-72 overflow-auto rounded border border-line bg-ink p-3 text-[12.5px] leading-[1.55] text-cream"
        data-instructions-preview
      >
        {#if draft.instructions.trim()}
          <!-- eslint-disable-next-line svelte/no-at-html-tags -- escaped and sanitized by renderMessage -->
          {@html renderMessage(draft.instructions, true)}
        {:else}
          <p class="text-cream-faint italic">Nothing to preview yet.</p>
        {/if}
      </div>
    {/if}
  </div>

  {#if error}
    <p class="line-status error" aria-live="polite">{error}</p>
  {/if}

  <div class="line-actions !justify-start">
    <button type="submit" class="primary" disabled={saving}>
      {saving ? "Saving…" : job ? "Save job" : "Create job"}
    </button>
    <button type="button" disabled={saving} onclick={oncancel}>Cancel</button>
  </div>
</form>
