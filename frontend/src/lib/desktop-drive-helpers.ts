/** Pure helpers for desktop drive validation, status labels, and approval sorting. */
import type {
  DesktopApproval,
  DesktopDevice,
  DesktopDriveSettings,
  DesktopDriveStatusPhase,
} from "./desktop-drive-contracts";

import { DESKTOP_DRIVE_PROVIDERS } from "./desktop-drive-presets";
import { isCompatiblePlanner, plannerProvider } from "./desktop-drive-models";
import {
  defaultRealtimeUrlFor,
  isValidBaseUrl,
  validateMotor,
  validateRealtimeStt,
} from "./desktop-drive-realtime";

export { DECISION_PRESETS, DESKTOP_DRIVE_PROVIDERS } from "./desktop-drive-presets";
export type { ProviderMeta } from "./desktop-drive-presets";
export {
  DECISION_CUSTOM_VALUE,
  PLANNER_CUSTOM_VALUE,
  buildDecisionGroups,
  buildPlannerGroups,
  formatDecisionLabel,
  formatPlannerLabel,
  isCompatibleDecision,
  isCompatiblePlanner,
  isDriveSettingsDirty,
  knownDecisionModels,
  knownPlannerModels,
  plannerProvider,
  splitModelChoice,
  toDriveSettings,
  type DecisionOptionGroup,
  type PlannerOptionGroup,
} from "./desktop-drive-models";
export {
  DEFAULT_LOCAL_NEMOTRON_URL,
  DEFAULT_LOCAL_PLANNER_URL,
  LOCAL_NEMOTRON_MODEL,
  LOCAL_PLANNER_VLM_8B_MODEL,
  LOCAL_REALTIME_DEFAULTS,
  MOTOR_CLOUD_MODELS,
  MOTOR_COMPATIBLE_MODELS,
  MOTOR_CUSTOM_VALUE,
  MOTOR_PRESET_MODELS,
  MOTOR_SAME_VALUE,
  REALTIME_STT_CUSTOM_VALUE,
  REALTIME_STT_PRESETS,
  buildMotorGroups,
  buildRealtimeSttGroups,
  defaultRealtimeUrlFor,
  formatMotorLabel,
  formatRealtimeSttLabel,
  isCompatibleRealtimeStt,
  knownMotorModels,
  knownRealtimeSttModels,
  realtimeStateMeta,
  validateMotor,
  validateRealtimeStt,
  type MotorOptionGroups,
  type RealtimeSttBadgeMeta,
  type RealtimeSttOptionGroup,
} from "./desktop-drive-realtime";

const SUPPORTED_PROVIDERS = new Set([...DESKTOP_DRIVE_PROVIDERS.map((provider) => provider.id), "fake"]);
const MODEL_PATTERN = /^[a-z-]+:[\w.-]+(?:[/:][\w.-]+)*$/;
const DECISION_MODEL_PATTERN = /^(?:local|fake|[a-z-]+:[\w.-]+(?:[/:][\w.-]+)*)$/;

export interface DriveSettingsValidationErrors {
  planner_model?: string;
  planner_base_url?: string;
  decision_model?: string;
  decision_base_url?: string;
  realtime_stt_model?: string;
  realtime_stt_base_url?: string;
  motor_model?: string;
  motor_base_url?: string;
}

export function normalizeBaseUrl(raw: string | null | undefined): string | null {
  const trimmed = (raw ?? "").trim();
  return trimmed.length > 0 ? trimmed : null;
}

function validateBaseUrlField(
  compatible: boolean,
  raw: string | null | undefined,
  label: string,
  defaultUrl: string | null = null,
): string | undefined {
  const url = normalizeBaseUrl(raw);
  if (compatible && !url && !defaultUrl) return `OpenAI-compatible ${label} require an HTTP(S) base URL.`;
  if (url && !isValidBaseUrl(url, false)) {
    return "Use an HTTP(S) base URL without credentials, query, or fragment.";
  }
  return undefined;
}

export function validateDriveSettings(draft: DesktopDriveSettings): DriveSettingsValidationErrors {
  const errors: DriveSettingsValidationErrors = {};
  const planner = draft.planner_model.trim();
  if (!MODEL_PATTERN.test(planner) || planner.length > 200) {
    errors.planner_model = "Use vendor:model format (for example openai:gpt-6-luna).";
  } else if (!SUPPORTED_PROVIDERS.has(plannerProvider(planner))) {
    errors.planner_model = "Unsupported planner provider.";
  }
  const plannerUrlErr = validateBaseUrlField(
    isCompatiblePlanner(planner),
    draft.planner_base_url,
    "planners",
    defaultRealtimeUrlFor(planner),
  );
  if (plannerUrlErr) errors.planner_base_url = plannerUrlErr;

  const decision = draft.decision_model.trim();
  if (!DECISION_MODEL_PATTERN.test(decision) || decision.length > 200) {
    errors.decision_model = "Use local or vendor:model format (for example openai:gpt-6-luna).";
  } else if (
    decision !== "local" &&
    decision !== "fake" &&
    !SUPPORTED_PROVIDERS.has(plannerProvider(decision))
  ) {
    errors.decision_model = "Unsupported decision provider.";
  }
  const decUrlErr = validateBaseUrlField(
    isCompatiblePlanner(decision),
    draft.decision_base_url,
    "decision models",
  );
  if (decUrlErr) errors.decision_base_url = decUrlErr;

  Object.assign(errors, validateRealtimeStt(draft.realtime_stt_model, draft.realtime_stt_base_url));
  Object.assign(errors, validateMotor(draft.motor_model, draft.motor_base_url));
  return errors;
}

const STATUS_LABELS: Record<DesktopDriveStatusPhase, string> = {
  idle: "Ready",
  listening: "Listening",
  thinking: "Thinking",
  driving: "Driving",
  paused: "Paused",
  needs_input: "Needs input",
  disconnected: "Disconnected",
};

export function formatStatusLabel(status: DesktopDriveStatusPhase): string {
  return STATUS_LABELS[status];
}

export function statusDotClass(status: DesktopDriveStatusPhase | undefined): string {
  switch (status) {
    case "idle":
      return "bg-green";
    case "driving":
    case "thinking":
      return "bg-copper animate-pulse-led";
    case "listening":
      return "bg-sky animate-pulse-led";
    case "paused":
      return "bg-gold";
    case "needs_input":
      return "bg-gold animate-pulse-led";
    default:
      return "bg-cream-faint";
  }
}

export function resolveDeviceName(
  devices: readonly DesktopDevice[],
  deviceId: string,
  fallbackDevices?: readonly { id: string; name: string }[],
): string {
  return (
    devices.find((d) => d.device_id === deviceId)?.name ??
    fallbackDevices?.find((d) => d.id === deviceId)?.name ??
    deviceId
  );
}

export function sortPendingApprovals(
  pending: readonly DesktopApproval[],
  currentConvId: string | null,
): DesktopApproval[] {
  if (!currentConvId) return [...pending];
  return [
    ...pending.filter((item) => item.conv_id === currentConvId),
    ...pending.filter((item) => item.conv_id !== currentConvId),
  ];
}
