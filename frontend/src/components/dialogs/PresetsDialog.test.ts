import { mount, tick, unmount } from "svelte";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { Preset } from "../../lib/preset-contracts";
import { session } from "../../state/session.svelte.js";
import PresetsDialog from "./PresetsDialog.svelte";

const review: Preset = {
  id: "review",
  title: "Code Review",
  name: "reviewer",
  adapter: "codex",
  command: "",
  created_at: 1,
  reads_images: false,
  can_manage: false,
  implements: true,
};
const monitor: Preset = { ...review, id: "monitor", title: "Monitor", name: "build-bot" };

function input(selector: string): HTMLInputElement {
  const element = document.querySelector<HTMLInputElement>(selector);
  if (!element) throw new Error(`missing ${selector}`);
  return element;
}

async function type(selector: string, value: string): Promise<void> {
  const element = input(selector);
  element.value = value;
  element.dispatchEvent(new Event("input", { bubbles: true }));
  await tick();
}

function visible(input: HTMLInputElement): boolean {
  return !input.closest("[hidden]");
}

beforeEach(() => {
  vi.spyOn(session, "refreshPresets").mockResolvedValue({
    path: "presets.toml",
    valid: true,
    error: null,
    using_fallback: false,
    count: 2,
    mtime: 1,
  });
});

afterEach(() => {
  vi.restoreAllMocks();
  session.presets = [];
  document.body.replaceChildren();
});

it("focuses header search, preserves hidden drafts, and clears a query on the first Escape", async () => {
  session.presets = [review, monitor];
  const dialog = mount(PresetsDialog, { target: document.body, props: { close: vi.fn() } });
  const escape = vi.fn();
  window.addEventListener("keydown", escape);
  try {
    await tick();
    const search = input("header #presetSearch");
    expect(document.activeElement).toBe(search);
    const title = input("#pTitle-review");
    await type("#pTitle-review", "Unsaved review title");
    await type("#presetSearch", " @BUILD ");
    expect(visible(title)).toBe(false);
    expect(visible(input("#pTitle-monitor"))).toBe(true);

    search.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
    await tick();
    expect(escape).not.toHaveBeenCalled();
    expect(search.value).toBe("");
    expect(visible(title)).toBe(true);
    expect(input("#pTitle-review")).toBe(title);
    expect(title.value).toBe("Unsaved review title");

    search.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    expect(escape).toHaveBeenCalledOnce();
  } finally {
    window.removeEventListener("keydown", escape);
    await unmount(dialog);
  }
});

it("updates results and pristine fields as presets change or are deleted", async () => {
  session.presets = [review, monitor];
  const dialog = mount(PresetsDialog, { target: document.body, props: { close: vi.fn() } });
  try {
    const status = document.querySelector<HTMLElement>('[role="status"]');
    await type("#pCmd-monitor", "unsaved command");
    await type("#presetSearch", "nightly");
    expect(status?.hidden).toBe(false);
    expect(status?.textContent).toContain("no presets match “nightly”");
    expect(visible(input("#pTitle-monitor"))).toBe(false);

    session.presets = [review, { ...monitor, title: "Nightly Monitor", command: "server command" }];
    await tick();
    expect(visible(input("#pTitle-monitor"))).toBe(true);
    expect(input("#pTitle-monitor").value).toBe("Nightly Monitor");
    expect(input("#pCmd-monitor").value).toBe("unsaved command");
    expect(status?.hidden).toBe(true);

    session.presets = [review];
    await tick();
    expect(document.querySelector("#pTitle-monitor")).toBeNull();
    expect(status?.hidden).toBe(false);

    session.presets = [];
    await tick();
    expect(document.querySelector("#presetSearch")).toBeNull();
    expect(document.querySelector('[role="dialog"]')?.textContent).toContain("no presets yet");
  } finally {
    await unmount(dialog);
  }
});
