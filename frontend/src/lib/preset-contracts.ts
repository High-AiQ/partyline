/** Attach-preset traits and lead-scoped staffing — omitted fields use defaults. */

import { z } from "zod";

export const PresetTraitFieldsSchema = z.object({
  reads_images: z.boolean().optional().default(false),
  can_manage: z.boolean().optional().default(false),
  implements: z.boolean().optional().default(true),
  emitter: z.boolean().optional(),
});

export const PresetSchema = z
  .object({
    id: z.string(),
    title: z.string(),
    name: z.string(),
    adapter: z.string(),
    command: z.string(),
    created_at: z.number(),
    max_instances: z.number().int().optional(),
    auto_compact_tokens: z.number().int().optional(),
  })
  .extend(PresetTraitFieldsSchema.shape)
  // Compactions before a process of this preset is rotated; null inherits the instance setting.
  .extend({ max_compactions: z.number().int().nullable().optional() });
export type Preset = z.infer<typeof PresetSchema>;

export const StaffingTraitsSchema = z.object({
  reads_images: z.boolean(),
  can_manage: z.boolean(),
  implements: z.boolean(),
  emitter: z.boolean().optional(),
});

export const StaffingPresetSchema = z
  .object({
    id: z.string(),
    title: z.string(),
    name: z.string(),
    adapter: z.string(),
  })
  .extend(StaffingTraitsSchema.shape);

export const StaffingProcessSchema = z.object({
  line_id: z.string(),
  line: z.string(),
  handle: z.string(),
  adapter: z.string(),
  captain: z.boolean(),
  matched_preset: z.object({ id: z.string(), name: z.string(), title: z.string() }).nullable(),
  traits: StaffingTraitsSchema.nullable(),
});

export const StaffingSchema = z.object({
  presets_in_use: z.boolean(),
  presets: z.array(StaffingPresetSchema),
  processes: z.array(StaffingProcessSchema),
});
export type Staffing = z.infer<typeof StaffingSchema>;

export const PresetStatusSchema = z.object({
  path: z.string(),
  valid: z.boolean(),
  error: z.string().nullable(),
  using_fallback: z.boolean(),
  count: z.number(),
  mtime: z.number().nullable(),
});
export type PresetStatus = z.infer<typeof PresetStatusSchema>;

export const PresetExportSchema = z.object({
  toml: z.string(),
  filename: z.string(),
  count: z.number(),
});

export const PresetImportSchema = z.object({
  toml: z.string(),
  mode: z.enum(["merge", "replace"]),
});
export type PresetImport = z.infer<typeof PresetImportSchema>;

const ImportSummarySchema = z.object({
  add: z.number(),
  update: z.number(),
  unchanged: z.number(),
  remove: z.number(),
});

export const ImportPreviewSchema = z.object({
  valid: z.boolean(),
  errors: z.array(z.string()),
  mode: PresetImportSchema.shape.mode,
  items: z.array(
    z.object({
      action: ImportSummarySchema.keyof(),
      id: z.string(),
      name: z.string(),
      title: z.string(),
      changed_fields: z.array(z.string()),
    }),
  ),
  summary: ImportSummarySchema,
});
export type ImportPreview = z.infer<typeof ImportPreviewSchema>;

export const ImportResultSchema = z.object({
  presets: z.array(PresetSchema),
  summary: ImportSummarySchema,
});
