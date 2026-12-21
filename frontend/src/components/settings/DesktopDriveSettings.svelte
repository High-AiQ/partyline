<script lang="ts">
  /** Planner, decision, voice status, and paired computers settings for live desktop drive. */
  import { onDestroy, onMount } from "svelte";
  import SettingsSection from "./SettingsSection.svelte";
  import SettingRow from "./SettingRow.svelte";
  import DesktopDriveDecisionRow from "./DesktopDriveDecisionRow.svelte";
  import DesktopDriveVoiceRow from "./DesktopDriveVoiceRow.svelte";
  import DesktopDriveComputers from "./DesktopDriveComputers.svelte";
  import SaveIndicator from "./SaveIndicator.svelte";
  import { desktopDriveApi } from "../../lib/desktop-drive-api";
  import type { DesktopDriveSettings, DesktopDriveSettingsListing } from "../../lib/desktop-drive-contracts";
  import {
    DECISION_CUSTOM_VALUE,
    DESKTOP_DRIVE_PROVIDERS,
    PLANNER_CUSTOM_VALUE,
    buildDecisionGroups,
    buildPlannerGroups,
    isCompatibleDecision,
    isCompatiblePlanner,
    knownDecisionModels,
    knownPlannerModels,
    normalizeBaseUrl,
    validateDriveSettings,
  } from "../../lib/desktop-drive-helpers";
  import { SaveTracker } from "../../lib/save-state";
  import type { SaveSnapshot } from "../../lib/save-state";
  import { desktopDrive } from "../../state/desktop-drive.svelte.js";
  import { settingsNav } from "../../state/settings-nav.svelte.js";
  import { voicePresets } from "../../state/voice-presets.svelte.js";

  let listing = $state<DesktopDriveSettingsListing | null>(null);
  let plannerChoice = $state("");
  let customPlanner = $state("");
  let plannerBaseUrl = $state("");
  let decisionChoice = $state("");
  let customDecision = $state("");
  let decisionBaseUrl = $state("");
  let save = $state<SaveSnapshot>({ phase: "idle", message: "" });
  let tried = $state(false);
  let loadedVoiceRevision = $state(0);
  let wasDesktopSection = false;
  let refreshGen = 0;
  const tracker = new SaveTracker((next) => (save = next));

  const groups = $derived(listing ? buildPlannerGroups(listing) : []);
  const effectivePlanner = $derived(
    plannerChoice === PLANNER_CUSTOM_VALUE ? customPlanner.trim() : plannerChoice,
  );
  const needsPlannerUrl = $derived(isCompatiblePlanner(effectivePlanner));
  const effectiveDecision = $derived(
    decisionChoice === DECISION_CUSTOM_VALUE ? customDecision.trim() : decisionChoice,
  );
  const needsDecisionUrl = $derived(isCompatibleDecision(effectiveDecision));
  const draft = $derived<DesktopDriveSettings>({
    planner_model: effectivePlanner,
    planner_base_url: needsPlannerUrl ? normalizeBaseUrl(plannerBaseUrl) : null,
    decision_model: effectiveDecision,
    decision_base_url: needsDecisionUrl ? normalizeBaseUrl(decisionBaseUrl) : null,
  });
  const errors = $derived(listing ? validateDriveSettings(draft) : {});
  const shown = $derived(tried ? errors : {});
  const dirty = $derived(
    Boolean(
      listing &&
      (draft.planner_model !== listing.planner_model ||
        draft.planner_base_url !== listing.planner_base_url ||
        draft.decision_model !== listing.decision_model ||
        draft.decision_base_url !== listing.decision_base_url),
    ),
  );
  const busy = $derived(!listing || save.phase === "saving");

  onMount(() => {
    wasDesktopSection = settingsNav.section === "desktop-drive";
    void load();
  });
  onDestroy(() => {
    tracker.dispose();
  });

  $effect(() => {
    const isDesktop = settingsNav.section === "desktop-drive";
    if (isDesktop && !wasDesktopSection && listing) void refreshSummary();
    wasDesktopSection = isDesktop;
  });

  async function refreshSummary(): Promise<void> {
    const startedRevision = voicePresets.revision;
    const gen = ++refreshGen;
    try {
      const fresh = await desktopDriveApi.getSettings();
      if (gen !== refreshGen || !listing) return;
      loadedVoiceRevision = startedRevision;
      listing = {
        ...listing,
        providers: fresh.providers,
        available_planners: fresh.available_planners,
        decision_options: fresh.decision_options,
        voice_preset: fresh.voice_preset,
      };
    } catch {
      // Keep the existing summary visible if a background refresh fails.
    }
  }

  async function load(): Promise<void> {
    const startedRevision = voicePresets.revision;
    refreshGen++;
    try {
      accept(await desktopDriveApi.getSettings(), startedRevision);
    } catch (failure: unknown) {
      save = {
        phase: "error",
        message: failure instanceof Error ? failure.message : "could not load desktop control settings",
      };
    }
  }

  function accept(next: DesktopDriveSettingsListing, startedRevision: number): void {
    loadedVoiceRevision = startedRevision;
    listing = next;
    const knownPlanners = knownPlannerModels(buildPlannerGroups(next));
    [plannerChoice, customPlanner] = knownPlanners.has(next.planner_model)
      ? [next.planner_model, ""]
      : [PLANNER_CUSTOM_VALUE, next.planner_model];
    plannerBaseUrl = next.planner_base_url ?? "";

    const knownDecisions = knownDecisionModels(buildDecisionGroups(next));
    [decisionChoice, customDecision] = knownDecisions.has(next.decision_model)
      ? [next.decision_model, ""]
      : [DECISION_CUSTOM_VALUE, next.decision_model];
    decisionBaseUrl = next.decision_base_url ?? "";
    tried = false;
    desktopDrive.settings = {
      planner_model: next.planner_model,
      planner_base_url: next.planner_base_url,
      decision_model: next.decision_model,
      decision_base_url: next.decision_base_url,
    };
  }

  async function submit(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    tried = true;
    if (!listing || Object.keys(errors).length > 0) return;
    const startedRevision = voicePresets.revision;
    refreshGen++;
    const next = await tracker.run(
      () => desktopDriveApi.saveSettings(draft),
      "could not save desktop control settings",
    );
    if (next) accept(next, startedRevision);
  }
