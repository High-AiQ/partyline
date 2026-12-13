import { z } from "zod";
import { request } from "./http";

export const MemoryLimitRequestSchema = z.object({
  limit: z
    .string()
    .regex(/^[1-9][0-9]{0,5}[KMG]$/)
    .nullable(),
});
export const MemorySettingsSchema = z.object({
  configured_limit: z.string().nullable(),
  effective_limit: z.string(),
  default_limit: z.string(),
  maximum_bytes: z.number().positive(),
  live: z.boolean(),
  applied_live: z.boolean().nullable(),
  last_incident: z
    .object({ id: z.number(), reason: z.string(), created_at: z.number(), peak_bytes: z.number().nullable() })
    .nullable(),
});
export type MemorySettings = z.infer<typeof MemorySettingsSchema>;

export const memoryApi = {
  get: (id: string): Promise<MemorySettings> =>
    request(`/api/attachments/${encodeURIComponent(id)}/memory`, { schema: MemorySettingsSchema }),
  set: (id: string, limit: string | null): Promise<MemorySettings> =>
    request(`/api/attachments/${encodeURIComponent(id)}/memory`, {
      method: "PUT",
      schema: MemorySettingsSchema,
      body: MemoryLimitRequestSchema.parse({ limit }),
    }),
};
