<script lang="ts">
  /** Flexible decision model selector supporting native Decisions APIs, third-party, local, and custom URLs. */
  import SettingRow from "./SettingRow.svelte";
  import type { DesktopDriveSettingsListing } from "../../lib/desktop-drive-contracts";
  import {
    DECISION_CUSTOM_VALUE,
    buildDecisionGroups,
    formatDecisionLabel,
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

  const groups = $derived(listing ? buildDecisionGroups(listing) : []);
</script>

<SettingRow
  id="setting-desktop-drive-decision"
  label="Decision model"
  control="desktopDriveDecision"
  description="Fast model that checks whether the goal finished or the screen diverged before spending another planner turn. Supports native Decisions APIs, local OpenAI-compatible servers, or third-party models."
  stacked
>
  {#if listing}
    <div class="flex flex-col gap-3">
      <select
        id="desktopDriveDecision"
        class="w-full"
        bind:value={choice}
        disabled={busy}
        aria-invalid={Boolean(modelError)}
        aria-describedby={modelError ? "desktopDriveDecision-error" : undefined}
      >
        {#each groups as group (group.provider)}
          <optgroup
            label={group.requiresKey
              ? `${group.label} (${group.configured ? "API key configured" : "not configured"})`
              : group.provider === "openai-compatible"
                ? `${group.label} (custom endpoint)`
                : group.label}
          >
            {#each group.options as option (option.model)}
              <option value={option.model}>{formatDecisionLabel(option)}</option>
            {/each}
          </optgroup>
        {/each}
        <option value={DECISION_CUSTOM_VALUE}>Custom (vendor:model)…</option>
      </select>

      {#if choice === DECISION_CUSTOM_VALUE}
        <div class="flex flex-col gap-1">
          <label for="desktopDriveCustomDecision" class="text-[11px] text-cream-dim">
            Custom decision model (vendor:model or local)
          </label>
          <input
            id="desktopDriveCustomDecision"
            type="text"
            class="w-full {modelError ? 'border-red' : ''}"
            placeholder="openai:gpt-6-luna or openai-compatible:vision-fast"
            bind:value={custom}
            disabled={busy}
            aria-invalid={Boolean(modelError)}
          />
        </div>
      {/if}

      {#if needsBaseUrl}
        <div class="flex flex-col gap-1">
          <label for="desktopDriveDecisionBaseUrl" class="text-[11px] text-cream-dim">
            Compatible decision base URL
          </label>
          <input
            id="desktopDriveDecisionBaseUrl"
            type="url"
            class="w-full {baseUrlError ? 'border-red' : ''}"
            placeholder="https://decisions.example.com/v1"
            bind:value={baseUrl}
            disabled={busy}
            aria-invalid={Boolean(baseUrlError)}
            aria-describedby={baseUrlError ? "desktopDriveDecisionBaseUrl-error" : undefined}
          />
          <p class="text-[10.5px] text-cream-faint">
            Use an HTTP(S) base URL without credentials, query, or fragment. No server API keys are sent to
            compatible endpoints.
          </p>
          {#if baseUrlError}
            <p id="desktopDriveDecisionBaseUrl-error" class="text-[10.5px] text-red" role="alert">
              {baseUrlError}
            </p>
          {/if}
        </div>
      {/if}
    </div>
  {:else}
    <p class="text-[11.5px] text-cream-faint">Loading decision models…</p>
  {/if}
  {#snippet status()}
    {#if modelError}
      <p id="desktopDriveDecision-error" class="text-[10.5px] text-red" role="alert">{modelError}</p>
    {/if}
  {/snippet}
</SettingRow>
