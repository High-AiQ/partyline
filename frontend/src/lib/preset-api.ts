import { request } from "./http";
import { OkResultSchema } from "./contracts";
import {
  ImportPreviewSchema,
  ImportResultSchema,
  PresetExportSchema,
  PresetImportSchema,
  PresetStatusSchema,
  PresetSchema,
  type PresetImport,
} from "./preset-contracts";

export interface PresetDraft {
  id?: string;
  title: string;
  name: string;
  adapter: string;
  command: string;
  reads_images?: boolean;
  can_manage?: boolean;
  implements?: boolean;
  emitter?: boolean | undefined;
  max_compactions?: number | null | undefined;
}

export const presetApi = {
  presets: () => request("/api/presets", { schema: PresetSchema.array() }),
  savePreset: (preset: PresetDraft) =>
    request(preset.id ? `/api/presets/${preset.id}` : "/api/presets", {
      schema: PresetSchema,
      method: preset.id ? "PUT" : "POST",
      body: preset,
      fallback: "save failed",
    }),
  deletePreset: (id: string) =>
    request(`/api/presets/${id}`, {
      schema: OkResultSchema,
      method: "DELETE",
      fallback: "could not delete preset",
    }),
  presetStatus: () => request("/api/presets/status", { schema: PresetStatusSchema }),
  exportPresets: (ids?: string[]) => {
    const query = ids ? "?" + new URLSearchParams({ ids: ids.join(",") }).toString() : "";
    return request("/api/presets/export" + query, { schema: PresetExportSchema });
  },
  previewPresets: (body: PresetImport) =>
    request("/api/presets/import/preview", {
      schema: ImportPreviewSchema,
      method: "POST",
      body: PresetImportSchema.parse(body),
    }),
  importPresets: (body: PresetImport) =>
    request("/api/presets/import", {
      schema: ImportResultSchema,
      method: "POST",
      body: PresetImportSchema.parse(body),
    }),
};
export type PresetApi = typeof presetApi;
