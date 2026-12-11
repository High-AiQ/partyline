import type { Preset } from "./preset-contracts";

type SearchablePreset = Pick<Preset, "title" | "name">;

export function filterPresets<T extends SearchablePreset>(
  presets: readonly T[],
  query: string,
): readonly T[] {
  const term = query.trim().toLowerCase();
  if (!term) return presets;

  return presets.filter(
    (preset) => preset.title.toLowerCase().includes(term) || `@${preset.name.toLowerCase()}`.includes(term),
  );
}
