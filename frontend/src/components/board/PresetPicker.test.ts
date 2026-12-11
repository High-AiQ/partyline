import { mount, tick, unmount } from "svelte";
import { afterEach, expect, it, vi } from "vitest";
import type { Preset } from "../../lib/preset-contracts";
import PresetPicker from "./PresetPicker.svelte";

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
const monitor: Preset = { ...review, id: "monitor", title: "Build Monitor", name: "build", emitter: true };

function input(): HTMLInputElement {
  const picker = document.querySelector<HTMLInputElement>("#aPreset");
  if (!picker) throw new Error("missing preset picker");
  return picker;
}

function options(): HTMLElement[] {
  return [...document.querySelectorAll<HTMLElement>('[role="option"]')];
}

function active(): HTMLElement | null {
  return document.getElementById(input().getAttribute("aria-activedescendant") ?? "");
}

async function type(query: string): Promise<void> {
  input().value = query;
  input().dispatchEvent(new Event("input", { bubbles: true }));
  await tick();
}

async function key(key: string): Promise<KeyboardEvent> {
  const event = new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true });
  input().dispatchEvent(event);
  await tick();
  return event;
}

afterEach(() => {
  vi.restoreAllMocks();
  document.body.replaceChildren();
});

it("reopens a selected preset with all options and wraps the active row", async () => {
  const onselect = vi.fn();
  const component = mount(PresetPicker, {
    target: document.body,
    props: { presets: [review, monitor], selectedId: monitor.id, onselect },
  });
  const scroll = vi.fn();
  const originalScroll = Object.getOwnPropertyDescriptor(Element.prototype, "scrollIntoView");
  Object.defineProperty(Element.prototype, "scrollIntoView", { value: scroll, configurable: true });
  try {
    expect(input().value).toBe("Build Monitor · emitter");
    expect(input().getAttribute("aria-expanded")).toBe("false");
    input().focus();
    await tick();
    expect(input().getAttribute("aria-expanded")).toBe("true");
    expect(document.getElementById(input().getAttribute("aria-controls") ?? "")?.role).toBe("listbox");
    expect(options()).toHaveLength(3);
    expect(active()?.getAttribute("aria-selected")).toBe("true");
    expect(active()?.textContent).toContain("Build Monitor · emitter");

    scroll.mockClear();
    await key("ArrowDown");
    expect(active()?.textContent.trim()).toBe("— none —");
    expect(scroll).toHaveBeenCalledWith({ block: "nearest" });
    await key("ArrowUp");
    expect(active()?.textContent).toContain("Build Monitor · emitter");
    expect(document.activeElement).toBe(input());

    await type(" @REVIEW ");
    expect(options()).toHaveLength(1);
    expect(active()?.textContent).toContain("Code Review");
    expect((await key("Enter")).defaultPrevented).toBe(true);
    expect(onselect).toHaveBeenCalledExactlyOnceWith(review.id);
    expect(input().getAttribute("aria-expanded")).toBe("false");
  } finally {
    if (originalScroll) Object.defineProperty(Element.prototype, "scrollIntoView", originalScroll);
    else Reflect.deleteProperty(Element.prototype, "scrollIntoView");
    await unmount(component);
  }
});

it("keeps an empty result non-selectable and closes on Escape, blur, and outside click", async () => {
  const onselect = vi.fn();
  const component = mount(PresetPicker, {
    target: document.body,
    props: { presets: [review, monitor], selectedId: review.id, onselect },
  });
  const outer = vi.fn();
  window.addEventListener("keydown", outer);
  try {
    input().focus();
    await type("missing");
    expect(options()).toEqual([]);
    expect(active()).toBeNull();
    expect(document.querySelector('[role="status"]')?.textContent).toContain("no matching presets");
    await key("ArrowDown");
    await key("Enter");
    expect(onselect).not.toHaveBeenCalled();
    outer.mockClear();
    await key("Escape");
    expect(outer).not.toHaveBeenCalled();
    expect(input().value).toBe("Code Review");
    expect(input().getAttribute("aria-expanded")).toBe("false");
    await key("Escape");
    expect(outer).toHaveBeenCalledOnce();

    input().click();
    await tick();
    expect(options()).toHaveLength(3);
    document.body.click();
    await tick();
    expect(input().getAttribute("aria-expanded")).toBe("false");
    input().click();
    await type("build");
    input().blur();
    await tick();
    expect(input().value).toBe("Code Review");
    expect(input().getAttribute("aria-expanded")).toBe("false");
  } finally {
    window.removeEventListener("keydown", outer);
    await unmount(component);
  }
});
