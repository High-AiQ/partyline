import { AsrSettingsSchema } from "./asr-contracts";
/** Runtime-validated WebSocket events and commands. */
import { z } from "zod";
import { WorkflowRunsChangedEventSchema } from "./workflow-events";
import {
  AttachmentSchema,
  ChatMessageSchema,
  ConversationSchema,
  PresenceCompletionSchema,
  PresencePhaseSchema,
  ReattachCandidateSchema,
  RestartRequestSchema,
} from "./contracts";
import { MemoryRequestSchema } from "./memory-request-contracts";
import { WriteSetGrantRequestSchema } from "./write-set-contracts";
import { ReactionResponseSchema } from "./reaction-contracts";
import { PinsChangedEventSchema } from "./pin-contracts";
import { StorageCleanupStatusEventSchema } from "./storage-cleanup-contracts";
import { ResourceSnapshotSchema } from "./resource-contracts";
import { ScreenShareSchema } from "./screen-contracts";
import { ChromeApprovalEventSchema } from "./chrome-approval-event";
import { IndicatorSchema, ScreenDeviceSchema } from "./screen-device-contracts";
export const HelloEventSchema = z.object({
  type: z.literal("hello"),
  conversation_id: z.string(),
  handle: z.string(),
  speech_settings: AsrSettingsSchema.optional(),
  resource_snapshot: ResourceSnapshotSchema.optional(),
  /** The instance-wide pending restart, replayed on every handshake; absent from older servers. */
  restart_request: z
    .lazy(() => RestartRequestSchema)
    .nullable()
    .optional(),
  build: z.string().optional(),
  // Required: an old tab must not retain a stale release badge after reconnect.
  version: z.string(),
  instance_name: z.string().nullable().default(null),
});
export type HelloEvent = z.infer<typeof HelloEventSchema>;
/** A deliberately lax hello used only to decide whether an old tab reloads. */
export const LegacyHelloSchema = z.object({
  type: z.literal("hello"),
  conversation_id: z.string(),
  build: z.string().optional(),
});
export type LegacyHello = z.infer<typeof LegacyHelloSchema>;

export const MessageEventSchema = z.object({
  type: z.literal("message"),
  message: z.lazy(() => ChatMessageSchema),
});
export type MessageEvent = z.infer<typeof MessageEventSchema>;

export const ReactionEventSchema = z.object({
  type: z.literal("reaction"),
  message_id: z.number().int(),
  reactions: z.array(ReactionResponseSchema),
});
export type ReactionEvent = z.infer<typeof ReactionEventSchema>;

export const AttachmentEventSchema = z.object({
  type: z.literal("attachment"),
  attachment: z.lazy(() => AttachmentSchema),
});
export type AttachmentEvent = z.infer<typeof AttachmentEventSchema>;

export const CaptainChangedEventSchema = z.object({
  type: z.literal("captain_changed"),
  conversation_id: z.string(),
  attachment_id: z.string().nullable().default(null),
});

/** A stopped jack was forgotten (or replaced by a fresh one); drop its card. */
export const AttachmentRemovedEventSchema = z.object({
  type: z.literal("attachment_removed"),
  attachment_id: z.string(),
  conversation_id: z.string(),
});
export type AttachmentRemovedEvent = z.infer<typeof AttachmentRemovedEventSchema>;

export const LineLiveEventSchema = z.object({
  type: z.literal("line_live"),
  conversation_id: z.string(),
  live_count: z.number().int().nonnegative(),
});
export type LineLiveEvent = z.infer<typeof LineLiveEventSchema>;

export const AttentionEventSchema = z.object({
  type: z.literal("attention"),
  attachment_id: z.string(),
});
export type AttentionEvent = z.infer<typeof AttentionEventSchema>;

