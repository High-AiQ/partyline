/** Pure helpers for desktop drive provider grouping, settings validation, and status labels. */
import type {
  DesktopApproval,
  DesktopDecisionOption,
  DesktopDevice,
  DesktopDriveSettings,
  DesktopDriveSettingsListing,
  DesktopDriveStatusPhase,
} from "./desktop-drive-contracts";

import { DECISION_PRESETS, DESKTOP_DRIVE_PROVIDERS } from "./desktop-drive-presets";
import { validateMotor, validateRealtimeStt } from "./desktop-drive-realtime";
export { DECISION_PRESETS, DESKTOP_DRIVE_PROVIDERS } from "./desktop-drive-presets";
export type { ProviderMeta } from "./desktop-drive-presets";
export {
  DEFAULT_LOCAL_MOTOR_VLM_URL,
  DEFAULT_LOCAL_NEMOTRON_URL,
  LOCAL_MOTOR_VLM_MODEL,
  LOCAL_NEMOTRON_MODEL,
  LOCAL_REALTIME_DEFAULTS,
  MOTOR_CLOUD_MODELS,
  MOTOR_CUSTOM_VALUE,
  MOTOR_PRESET_MODELS,
  MOTOR_SAME_VALUE,
  REALTIME_STT_CUSTOM_VALUE,
  REALTIME_STT_PRESETS,
  buildRealtimeSttGroups,
  defaultRealtimeUrlFor,
  formatMotorLabel,
  formatRealtimeSttLabel,
  isCompatibleRealtimeStt,
  knownRealtimeSttModels,
  realtimeStateMeta,
  type RealtimeSttBadgeMeta,
  type RealtimeSttOptionGroup,
} from "./desktop-drive-realtime";

export const PLANNER_CUSTOM_VALUE = "__custom__";
export const DECISION_CUSTOM_VALUE = "__custom__";

const SUPPORTED_PROVIDERS = new Set([...DESKTOP_DRIVE_PROVIDERS.map((provider) => provider.id), "fake"]);
const MODEL_PATTERN = /^[a-z-]+:[\w.-]+(?:[/:][\w.-]+)*$/;
const DECISION_MODEL_PATTERN = /^(?:local|fake|[a-z-]+:[\w.-]+(?:[/:][\w.-]+)*)$/;

export interface PlannerOptionGroup {
  provider: string;
  label: string;
  configured: boolean;
  requiresKey: boolean;
  models: string[];
}

export interface DecisionOptionGroup {
  provider: string;
  label: string;
  configured: boolean;
  requiresKey: boolean;
  options: DesktopDecisionOption[];
}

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

export function plannerProvider(model: string): string {
  const colon = model.indexOf(":");
  return colon > 0 ? model.slice(0, colon) : "";
}

export function isCompatiblePlanner(model: string): boolean {
  return plannerProvider(model.trim()) === "openai-compatible";
}

export const isCompatibleDecision = isCompatiblePlanner;

export function buildPlannerGroups(listing: DesktopDriveSettingsListing): PlannerOptionGroup[] {
  const configuredSet = new Set(listing.providers);
  const byProvider = new Map<string, string[]>();
  const add = (provider: string, model: string) => {
    const list = byProvider.get(provider) ?? [];
    if (!list.includes(model)) list.push(model);
    byProvider.set(provider, list);
  };
  for (const model of listing.available_planners) {
    const provider = plannerProvider(model);
    if (provider) add(provider, model);
  }
  for (const meta of DESKTOP_DRIVE_PROVIDERS) for (const model of meta.models) add(meta.id, model);
  const groups: PlannerOptionGroup[] = [];
  for (const meta of DESKTOP_DRIVE_PROVIDERS) {
    groups.push({
      provider: meta.id,
      label: meta.label,
      configured: meta.requiresKey ? configuredSet.has(meta.id) : true,
      requiresKey: meta.requiresKey,
      models: byProvider.get(meta.id) ?? [],
    });
    byProvider.delete(meta.id);
  }
  for (const [provider, models] of byProvider) {
    groups.push({
      provider,
      label: provider,
      configured: configuredSet.has(provider),
      requiresKey: true,
      models,
    });
  }
  return groups.sort((left, right) => {
    const rank = (g: PlannerOptionGroup): number =>
      g.requiresKey && g.configured ? 0 : !g.requiresKey ? 1 : 2;
    return rank(left) - rank(right);
  });
}

export function buildDecisionGroups(listing: DesktopDriveSettingsListing): DecisionOptionGroup[] {
  const configured = new Set(listing.providers);
  const availability = new Map(listing.decision_options.map((opt) => [opt.model, opt.available]));
  return DECISION_PRESETS.map((preset) => {
    const models: string[] = [...preset.models];
    for (const opt of listing.decision_options) {
      const provider = opt.model === "local" ? "local" : plannerProvider(opt.model);
      if (provider === preset.provider && !models.includes(opt.model)) models.push(opt.model);
    }
    return {
      provider: preset.provider,
      label: preset.label,
      configured: preset.requiresKey ? configured.has(preset.provider) : true,
      requiresKey: preset.requiresKey,
      options: models.map((model) => ({
        model,
        available: availability.get(model) ?? (preset.requiresKey ? configured.has(preset.provider) : true),
      })),
    };
  });
}

export function knownPlannerModels(groups: readonly PlannerOptionGroup[]): Set<string> {
  const models = new Set<string>();
  for (const group of groups) for (const model of group.models) models.add(model);
  return models;
}

export function knownDecisionModels(groups: readonly DecisionOptionGroup[]): Set<string> {
  const models = new Set<string>();
  for (const group of groups) for (const opt of group.options) models.add(opt.model);
  return models;
}

export function normalizeBaseUrl(raw: string | null | undefined): string | null {
  const trimmed = (raw ?? "").trim();
  return trimmed.length > 0 ? trimmed : null;
}

function isValidBaseUrl(baseUrl: string): boolean {
  if (baseUrl.length > 1024 || baseUrl.includes("\\")) return false;
  try {
    const p = new URL(baseUrl);
    return (
      (p.protocol === "http:" || p.protocol === "https:") &&
      Boolean(p.hostname) &&
      !p.username &&
      !p.password &&
      !p.search &&
      !p.hash &&
      p.port !== "0"
    );
  } catch {
    return false;
  }
}

function validateBaseUrlField(
  compatible: boolean,
  raw: string | null | undefined,
  label: string,
): string | undefined {
  const url = normalizeBaseUrl(raw);
  if (compatible && !url) return `OpenAI-compatible ${label} require an HTTP(S) base URL.`;
  if (url && !isValidBaseUrl(url)) return "Use an HTTP(S) base URL without credentials, query, or fragment.";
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
    isCompatibleDecision(decision),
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

export function formatDecisionLabel(option: DesktopDecisionOption): string {
  if (option.model === "local") return "local (offline heuristics)";
  if (option.model.startsWith("openai-compatible:")) return `${option.model} (custom URL)`;
  const provider = plannerProvider(option.model);
  const labels: Record<string, string> = {
    openai: "OpenAI",
    gemini: "Gemini",
    anthropic: "Anthropic",
    openrouter: "OpenRouter",
  };
  const label = labels[provider] ?? provider;
  return `${option.model} (${option.available ? "API key set" : `${label} key not configured`})`;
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
