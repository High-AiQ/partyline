/** Preset provider and model catalogs for Desktop Drive planner and decision pickers. */

export interface ProviderMeta {
  id: string;
  label: string;
  suggestedModel: string;
  models: readonly string[];
  requiresKey: boolean;
}

export const DESKTOP_DRIVE_PROVIDERS: readonly ProviderMeta[] = [
  {
    id: "openai",
    label: "OpenAI",
    suggestedModel: "openai:gpt-6-luna",
    models: ["openai:gpt-6-luna", "openai:gpt-6.1-terra", "openai:gpt-6.2-sol", "openai:gpt-6.3-astra"],
    requiresKey: true,
  },
  {
    id: "anthropic",
    label: "Anthropic",
    suggestedModel: "anthropic:claude-haiku-5-5",
    models: [
      "anthropic:claude-haiku-5-5",
      "anthropic:claude-sonnet-5-5",
      "anthropic:claude-opus-5-5",
      "anthropic:claude-fable-5-2",
    ],
    requiresKey: true,
  },
  {
    id: "gemini",
    label: "Gemini",
    suggestedModel: "gemini:gemini-4-hydrogen",
    models: ["gemini:gemini-4-hydrogen", "gemini:gemini-helium", "gemini:gemini-4-neon"],
    requiresKey: true,
  },
  {
    id: "openrouter",
    label: "OpenRouter",
    suggestedModel: "openrouter:anthropic/claude-haiku-5.5",
    models: [
      "openrouter:anthropic/claude-haiku-5.5",
      "openrouter:openai/gpt-6-luna",
      "openrouter:google/gemini-helium",
    ],
    requiresKey: true,
  },
  {
    id: "openai-compatible",
    label: "OpenAI-compatible",
    suggestedModel: "openai-compatible:local",
    models: ["openai-compatible:local"],
    requiresKey: false,
  },
];

export const DECISION_PRESETS = [
  { provider: "openai", label: "OpenAI Decisions", requiresKey: true, models: ["openai:gpt-6-luna"] },
  {
    provider: "gemini",
    label: "Gemini Decisions",
    requiresKey: true,
    models: ["gemini:gemini-decision-2", "gemini:gemini-decision-1"],
  },
  { provider: "anthropic", label: "Anthropic", requiresKey: true, models: ["anthropic:claude-haiku-5-5"] },
  {
    provider: "openrouter",
    label: "OpenRouter",
    requiresKey: true,
    models: ["openrouter:anthropic/claude-haiku-5.5", "openrouter:openai/gpt-6-luna"],
  },
  {
    provider: "openai-compatible",
    label: "OpenAI-compatible",
    requiresKey: false,
    models: ["openai-compatible:local"],
  },
  { provider: "local", label: "Local (offline heuristics)", requiresKey: false, models: ["local"] },
] as const;
