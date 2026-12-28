/** Planner and decision model grouping, label formatting, and draft/dirty helpers. */
import type {
  DesktopDecisionOption,
  DesktopDriveSettings,
  DesktopDriveSettingsListing,
} from "./desktop-drive-contracts";
import {
  DECISION_PRESETS,
  DESKTOP_DRIVE_PROVIDERS,
  LOCAL_PLANNER_VLM_8B_MODEL,
} from "./desktop-drive-presets";

export const PLANNER_CUSTOM_VALUE = "__custom__";
export const DECISION_CUSTOM_VALUE = "__custom__";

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

export function formatPlannerLabel(model: string): string {
  if (model === LOCAL_PLANNER_VLM_8B_MODEL) {
    return "Local Qwen3-VL 8B FP8 (Qwen/Qwen3-VL-8B-Instruct-FP8)";
  }
  if (model.startsWith("openai-compatible:")) return `${model} (custom URL)`;
  return model;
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

export function splitModelChoice(
  model: string,
  known: ReadonlySet<string>,
  customValue: string,
): [string, string] {
  return known.has(model) ? [model, ""] : [customValue, model];
}

export function toDriveSettings(listing: DesktopDriveSettingsListing): DesktopDriveSettings {
  return {
    planner_model: listing.planner_model,
    planner_base_url: listing.planner_base_url,
    decision_model: listing.decision_model,
    decision_base_url: listing.decision_base_url,
    realtime_stt_model: listing.realtime_stt_model,
    realtime_stt_base_url: listing.realtime_stt_base_url,
    realtime_stt_streaming: listing.realtime_stt_streaming,
    motor_model: listing.motor_model,
    motor_base_url: listing.motor_base_url,
  };
}

export function isDriveSettingsDirty(
  listing: DesktopDriveSettingsListing,
  draft: DesktopDriveSettings,
): boolean {
  return (
    draft.planner_model !== listing.planner_model ||
    draft.planner_base_url !== listing.planner_base_url ||
    draft.decision_model !== listing.decision_model ||
    draft.decision_base_url !== listing.decision_base_url ||
    draft.realtime_stt_model !== listing.realtime_stt_model ||
    draft.realtime_stt_base_url !== listing.realtime_stt_base_url ||
    draft.realtime_stt_streaming !== listing.realtime_stt_streaming ||
    draft.motor_model !== listing.motor_model ||
    draft.motor_base_url !== listing.motor_base_url
  );
}
