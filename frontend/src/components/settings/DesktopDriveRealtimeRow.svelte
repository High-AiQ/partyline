<script lang="ts">
  /** Live streaming Realtime STT selector (Off, OpenAI Realtime, Local Nemotron, or Custom). */
  import SettingRow from "./SettingRow.svelte";
  import type {
    DesktopDriveSettingsListing,
    DesktopRealtimeSttState,
  } from "../../lib/desktop-drive-contracts";
  import {
    DEFAULT_LOCAL_NEMOTRON_URL,
    LOCAL_REALTIME_DEFAULTS,
    REALTIME_STT_CUSTOM_VALUE,
    buildRealtimeSttGroups,
    defaultRealtimeUrlFor,
    formatRealtimeSttLabel,
    realtimeStateMeta,
  } from "../../lib/desktop-drive-helpers";
  import { desktopDrive } from "../../state/desktop-drive.svelte.js";

  interface Props {
    listing: DesktopDriveSettingsListing | null;
    choice?: string;
    custom?: string;
    baseUrl?: string;
    streaming?: boolean;
    needsBaseUrl: boolean;
    busy: boolean;
    modelError?: string | undefined;
    baseUrlError?: string | undefined;
  }

  let {
    listing,
    choice = $bindable("off"),
    custom = $bindable(""),
    baseUrl = $bindable(""),
    streaming = $bindable(true),
    needsBaseUrl,
    busy,
    modelError,
    baseUrlError,
  }: Props = $props();

  const groups = $derived(listing ? buildRealtimeSttGroups(listing) : []);
  const effectiveModel = $derived(choice === REALTIME_STT_CUSTOM_VALUE ? custom.trim() : choice);
  const urlPlaceholder = $derived(defaultRealtimeUrlFor(effectiveModel) ?? DEFAULT_LOCAL_NEMOTRON_URL);
  const knownDefaultUrls = new Set(Object.values(LOCAL_REALTIME_DEFAULTS));
  const liveState = $derived<DesktopRealtimeSttState | null>(
    needsBaseUrl && effectiveModel
      ? (desktopDrive.realtimeSttStates[effectiveModel] ??
          listing?.realtime_stt_states?.[effectiveModel] ?? { state: "not_loaded", detail: null })
      : null,
  );
  const badge = $derived(liveState ? realtimeStateMeta(liveState) : null);

  function onChoiceChange(): void {
    const suggested = defaultRealtimeUrlFor(choice);
    const trimmed = baseUrl.trim();
    if (suggested && (!trimmed || knownDefaultUrls.has(trimmed))) {
      baseUrl = suggested;
    }
  }
</script>

<SettingRow
  id="setting-desktop-drive-realtime-stt"
  label="Live transcription"
  control="desktopDriveRealtimeStt"
  description="Optional streaming Realtime WebSocket transcription for continuous Hands-free captions and low-latency voice commands. Local models load on demand and unload when idle. Leave Off to use the batch Settings → Voice preset."
  stacked
