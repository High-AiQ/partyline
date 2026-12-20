<script lang="ts">
  /** Decision/planner model and speech transcription settings for live desktop drive. */
  import { onDestroy, onMount } from "svelte";
  import SettingsSection from "./SettingsSection.svelte";
  import SettingRow from "./SettingRow.svelte";
  import SaveIndicator from "./SaveIndicator.svelte";
  import { desktopDriveApi } from "../../lib/desktop-drive-api";
  import type { DesktopDriveSettings, DesktopDriveSettingsListing } from "../../lib/desktop-drive-contracts";
  import {
    DESKTOP_DRIVE_PROVIDERS,
    PLANNER_CUSTOM_VALUE,
    buildPlannerGroups,
    formatSttLabel,
    isCompatiblePlanner,
    knownPlannerModels,
    normalizeBaseUrl,
    validateDriveSettings,
  } from "../../lib/desktop-drive-helpers";
  import { SaveTracker } from "../../lib/save-state";
  import type { SaveSnapshot } from "../../lib/save-state";
  import { desktopDrive } from "../../state/desktop-drive.svelte.js";

  let listing = $state<DesktopDriveSettingsListing | null>(null);
  let plannerChoice = $state("");
  let customPlanner = $state("");
  let baseUrl = $state("");
  let sttModel = $state("");
  let save = $state<SaveSnapshot>({ phase: "idle", message: "" });
  let tried = $state(false);
  const tracker = new SaveTracker((next) => (save = next));

  const groups = $derived(listing ? buildPlannerGroups(listing) : []);
  const effectivePlanner = $derived(
    plannerChoice === PLANNER_CUSTOM_VALUE ? customPlanner.trim() : plannerChoice,
  );
  const needsBaseUrl = $derived(isCompatiblePlanner(effectivePlanner));
  const effectiveBaseUrl = $derived(needsBaseUrl ? normalizeBaseUrl(baseUrl) : null);
  const draft = $derived<DesktopDriveSettings>({
    planner_model: effectivePlanner,
    planner_base_url: effectiveBaseUrl,
    stt_model: sttModel,
  });
  const errors = $derived(listing ? validateDriveSettings(draft) : {});
  const shown = $derived(tried ? errors : {});
  const dirty = $derived(
    Boolean(
      listing &&
      (draft.planner_model !== listing.planner_model ||
        draft.planner_base_url !== listing.planner_base_url ||
        draft.stt_model !== listing.stt_model),
    ),
  );
  const busy = $derived(!listing || save.phase === "saving");
  const localSttOptions = $derived(
    listing ? listing.stt_options.filter((option) => option.model.startsWith("local:")) : [],
  );
  const hostedSttOptions = $derived(
    listing ? listing.stt_options.filter((option) => !option.model.startsWith("local:")) : [],
  );
  const hasCurrentSttOption = $derived(
    Boolean(listing?.stt_options.some((option) => option.model === sttModel)),
  );

  onMount(() => {
    void load();
  });
  onDestroy(() => {
    tracker.dispose();
  });

  async function load(): Promise<void> {
    try {
      accept(await desktopDriveApi.getSettings());
    } catch (failure: unknown) {
      save = {
        phase: "error",
        message: failure instanceof Error ? failure.message : "could not load desktop control settings",
      };
    }
  }

  function accept(next: DesktopDriveSettingsListing): DesktopDriveSettingsListing {
    listing = next;
    const known = knownPlannerModels(buildPlannerGroups(next));
    if (known.has(next.planner_model)) {
      plannerChoice = next.planner_model;
      customPlanner = "";
    } else {
      plannerChoice = PLANNER_CUSTOM_VALUE;
      customPlanner = next.planner_model;
    }
    baseUrl = next.planner_base_url ?? "";
    sttModel = next.stt_model;
    tried = false;
    desktopDrive.settings = {
      planner_model: next.planner_model,
      planner_base_url: next.planner_base_url,
      stt_model: next.stt_model,
    };
    return next;
  }

  async function submit(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    tried = true;
    if (!listing || Object.keys(errors).length > 0) return;
    const next = await tracker.run(
      () => desktopDriveApi.saveSettings(draft),
      "could not save desktop control settings",
    );
    if (next) accept(next);
  }
</script>

