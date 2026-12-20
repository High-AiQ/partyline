/** Pure helpers for desktop drive provider grouping, settings validation, and status labels. */
import type {
  DesktopApproval,
  DesktopDevice,
  DesktopDriveSettings,
  DesktopDriveSettingsListing,
  DesktopDriveStatusPhase,
  DesktopSttOption,
} from "./desktop-drive-contracts";

export const PLANNER_CUSTOM_VALUE = "__custom__";

export interface ProviderMeta {
  id: string;
  label: string;
  suggestedModel: string;
  requiresKey: boolean;
}

export const DESKTOP_DRIVE_PROVIDERS: readonly ProviderMeta[] = [
  { id: "openai", label: "OpenAI", suggestedModel: "openai:gpt-5.4-mini", requiresKey: true },
  { id: "anthropic", label: "Anthropic", suggestedModel: "anthropic:claude-haiku-4-5", requiresKey: true },
  { id: "gemini", label: "Gemini", suggestedModel: "gemini:gemini-2.5-flash", requiresKey: true },
  {
    id: "openrouter",
    label: "OpenRouter",
    suggestedModel: "openrouter:openai/gpt-5.4-mini",
    requiresKey: true,
  },
  {
    id: "openai-compatible",
    label: "OpenAI-compatible",
    suggestedModel: "openai-compatible:local",
    requiresKey: false,
  },
];

const SUPPORTED_PROVIDERS = new Set([...DESKTOP_DRIVE_PROVIDERS.map((provider) => provider.id), "fake"]);
const PLANNER_MODEL_PATTERN = /^[a-z-]+:[\w.-]+(?:[/:][\w.-]+)*$/;
const STT_MODEL_PATTERN = /^(local|openai):[a-zA-Z0-9_.-]{1,80}$/;

export interface PlannerOptionGroup {
  provider: string;
  label: string;
  configured: boolean;
  requiresKey: boolean;
  models: string[];
}

export interface DriveSettingsValidationErrors {
  planner_model?: string;
  planner_base_url?: string;
  stt_model?: string;
}

export function plannerProvider(model: string): string {
  const colon = model.indexOf(":");
  return colon > 0 ? model.slice(0, colon) : "";
}

export function isCompatiblePlanner(model: string): boolean {
  return plannerProvider(model.trim()) === "openai-compatible";
}

export function buildPlannerGroups(listing: DesktopDriveSettingsListing): PlannerOptionGroup[] {
  const configuredSet = new Set(listing.providers);
  const byProvider = new Map<string, string[]>();

  for (const model of listing.available_planners) {
    const provider = plannerProvider(model);
    if (!provider) continue;
    const list = byProvider.get(provider) ?? [];
    if (!list.includes(model)) list.push(model);
    byProvider.set(provider, list);
  }

  for (const meta of DESKTOP_DRIVE_PROVIDERS) {
    const list = byProvider.get(meta.id) ?? [];
    if (!list.includes(meta.suggestedModel)) list.push(meta.suggestedModel);
    byProvider.set(meta.id, list);
  }

  const groups: PlannerOptionGroup[] = [];
  for (const meta of DESKTOP_DRIVE_PROVIDERS) {
    const models = byProvider.get(meta.id) ?? [];
    groups.push({
      provider: meta.id,
      label: meta.label,
      configured: meta.requiresKey ? configuredSet.has(meta.id) : true,
      requiresKey: meta.requiresKey,
      models,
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
    const rank = (group: PlannerOptionGroup): number => {
      if (group.requiresKey && group.configured) return 0;
      if (!group.requiresKey) return 1;
      return 2;
    };
    return rank(left) - rank(right);
  });
}

export function knownPlannerModels(groups: readonly PlannerOptionGroup[]): Set<string> {
  const models = new Set<string>();
  for (const group of groups) {
    for (const model of group.models) models.add(model);
  }
  return models;
}

export function normalizeBaseUrl(raw: string | null | undefined): string | null {
  const trimmed = (raw ?? "").trim();
  return trimmed.length > 0 ? trimmed : null;
}

export function validateDriveSettings(draft: DesktopDriveSettings): DriveSettingsValidationErrors {
  const errors: DriveSettingsValidationErrors = {};
  const planner = draft.planner_model.trim();
  const baseUrl = normalizeBaseUrl(draft.planner_base_url);
  const stt = draft.stt_model.trim();

  if (!PLANNER_MODEL_PATTERN.test(planner) || planner.length > 200) {
    errors.planner_model = "Use vendor:model format (for example openai:gpt-5.4-mini).";
  } else if (!SUPPORTED_PROVIDERS.has(plannerProvider(planner))) {
    errors.planner_model = "Unsupported planner provider.";
  }

  if (isCompatiblePlanner(planner) && !baseUrl) {
    errors.planner_base_url = "OpenAI-compatible planners require an HTTP(S) base URL.";
  } else if (baseUrl) {
    if (baseUrl.length > 1024 || baseUrl.includes("\\")) {
      errors.planner_base_url = "Use an HTTP(S) base URL without credentials, query, or fragment.";
    } else {
      try {
        const parsed = new URL(baseUrl);
        if (
          (parsed.protocol !== "http:" && parsed.protocol !== "https:") ||
          !parsed.hostname ||
          parsed.username !== "" ||
          parsed.password !== "" ||
          parsed.search !== "" ||
          parsed.hash !== ""
        ) {
          errors.planner_base_url = "Use an HTTP(S) base URL without credentials, query, or fragment.";
        }
      } catch {
        errors.planner_base_url = "Use an HTTP(S) base URL without credentials, query, or fragment.";
      }
    }
  }

  if (!STT_MODEL_PATTERN.test(stt)) {
    errors.stt_model = "Select a valid local or hosted speech transcription model.";
  }

  return errors;
}

export function formatStatusLabel(status: DesktopDriveStatusPhase): string {
  switch (status) {
    case "idle":
      return "Ready";
    case "listening":
      return "Listening";
    case "thinking":
      return "Thinking";
    case "driving":
      return "Driving";
    case "paused":
      return "Paused";
    case "disconnected":
      return "Disconnected";
  }
}

export function formatSttLabel(option: DesktopSttOption, gpuAvailable: boolean): string {
  const isLocal = option.model.startsWith("local:");
  if (isLocal) {
    const accel = gpuAvailable ? ", GPU" : "";
    const state = option.available ? `faster-whisper${accel}` : "faster-whisper — unavailable";
    return `${option.model} (${state})`;
  }
  const state = option.available ? "hosted" : "hosted — OpenAI key not configured";
  return `${option.model} (${state})`;
}

export function resolveDeviceName(
  devices: readonly DesktopDevice[],
  deviceId: string,
  fallbackDevices?: readonly { id: string; name: string }[],
): string {
  const online = devices.find((device) => device.device_id === deviceId);
  if (online) return online.name;
  const paired = fallbackDevices?.find((device) => device.id === deviceId);
  return paired ? paired.name : deviceId;
}

export function sortPendingApprovals(
  pending: readonly DesktopApproval[],
  currentConvId: string | null,
): DesktopApproval[] {
  if (!currentConvId) return [...pending];
  const onCurrent: DesktopApproval[] = [];
  const other: DesktopApproval[] = [];
  for (const item of pending) {
    if (item.conv_id === currentConvId) onCurrent.push(item);
    else other.push(item);
  }
  return [...onCurrent, ...other];
}
