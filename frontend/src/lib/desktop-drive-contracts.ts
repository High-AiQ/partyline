/** Runtime-validated contracts for live desktop drive REST and WebSocket boundaries. */
import { z } from "zod";

export const DesktopDeviceSchema = z.object({
  device_id: z.string(),
  name: z.string(),
  os: z.string(),
});
export type DesktopDevice = z.infer<typeof DesktopDeviceSchema>;

export const DesktopDriveStatusPhaseSchema = z.enum([
  "disconnected",
  "idle",
  "listening",
  "thinking",
  "driving",
  "paused",
  "needs_input",
]);
export type DesktopDriveStatusPhase = z.infer<typeof DesktopDriveStatusPhaseSchema>;

export const DesktopChatEntrySchema = z.object({
  role: z.enum(["user", "assistant"]),
  text: z.string(),
  kind: z.enum(["message", "reply", "question", "error"]).default("message"),
  ts: z.number(),
});
export type DesktopChatEntry = z.infer<typeof DesktopChatEntrySchema>;

export const DesktopRealtimeSttPhaseSchema = z.enum(["not_loaded", "loading", "loaded", "error"]);
export type DesktopRealtimeSttPhase = z.infer<typeof DesktopRealtimeSttPhaseSchema>;

export const DesktopRealtimeSttStateSchema = z.object({
  state: DesktopRealtimeSttPhaseSchema,
  detail: z.string().nullable().default(null),
});
export type DesktopRealtimeSttState = z.infer<typeof DesktopRealtimeSttStateSchema>;

const amount = z.number().nonnegative();
const count = amount.int();
export const DesktopDriveRateSchema = z.strictObject({
  input_per_1m: amount,
  cached_per_1m: amount,
  output_per_1m: amount,
  audio_per_min: amount,
});
export type DesktopDriveRate = z.infer<typeof DesktopDriveRateSchema>;
export const DesktopDriveSessionUsageSchema = z.object({
  calls: count,
  input_tokens: count,
  cached_tokens: count,
  output_tokens: count,
  total_tokens: count,
  audio_seconds: amount,
  cost_usd: amount,
  priced_calls: count,
  unpriced_calls: count,
  is_local: z.boolean(),
});
export type DesktopDriveSessionUsage = z.infer<typeof DesktopDriveSessionUsageSchema>;
const UsageWindow = z.enum(["today", "7d", "30d"]);
export type DesktopDriveUsageWindow = z.infer<typeof UsageWindow>;
const Role = z.enum(["planner", "decision", "stt"]);
export const DesktopDriveUsageSummarySchema = z.object({
  window: UsageWindow,
  since: amount,
  totals: DesktopDriveSessionUsageSchema,
  session: DesktopDriveSessionUsageSchema.nullable(),
  by_role: z.record(Role, DesktopDriveSessionUsageSchema),
  by_model: z.array(
    DesktopDriveSessionUsageSchema.extend({
      vendor: z.string(),
      model: z.string(),
      role: Role,
      effective_rate: DesktopDriveRateSchema.nullable(),
    }),
  ),
  default_rates: z.record(z.string(), DesktopDriveRateSchema),
  custom_rates: z.record(z.string(), DesktopDriveRateSchema),
});
export type DesktopDriveUsageSummary = z.infer<typeof DesktopDriveUsageSummarySchema>;
export const DesktopDriveResetSchema = z.object({ ok: z.literal(true) });

export const DesktopActiveSessionSchema = z.object({
  usage: DesktopDriveSessionUsageSchema.optional(),
  paused_owner_label: z.string().nullable().default(null),
  owner_label: z.string(),
  device_id: z.string(),
  conv_id: z.string().nullable().default(null),
  attachment_id: z.string().nullable().default(null),
  session_id: z.string(),
  line_name: z.string().nullable().default(null),
  status: DesktopDriveStatusPhaseSchema,
  text: z.string(),
  caption: z.string().default(""),
  realtime_stt_model: z.string().optional(),
  realtime_stt_state: DesktopRealtimeSttStateSchema.nullable().optional(),
  messages: z.array(DesktopChatEntrySchema).default([]),
});
export type DesktopActiveSession = Omit<z.infer<typeof DesktopActiveSessionSchema>, "paused_owner_label"> & {
  paused_owner_label?: string | null;
};

export const DesktopApprovalSchema = z.object({
  req_id: z.string(),
  reason: z.string(),
  owner_label: z.string(),
  device_id: z.string(),
  conv_id: z.string().nullable().default(null),
  attachment_id: z.string().nullable().default(null),
});
export type DesktopApproval = z.infer<typeof DesktopApprovalSchema>;

export const DesktopDriveSettingsSchema = z.object({
  planner_model: z.string(),
  planner_base_url: z.string().nullable().default(null),
  decision_model: z.string().default("local"),
  decision_base_url: z.string().nullable().default(null),
  realtime_stt_model: z.string().default("off"),
  realtime_stt_base_url: z.string().nullable().default(null),
  realtime_stt_streaming: z.boolean().default(true),
  motor_model: z.string().default("same"),
  motor_base_url: z.string().nullable().default(null),
});
export type DesktopDriveSettings = z.infer<typeof DesktopDriveSettingsSchema>;

