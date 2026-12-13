<script lang="ts">
  import { onMount } from "svelte";
  import Modal from "../Modal.svelte";
  import { ApiError } from "../../lib/http";
  import type { Attachment } from "../../lib/contracts";
  import { memoryApi, type MemorySettings } from "../../lib/memory-api";
  import { formatMemoryBytes, memoryLimitBytes, memoryPresets, normalizeMemoryLimit } from "../../lib/memory";

  interface Props {
    attachment: Attachment;
    close: () => void;
  }
  let { attachment, close }: Props = $props();
  let settings = $state<MemorySettings | null>(null);
  let value = $state("");
  let error = $state("");
  let saving = $state(false);
  onMount(() => {
    void memoryApi
      .get(attachment.id)
      .then((result) => {
        settings = result;
        value = result.effective_limit;
      })
      .catch((failure: unknown) => {
        error = failure instanceof Error ? failure.message : "could not load memory settings";
      });
  });
  async function save(limit: string | null): Promise<void> {
    saving = true;
    error = "";
    try {
      await memoryApi.set(attachment.id, limit);
      close();
    } catch (failure: unknown) {
      error = failure instanceof ApiError ? failure.message : "could not save memory allowance";
      saving = false;
    }
  }
  function submit(event: SubmitEvent): void {
    event.preventDefault();
    const limit = normalizeMemoryLimit(value);
    if (!limit) {
      error = "Enter a positive size such as 4G, 512M, or 1024K.";
      return;
    }
    if (settings && memoryLimitBytes(limit) > settings.maximum_bytes) {
      error = "Size exceeds the host ceiling.";
      return;
    }
    if (settings && !settings.configured_limit && limit === settings.effective_limit) {
      close();
      return;
    }
    void save(limit);
  }
</script>

<Modal title="memory allowance · {attachment.name}" {close}>
  {#if settings}
    <p class="dialog-text">
      Current: {settings.effective_limit} ({settings.configured_limit ? "custom override" : "host default"})
    </p>
    {#if settings.live && attachment.memory_usage_bytes != null}<p class="dialog-text">
        Live usage: {formatMemoryBytes(attachment.memory_usage_bytes)}
      </p>{/if}
    <p class="dialog-text">Host ceiling: {formatMemoryBytes(settings.maximum_bytes)}</p>
    {#if settings.last_incident}<p class="dialog-text">
        Last incident: {settings.last_incident.reason} · {new Date(
          settings.last_incident.created_at * 1000,
        ).toLocaleString()}
      </p>{/if}
    <p class="dialog-text">
      {settings.live
        ? "Changes apply immediately to the running process."
        : "Changes apply on next resume or start."}
    </p>
    <div class="flex flex-wrap gap-2 my-3" aria-label="memory presets">
      {#each memoryPresets(settings.maximum_bytes) as preset (preset)}
        <button
          type="button"
          aria-pressed={value.trim().toUpperCase() === preset}
          class:primary={value.trim().toUpperCase() === preset}
          onclick={() => {
            value = preset;
            error = "";
          }}>{preset}</button
        >
      {/each}
    </div>
    <form class="line-form" onsubmit={submit}>
      <label for="memory-limit">Custom size</label>
      <input id="memory-limit" bind:value autocomplete="off" spellcheck="false" placeholder="4G" />
      <div class="line-actions">
        <button type="button" disabled={saving || !settings.configured_limit} onclick={() => save(null)}
          >Use default ({settings.default_limit})</button
        >
        <button type="button" onclick={close}>cancel</button>
        <button class="primary" type="submit" disabled={saving}>{saving ? "saving…" : "save"}</button>
      </div>
    </form>
  {:else if !error}<p class="dialog-text">Loading memory settings…</p>{/if}
  {#if error}<p class="line-status error" role="alert">{error}</p>{/if}
</Modal>
