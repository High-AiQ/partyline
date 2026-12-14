import { mount, tick, unmount } from "svelte";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "../../lib/api";
import { PresetSchema } from "../../lib/preset-contracts";
import { session } from "../../state/session.svelte.js";
import PresetsDialog from "./PresetsDialog.svelte";

const one = PresetSchema.parse({
  id: "one",
  title: "First",
  name: "worker",
  command: "",
  adapter: "opencode",
  created_at: 1,
});
const two = { ...one, id: "two", title: "Second", name: "other" };
const status = {
  path: "/config/presets.toml",
  valid: true,
  error: null,
  using_fallback: false,
  count: 2,
  mtime: 1,
};

afterEach(() => {
  vi.restoreAllMocks();
  session.presets = [];
  document.body.replaceChildren();
});

function field(selector: string): HTMLInputElement | HTMLTextAreaElement {
  const element = document.querySelector(selector);
  if (!(element instanceof HTMLInputElement || element instanceof HTMLTextAreaElement))
    throw new Error("Missing " + selector);
  return element;
}

function button(label: string): HTMLButtonElement {
  const found = Array.from(document.querySelectorAll("button")).find(
    (item) => item.textContent.trim() === label,
  );
  if (!found) throw new Error("Missing " + label);
  return found;
}

function open() {
  vi.spyOn(api, "presets").mockResolvedValue([one, two]);
  return mount(PresetsDialog, { target: document.body, props: { close: vi.fn() } });
}

it("loads external edits on open, blocks saves on file errors and recovers on Reload", async () => {
  vi.spyOn(api, "presetStatus")
    .mockResolvedValueOnce({
      ...status,
      valid: false,
      using_fallback: true,
      error: "invalid adapter",
    })
    .mockResolvedValue(status);
  const view = open();
  try {
    await vi.waitFor(() => {
      expect(document.querySelector('[role="alert"]')?.textContent).toContain("invalid adapter");
    });
    expect(document.body.textContent).toContain(status.path);
    expect(session.presets).toHaveLength(2);
    expect(document.querySelector("button.save")?.matches(":disabled")).toBe(true);
    expect(button("Import").disabled).toBe(true);
    button("Reload").click();
    await vi.waitFor(() => {
      expect(button("Import").disabled).toBe(false);
    });
    expect(document.querySelector('[role="alert"]')).toBeNull();
    const exporter = vi.spyOn(api, "exportPresets").mockRejectedValue(new Error("offline"));
    const search = field("#presetSearch");
    search.value = "worker";
    search.dispatchEvent(new Event("input", { bubbles: true }));
    await tick();
    button("Export (1)").click();
    expect(exporter).toHaveBeenCalledWith(["one"]);
  } finally {
    await unmount(view);
  }
});

it("requires a fresh preview after changing mode or input and applies to the live list", async () => {
  vi.spyOn(api, "presetStatus").mockResolvedValue(status);
  const summary = { add: 0, update: 0, remove: 1, unchanged: 1 };
  const preview = vi.spyOn(api, "previewPresets").mockResolvedValue({
    valid: true,
    errors: [],
    mode: "replace",
    items: [{ action: "remove", id: "two", name: "other", title: "Second", changed_fields: [] }],
    summary,
  });
  const apply = vi.spyOn(api, "importPresets").mockResolvedValue({ presets: [one], summary });
  const view = open();
  try {
    await vi.waitFor(() => {
      expect(button("Import").disabled).toBe(false);
    });
    button("Import").click();
    await tick();
    const input = field("textarea");
    input.value = "version = 1";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    await tick();
    button("Preview").click();
    await vi.waitFor(() => {
      expect(button("Apply import")).toBeDefined();
    });
    expect(preview).toHaveBeenCalledWith({ toml: input.value, mode: "merge" });
    field('input[value="replace"]').click();
    await tick();
    button("Preview").click();
    await vi.waitFor(() => {
      expect(button("Apply import")).toBeDefined();
    });
    input.value += "\n# edited";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    await tick();
    expect(apply).not.toHaveBeenCalled();
    button("Preview").click();
    await vi.waitFor(() => {
      expect(button("Apply import")).toBeDefined();
    });
    button("Apply import").click();
    await vi.waitFor(() => {
      expect(session.presets).toEqual([one]);
    });
    expect(apply).toHaveBeenCalledWith({ toml: input.value, mode: "replace" });
  } finally {
    await unmount(view);
  }
});
