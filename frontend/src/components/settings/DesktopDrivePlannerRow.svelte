<script lang="ts">
  /** Planner model selector with server provider status badges and custom URL support. */
  import SettingRow from "./SettingRow.svelte";
  import type { DesktopDriveSettingsListing } from "../../lib/desktop-drive-contracts";
  import {
    DESKTOP_DRIVE_PROVIDERS,
    PLANNER_CUSTOM_VALUE,
    buildPlannerGroups,
  } from "../../lib/desktop-drive-helpers";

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
</script>

<SettingRow
  id="setting-desktop-drive-planner"
  label="Planner model"
  control="desktopDrivePlanner"
  description="Model that turns desktop screenshots and directives into pointer and keyboard actions. API keys stay on the server."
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

      <select
        id="desktopDrivePlanner"
        class="w-full"
        bind:value={choice}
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
                : "custom endpoint"
            })`}
          >
            {#each group.models as model (model)}
              <option value={model}>{model}</option>
            {/each}
          </optgroup>
        {/each}
        <option value={PLANNER_CUSTOM_VALUE}>Custom (vendor:model)…</option>
      </select>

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
            placeholder="https://planner.example.com/v1"
            bind:value={baseUrl}
            disabled={busy}
            aria-invalid={Boolean(baseUrlError)}
            aria-describedby={baseUrlError ? "desktopDriveBaseUrl-error" : undefined}
          />
          <p class="text-[10.5px] text-cream-faint">
            Use an HTTP(S) base URL without credentials, query, or fragment. No server API keys are sent to
            compatible endpoints.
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
