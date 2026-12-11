import { mount, tick, unmount } from "svelte";
import { afterEach, describe, expect, it, vi } from "vitest";
import AttachForm from "./AttachForm.svelte";
import { ApiError, api } from "../../lib/api";
import type { Adapter, Conversation, Preset } from "../../lib/contracts";
import { session } from "../../state/session.svelte.js";
import { room } from "../../state/room.svelte.js";

const adapter: Adapter = {
  id: "codex",
  command: ["codex"],
  capabilities: {},
  overrides_bundled: false,
  update_command: null,
  compact_paste: null,
};

const preset: Preset = {
  id: "preset-1",
  title: "captain",
  name: "sol",
  adapter: "codex",
  command: "codex",
  created_at: 1,
  reads_images: true,
  can_manage: true,
  implements: false,
};

afterEach(() => {
  session.adapters = [];
  session.presets = [];
  room.conversation = null;
  room.attachments = [];
  vi.restoreAllMocks();
  document.body.replaceChildren();
});

describe("AttachForm process traits", () => {
  it("does not render stray text between save and manage", () => {
    session.adapters = [adapter];
    const form = mount(AttachForm, { target: document.body });
    try {
      const row = document.querySelector("#presetRow");
      if (!(row instanceof HTMLElement)) throw new Error("missing #presetRow");
      const stray = [...row.childNodes]
        .filter((node) => node.nodeType === Node.TEXT_NODE)
        .map((node) => (node.textContent ?? "").trim())
        .filter(Boolean);
      expect(stray).toEqual([]);
      expect(row.querySelector("input")?.placeholder).toBe("— none —");
      expect(row.textContent.replace(/\s+/g, " ").trim()).toBe("save manage");
    } finally {
      void unmount(form);
    }
  });

  it("hides the trait checkboxes behind a process traits accordion", () => {
    session.adapters = [adapter];
    const form = mount(AttachForm, { target: document.body });
    try {
      const details = document.querySelector("#processTraits");
      if (!(details instanceof HTMLDetailsElement)) throw new Error("missing #processTraits");
      const summary = details.querySelector("summary");
      expect(summary?.textContent).toBe("process traits");
      expect(details.open).toBe(false);
    } finally {
      void unmount(form);
    }
  });

  it("shows the four trait labels once the accordion is opened", async () => {
    session.adapters = [adapter];
    const form = mount(AttachForm, { target: document.body });
    try {
      const details = document.querySelector("#processTraits");
      if (!(details instanceof HTMLDetailsElement)) throw new Error("missing #processTraits");
      details.open = true;
      await tick();
      expect(details.textContent).toContain("Reads images");
      expect(details.textContent).toContain("Can manage a line");
      expect(details.textContent).toContain("Fast implementer");
      expect(details.textContent).toContain("Emitter");
    } finally {
      void unmount(form);
    }
  });

  it.each(["codex", "raw"])("submits exclusive emitter traits for %s", async (adapterId) => {
    session.adapters = [{ ...adapter, id: adapterId }];
    room.conversation = {
      id: "line",
      name: "Line",
      topic: "",
      created_at: 1,
      archived_at: null,
      live_count: 0,
    };
    const attach = vi.spyOn(api, "attach").mockRejectedValue(new ApiError("Test response", 409));
    const form = mount(AttachForm, { target: document.body });
    try {
      await tick();
      const emitter = document.querySelector<HTMLInputElement>("#attach-trait-emitter");
      const name = document.querySelector<HTMLInputElement>("#aName");
      if (!emitter || !name) throw new Error("missing attach inputs");
      if (adapterId === "raw") {
        expect(emitter.checked).toBe(true);
        expect(emitter.disabled).toBe(true);
      } else {
        document.querySelector<HTMLInputElement>("#attach-trait-reads_images")?.click();
        emitter.click();
        await tick();
      }
      expect(document.querySelector<HTMLInputElement>("#attach-trait-implements")?.checked).toBe(false);
      expect(document.querySelector<HTMLInputElement>("#attach-trait-reads_images")?.disabled).toBe(true);
      name.value = "monitor";
      name.dispatchEvent(new Event("input", { bubbles: true }));
      document
        .querySelector("#attach")
        ?.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
      await vi.waitFor(() => {
        expect(attach).toHaveBeenCalledWith(
          "line",
          expect.objectContaining({
            adapter: adapterId,
            emitter: true,
            implements: false,
            can_manage: false,
            reads_images: false,
          }),
        );
      });
    } finally {
      await unmount(form);
    }
  });

  it("applies a preset, clears unsupported updates, and preserves form edits when cleared", async () => {
    session.adapters = [{ ...adapter, id: "other", update_command: ["update"] }, adapter];
    session.presets = [preset];
    const form = mount(AttachForm, { target: document.body });
    try {
      const picker = document.querySelector<HTMLInputElement>("#aPreset");
      const name = document.querySelector<HTMLInputElement>("#aName");
      const command = document.querySelector<HTMLInputElement>("#aCmd");
      const update = document.querySelector<HTMLInputElement>("#aUpdate");
      if (!picker || !name || !command || !update) throw new Error("missing form inputs");
      await tick();
      expect(update.disabled).toBe(false);
      update.click();
      picker.focus();
      picker.value = "capt";
      picker.dispatchEvent(new Event("input", { bubbles: true }));
      await tick();
      const submit = vi.fn();
      document.querySelector("#attach")?.addEventListener("submit", submit);
      const enter = new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true });
      picker.dispatchEvent(enter);
      await tick();

      expect(enter.defaultPrevented).toBe(true);
      expect(submit).not.toHaveBeenCalled();
      expect(name.value).toBe(preset.name);
      expect(command.value).toBe(preset.command);
      expect(document.querySelector<HTMLSelectElement>("#aAdapter")?.value).toBe(preset.adapter);
      expect(update.checked).toBe(false);
      expect(update.disabled).toBe(true);

      const details = document.querySelector("#processTraits");
      if (!(details instanceof HTMLDetailsElement)) throw new Error("missing #processTraits");
      details.open = true;
      await tick();

      const reads = document.querySelector("#attach-trait-reads_images");
      const manage = document.querySelector("#attach-trait-can_manage");
      const implementsBox = document.querySelector("#attach-trait-implements");
      if (
        !(reads instanceof HTMLInputElement) ||
        !(manage instanceof HTMLInputElement) ||
        !(implementsBox instanceof HTMLInputElement)
      ) {
        throw new Error("missing attach trait checkboxes");
      }
      expect(reads.checked).toBe(true);
      expect(manage.checked).toBe(true);
      expect(implementsBox.checked).toBe(false);

      command.value = "custom command";
      command.dispatchEvent(new Event("input", { bubbles: true }));
      picker.click();
      await tick();
      document.querySelector<HTMLElement>('[role="option"]')?.click();
      await tick();
      expect(picker.value).toBe("");
      expect(name.value).toBe(preset.name);
      expect(command.value).toBe("custom command");
      expect(reads.checked).toBe(true);
    } finally {
      void unmount(form);
    }
  });

  it("only shows emitter presets on a task line", async () => {
    session.presets = [
      preset,
      { ...preset, id: "emitter", title: "Monitor", emitter: true },
      { ...preset, id: "raw", title: "Raw", adapter: "raw" },
    ];
    const form = mount(AttachForm, { target: document.body, props: { emitterOnly: true } });
    try {
      document.querySelector<HTMLInputElement>("#aPreset")?.focus();
      await tick();
      const options = Array.from(document.querySelectorAll('[role="option"]'), (option) =>
        option.textContent.trim(),
      );
      expect(options).toHaveLength(3);
      expect(options[0]).toBe("— none —");
      expect(options[1]).toContain("Monitor · emitter");
      expect(options[2]).toContain("Raw · emitter");
    } finally {
      await unmount(form);
    }
  });

  it("shows a capacity refusal inline in the attach form", async () => {
    session.adapters = [adapter];
    room.conversation = {
      id: "line",
      name: "Line",
      topic: "",
      created_at: 1,
      archived_at: null,
      live_count: 0,
    } satisfies Conversation;
    vi.spyOn(api, "attach").mockRejectedValue(
      new ApiError("24 of 24 live processes in use; stop one or raise the limit in settings", 409),
    );
    const form = mount(AttachForm, { target: document.body });
    try {
      const name = document.querySelector("#aName");
      if (!(name instanceof HTMLInputElement)) throw new Error("missing name input");
      name.value = "budget-check";
      name.dispatchEvent(new Event("input", { bubbles: true }));
      const attachForm = document.querySelector("#attach");
      if (!(attachForm instanceof HTMLFormElement)) throw new Error("missing attach form");
      attachForm.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
      await vi.waitFor(() => {
        expect(document.querySelector('#attach [role="alert"]')?.textContent).toContain(
          "24 of 24 live processes in use",
        );
      });
    } finally {
      await unmount(form);
    }
  });
});
