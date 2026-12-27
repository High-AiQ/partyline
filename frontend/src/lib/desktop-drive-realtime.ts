/** Grouping, formatting, live-state badge metadata, and validation for Realtime STT and Motor settings. */
import type {
  DesktopDriveSettingsListing,
  DesktopMotorOption,
  DesktopRealtimeSttOption,
  DesktopRealtimeSttState,
} from "./desktop-drive-contracts";
import {
  DEFAULT_LOCAL_NEMOTRON_URL,
  DEFAULT_LOCAL_PLANNER_URL,
  LOCAL_NEMOTRON_MODEL,
  LOCAL_PLANNER_VLM_8B_MODEL,
  LOCAL_REALTIME_DEFAULTS,
  MOTOR_CLOUD_MODELS,
  MOTOR_COMPATIBLE_MODELS,
  MOTOR_PRESET_MODELS,
  MOTOR_SAME_VALUE,
  REALTIME_STT_PRESETS,
} from "./desktop-drive-presets";

export {
  DEFAULT_LOCAL_NEMOTRON_URL,
  DEFAULT_LOCAL_PLANNER_URL,
  LOCAL_NEMOTRON_MODEL,
  LOCAL_PLANNER_VLM_8B_MODEL,
  LOCAL_REALTIME_DEFAULTS,
  MOTOR_CLOUD_MODELS,
  MOTOR_COMPATIBLE_MODELS,
  MOTOR_PRESET_MODELS,
  MOTOR_SAME_VALUE,
  REALTIME_STT_PRESETS,
};

export const REALTIME_STT_CUSTOM_VALUE = "__custom__";
const REALTIME_PROVIDERS = new Set(["openai", "gemini", "openai-compatible", "fake"]);
const REALTIME_MODEL_PATTERN = /^(?:off|fake|[a-z-]+:[\w.-]+(?:[/:][\w.-]+)*)$/;
const PROVIDER_LABELS: Readonly<Record<string, string>> = {
  openai: "OpenAI",
  gemini: "Gemini",
};

export interface RealtimeSttOptionGroup {
  provider: string;
  label: string;
  configured: boolean;
  requiresKey: boolean;
  options: DesktopRealtimeSttOption[];
}

export interface MotorOptionGroups {
  cloud: DesktopMotorOption[];
  compatible: DesktopMotorOption[];
}

export interface RealtimeSttBadgeMeta {
  label: string;
  badgeClass: string;
  dotClass: string;
}

function modelProvider(model: string): string {
  const colon = model.indexOf(":");
  return colon > 0 ? model.slice(0, colon) : "";
}

export function isCompatibleRealtimeStt(model: string): boolean {
  return modelProvider(model.trim()) === "openai-compatible";
}

export function defaultRealtimeUrlFor(model: string): string | null {
  return LOCAL_REALTIME_DEFAULTS[model.trim()] ?? null;
}

export function realtimeStateMeta(status: DesktopRealtimeSttState | null | undefined): RealtimeSttBadgeMeta {
  switch (status?.state) {
    case "loading":
      return {
        label: "Loading…",
        badgeClass: "border-copper/55 bg-copper/15 text-copper-hot",
        dotClass: "bg-copper animate-pulse-led",
      };
    case "loaded":
      return {
        label: "Loaded",
        badgeClass: "border-green/50 bg-green/10 text-green",
        dotClass: "bg-green",
      };
    case "error":
      return {
        label: "Error",
        badgeClass: "border-red/50 bg-red/10 text-red",
        dotClass: "bg-red",
      };
    default:
      return {
        label: "Not loaded",
        badgeClass: "border-line bg-ink-3 text-cream-faint",
        dotClass: "bg-cream-faint",
      };
  }
}

