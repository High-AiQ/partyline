<script lang="ts">
  /** Planner, decision, live transcription, voice status, and paired computers settings for Desktop Drive. */
  import { onDestroy, onMount } from "svelte";
  import SettingsSection from "./SettingsSection.svelte";
  import DesktopDrivePlannerRow from "./DesktopDrivePlannerRow.svelte";
  import DesktopDriveDecisionRow from "./DesktopDriveDecisionRow.svelte";
  import DesktopDriveMotorRow from "./DesktopDriveMotorRow.svelte";
  import DesktopDriveRealtimeRow from "./DesktopDriveRealtimeRow.svelte";
  import DesktopDriveVoiceRow from "./DesktopDriveVoiceRow.svelte";
  import DesktopDriveUsageSection from "./DesktopDriveUsageSection.svelte";
  import DesktopDriveComputers from "./DesktopDriveComputers.svelte";
  import SaveIndicator from "./SaveIndicator.svelte";
  import { desktopDriveApi } from "../../lib/desktop-drive-api";
  import type { DesktopDriveSettings, DesktopDriveSettingsListing } from "../../lib/desktop-drive-contracts";
  import {
    DECISION_CUSTOM_VALUE,
    LOCAL_MOTOR_VLM_MODEL,
    MOTOR_CUSTOM_VALUE,
    MOTOR_SAME_VALUE,
    PLANNER_CUSTOM_VALUE,
    REALTIME_STT_CUSTOM_VALUE,
    buildDecisionGroups,
    buildPlannerGroups,
    buildRealtimeSttGroups,
    defaultRealtimeUrlFor,
    isCompatibleDecision,
    isCompatiblePlanner,
    isCompatibleRealtimeStt,
    knownDecisionModels,
    knownPlannerModels,
    knownRealtimeSttModels,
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
  let realtimeChoice = $state("off");
  let customRealtime = $state("");
  let realtimeBaseUrl = $state("");
  let realtimeStreaming = $state(true);
  let motorChoice = $state(MOTOR_SAME_VALUE);
  let customMotor = $state("");
  let motorBaseUrl = $state("");
  let save = $state<SaveSnapshot>({ phase: "idle", message: "" });
  let tried = $state(false);
  let loadedVoiceRevision = $state(0);
  let wasDesktopSection = false;
  let refreshGen = 0;
  const tracker = new SaveTracker((next) => (save = next));

  const effectivePlanner = $derived(
    plannerChoice === PLANNER_CUSTOM_VALUE ? customPlanner.trim() : plannerChoice,
  );
  const needsPlannerUrl = $derived(isCompatiblePlanner(effectivePlanner));
  const effectiveDecision = $derived(
    decisionChoice === DECISION_CUSTOM_VALUE ? customDecision.trim() : decisionChoice,
  );
  const needsDecisionUrl = $derived(isCompatibleDecision(effectiveDecision));
  const effectiveRealtime = $derived(
    realtimeChoice === REALTIME_STT_CUSTOM_VALUE ? customRealtime.trim() : realtimeChoice,
  );
  const needsRealtimeUrl = $derived(isCompatibleRealtimeStt(effectiveRealtime));
  const resolvedRealtimeBaseUrl = $derived(
    needsRealtimeUrl ? (normalizeBaseUrl(realtimeBaseUrl) ?? defaultRealtimeUrlFor(effectiveRealtime)) : null,
  );
  const effectiveMotor = $derived(motorChoice === MOTOR_CUSTOM_VALUE ? customMotor.trim() : motorChoice);
  const needsMotorUrl = $derived(isCompatibleRealtimeStt(effectiveMotor));
  const draft = $derived<DesktopDriveSettings>({
    planner_model: effectivePlanner,
    planner_base_url: needsPlannerUrl ? normalizeBaseUrl(plannerBaseUrl) : null,
    decision_model: effectiveDecision,
    decision_base_url: needsDecisionUrl ? normalizeBaseUrl(decisionBaseUrl) : null,
    realtime_stt_model: effectiveRealtime,
    realtime_stt_base_url: resolvedRealtimeBaseUrl,
    realtime_stt_streaming: realtimeStreaming,
    motor_model: effectiveMotor,
    motor_base_url: needsMotorUrl
      ? (normalizeBaseUrl(motorBaseUrl) ?? defaultRealtimeUrlFor(effectiveMotor))
      : null,
  });
  const errors = $derived(listing ? validateDriveSettings(draft) : {});
  const shown = $derived(tried ? errors : {});
  const dirty = $derived(
    Boolean(
      listing &&
      (draft.planner_model !== listing.planner_model ||
        draft.planner_base_url !== listing.planner_base_url ||
        draft.decision_model !== listing.decision_model ||
        draft.decision_base_url !== listing.decision_base_url ||
        draft.realtime_stt_model !== listing.realtime_stt_model ||
        draft.realtime_stt_base_url !== listing.realtime_stt_base_url ||
        draft.realtime_stt_streaming !== listing.realtime_stt_streaming ||
        draft.motor_model !== listing.motor_model ||
        draft.motor_base_url !== listing.motor_base_url),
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
        realtime_stt_providers: fresh.realtime_stt_providers,
        realtime_stt_options: fresh.realtime_stt_options,
        motor_options: fresh.motor_options,
        realtime_stt_state: fresh.realtime_stt_state,
        realtime_stt_states: fresh.realtime_stt_states,
        voice_preset: fresh.voice_preset,
      };
      if (fresh.realtime_stt_states && Object.keys(fresh.realtime_stt_states).length > 0) {
        desktopDrive.realtimeSttStates = {
          ...desktopDrive.realtimeSttStates,
          ...fresh.realtime_stt_states,
        };
      }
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

    const knownRealtime = knownRealtimeSttModels(buildRealtimeSttGroups(next));
    [realtimeChoice, customRealtime] = knownRealtime.has(next.realtime_stt_model)
      ? [next.realtime_stt_model, ""]
      : [REALTIME_STT_CUSTOM_VALUE, next.realtime_stt_model];
    realtimeBaseUrl = next.realtime_stt_base_url ?? "";
    realtimeStreaming = next.realtime_stt_streaming;
    const knownMotors = new Set(["same", LOCAL_MOTOR_VLM_MODEL, ...next.motor_options.map((o) => o.model)]);
    [motorChoice, customMotor] = knownMotors.has(next.motor_model)
      ? [next.motor_model, ""]
      : [MOTOR_CUSTOM_VALUE, next.motor_model];
    motorBaseUrl = next.motor_base_url ?? "";
    tried = false;
    desktopDrive.settings = {
      planner_model: next.planner_model,
      planner_base_url: next.planner_base_url,
      decision_model: next.decision_model,
      decision_base_url: next.decision_base_url,
      realtime_stt_model: next.realtime_stt_model,
      realtime_stt_base_url: next.realtime_stt_base_url,
      realtime_stt_streaming: next.realtime_stt_streaming,
      motor_model: next.motor_model,
      motor_base_url: next.motor_base_url,
    };
    if (next.realtime_stt_states && Object.keys(next.realtime_stt_states).length > 0) {
      desktopDrive.realtimeSttStates = {
        ...desktopDrive.realtimeSttStates,
        ...next.realtime_stt_states,
      };
    }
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
    <DesktopDrivePlannerRow
      {listing}
      bind:choice={plannerChoice}
      bind:custom={customPlanner}
      bind:baseUrl={plannerBaseUrl}
      needsBaseUrl={needsPlannerUrl}
      {busy}
      modelError={shown.planner_model}
      baseUrlError={shown.planner_base_url}
    />

    <DesktopDriveMotorRow
      {listing}
      bind:choice={motorChoice}
      bind:custom={customMotor}
      bind:baseUrl={motorBaseUrl}
      needsBaseUrl={needsMotorUrl}
      {busy}
      modelError={shown.motor_model}
      baseUrlError={shown.motor_base_url}
    />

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

    <DesktopDriveRealtimeRow
      {listing}
      bind:choice={realtimeChoice}
      bind:custom={customRealtime}
      bind:baseUrl={realtimeBaseUrl}
      bind:streaming={realtimeStreaming}
      needsBaseUrl={needsRealtimeUrl}
      {busy}
      modelError={shown.realtime_stt_model}
      baseUrlError={shown.realtime_stt_base_url}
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

  <DesktopDriveUsageSection />
  <DesktopDriveComputers />
</SettingsSection>