export const WorkingEventSchema = z.object({
  type: z.literal("working"),
  attachment_id: z.string(),
  working: z.boolean(),
  // Optional at the exported boundary so test fakes and pre-phase servers
  // remain source-compatible. `WireEventSchema` normalizes real frames below.
  phase: z.lazy(() => PresencePhaseSchema).optional(),
  completion: z.lazy(() => PresenceCompletionSchema).optional(),
  since: z.number().optional(),
  turn: z.number().int().nonnegative().optional(),
  revision: z.number().int().nonnegative().optional(),
  held: z.number().int().nonnegative().optional(),
  activity_steps: z.number().int().nonnegative().optional(),
  activity_label: z.string().optional(),
});
export type WorkingEvent = z.infer<typeof WorkingEventSchema>;

export const ConversationEventSchema = z.object({
  type: z.literal("conversation"),
  conversation: z.lazy(() => ConversationSchema),
});
export type ConversationEvent = z.infer<typeof ConversationEventSchema>;

export const ConversationArchivedEventSchema = z.object({
  type: z.literal("conversation_archived"),
  conversation_id: z.string(),
});
export type ConversationArchivedEvent = z.infer<typeof ConversationArchivedEventSchema>;

export const ConversationDeletedEventSchema = z.object({
  type: z.literal("conversation_deleted"),
  conversation_id: z.string(),
});
export type ConversationDeletedEvent = z.infer<typeof ConversationDeletedEventSchema>;

export const ErrorEventSchema = z.object({
  type: z.literal("error"),
  conversation_id: z.string(),
  message: z.string(),
});
export type ErrorEvent = z.infer<typeof ErrorEventSchema>;

export const ShutdownEventSchema = z.object({
  type: z.literal("shutdown"),
});
export type ShutdownEvent = z.infer<typeof ShutdownEventSchema>;

export const ReattachOfferEventSchema = z.object({
  type: z.literal("reattach_offer"),
  conversation_id: z.string(),
  token: z.string(),
  attachments: z.array(z.lazy(() => ReattachCandidateSchema)),
  debrief: z.string(),
});
export type ReattachOfferEvent = z.infer<typeof ReattachOfferEventSchema>;

export const ReattachDecisionEventSchema = z.object({
  type: z.literal("reattach_decision"),
  conversation_id: z.string(),
  token: z.string(),
  action: z.enum(["started", "cancelled"]),
});
export type ReattachDecisionEvent = z.infer<typeof ReattachDecisionEventSchema>;

export const ConversationsChangedEventSchema = z.object({
  type: z.literal("conversations_changed"),
});

export const ApprovalsChangedEventSchema = z.object({
  type: z.literal("approvals_changed"),
});
export type ApprovalsChangedEvent = z.infer<typeof ApprovalsChangedEventSchema>;

export const RestartRequestEventSchema = z.object({
  type: z.literal("restart_request"),
  request: z
    .lazy(() => RestartRequestSchema)
    .nullable()
    .default(null),
});
export type RestartRequestEvent = z.infer<typeof RestartRequestEventSchema>;

export const WriteSetGrantRequestEventSchema = z.object({
  type: z.literal("write_set_grant_request"),
  request: z
    .lazy(() => WriteSetGrantRequestSchema)
    .nullable()
    .default(null),
});
export type WriteSetGrantRequestEvent = z.infer<typeof WriteSetGrantRequestEventSchema>;