</script>

<SettingsSection id="desktop-drive">
  <form id="desktopDriveSettingsForm" class="flex flex-col gap-3" onsubmit={submit} novalidate>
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
                placeholder="openai:gpt-6-luna or openai-compatible:vision-model"
                bind:value={customPlanner}
                disabled={busy}
                aria-invalid={Boolean(shown.planner_model)}
              />
            </div>
          {/if}

          {#if needsPlannerUrl}
            <div class="flex flex-col gap-1">
              <label for="desktopDriveBaseUrl" class="text-[11px] text-cream-dim">
                Compatible planner base URL
              </label>
              <input
                id="desktopDriveBaseUrl"
                type="url"
                class="w-full {shown.planner_base_url ? 'border-red' : ''}"
                placeholder="https://planner.example.com/v1"
                bind:value={plannerBaseUrl}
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

    <DesktopDriveDecisionRow
      {listing}
      bind:choice={decisionChoice}
      bind:custom={customDecision}
      bind:baseUrl={decisionBaseUrl}
      needsBaseUrl={needsDecisionUrl}
      {busy}
      modelError={shown.decision_model}
      baseUrlError={shown.decision_base_url}
    />

    <DesktopDriveVoiceRow preset={listing?.voice_preset ?? null} loadedRevision={loadedVoiceRevision} />

    <div
      class="sticky bottom-0 flex flex-wrap items-center justify-between gap-3 border-t border-line bg-ink py-3"
    >
      <SaveIndicator state={save} idle={!listing ? "loading…" : dirty ? "unsaved changes" : ""} />
      <div class="flex gap-2">
        <button class="primary" type="submit" disabled={busy || !dirty}>save desktop control</button>
      </div>
    </div>
  </form>

  <DesktopDriveComputers />
</SettingsSection>