<SettingsSection id="desktop-drive">
  <form id="desktopDriveSettingsForm" class="flex flex-col gap-3" onsubmit={submit} novalidate>
    <SettingRow
      id="setting-desktop-drive-planner"
      label="Decision / planner model"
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
            bind:value={plannerChoice}
            disabled={busy}
            aria-invalid={Boolean(shown.planner_model)}
            aria-describedby={shown.planner_model ? "desktopDrivePlanner-error" : undefined}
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

          {#if plannerChoice === PLANNER_CUSTOM_VALUE}
            <div class="flex flex-col gap-1">
              <label for="desktopDriveCustomPlanner" class="text-[11px] text-cream-dim">
                Custom planner (vendor:model)
              </label>
              <input
                id="desktopDriveCustomPlanner"
                type="text"
                class="w-full {shown.planner_model ? 'border-red' : ''}"
                placeholder="openai:gpt-5.4-mini or openai-compatible:vision-model"
                bind:value={customPlanner}
                disabled={busy}
                aria-invalid={Boolean(shown.planner_model)}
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
                class="w-full {shown.planner_base_url ? 'border-red' : ''}"
                placeholder="https://planner.example.com/v1"
                bind:value={baseUrl}
                disabled={busy}
                aria-invalid={Boolean(shown.planner_base_url)}
                aria-describedby={shown.planner_base_url ? "desktopDriveBaseUrl-error" : undefined}
              />
              <p class="text-[10.5px] text-cream-faint">
                Use an HTTP(S) base URL without credentials, query, or fragment. No server API keys are sent
                to compatible endpoints.
              </p>
              {#if shown.planner_base_url}
                <p id="desktopDriveBaseUrl-error" class="text-[10.5px] text-red" role="alert">
                  {shown.planner_base_url}
                </p>
              {/if}
            </div>
          {/if}
        </div>
      {:else}
        <p class="text-[11.5px] text-cream-faint">Loading planner options…</p>
      {/if}
      {#snippet status()}
        {#if shown.planner_model}
          <p id="desktopDrivePlanner-error" class="text-[10.5px] text-red" role="alert">
            {shown.planner_model}
          </p>
        {/if}
      {/snippet}
    </SettingRow>

    <SettingRow
      id="setting-desktop-drive-stt"
      label="Speech transcription (STT) model"
      control="desktopDriveStt"
      description="Transcribes voice directives from the desktop HUD or browser into planner instructions."
      stacked
    >
      {#if listing}
        <div class="flex flex-col gap-2">
          <select
            id="desktopDriveStt"
            class="w-full"
            bind:value={sttModel}
            disabled={busy}
            aria-invalid={Boolean(shown.stt_model)}
            aria-describedby={shown.stt_model ? "desktopDriveStt-error" : undefined}
          >
            {#if !hasCurrentSttOption && sttModel}
              <option value={sttModel}>{sttModel}</option>
            {/if}
            {#if localSttOptions.length > 0}
              <optgroup label="Local (faster-whisper)">
                {#each localSttOptions as option (option.model)}
                  <option value={option.model}>
                    {formatSttLabel(option, listing.gpu_available)}
                  </option>
                {/each}
              </optgroup>
            {/if}
            {#if hostedSttOptions.length > 0}
              <optgroup label="Hosted (OpenAI)">
                {#each hostedSttOptions as option (option.model)}
                  <option value={option.model}>
                    {formatSttLabel(option, listing.gpu_available)}
                  </option>
                {/each}
              </optgroup>
            {/if}
          </select>
          <p class="text-[10.5px] text-cream-faint">
            Local faster-whisper: {listing.local_available
              ? listing.gpu_available
                ? "available (GPU detected)"
                : "available (CPU)"
              : "unavailable on this host"} · Hosted OpenAI: {listing.providers.includes("openai")
              ? "API key configured"
              : "not configured"}
          </p>
        </div>
      {:else}
        <p class="text-[11.5px] text-cream-faint">Loading speech models…</p>
      {/if}
      {#snippet status()}
        {#if shown.stt_model}
          <p id="desktopDriveStt-error" class="text-[10.5px] text-red" role="alert">
            {shown.stt_model}
          </p>
        {/if}
      {/snippet}
    </SettingRow>

    <div
      class="sticky bottom-0 flex flex-wrap items-center justify-between gap-3 border-t border-line bg-ink py-3"
    >
      <SaveIndicator state={save} idle={!listing ? "loading…" : dirty ? "unsaved changes" : ""} />
      <div class="flex gap-2">
        <button class="primary" type="submit" disabled={busy || !dirty}>save desktop control</button>
      </div>
    </div>
  </form>
</SettingsSection>
