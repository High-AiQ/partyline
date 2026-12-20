/** Runtime-validated contracts shared by the REST and WebSocket boundaries. */

import { z } from "zod";
import { AttachmentSchema } from "./attachment-contracts";
import { ConversationSchema } from "./conversation-contracts";
export { ConversationListSchema, ConversationSchema } from "./conversation-contracts";
export type { Conversation } from "./conversation-contracts";
import { MessageReplyPreviewSchema } from "./reply-contracts";
import { ReactionResponseSchema } from "./reaction-contracts";

export { AttachmentSchema, AttachmentStatusSchema, CwdGitStateSchema } from "./attachment-contracts";
export type { Attachment, AttachmentStatus, CwdGitState } from "./attachment-contracts";

export const SenderTypeSchema = z.enum(["human", "agent", "system"]);
export type SenderType = z.infer<typeof SenderTypeSchema>;

// Two dialects of the same models: REST spells an empty field `null`; the wire
// omits it (`broadcast()` serializes with `exclude_none=True`). A field that can
// be None on the server must read omitted and null as the same fact — `.nullable()`
// alone rejects the omitted spelling, which surfaced as "client/server protocol
// mismatch" when a fresh attachment (no cli_session yet) arrived. Absent means null.

export const ImageVariantSchema = z.object({
  mime: z.string(),
  width: z.number().int().positive(),
  height: z.number().int().positive(),
  bytes: z.number().int().nonnegative().nullable().default(null),
});
export type ImageVariant = z.infer<typeof ImageVariantSchema>;

export const ImageUrlsSchema = z.object({
  original: z.string(),
  thumb: z.string(),
  slim: z.string().nullable().default(null),
});
export type ImageUrls = z.infer<typeof ImageUrlsSchema>;

export const FileKindSchema = z.enum(["image", "audio", "video", "model", "file"]);
export type FileKind = z.infer<typeof FileKindSchema>;

export const FileRefSchema = z.object({
  id: z.string(),
  kind: FileKindSchema,
  filename: z.string().nullable().default(null),
  title: z.string().max(200).nullable().default(null),
  description: z.string().max(2000).nullable().default(null),
  mime: z.string(),
  bytes: z.number().int().nonnegative(),
  // Images only; the server maps a non-image's stored 0 to None on the wire.
  width: z.number().int().positive().nullable().default(null),
  height: z.number().int().positive().nullable().default(null),
  thumb: ImageVariantSchema.nullable().default(null),
  slim: ImageVariantSchema.nullable().default(null),
  urls: ImageUrlsSchema,
});
export type FileRef = z.infer<typeof FileRefSchema>;

export const ChatMessageSchema = z.object({
  id: z.number().int(),
  conv_id: z.string(),
  sender: z.string(),
  sender_type: SenderTypeSchema,
  reply_to_message_id: z.number().int().nullish(),
  reply_to: MessageReplyPreviewSchema.nullish(),
  body: z.string(),
  created_at: z.number(),
  files: z.array(FileRefSchema).default([]),
  source_conv_id: z.string().nullable().optional(), // said on another line, relayed here
  source_conv_name: z.string().nullable().optional(),
  audience_attachment_id: z.string().nullable().optional(), // a private copy for one process
  reactions: z.array(ReactionResponseSchema).optional(),
});
export type ChatMessage = z.infer<typeof ChatMessageSchema>;
export type { ReactionResponse } from "./reaction-contracts";

export const FileUploadResponseSchema = z.object({
  message: ChatMessageSchema,
  files: z.array(FileRefSchema),
});
export type FileUploadResponse = z.infer<typeof FileUploadResponseSchema>;

export const PresenceCompletionSchema = z.enum(["receipt", "none"]);
export type PresenceCompletion = z.infer<typeof PresenceCompletionSchema>;

export const AdapterCapabilitiesSchema = z.object({
  listens: z.boolean().optional(),
  resume: z.boolean().optional(),
  interrupt: z.boolean().optional(),
});
export type AdapterCapabilities = z.infer<typeof AdapterCapabilitiesSchema>;

export const AdapterSchema = z.object({
  id: z.string(),
  name: z.string().optional(),
  version: z.string().optional(),
  description: z.string().optional(),
  entrypoint: z.string().optional(),
  class: z.string().optional(),
  command: z.array(z.string()),
  requires: z.array(z.string()).optional(),
  env_unset: z.array(z.string()).optional(),
  output: z.string().optional(),
  capabilities: AdapterCapabilitiesSchema,
  source: z.string().optional(),
  overrides_bundled: z.boolean().optional().default(false),
  update_command: z.array(z.string()).nullable().optional().default(null),
  compact_paste: z.string().nullable().optional().default(null),
});
export type Adapter = z.infer<typeof AdapterSchema>;

export { PresetSchema } from "./preset-contracts";
export type { Preset } from "./preset-contracts";

export const RunningProcessSchema = z.object({
  emitter: z.boolean().optional(),
  name: z.string(),
  adapter: z.string(),
  conversation: z.string(),
});
export type RunningProcess = z.infer<typeof RunningProcessSchema>;

export const VersionInfoSchema = z.object({
  version: z.string(),
  build: z.string(),
  instance_name: z.string().nullable().default(null),
});
export type VersionInfo = z.infer<typeof VersionInfoSchema>;

export const HandleSchema = z.string().regex(/^[A-Za-z0-9_.-]{3,32}$/);
export type Handle = z.infer<typeof HandleSchema>;

export const AuthUserSchema = z.object({
  id: z.number().int().positive(),
  email: z.email(),
  handle: HandleSchema,
});
export type AuthUser = z.infer<typeof AuthUserSchema>;

