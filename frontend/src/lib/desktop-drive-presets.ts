/** Preset model catalogs for Desktop Drive live transcription pickers. */

export const DEFAULT_LOCAL_NEMOTRON_URL = "http://127.0.0.1:8124";
export const LOCAL_NEMOTRON_MODEL = "openai-compatible:nvidia/nemotron-speech-streaming-en-0.6b";
export const LOCAL_REALTIME_DEFAULTS: Readonly<Record<string, string>> = {
  [LOCAL_NEMOTRON_MODEL]: DEFAULT_LOCAL_NEMOTRON_URL,
};

/** Legacy motor constants kept for desktop-drive-realtime.ts compatibility. */
export const MOTOR_SAME_VALUE = "same";
export const MOTOR_CLOUD_MODELS = [
  "openai:gpt-6-luna",
  "openai:gpt-5.4-nano",
  "gemini:gemini-4-hydrogen",
] as const;
export const MOTOR_PRESET_MODELS: readonly string[] = [MOTOR_SAME_VALUE, ...MOTOR_CLOUD_MODELS];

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
