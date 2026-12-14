<script lang="ts">
  import { api, ApiError } from "../../lib/api";
  import type { ImportPreview, PresetImport } from "../../lib/preset-contracts";
  import { session } from "../../state/session.svelte.js";

  interface Props {
    cancel: () => void;
    applied: () => void;
    conflict: () => void;
    paused: boolean;
  }

  let { cancel, applied, conflict, paused }: Props = $props();
  let toml = $state("");
  let mode = $state<PresetImport["mode"]>("merge");
  let preview = $state.raw<ImportPreview | null>(null);
  let busy = $state(false);
  let error = $state("");
  const actions = ["add", "update", "unchanged", "remove"] as const;

  function reset(): void {
    error = "";
    preview = null;
  }

  async function readFile(file: File | undefined): Promise<void> {
    if (!file) return;
    busy = true;
    reset();
    try {
      toml = await file.text();
    } catch {
      error = "Could not read the file. Paste its contents below.";
    } finally {
      busy = false;
    }
  }

  async function submit(apply: boolean): Promise<void> {
    busy = true;
    error = "";
    try {
      if (apply && preview?.valid && !paused) {
        const result = await api.importPresets({ toml, mode });
        session.presets = result.presets;
        applied();
      } else {
        preview = await api.previewPresets({ toml, mode });
      }
    } catch (failure) {
      preview = null;
      error = failure instanceof Error ? failure.message : "Could not import presets.";
      if (failure instanceof ApiError && failure.status === 409) conflict();
    } finally {
      busy = false;
    }
  }
</script>

<div class="flex items-center justify-between gap-2">
  <label class="text-xs text-cream" for="presetSource">Paste TOML or</label>
  <label
    class="relative cursor-pointer rounded border border-line bg-ink-3 px-3 py-1.5 text-xs text-cream focus-within:border-copper"
  >
    Choose file…
    <input
      type="file"
      accept=".toml"
      class="absolute inset-0 w-full cursor-pointer opacity-0"
      disabled={busy}
      onchange={(event) => {
        const input = event.currentTarget;
        void readFile(input.files?.[0]);
        input.value = "";
      }}
    />
  </label>
</div>
<textarea
  id="presetSource"
  class="min-h-24 shrink-0 rounded border border-line bg-ink p-2 text-xs text-cream focus:border-copper focus:outline-none"
  rows="6"
  spellcheck="false"
  placeholder="version = 1"
  disabled={busy}
  bind:value={toml}
  oninput={reset}></textarea>

<fieldset class="flex gap-5 text-xs" disabled={busy}>
  <legend class="sr-only">Import mode</legend>
  {#each ["merge", "replace"] as option (option)}
    <label class="flex items-center gap-1.5">
      <input type="radio" name="presetMode" value={option} bind:group={mode} onchange={reset} />
      {option === "merge" ? "Merge" : "Replace all"}
    </label>
  {/each}
</fieldset>
<p class={mode === "replace" ? "text-red text-xs" : "text-cream-dim text-xs"}>
  {mode === "replace"
    ? "Remove every preset whose ID is missing from this import."
    : "Update matching IDs and keep all other presets."}
</p>

{#if error || (preview && !preview.valid)}
  <p
    role="alert"
    class="rounded border border-red/60 bg-red/10 p-2 text-xs whitespace-pre-wrap wrap-anywhere text-red"
  >
    {error || preview?.errors.join("\n")}
  </p>
{:else if preview}
  <div role="status" class="flex flex-wrap gap-x-4 gap-y-1 text-xs text-cream">
    {#each actions as action (action)}
      <span class="capitalize">{action} <strong>{preview.summary[action]}</strong></span>
    {/each}
  </div>
  <ul class="divide-y divide-line rounded border border-line bg-ink-3 px-2 text-xs">
    {#each preview.items as item (item.id)}
      <li class="flex items-baseline gap-2 py-2 wrap-anywhere">
        <span
          class={[
            "w-20 shrink-0 rounded border px-1 text-center capitalize",
            {
              "text-red": item.action === "remove",
              "text-green": item.action === "add",
              "text-copper-hot": item.action === "update",
              "text-cream-dim": item.action === "unchanged",
            },
          ]}>{item.action}</span
        >
        <div>
          {item.title} <span class="text-cream-dim">({item.id})</span>
          {#if item.changed_fields.length}<p class="text-copper-hot">{item.changed_fields.join(", ")}</p>{/if}
        </div>
      </li>
    {/each}
  </ul>
{/if}

<div class="flex flex-wrap justify-end gap-2">
  <button type="button" disabled={busy} onclick={cancel}>Cancel</button>
  {#if preview?.valid}
    <button type="button" class="primary" disabled={busy || paused} onclick={() => submit(true)}
      >Apply import</button
    >
  {:else}
    <button type="button" class="primary" disabled={busy || !toml.trim()} onclick={() => submit(false)}
      >Preview</button
    >
  {/if}
</div>
