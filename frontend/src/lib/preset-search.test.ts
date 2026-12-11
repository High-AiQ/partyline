import { expect, it } from "vitest";
import { filterPresets } from "./preset-search";

const presets = [
  { id: "1", title: "Build Review", name: "reviewer" },
  { id: "2", title: "Monitor", name: "build-bot" },
  { id: "3", title: "Test Runner", name: "tester" },
];

it("matches case-insensitive title and handle substrings in their existing order", () => {
  expect(filterPresets(presets, "  bUiLd \t").map((preset) => preset.id)).toEqual(["1", "2"]);
  expect(filterPresets(presets, "  @REVIEW  ").map((preset) => preset.id)).toEqual(["1"]);
  expect(filterPresets(presets, "runner").map((preset) => preset.id)).toEqual(["3"]);
  expect(filterPresets(presets, "missing")).toEqual([]);
});

it("keeps every preset in order for an empty or whitespace query", () => {
  expect(filterPresets(presets, "")).toEqual(presets);
  expect(filterPresets(presets, " \t ")).toEqual(presets);
});