export const AuthTokenResponseSchema = z.object({
  access_token: z.string().min(1),
  refresh_token: z.string().min(1),
  token_type: z.literal("bearer"),
  user: AuthUserSchema,
});
export type AuthTokenResponse = z.infer<typeof AuthTokenResponseSchema>;

export const AuthRegisterRequestSchema = z.object({
  email: z.email().max(254),
  password: z.string().min(8).max(1024),
  handle: HandleSchema,
});
export type AuthRegisterRequest = z.infer<typeof AuthRegisterRequestSchema>;

export const AuthLoginRequestSchema = z.object({
  email: z.email().max(254),
  password: z.string().min(8).max(1024),
});
export type AuthLoginRequest = z.infer<typeof AuthLoginRequestSchema>;

export const HandleUpdateRequestSchema = z.object({ handle: HandleSchema });
export type HandleUpdateRequest = z.infer<typeof HandleUpdateRequestSchema>;

export const PresencePhaseSchema = z.enum(["idle", "working", "speaking", "quiet"]);
export type PresencePhase = z.infer<typeof PresencePhaseSchema>;

export const PresenceStateSchema = z.object({
  id: z.string(),
  phase: PresencePhaseSchema,
  completion: PresenceCompletionSchema,
  since: z.number(),
  turn: z.number().int().nonnegative(),
  revision: z.number().int().nonnegative(),
  held: z.number().int().nonnegative().default(0),
  activity_steps: z.number().int().nonnegative().default(0),
  activity_label: z.string().default(""),
});
export type PresenceState = z.infer<typeof PresenceStateSchema>;

export const ConversationDetailSchema = z.object({
  conversation: ConversationSchema,
  messages: z.array(ChatMessageSchema),
  has_more_messages: z.boolean().default(false),
  attachments: z.array(AttachmentSchema),
  working: z.array(z.string()).default([]),
  // Null/absent means a legacy server: replay buffered boolean events without
  // revision filtering until the backend starts supplying structured state.
  presence: z.array(PresenceStateSchema).nullable().default(null),
});
export type ConversationDetail = z.infer<typeof ConversationDetailSchema>;

export const ReattachCandidateSchema = z.object({
  id: z.string(),
  name: z.string(),
  adapter: z.string(),
});
export type ReattachCandidate = z.infer<typeof ReattachCandidateSchema>;

export const RestartPlanRequestSchema = z.object({
  conversation_id: z.string(),
  debrief: z.string().max(10_000),
});
export type RestartPlanRequest = z.infer<typeof RestartPlanRequestSchema>;

export const RestartPlanSchema = z.object({
  conversation_id: z.string(),
  token: z.string(),
  attachments: z.array(ReattachCandidateSchema),
  debrief: z.string(),
});
export type RestartPlan = z.infer<typeof RestartPlanSchema>;

export const RestartRequestSchema = z.object({
  id: z.string(),
  conversation_id: z.string(),
  requester: z.string(),
  reason: z.string(),
  created_at: z.number(),
});
export type RestartRequest = z.infer<typeof RestartRequestSchema>;

export const PendingRestartSchema = z.object({
  request: RestartRequestSchema.nullable().default(null),
});
export type PendingRestart = z.infer<typeof PendingRestartSchema>;

export {
  PendingWriteSetGrantSchema,
  WriteSetGrantRequestSchema,
  type PendingWriteSetGrant,
  type WriteSetGrantRequest,
} from "./write-set-contracts";

export const ShutdownRequestSchema = z.object({
  reattach: RestartPlanRequestSchema.optional(),
});
export type ShutdownRequest = z.infer<typeof ShutdownRequestSchema>;

export const ShutdownResultSchema = z.object({
  ok: z.literal(true),
  stopping: z.array(z.string()),
  reattach: RestartPlanSchema.optional(),
});
export type ShutdownResult = z.infer<typeof ShutdownResultSchema>;

export const AdapterImportResultSchema = z.object({
  loaded: z.array(z.string()),
  adapters: z.array(AdapterSchema),
});
export type AdapterImportResult = z.infer<typeof AdapterImportResultSchema>;

export const ArchiveResultSchema = z.object({
  ok: z.literal(true),
  archived: z.literal(true),
  stopped: z.array(z.string()),
  archived_ids: z.array(z.string()).default([]),
  worktree_removed: z.boolean().default(false),
  worktree_kept_reason: z.string().nullable().default(null),
  conversation: ConversationSchema,
});
export type ArchiveResult = z.infer<typeof ArchiveResultSchema>;

export const CloseProcessesResultSchema = z.object({
  ok: z.literal(true),
  stopped: z.array(z.string()),
});
export type CloseProcessesResult = z.infer<typeof CloseProcessesResultSchema>;

export const PurgeResultSchema = z.object({
  ok: z.literal(true),
  purged: z.literal(true),
});
export type PurgeResult = z.infer<typeof PurgeResultSchema>;

export const OkResultSchema = z.object({
  ok: z.literal(true),
});
export type OkResult = z.infer<typeof OkResultSchema>;

export const CompactResultSchema = z.object({
  ok: z.literal(true),
  queued: z.boolean(),
});
export type CompactResult = z.infer<typeof CompactResultSchema>;
export const ScreenResultSchema = z.object({
  screen: z.string(),
});
export type ScreenResult = z.infer<typeof ScreenResultSchema>;

export const ApiErrorBodySchema = z.object({
  detail: z.string().optional(),
});
export type ApiErrorBody = z.infer<typeof ApiErrorBodySchema>;

// Keep the import surface stable while wire-only contracts live in `events.ts`,
// whose lazy entity schemas make this intentional re-export cycle safe at runtime.
export * from "./events";
export * from "./conversation-contracts";