>
  {#if listing}
    <div class="flex flex-col gap-3">
      <div class="flex flex-wrap items-center gap-2">
        <select
          id="desktopDriveRealtimeStt"
          class="min-w-[220px] flex-1"
          bind:value={choice}
          onchange={onChoiceChange}
          disabled={busy}
          aria-invalid={Boolean(modelError)}
          aria-describedby={modelError ? "desktopDriveRealtimeStt-error" : undefined}
        >
          {#each groups as group (group.provider)}
            {#if group.provider === "off"}
              {#each group.options as option (option.model)}
                <option value={option.model}>{formatRealtimeSttLabel(option)}</option>
              {/each}
            {:else}
              <optgroup
                label={group.requiresKey
                  ? `${group.label} (${group.configured ? "API key configured" : "not configured"})`
                  : `${group.label} (local / custom URL)`}
              >
                {#each group.options as option (option.model)}
                  <option value={option.model} disabled={!option.available && option.model !== choice}>
                    {formatRealtimeSttLabel(option)}
                  </option>
                {/each}
              </optgroup>
            {/if}
          {/each}
          <option value={REALTIME_STT_CUSTOM_VALUE}>Custom (vendor:model)…</option>
        </select>

        {#if liveState && badge}
          <span
            data-realtime-stt-state={liveState.state}
            class="inline-flex items-center gap-1.5 rounded border px-2 py-0.5 text-[10.5px] font-medium {badge.badgeClass}"
            role="status"
          >
            <span class="size-[6px] rounded-full {badge.dotClass}" aria-hidden="true"></span>
            <span>{badge.label}</span>
          </span>
        {/if}
      </div>

      {#if effectiveModel !== "off"}
        <fieldset class="flex flex-col gap-1.5" data-speech-mode>
          <legend class="mb-1 text-[11px] text-cream-dim">Speech mode</legend>
          <label class="flex items-center gap-2 text-[12px]">
            <input
              type="radio"
              name="desktopDriveSpeechMode"
              value="streaming"
              checked={streaming}
              onchange={() => (streaming = true)}
              disabled={busy}
            />
            Streaming (live captions)
          </label>
          <label class="flex items-center gap-2 text-[12px]">
            <input
              type="radio"
              name="desktopDriveSpeechMode"
              value="batch"
              checked={!streaming}
              onchange={() => (streaming = false)}
              disabled={busy}
            />
            Send when done talking (after ~1.4s pause)
          </label>
          <p class="text-[10.5px] text-cream-faint">
            Switching applies when you reconnect Desktop Drive. Send when done talking records until about
            1.4s of silence, then transcribes once (with the selected local model, or Settings → Voice).
          </p>
        </fieldset>
      {/if}

      {#if liveState?.state === "error" && liveState.detail}
        <p class="text-[10.5px] text-red" role="alert" data-realtime-stt-state-detail>
          {liveState.detail}
        </p>
      {/if}

      {#if choice === REALTIME_STT_CUSTOM_VALUE}
        <div class="flex flex-col gap-1">
          <label for="desktopDriveCustomRealtimeStt" class="text-[11px] text-cream-dim">
            Custom live transcription model (vendor:model)
          </label>
          <input
            id="desktopDriveCustomRealtimeStt"
            type="text"
            class="w-full {modelError ? 'border-red' : ''}"
            placeholder="openai:gpt-4o-transcribe or openai-compatible:my-speech-model"
            bind:value={custom}
            disabled={busy}
            aria-invalid={Boolean(modelError)}
          />
        </div>
      {/if}

      {#if needsBaseUrl}
        <div class="flex flex-col gap-1">
          <label for="desktopDriveRealtimeSttBaseUrl" class="text-[11px] text-cream-dim">
            Realtime server base URL
          </label>
          <input
            id="desktopDriveRealtimeSttBaseUrl"
            type="url"
            class="w-full {baseUrlError ? 'border-red' : ''}"
            placeholder={urlPlaceholder}
            bind:value={baseUrl}
            disabled={busy}
            aria-invalid={Boolean(baseUrlError)}
            aria-describedby={baseUrlError ? "desktopDriveRealtimeSttBaseUrl-error" : undefined}
          />
          <p class="text-[10.5px] text-cream-faint">
            Use an HTTP(S) or WS(S) base URL without credentials, query, or fragment. Server OpenAI keys are
            never sent to compatible endpoints.
          </p>
          {#if baseUrlError}
            <p id="desktopDriveRealtimeSttBaseUrl-error" class="text-[10.5px] text-red" role="alert">
              {baseUrlError}
            </p>
          {/if}
        </div>
      {/if}
    </div>
  {:else}
    <p class="text-[11.5px] text-cream-faint">Loading live transcription options…</p>
  {/if}
  {#snippet status()}
    {#if modelError}
      <p id="desktopDriveRealtimeStt-error" class="text-[10.5px] text-red" role="alert">{modelError}</p>
    {/if}
  {/snippet}
</SettingRow>
