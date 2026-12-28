<script lang="ts">
  /** Planner model selector with server provider status badges, local Qwen3-VL state, and custom URL support. */
  import SettingRow from "./SettingRow.svelte";
  import type {
    DesktopDriveSettingsListing,
    DesktopRealtimeSttState,
  } from "../../lib/desktop-drive-contracts";
  import {
    DESKTOP_DRIVE_PROVIDERS,
    LOCAL_REALTIME_DEFAULTS,
    PLANNER_CUSTOM_VALUE,
    buildPlannerGroups,
    defaultRealtimeUrlFor,
    formatPlannerLabel,
    realtimeStateMeta,
  } from "../../lib/desktop-drive-helpers";
  import { desktopDrive } from "../../state/desktop-drive.svelte.js";

  interface Props {
    listing: DesktopDriveSettingsListing | null;
    choice?: string;
    custom?: string;
    baseUrl?: string;
    needsBaseUrl: boolean;
    busy: boolean;
    modelError?: string | undefined;
    baseUrlError?: string | undefined;
  }

  let {
    listing,
    choice = $bindable(""),
    custom = $bindable(""),
    baseUrl = $bindable(""),
    needsBaseUrl,
    busy,
    modelError,
    baseUrlError,
  }: Props = $props();

  const groups = $derived(listing ? buildPlannerGroups(listing) : []);
  const effectiveModel = $derived(choice === PLANNER_CUSTOM_VALUE ? custom.trim() : choice);
  const urlPlaceholder = $derived(defaultRealtimeUrlFor(effectiveModel) ?? "https://planner.example.com/v1");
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
    } else if (!suggested && knownDefaultUrls.has(trimmed)) {
      baseUrl = "";
    }
  }
</script>

<SettingRow
  id="setting-desktop-drive-planner"
  label="Planner model"
  control="desktopDrivePlanner"
  description="Model that turns desktop screenshots and directives into pointer and keyboard actions. Local Qwen3-VL-8B loads on demand and unloads when idle. API keys stay on the server."
  stacked
>
  {#if listing}
    <div class="flex flex-col gap-3">
      <div class="flex flex-wrap gap-1.5" aria-label="Configured planner providers">
        {#each DESKTOP_DRIVE_PROVIDERS as provider (provider.id)}
          {@const configured = provider.requiresKey ? listing.providers.includes(provider.id) : true}
          <span
            data-provider-status={provider.id}
            class="inline-flex items-center gap-1 rounded border px-2 py-0.5 text-[10px] {provider.requiresKey
              ? configured
                ? 'border-green/50 bg-green/10 text-green'
                : 'border-line bg-ink-3 text-cream-faint'
              : 'border-copper/45 bg-copper/10 text-copper-hot'}"
          >
            <span>{provider.label}</span>
            <span class="opacity-80">
              · {provider.requiresKey ? (configured ? "API key set" : "no key") : "custom URL"}
            </span>
          </span>
        {/each}
      </div>

      <div class="flex flex-wrap items-center gap-2">
        <select
          id="desktopDrivePlanner"
          class="min-w-[220px] flex-1"
          bind:value={choice}
          onchange={onChoiceChange}
          disabled={busy}
          aria-invalid={Boolean(modelError)}
          aria-describedby={modelError ? "desktopDrivePlanner-error" : undefined}
        >
          {#each groups as group (group.provider)}
            <optgroup
              label={`${group.label} (${
                group.requiresKey
                  ? group.configured
                    ? "API key configured"
                    : "not configured"
                  : "local / custom endpoint"
              })`}
            >
              {#each group.models as model (model)}
                <option value={model}>{formatPlannerLabel(model)}</option>
              {/each}
            </optgroup>
          {/each}
          <option value={PLANNER_CUSTOM_VALUE}>Custom (vendor:model)…</option>
        </select>

        {#if liveState && badge}
          <span
            data-planner-state={liveState.state}
            class="inline-flex items-center gap-1.5 rounded border px-2 py-0.5 text-[10.5px] font-medium {badge.badgeClass}"
            role="status"
          >
            <span class="size-[6px] rounded-full {badge.dotClass}" aria-hidden="true"></span>
            <span>{badge.label}</span>
          </span>
        {/if}
      </div>

      {#if liveState?.state === "error" && liveState.detail}
        <p class="text-[10.5px] text-red" role="alert" data-planner-state-detail>
          {liveState.detail}
        </p>
      {/if}

      {#if choice === PLANNER_CUSTOM_VALUE}
        <div class="flex flex-col gap-1">
          <label for="desktopDriveCustomPlanner" class="text-[11px] text-cream-dim">
            Custom planner (vendor:model)
          </label>
          <input
            id="desktopDriveCustomPlanner"
            type="text"
            class="w-full {modelError ? 'border-red' : ''}"
            placeholder="openai:gpt-6-luna or openai-compatible:vision-model"
            bind:value={custom}
            disabled={busy}
            aria-invalid={Boolean(modelError)}
          />
        </div>
      {/if}

      {#if needsBaseUrl}
        <div class="flex flex-col gap-1">
          <label for="desktopDriveBaseUrl" class="text-[11px] text-cream-dim">
            Compatible planner base URL
          </label>
          <input
            id="desktopDriveBaseUrl"
            type="url"
            class="w-full {baseUrlError ? 'border-red' : ''}"
            placeholder={urlPlaceholder}
            bind:value={baseUrl}
            disabled={busy}
            aria-invalid={Boolean(baseUrlError)}
            aria-describedby={baseUrlError ? "desktopDriveBaseUrl-error" : undefined}
          />
          <p class="text-[10.5px] text-cream-faint">
            Use an HTTP(S) base URL without credentials, query, or fragment. The built-in local Qwen3-VL-8B
            preset defaults to http://127.0.0.1:8125 if left blank. No server API keys are sent to compatible
            endpoints.
          </p>
          {#if baseUrlError}
            <p id="desktopDriveBaseUrl-error" class="text-[10.5px] text-red" role="alert">
              {baseUrlError}
            </p>
          {/if}
        </div>
      {/if}
    </div>
  {:else}
    <p class="text-[11.5px] text-cream-faint">Loading planner options…</p>
  {/if}
  {#snippet status()}
    {#if modelError}
      <p id="desktopDrivePlanner-error" class="text-[10.5px] text-red" role="alert">
        {modelError}
      </p>
    {/if}
  {/snippet}
</SettingRow>
