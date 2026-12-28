/** Preset provider and model catalogs for Desktop Drive planner, decision, motor, and speech pickers. */

export interface ProviderMeta {
  id: string;
  label: string;
  suggestedModel: string;
  models: readonly string[];
  requiresKey: boolean;
}

export const DEFAULT_LOCAL_NEMOTRON_URL = "http://127.0.0.1:8124";
export const LOCAL_NEMOTRON_MODEL = "openai-compatible:nvidia/nemotron-speech-streaming-en-0.6b";
export const DEFAULT_LOCAL_PLANNER_URL = "http://127.0.0.1:8125";
export const LOCAL_PLANNER_VLM_8B_MODEL = "openai-compatible:Qwen/Qwen3-VL-8B-Instruct-FP8";

export const LOCAL_REALTIME_DEFAULTS: Readonly<Record<string, string>> = {
  [LOCAL_NEMOTRON_MODEL]: DEFAULT_LOCAL_NEMOTRON_URL,
  [LOCAL_PLANNER_VLM_8B_MODEL]: DEFAULT_LOCAL_PLANNER_URL,
};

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
    suggestedModel: "openrouter:qwen/qwen4-35b-a3b",
    models: [
      "openrouter:qwen/qwen4-35b-a3b",
      "openrouter:deepseek/deepseek-v4.1-flash-1214",
      "openrouter:google/gemini-4-hydrogen",
      "openrouter:anthropic/claude-haiku-5.5",
      "openrouter:openai/gpt-6-luna",
      "openrouter:google/gemini-helium",
    ],
    requiresKey: true,
  },
  {
    id: "openai-compatible",
    label: "OpenAI-compatible",
    suggestedModel: LOCAL_PLANNER_VLM_8B_MODEL,
    models: [LOCAL_PLANNER_VLM_8B_MODEL, "openai-compatible:local"],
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

/** Real-time motor model choices; "same" reuses the planner and cloud entries are fast hosted models. */
export const MOTOR_SAME_VALUE = "same";
export const MOTOR_CLOUD_MODELS = [
  "openai:gpt-6-luna",
  "openai:gpt-5.4-nano",
  "gemini:gemini-4-hydrogen",
] as const;
export const MOTOR_COMPATIBLE_MODELS = ["openai-compatible:local"] as const;
export const MOTOR_PRESET_MODELS: readonly string[] = [
  MOTOR_SAME_VALUE,
  ...MOTOR_CLOUD_MODELS,
  ...MOTOR_COMPATIBLE_MODELS,
];

export const REALTIME_STT_PRESETS = [
  { provider: "off", label: "Off (use Settings → Voice)", requiresKey: false, models: ["off"] },
  {
    provider: "openai",
    label: "OpenAI Realtime",
    requiresKey: true,
    models: ["openai:gpt-realtime-2.1", "openai:gpt-4o-transcribe", "openai:gpt-transcribe"],
  },
  {
    provider: "gemini",
    label: "Gemini Live",
    requiresKey: true,
    models: ["gemini:gemini-live-1", "gemini:gemini-4-live"],
  },
  {
    provider: "openai-compatible",
    label: "Local Realtime (OpenAI-compatible)",
    requiresKey: false,
    models: [LOCAL_NEMOTRON_MODEL],
  },
] as const;