export function buildRealtimeSttGroups(listing: DesktopDriveSettingsListing): RealtimeSttOptionGroup[] {
  const configured = new Set(
    listing.realtime_stt_providers.length > 0 ? listing.realtime_stt_providers : listing.providers,
  );
  const availability = new Map(listing.realtime_stt_options.map((opt) => [opt.model, opt.available]));
  return REALTIME_STT_PRESETS.map((preset) => {
    const models: string[] = [...preset.models];
    for (const opt of listing.realtime_stt_options) {
      const provider = opt.model === "off" ? "off" : modelProvider(opt.model);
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

export function knownRealtimeSttModels(groups: readonly RealtimeSttOptionGroup[]): Set<string> {
  const models = new Set<string>();
  for (const group of groups) for (const opt of group.options) models.add(opt.model);
  return models;
}

export function formatRealtimeSttLabel(option: DesktopRealtimeSttOption): string {
  if (option.model === "off") return "Off (use Settings → Voice)";
  if (option.model === LOCAL_NEMOTRON_MODEL) {
    return "Local Nemotron Realtime (nvidia/nemotron-speech-streaming-en-0.6b)";
  }
  if (option.model.startsWith("openai-compatible:")) return `${option.model} (custom URL)`;
  const provider = modelProvider(option.model);
  const label = PROVIDER_LABELS[provider] ?? provider;
  return `${option.model} (${option.available ? "API key set" : `${label} key not configured`})`;
}

export function isValidBaseUrl(baseUrl: string, allowWs = false): boolean {
  if (baseUrl.length > 1024 || baseUrl.includes("\\")) return false;
  try {
    const p = new URL(baseUrl);
    return (
      (p.protocol === "http:" ||
        p.protocol === "https:" ||
        (allowWs && (p.protocol === "ws:" || p.protocol === "wss:"))) &&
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

export function validateRealtimeStt(
  rawModel: string,
  rawBaseUrl: string | null | undefined,
): { realtime_stt_model?: string; realtime_stt_base_url?: string } {
  const errors: { realtime_stt_model?: string; realtime_stt_base_url?: string } = {};
  const model = rawModel.trim();
  if (!REALTIME_MODEL_PATTERN.test(model) || model.length > 200) {
    errors.realtime_stt_model = "Use off or vendor:model (for example openai:gpt-4o-transcribe).";
  } else if (model !== "off" && model !== "fake" && !REALTIME_PROVIDERS.has(modelProvider(model))) {
    errors.realtime_stt_model = "Unsupported live transcription provider.";
  }
  const url = (rawBaseUrl ?? "").trim();
  if (isCompatibleRealtimeStt(model) && !url && !defaultRealtimeUrlFor(model)) {
    errors.realtime_stt_base_url = "OpenAI-compatible live transcription requires an HTTP(S)/WS(S) base URL.";
  } else if (url && !isValidBaseUrl(url, true)) {
    errors.realtime_stt_base_url =
      "Use an HTTP(S) or WS(S) base URL without credentials, query, or fragment.";
  }
  return errors;
}

export const MOTOR_CUSTOM_VALUE = "__custom__";
const MOTOR_MODEL_PATTERN = /^(?:same|fake|[a-z-]+:[\w.-]+(?:[/:][\w.-]+)*)$/;
const MOTOR_PROVIDERS = new Set(["openai", "anthropic", "gemini", "openrouter", "openai-compatible", "fake"]);

export function buildMotorGroups(listing: DesktopDriveSettingsListing): MotorOptionGroups {
  const configured = new Set(listing.providers);
  const availability = new Map(listing.motor_options.map((opt) => [opt.model, opt.available]));
  const cloudModels: string[] = [...MOTOR_CLOUD_MODELS];
  const compatibleModels: string[] = [...MOTOR_COMPATIBLE_MODELS];
  for (const opt of listing.motor_options) {
    if (opt.model === MOTOR_SAME_VALUE || opt.model === "fake") continue;
    if (opt.model.startsWith("openai-compatible:")) {
      if (!compatibleModels.includes(opt.model)) compatibleModels.push(opt.model);
    } else if (!cloudModels.includes(opt.model)) {
      cloudModels.push(opt.model);
    }
  }
  return {
    cloud: cloudModels.map((model) => ({
      model,
      available: availability.get(model) ?? configured.has(modelProvider(model)),
    })),
    compatible: compatibleModels.map((model) => ({
      model,
      available: availability.get(model) ?? true,
    })),
  };
}

export function knownMotorModels(groups: MotorOptionGroups): Set<string> {
  return new Set([
    MOTOR_SAME_VALUE,
    ...groups.cloud.map((opt) => opt.model),
    ...groups.compatible.map((opt) => opt.model),
  ]);
}

export function formatMotorLabel(model: string, available = true): string {
  if (model === MOTOR_SAME_VALUE) return "Same as planner (default)";
  if (model.startsWith("openai-compatible:")) return `${model} (custom URL)`;
  return `${model} (${available ? "API key set" : "key not configured"})`;
}

export function validateMotor(
  rawModel: string,
  rawBaseUrl: string | null | undefined,
): { motor_model?: string; motor_base_url?: string } {
  const errors: { motor_model?: string; motor_base_url?: string } = {};
  const model = rawModel.trim();
  if (!MOTOR_MODEL_PATTERN.test(model) || model.length > 200) {
    errors.motor_model = "Use same or vendor:model (for example openai:gpt-6-luna).";
  } else if (model !== MOTOR_SAME_VALUE && !MOTOR_PROVIDERS.has(modelProvider(model))) {
    errors.motor_model = "Unsupported motor provider.";
  }
  const url = (rawBaseUrl ?? "").trim();
  if (isCompatibleRealtimeStt(model) && !url) {
    errors.motor_base_url = "OpenAI-compatible motor models require an HTTP(S) base URL.";
  } else if (url && !isValidBaseUrl(url, false)) {
    errors.motor_base_url = "Use an HTTP(S) base URL without credentials, query, or fragment.";
  }
  return errors;
}
