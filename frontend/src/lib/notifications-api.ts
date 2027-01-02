/** REST client and schemas for push notification providers and per-line notification settings. */
import { z } from "zod";
import { OkResultSchema } from "./contracts";
import { request } from "./http";

export const NotificationProviderKindSchema = z.enum(["mqtt", "webhook"]);
export type NotificationProviderKind = z.infer<typeof NotificationProviderKindSchema>;

export const NotificationProviderViewSchema = z.object({
  id: z.string(),
  name: z.string(),
  kind: NotificationProviderKindSchema,
  enabled: z.boolean(),
  config: z.record(z.string(), z.unknown()).default({}),
  secret_set: z.boolean().default(false),
  created_at: z.number(),
  updated_at: z.number(),
});
export type NotificationProviderView = z.infer<typeof NotificationProviderViewSchema>;

/** Lightweight provider summary returned on line notification endpoints (never exposes config/targets). */
export const LineNotificationProviderSchema = z.object({
  id: z.string(),
  name: z.string(),
  kind: NotificationProviderKindSchema,
  enabled: z.boolean(),
});
export type LineNotificationProvider = z.infer<typeof LineNotificationProviderSchema>;

export const NotificationProvidersResponseSchema = z.object({
  providers: z.array(NotificationProviderViewSchema),
  available_secret_envs: z.array(z.string()).default([]),
});
export type NotificationProvidersResponse = z.infer<typeof NotificationProvidersResponseSchema>;

export const NotificationTestResultSchema = z.object({
  ok: z.boolean(),
  provider_id: z.string(),
  provider_name: z.string(),
  kind: z.string(),
  target: z.string(),
  detail: z.string(),
});
export type NotificationTestResult = z.infer<typeof NotificationTestResultSchema>;

export const NotificationDeliverySchema = z
  .object({
    id: z.union([z.string(), z.number()]).optional(),
    conv_id: z.string().nullish(),
    provider_id: z.string().nullish(),
    dedupe_key: z.string().nullish(),
    severity: z.string().nullish(),
    title: z.string().nullish(),
    status: z.string().nullish(),
    detail: z.string().nullish(),
    created_at: z.number().nullish(),
  })
  .loose();
export type NotificationDelivery = z.infer<typeof NotificationDeliverySchema>;

export const LineNotificationConfigSchema = z.object({
  enabled: z.boolean().default(false),
  provider_id: z.string().nullish(),
  topic: z.string().nullish(),
  rate_limit_per_hour: z.number().int().min(0).max(1000).default(10),
  updated_at: z.number().nullish(),
});
export type LineNotificationConfig = z.infer<typeof LineNotificationConfigSchema>;

export const LineNotificationSettingsSchema = z.object({
  config: LineNotificationConfigSchema,
  default_topic: z.string().default(""),
  providers: z.array(LineNotificationProviderSchema).default([]),
  deliveries: z.array(NotificationDeliverySchema).default([]),
});
export type LineNotificationSettings = z.infer<typeof LineNotificationSettingsSchema>;

export interface NotificationProviderPayload {
  name: string;
  kind: NotificationProviderKind;
  enabled: boolean;
  config: Record<string, unknown>;
}

export interface LineNotificationUpdatePayload {
  enabled: boolean;
  provider_id: string | null;
  topic: string | null;
  rate_limit_per_hour: number;
}

export const notificationsApi = {
  listProviders: (): Promise<NotificationProvidersResponse> =>
    request("/api/settings/notification-providers", {
      schema: NotificationProvidersResponseSchema,
      fallback: "could not load notification providers",
    }),

  createProvider: (body: NotificationProviderPayload): Promise<NotificationProviderView> =>
    request("/api/settings/notification-providers", {
      method: "POST",
      body,
      schema: NotificationProviderViewSchema,
      fallback: "could not create notification provider",
    }),

  updateProvider: (
    id: string,
    body: Partial<NotificationProviderPayload>,
  ): Promise<NotificationProviderView> =>
    request(`/api/settings/notification-providers/${encodeURIComponent(id)}`, {
      method: "PUT",
      body,
      schema: NotificationProviderViewSchema,
      fallback: "could not update notification provider",
    }),

  deleteProvider: (id: string) =>
    request(`/api/settings/notification-providers/${encodeURIComponent(id)}`, {
      method: "DELETE",
      schema: OkResultSchema,
      fallback: "could not delete notification provider",
    }),

  testProvider: (id: string): Promise<NotificationTestResult> =>
    request(`/api/settings/notification-providers/${encodeURIComponent(id)}/test`, {
      method: "POST",
      schema: NotificationTestResultSchema,
      fallback: "could not send test notification",
    }),

  getLineSettings: (convId: string): Promise<LineNotificationSettings> =>
    request(`/api/conversations/${encodeURIComponent(convId)}/notifications`, {
      schema: LineNotificationSettingsSchema,
      fallback: "could not load line notification settings",
    }),

  updateLineSettings: (
    convId: string,
    body: LineNotificationUpdatePayload,
  ): Promise<LineNotificationSettings> =>
    request(`/api/conversations/${encodeURIComponent(convId)}/notifications`, {
      method: "PUT",
      body,
      schema: LineNotificationSettingsSchema,
      fallback: "could not save line notification settings",
    }),
};
