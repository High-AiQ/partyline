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

export const DesktopActiveSessionSchema = z.object({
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
export type DesktopActiveSession = z.infer<typeof DesktopActiveSessionSchema>;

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
export type DesktopStatusEvent = z.infer<typeof DesktopStatusEventSchema>;

export const DesktopApprovalEventSchema = z.object({
  type: z.literal("desktop_approval"),
  devices: z.array(DesktopDeviceSchema),
  active: DesktopActiveSessionSchema.nullable().default(null),
  pending: z.array(DesktopApprovalSchema),
  realtime_stt_states: z.record(z.string(), DesktopRealtimeSttStateSchema).optional(),
});
export type DesktopApprovalEvent = z.infer<typeof DesktopApprovalEventSchema>;

export type DesktopWireEvent = DesktopStatusEvent | DesktopApprovalEvent;

export const DesktopStatusResponseSchema = DesktopStatusEventSchema.extend({
  settings: DesktopDriveSettingsSchema,
  realtime_stt_state: DesktopRealtimeSttStateSchema.nullable().optional(),
});
export type DesktopStatusResponse = z.infer<typeof DesktopStatusResponseSchema>;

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
