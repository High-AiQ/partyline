import { z } from "zod";

export const StorageCleanupStatusSchema = z.object({
  running: z.boolean(),
  trigger: z.enum(["startup", "manual"]).nullable().default(null),
  phase: z.string(),
  processed: z.number().int().nonnegative(),
  total: z.number().int().nonnegative(),
  removed_count: z.number().int().nonnegative(),
  skipped_count: z.number().int().nonnegative(),
  freed_bytes: z.number().int().nonnegative(),
  started_at: z.number().nullable().default(null),
  finished_at: z.number().nullable().default(null),
  error: z.string().nullable().default(null),
});

export type StorageCleanupStatus = z.infer<typeof StorageCleanupStatusSchema>;

export const StorageCleanupStatusEventSchema = z.object({
  type: z.literal("storage_cleanup_status"),
  status: StorageCleanupStatusSchema,
});
