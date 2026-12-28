<script lang="ts">
  /** Planner, decision, motor, live speech transcription, voice fallback, and paired computers settings. */
  import { onDestroy, onMount } from "svelte";
  import SettingsSection from "./SettingsSection.svelte";
  import DesktopDrivePlannerRow from "./DesktopDrivePlannerRow.svelte";
  import DesktopDriveDecisionRow from "./DesktopDriveDecisionRow.svelte";
  import DesktopDriveMotorRow from "./DesktopDriveMotorRow.svelte";
  import DesktopDriveRealtimeRow from "./DesktopDriveRealtimeRow.svelte";
  import DesktopDriveVoiceRow from "./DesktopDriveVoiceRow.svelte";
  import DesktopDriveComputers from "./DesktopDriveComputers.svelte";
  import SaveIndicator from "./SaveIndicator.svelte";
  import { desktopDriveApi } from "../../lib/desktop-drive-api";
  import type { DesktopDriveSettings, DesktopDriveSettingsListing } from "../../lib/desktop-drive-contracts";
  import {
    DECISION_CUSTOM_VALUE,
    MOTOR_CUSTOM_VALUE,
    MOTOR_SAME_VALUE,
    PLANNER_CUSTOM_VALUE,
    REALTIME_STT_CUSTOM_VALUE,
    buildDecisionGroups,
    buildMotorGroups,
    buildPlannerGroups,
    buildRealtimeSttGroups,
    defaultRealtimeUrlFor,
    isCompatibleDecision,
    isCompatiblePlanner,
    isCompatibleRealtimeStt,
    isDriveSettingsDirty,
    knownDecisionModels,
    knownMotorModels,
    knownPlannerModels,
    knownRealtimeSttModels,
    normalizeBaseUrl,
    splitModelChoice,
    toDriveSettings,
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
  let motorChoice = $state(MOTOR_SAME_VALUE);
  let customMotor = $state("");
  let motorBaseUrl = $state("");
  let realtimeChoice = $state("off");
  let customRealtime = $state("");
  let realtimeBaseUrl = $state("");
  let realtimeStreaming = $state(true);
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
  const resolvedPlannerBaseUrl = $derived(
    needsPlannerUrl ? (normalizeBaseUrl(plannerBaseUrl) ?? defaultRealtimeUrlFor(effectivePlanner)) : null,
  );
  const effectiveDecision = $derived(
    decisionChoice === DECISION_CUSTOM_VALUE ? customDecision.trim() : decisionChoice,
  );
  const needsDecisionUrl = $derived(isCompatibleDecision(effectiveDecision));
  const effectiveMotor = $derived(motorChoice === MOTOR_CUSTOM_VALUE ? customMotor.trim() : motorChoice);
  const needsMotorUrl = $derived(isCompatibleRealtimeStt(effectiveMotor));
  const effectiveRealtime = $derived(
    realtimeChoice === REALTIME_STT_CUSTOM_VALUE ? customRealtime.trim() : realtimeChoice,
  );
  const needsRealtimeUrl = $derived(isCompatibleRealtimeStt(effectiveRealtime));
  const resolvedRealtimeBaseUrl = $derived(
    needsRealtimeUrl ? (normalizeBaseUrl(realtimeBaseUrl) ?? defaultRealtimeUrlFor(effectiveRealtime)) : null,
  );
  const draft = $derived<DesktopDriveSettings | null>(
    listing
      ? {
          planner_model: effectivePlanner,
          planner_base_url: resolvedPlannerBaseUrl,
          decision_model: effectiveDecision,
          decision_base_url: needsDecisionUrl ? normalizeBaseUrl(decisionBaseUrl) : null,
          realtime_stt_model: effectiveRealtime,
          realtime_stt_base_url: resolvedRealtimeBaseUrl,
          realtime_stt_streaming: realtimeStreaming,
          motor_model: effectiveMotor,
          motor_base_url: needsMotorUrl ? normalizeBaseUrl(motorBaseUrl) : null,
        }
      : null,
  );
  const errors = $derived(draft ? validateDriveSettings(draft) : {});
  const shown = $derived(tried ? errors : {});
  const dirty = $derived(Boolean(listing && draft && isDriveSettingsDirty(listing, draft)));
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

  interface RefreshMask {
    planner: boolean;
    decision: boolean;
    motor: boolean;
    realtime: boolean;
    realtimeStreaming: boolean;
  }

  function applyListingFields(next: DesktopDriveSettingsListing, mask: RefreshMask): void {
    if (mask.planner) {
      [plannerChoice, customPlanner] = splitModelChoice(
        next.planner_model,
        knownPlannerModels(buildPlannerGroups(next)),
        PLANNER_CUSTOM_VALUE,
      );
      plannerBaseUrl = next.planner_base_url ?? "";
    }
    if (mask.decision) {
      [decisionChoice, customDecision] = splitModelChoice(
        next.decision_model,
        knownDecisionModels(buildDecisionGroups(next)),
        DECISION_CUSTOM_VALUE,
      );
      decisionBaseUrl = next.decision_base_url ?? "";
    }
    if (mask.motor) {
      [motorChoice, customMotor] = splitModelChoice(
        next.motor_model,
        knownMotorModels(buildMotorGroups(next)),
        MOTOR_CUSTOM_VALUE,
      );
      motorBaseUrl = next.motor_base_url ?? "";
    }
    if (mask.realtime) {
      [realtimeChoice, customRealtime] = splitModelChoice(
        next.realtime_stt_model,
        knownRealtimeSttModels(buildRealtimeSttGroups(next)),
        REALTIME_STT_CUSTOM_VALUE,
      );
      realtimeBaseUrl = next.realtime_stt_base_url ?? "";
    }
    if (mask.realtimeStreaming) realtimeStreaming = next.realtime_stt_streaming;
    desktopDrive.settings = toDriveSettings(next);
    if (next.realtime_stt_states && Object.keys(next.realtime_stt_states).length > 0) {
      desktopDrive.realtimeSttStates = {
        ...desktopDrive.realtimeSttStates,
        ...next.realtime_stt_states,
      };
    }
  }

  async function refreshSummary(): Promise<void> {
    const startedRevision = voicePresets.revision;
    const gen = ++refreshGen;
    try {
      const fresh = await desktopDriveApi.getSettings();
      if (gen !== refreshGen || !listing || !draft) return;
      loadedVoiceRevision = startedRevision;
      const mask: RefreshMask = {
        planner:
          draft.planner_model === listing.planner_model &&
          draft.planner_base_url === listing.planner_base_url,
        decision:
          draft.decision_model === listing.decision_model &&
          draft.decision_base_url === listing.decision_base_url,
        motor: draft.motor_model === listing.motor_model && draft.motor_base_url === listing.motor_base_url,
        realtime:
          draft.realtime_stt_model === listing.realtime_stt_model &&
          draft.realtime_stt_base_url === listing.realtime_stt_base_url,
        realtimeStreaming: draft.realtime_stt_streaming === listing.realtime_stt_streaming,
      };
      listing = { ...fresh };
      applyListingFields(fresh, mask);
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
    tried = false;
    applyListingFields(next, {
      planner: true,
      decision: true,
      motor: true,
      realtime: true,
      realtimeStreaming: true,
    });
  }

  async function submit(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    tried = true;
    if (!draft || Object.keys(errors).length > 0) return;
    const payload = draft;
    const startedRevision = voicePresets.revision;
    refreshGen++;
    const next = await tracker.run(
      () => desktopDriveApi.saveSettings(payload),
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

  <DesktopDriveComputers />
</SettingsSection>