export const DesktopDecisionOptionSchema = z.object({
  model: z.string(),
  available: z.boolean(),
});
export type DesktopDecisionOption = z.infer<typeof DesktopDecisionOptionSchema>;

export const DesktopRealtimeSttOptionSchema = z.object({
  model: z.string(),
  available: z.boolean(),
});
export type DesktopRealtimeSttOption = z.infer<typeof DesktopRealtimeSttOptionSchema>;

export const DesktopMotorOptionSchema = z.object({
  model: z.string(),
  available: z.boolean(),
});
export type DesktopMotorOption = z.infer<typeof DesktopMotorOptionSchema>;

export const DesktopVoicePresetSchema = z.object({
  name: z.string(),
  kind: z.string(),
  model: z.string().nullable().default(null),
  available: z.boolean(),
  reason: z.string().nullable().default(null),
});
export type DesktopVoicePreset = z.infer<typeof DesktopVoicePresetSchema>;

export const DesktopDriveSettingsListingSchema = DesktopDriveSettingsSchema.extend({
  providers: z.array(z.string()),
  available_planners: z.array(z.string()),
  decision_options: z.array(DesktopDecisionOptionSchema).default([]),
  realtime_stt_providers: z.array(z.string()).default([]),
  realtime_stt_options: z.array(DesktopRealtimeSttOptionSchema).default([]),
  motor_options: z.array(DesktopMotorOptionSchema).default([]),
  realtime_stt_state: DesktopRealtimeSttStateSchema.nullable().optional(),
  realtime_stt_states: z.record(z.string(), DesktopRealtimeSttStateSchema).optional(),
  voice_preset: DesktopVoicePresetSchema,
});
export type DesktopDriveSettingsListing = z.infer<typeof DesktopDriveSettingsListingSchema>;

export const DesktopStatusEventSchema = z.object({
  type: z.literal("desktop_status"),
  devices: z.array(DesktopDeviceSchema),
  active: DesktopActiveSessionSchema.nullable().default(null),
  pending: z.array(DesktopApprovalSchema),
  realtime_stt_states: z.record(z.string(), DesktopRealtimeSttStateSchema).optional(),
});
export type DesktopStatusEvent = Omit<z.infer<typeof DesktopStatusEventSchema>, "active"> & {
  active: DesktopActiveSession | null;
};

export const DesktopApprovalEventSchema = z.object({
  type: z.literal("desktop_approval"),
  devices: z.array(DesktopDeviceSchema),
  active: DesktopActiveSessionSchema.nullable().default(null),
  pending: z.array(DesktopApprovalSchema),
  realtime_stt_states: z.record(z.string(), DesktopRealtimeSttStateSchema).optional(),
});
export type DesktopApprovalEvent = Omit<z.infer<typeof DesktopApprovalEventSchema>, "active"> & {
  active: DesktopActiveSession | null;
};

export type DesktopWireEvent = DesktopStatusEvent | DesktopApprovalEvent;

export const DesktopStatusResponseSchema = DesktopStatusEventSchema.extend({
  settings: DesktopDriveSettingsSchema,
  realtime_stt_state: DesktopRealtimeSttStateSchema.nullable().optional(),
});
export type DesktopStatusResponse = Omit<z.infer<typeof DesktopStatusResponseSchema>, "active"> & {
  active: DesktopActiveSession | null;
};

export const DesktopConnectRequestSchema = z.object({
  device_id: z.string().nullable().optional(),
  conv_id: z.string().nullable().optional(),
});
export type DesktopConnectRequest = z.infer<typeof DesktopConnectRequestSchema>;

export const DesktopDisconnectResponseSchema = z.object({
  ok: z.literal(true),
  status: z.literal("disconnected"),
});
export type DesktopDisconnectResponse = z.infer<typeof DesktopDisconnectResponseSchema>;

export const DesktopDeclineResponseSchema = z.object({
  status: z.literal("declined"),
});
export type DesktopDeclineResponse = z.infer<typeof DesktopDeclineResponseSchema>;

export const DesktopUtteranceRequestSchema = z.object({
  text: z.string().min(1).max(4096),
});
export type DesktopUtteranceRequest = z.infer<typeof DesktopUtteranceRequestSchema>;

export const DesktopUtteranceResultSchema = z.object({
  ok: z.boolean(),
  status: z.string(),
  summary: z.string(),
  said: z.array(z.string()).default([]),
  actions: z.array(z.record(z.string(), z.unknown())).default([]),
  paused_by_user: z.boolean().default(false),
  needs_input: z.boolean().default(false),
  user_clicks: z.array(z.record(z.string(), z.unknown())).default([]),
});
export type DesktopUtteranceResult = z.infer<typeof DesktopUtteranceResultSchema>;
