<script lang="ts">
  import { untrack } from "svelte";
  import SettingRow from "../settings/SettingRow.svelte";
  import { ApiError } from "../../lib/http";
  import { storageCleanup } from "../../state/storage-cleanup.svelte";
  import { sectionShown } from "../settings/section-shown";
  import { humanSize } from "../../lib/files";
  import { storageCleanupApi, type StorageCleanup, type StorageDetails } from "../../lib/storage-api";

  let { refreshed }: { refreshed: () => void } = $props();
  let inventory = $state<StorageDetails | null>(null);
  let report = $state<StorageCleanup | null>(null);
  let reportSweep = $state<number | null>(null);
  let busy = $state(false);
  let error = $state("");
  const shown = sectionShown("storage");
  const status = $derived(storageCleanup.status);
  const result = $derived(reportSweep === (status?.started_at ?? null) ? report : null);
  const removed = $derived(result?.removed.length ?? status?.removed_count ?? 0);
  const removedItems = $derived(`${removed.toLocaleString()} ${removed === 1 ? "item" : "items"}`);
  const notice = $derived(error.length ? error : status?.error);
  const disabled = $derived(busy || status?.running === true);
  const kept = $derived(inventory?.kept ?? []);
  const idleLines = $derived(inventory?.idle_lines ?? []);
  const protectedMirrors = $derived(result?.retained_mirrors ?? inventory?.retained_mirrors ?? []);
  const protectedCount = $derived(protectedMirrors.reduce((total, item) => total + item.count, 0));

  let request = 0;
  let connection = storageCleanup.connections;
  let completion = storageCleanup.completions;

  async function load(): Promise<boolean> {
    const id = ++request;
    const wireRevision = storageCleanup.wireRevision;
    try {
      const details = await storageCleanupApi.details();
      if (id === request) {
        inventory = details;
        storageCleanup.hydrate(details.cleanup_status, wireRevision);
      }
      return true;
    } catch (failure: unknown) {
      if (id === request)
        error = failure instanceof Error ? failure.message : "could not load storage details";
      return false;
    }
  }

  $effect(() => {
    if (!shown()) return;
    const nextConnection = storageCleanup.connections;
    const nextCompletion = storageCleanup.completions;
    untrack(() => {
      if (connection !== nextConnection || completion !== nextCompletion) refreshed();
      connection = nextConnection;
      completion = nextCompletion;
      void load();
    });
  });

  async function clean(path?: string): Promise<void> {
    if (disabled) return;
    const before = storageCleanup.completions;
    busy = true;
    error = "";
    try {
      const cleaned = await storageCleanupApi.cleanup(path ? [path] : []);
      if (before === storageCleanup.completions) {
        refreshed();
        await load();
      }
      reportSweep = status?.started_at ?? null;
      report = cleaned;
    } catch (failure: unknown) {
      if (failure instanceof ApiError && failure.status === 409) {
        error = failure.message;
        if ((await load()) && storageCleanup.status?.started_at != null) error = "";
      } else {
        error = failure instanceof Error ? failure.message : "could not clean up storage";
      }
    } finally {
      busy = false;
    }
  }
</script>

<SettingRow
  id="setting-storage-cleanup"
  label="Automatic cleanup"
  description="On by default. Stopped processes shed recreatable caches. Retired and orphaned worktrees are removed after saving Git changes for recovery. Ignored files outside known caches are kept for your decision. Live processes and saved restarts are protected."
  stacked
>
  <button type="button" onclick={() => void clean()} {disabled}> Clean up now </button>
  <div class={["line-status", { error: Boolean(notice) && !status?.running }]} aria-live="polite">
    {#if status?.running}
      {status.trigger === "startup" ? "Startup cleanup running" : "Cleaning up"}
      {#if status.phase}
        — {status.phase}{status.total
          ? ` ${status.processed.toLocaleString()} / ${status.total.toLocaleString()}`
          : ""}
      {/if}
      · {status.removed_count.toLocaleString()} removed · {humanSize(status.freed_bytes)} freed
    {:else if notice}
      {notice}
    {:else if result != null || status?.finished_at != null}
      Net freed {humanSize(result?.freed_bytes ?? status?.freed_bytes ?? 0)} · removed {removedItems}.
    {/if}
  </div>
  {#if result?.skipped.length}
    <details class="text-[12px] text-cream-dim">
      <summary>Kept {result.skipped.length} items</summary>
      <ul>
        {#each result.skipped as item, index (index)}
          <li class="break-words py-1">
            {item.path} · {humanSize(item.size_bytes)} — {item.reason}
            {#if item.remove_anyway_allowed}
              <button type="button" {disabled} onclick={() => void clean(item.path)}
                >Remove anyway<span class="sr-only"> {item.path}</span></button
              >
              <span>Ignored files will be deleted.</span>
            {/if}
          </li>
        {/each}
      </ul>
    </details>
  {/if}
  {#if kept.length}
    <details class="text-[12px] text-cream-dim">
      <summary>Kept worktrees, mirrors and orphans ({kept.length})</summary>
      <ul>
        {#each kept as item, index (index)}
          <li class="break-words py-1">
            {item.path} · {humanSize(item.size_bytes)} — {item.reason}
            {#if item.remove_anyway_allowed}
              <button type="button" {disabled} onclick={() => void clean(item.path)}
                >Remove anyway<span class="sr-only"> {item.path}</span></button
              >
              <span>Ignored files will be deleted.</span>
            {/if}
          </li>
        {/each}
      </ul>
    </details>
  {/if}
  {#if protectedMirrors.length}
    <details class="text-[12px] text-cream-dim">
      <summary>Protected mirrors ({protectedCount})</summary>
      <ul>
        {#each protectedMirrors as item, index (index)}
          <li class="break-words py-1">{item.name} · {item.count} mirrors — {item.reason}</li>
        {/each}
      </ul>
    </details>
  {/if}
  {#if idleLines.length}
    <div class="text-[12px] text-cream-dim">
      <p>Open lines idle over 14 days · review when ready; these stay open.</p>
      <ul>
        {#each idleLines as line (line.id)}
          <li class="py-1">{line.name} · {humanSize(line.size_bytes)}</li>
        {/each}
      </ul>
    </div>
  {/if}
</SettingRow>
