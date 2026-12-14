<script lang="ts">
  /** Every saved preset, editable. */
  import { onMount } from "svelte";
  import { api } from "../../lib/api";
  import { copyText } from "../../lib/clipboard";
  import type { PresetStatus } from "../../lib/preset-contracts";
  import PresetImportPanel from "./PresetImportPanel.svelte";
  import Modal from "../Modal.svelte";
  import PresetCard from "./PresetCard.svelte";
  import { filterPresets } from "../../lib/preset-search";
  import { session } from "../../state/session.svelte.js";

  interface Props {
    close: () => void;
  }

  let { close }: Props = $props();
  let query = $state("");
  const matchingIds = $derived(new Set(filterPresets(session.presets, query).map((preset) => preset.id)));

  let status = $state.raw<PresetStatus | null>(null);
  let importing = $state(false);
  let loading = $state(true);
  let notice = $state("");
  let error = $state("");
  const paused = $derived(loading || !status?.valid);
  const filtered = $derived(Boolean(query.trim()));

  onMount(() => {
    void reload();
  });

  async function reload(): Promise<void> {
    loading = true;
    error = "";
    try {
      status = await session.refreshPresets();
    } catch {
      status = null;
      error = "Could not refresh presets.";
    } finally {
      loading = false;
    }
  }

  async function exportPresets(copy: boolean): Promise<void> {
    error = notice = "";
    try {
      const result = await api.exportPresets(filtered ? [...matchingIds] : undefined);
      if (copy) {
        if (await copyText(result.toml)) notice = "TOML copied.";
        else error = "Clipboard unavailable. Use Export to download the file.";
        return;
      }
      const url = URL.createObjectURL(new Blob([result.toml], { type: "application/toml" }));
      const link = document.createElement("a");
      link.href = url;
      link.download = result.filename;
      link.click();
      URL.revokeObjectURL(url);
    } catch (failure) {
      error = failure instanceof Error ? failure.message : "Could not export presets.";
    }
  }

  function focusSearch(input: HTMLInputElement): void {
    input.focus({ preventScroll: true });
  }
</script>

<Modal title={importing ? "Import presets" : "presets"} {close}>
  {#snippet tools()}
    {#if !importing && session.presets.length}
      <label class="sr-only" for="presetSearch">search presets</label>
      <input
        id="presetSearch"
        class="min-w-0 flex-1"
        type="search"
        autocomplete="off"
        placeholder="search presets"
        bind:value={query}
        {@attach focusSearch}
        onkeydown={(event) => {
          if (event.key !== "Escape" || !query || event.isComposing) return;
          event.preventDefault();
          event.stopPropagation();
          query = "";
        }}
      />
    {/if}
  {/snippet}
  {#if status}
    <code class="text-[11px] text-cream-dim wrap-anywhere select-all">{status.path}</code>
  {/if}
  {#if status && !status.valid}
    <div role="alert" class="rounded border border-red/70 bg-red/10 p-3 text-xs">
      <strong class="text-red">Preset file error</strong>
      <p class="mt-1 whitespace-pre-wrap wrap-anywhere">{status.error}</p>
      <p class="my-2">Last-known-good presets are active. Saves are paused until you fix the file.</p>
      <button type="button" disabled={loading} onclick={reload}>Reload</button>
    </div>
  {/if}
  {#if error}
    <div role="alert" class="text-xs text-red wrap-anywhere">
      {error}
      {#if !status}<button type="button" onclick={reload}>Reload</button>{/if}
    </div>
  {/if}
  {#if importing}
    <PresetImportPanel
      {paused}
      cancel={() => (importing = false)}
      conflict={reload}
      applied={() => {
        query = "";
        importing = false;
        notice = "Presets imported.";
      }}
    />
  {:else}
    <div class="flex flex-wrap items-center gap-2">
      <button type="button" disabled={!matchingIds.size} onclick={() => exportPresets(false)}
        >Export{filtered ? ` (${String(matchingIds.size)})` : ""}</button
      >
      <button type="button" disabled={!matchingIds.size} onclick={() => exportPresets(true)}>Copy TOML</button
      >
      <button
        type="button"
        class="primary ml-auto"
        disabled={paused}
        onclick={() => {
          notice = error = "";
          importing = true;
        }}>Import</button
      >
    </div>
    {#if notice}<p class="text-xs text-green" role="status">{notice}</p>{/if}
  {/if}
  <div hidden={importing} class="space-y-2.5">
    {#if !session.presets.length}
      <div class="dialog-note">no presets yet — fill the attach form and hit save</div>
    {:else}
      <div class="dialog-note" role="status" hidden={matchingIds.size > 0}>
        no presets match “{query.trim()}”
      </div>
      {#each session.presets as preset (preset.id)}
        <fieldset class="min-w-0" hidden={!matchingIds.has(preset.id)} disabled={paused}>
          <PresetCard {preset} onconflict={reload} />
        </fieldset>
      {/each}
    {/if}
  </div>
</Modal>
