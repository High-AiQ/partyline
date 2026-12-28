<script lang="ts">
  /** Optional real-time motor model selector: same as planner, fast cloud models, compatible, or custom. */
  import SettingRow from "./SettingRow.svelte";
  import type {
    DesktopDriveSettingsListing,
    DesktopRealtimeSttState,
  } from "../../lib/desktop-drive-contracts";
  import {
    MOTOR_CUSTOM_VALUE,
    MOTOR_SAME_VALUE,
    buildMotorGroups,
    formatMotorLabel,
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
    choice = $bindable(MOTOR_SAME_VALUE),
    custom = $bindable(""),
    baseUrl = $bindable(""),
    needsBaseUrl,
    busy,
    modelError,
    baseUrlError,
  }: Props = $props();

  const groups = $derived(listing ? buildMotorGroups(listing) : null);
  const effectiveModel = $derived(choice === MOTOR_CUSTOM_VALUE ? custom.trim() : choice);
  const liveState = $derived<DesktopRealtimeSttState | null>(
    needsBaseUrl && effectiveModel
      ? (desktopDrive.realtimeSttStates[effectiveModel] ??
          listing?.realtime_stt_states?.[effectiveModel] ?? { state: "not_loaded", detail: null })
      : null,
  );
  const badge = $derived(liveState ? realtimeStateMeta(liveState) : null);
</script>

<SettingRow
  id="setting-desktop-drive-motor"
  label="Motor model"
  control="desktopDriveMotor"
  description="Optional faster model for real-time pointer and keyboard actions. Same as planner keeps one model for everything."
  stacked
>
  {#if listing && groups}
    <div class="flex flex-col gap-3">
      <div class="flex flex-wrap items-center gap-2">
        <select
          id="desktopDriveMotor"
          class="min-w-[220px] flex-1"
          bind:value={choice}
          disabled={busy}
          aria-invalid={Boolean(modelError)}
          aria-describedby={modelError ? "desktopDriveMotor-error" : undefined}
        >
          <option value={MOTOR_SAME_VALUE}>{formatMotorLabel(MOTOR_SAME_VALUE)}</option>
          <optgroup label="Fast cloud models">
            {#each groups.cloud as option (option.model)}
              <option value={option.model} disabled={!option.available && option.model !== choice}>
                {formatMotorLabel(option.model, option.available)}
              </option>
            {/each}
          </optgroup>
          <optgroup label="OpenAI-compatible (custom URL)">
            {#each groups.compatible as option (option.model)}
              <option value={option.model}>{formatMotorLabel(option.model, option.available)}</option>
            {/each}
          </optgroup>
          <option value={MOTOR_CUSTOM_VALUE}>Custom (vendor:model)…</option>
        </select>

        {#if liveState && badge}
          <span
            data-motor-state={liveState.state}
            class="inline-flex items-center gap-1.5 rounded border px-2 py-0.5 text-[10.5px] font-medium {badge.badgeClass}"
            role="status"
          >
            <span class="size-[6px] rounded-full {badge.dotClass}" aria-hidden="true"></span>
            <span>{badge.label}</span>
          </span>
        {/if}
      </div>

      {#if liveState?.state === "error" && liveState.detail}
        <p class="text-[10.5px] text-red" role="alert" data-motor-state-detail>{liveState.detail}</p>
      {/if}

      {#if choice === MOTOR_CUSTOM_VALUE}
        <div class="flex flex-col gap-1">
          <label for="desktopDriveCustomMotor" class="text-[11px] text-cream-dim">
            Custom motor model (vendor:model)
          </label>
          <input
            id="desktopDriveCustomMotor"
            type="text"
            class="w-full {modelError ? 'border-red' : ''}"
            placeholder="openai:gpt-6-luna or openai-compatible:my-vlm"
            bind:value={custom}
            disabled={busy}
            aria-invalid={Boolean(modelError)}
          />
        </div>
      {/if}

      {#if needsBaseUrl}
        <div class="flex flex-col gap-1">
          <label for="desktopDriveMotorBaseUrl" class="text-[11px] text-cream-dim"
            >Motor server base URL</label
          >
          <input
            id="desktopDriveMotorBaseUrl"
            type="url"
            class="w-full {baseUrlError ? 'border-red' : ''}"
            placeholder="https://motor.example.com/v1"
            bind:value={baseUrl}
            disabled={busy}
            aria-invalid={Boolean(baseUrlError)}
            aria-describedby={baseUrlError ? "desktopDriveMotorBaseUrl-error" : undefined}
          />
          {#if baseUrlError}
            <p id="desktopDriveMotorBaseUrl-error" class="text-[10.5px] text-red" role="alert">
              {baseUrlError}
            </p>
          {/if}
        </div>
      {/if}
    </div>
  {:else}
    <p class="text-[11.5px] text-cream-faint">Loading motor model options…</p>
  {/if}
  {#snippet status()}
    {#if modelError}
      <p id="desktopDriveMotor-error" class="text-[10.5px] text-red" role="alert">{modelError}</p>
    {/if}
  {/snippet}
</SettingRow>