export const MemoryRequestEventSchema = z.object({
  type: z.literal("memory_request"),
  request: z
    .lazy(() => MemoryRequestSchema)
    .nullable()
    .default(null),
});
export const MemoryUsageEventSchema = z.object({
  type: z.literal("memory_usage"),
  attachment_id: z.string(),
  usage_bytes: z.number().int().nonnegative(),
  cap_bytes: z.number().int().positive(),
  raw_bytes: z.number().int().nonnegative().nullable().optional(),
  anon_bytes: z.number().int().nonnegative().nullable().optional(),
  file_bytes: z.number().int().nonnegative().nullable().optional(),
  kernel_bytes: z.number().int().nonnegative().nullable().optional(),
  percent: z.number().int().min(0).max(100),
});
export const ResourcesEventSchema = z.object({
  type: z.literal("resources"),
  snapshot: ResourceSnapshotSchema,
});
export type ResourcesEvent = z.infer<typeof ResourcesEventSchema>;
export const ScreenShareEventSchema = z.object({
  type: z.literal("screen_share"),
  share: ScreenShareSchema.nullable().default(null),
});
export const ScreenSnapshotEventSchema = z.object({
  type: z.literal("screen_snapshot"),
  indicators: z.array(IndicatorSchema),
  devices: z.array(ScreenDeviceSchema),
  share: ScreenShareSchema.nullable().default(null),
});
export const ScreenDevicesChangedEventSchema = z.object({
  type: z.literal("screen_devices_changed"),
  device_id: z.string(),
  online: z.boolean(),
});
export type MemoryRequestEvent = z.infer<typeof MemoryRequestEventSchema>;
export type ConversationsChangedEvent = z.infer<typeof ConversationsChangedEventSchema>;
/** Someone changed the speech presets in settings: refetch the preset list. */
export const AsrPresetsChangedEventSchema = z.object({
  type: z.literal("asr_presets_changed"),
  settings: AsrSettingsSchema,
});

const CurrentWireEventSchema = z.discriminatedUnion("type", [
  HelloEventSchema,
  MessageEventSchema,
  ReactionEventSchema,
  AttachmentEventSchema,
  AttachmentRemovedEventSchema,
  CaptainChangedEventSchema,
  LineLiveEventSchema,
  AttentionEventSchema,
  WorkingEventSchema,
  ConversationEventSchema,
  ConversationArchivedEventSchema,
  ConversationDeletedEventSchema,
  ConversationsChangedEventSchema,
  ErrorEventSchema,
  ShutdownEventSchema,
  ReattachOfferEventSchema,
  ReattachDecisionEventSchema,
  ApprovalsChangedEventSchema,
  RestartRequestEventSchema,
  WriteSetGrantRequestEventSchema,
  MemoryRequestEventSchema,
  MemoryUsageEventSchema,
  ResourcesEventSchema,
  StorageCleanupStatusEventSchema,
  ScreenShareEventSchema,
  ScreenDevicesChangedEventSchema,
  ScreenSnapshotEventSchema,
  WorkflowRunsChangedEventSchema,
  ChromeApprovalEventSchema,
  PinsChangedEventSchema,
  AsrPresetsChangedEventSchema,
]);

/** Normalize the boolean-only presence frame emitted by older servers. */
export const WireEventSchema = z.preprocess((input) => {
  if (typeof input !== "object" || input === null) return input;
  const candidate = input as Record<string, unknown>;
  if (candidate.type !== "working" || candidate.phase !== undefined) return input;
  return {
    phase: candidate.working === true ? "working" : "idle",
    completion: "none",
    since: 0,
    turn: 0,
    revision: 0,
    ...candidate,
  };
}, CurrentWireEventSchema);
export type WireEvent = z.infer<typeof WireEventSchema>;

export const WireHelloCommandSchema = z.object({
  type: z.literal("hello"),
  client_id: z.string(),
});
export type WireHelloCommand = z.infer<typeof WireHelloCommandSchema>;

export const WireMessageCommandSchema = z.object({
  body: z.string(),
});
export type WireMessageCommand = z.infer<typeof WireMessageCommandSchema>;

export const ReattachActionSchema = z.enum(["accept", "cancel"]);
export type ReattachAction = z.infer<typeof ReattachActionSchema>;

export const WireReattachCommandSchema = z.object({
  type: z.literal("reattach"),
  token: z.string(),
  action: ReattachActionSchema,
});
export type WireReattachCommand = z.infer<typeof WireReattachCommandSchema>;
