import { flushSync, mount, tick, unmount } from "svelte";
import { afterEach, describe, expect, it, vi } from "vitest";
import DesktopDriveSettings from "./DesktopDriveSettings.svelte";
import { desktopDriveApi } from "../../lib/desktop-drive-api";
import type { DesktopDriveSettingsListing } from "../../lib/desktop-drive-contracts";
import { desktopDrive } from "../../state/desktop-drive.svelte.js";

const baseListing: DesktopDriveSettingsListing = {
  planner_model: "openai:gpt-5.4-mini",
  planner_base_url: null,
  stt_model: "local:small",
  providers: ["openai", "gemini"],
  available_planners: ["openai:gpt-5.4-mini", "gemini:gemini-2.5-flash", "openai-compatible:local"],
  local_available: true,
  gpu_available: true,
  stt_options: [
    { model: "local:large-v3-turbo", available: true },
    { model: "local:small", available: true },
    { model: "openai:gpt-4o-mini-transcribe", available: true },
  ],
};

async function settle(): Promise<void> {
  for (let turn = 0; turn < 12; turn++) await tick();
}

afterEach(() => {
  desktopDrive.reset();
  vi.restoreAllMocks();
  document.body.replaceChildren();
});

describe("DesktopDriveSettings", () => {
  it("loads providers, planner presets, and STT options without exposing secrets", async () => {
    vi.spyOn(desktopDriveApi, "getSettings").mockResolvedValue(baseListing);
    const component = mount(DesktopDriveSettings, { target: document.body });
    try {
      await settle();
      expect(document.querySelector('[data-provider-status="openai"]')?.textContent).toContain("API key set");
      expect(document.querySelector('[data-provider-status="anthropic"]')?.textContent).toContain("no key");
      expect(document.querySelector<HTMLSelectElement>("#desktopDrivePlanner")?.value).toBe(
        "openai:gpt-5.4-mini",
      );
      expect(document.querySelector<HTMLSelectElement>("#desktopDriveStt")?.value).toBe("local:small");
      expect(document.body.textContent).toContain("GPU detected");
    } finally {
      await unmount(component);
    }
  });

  it("edits planner and STT models and saves them with feedback", async () => {
    vi.spyOn(desktopDriveApi, "getSettings").mockResolvedValue(baseListing);
    const save = vi.spyOn(desktopDriveApi, "saveSettings").mockResolvedValue({
      ...baseListing,
      planner_model: "gemini:gemini-2.5-flash",
      stt_model: "local:large-v3-turbo",
    });

    const component = mount(DesktopDriveSettings, { target: document.body });
    try {
      await settle();
      const planner = document.querySelector<HTMLSelectElement>("#desktopDrivePlanner");
      const stt = document.querySelector<HTMLSelectElement>("#desktopDriveStt");
      const form = document.querySelector<HTMLFormElement>("#desktopDriveSettingsForm");
      if (!planner || !stt || !form) throw new Error("missing form controls");

      planner.value = "gemini:gemini-2.5-flash";
      planner.dispatchEvent(new Event("change", { bubbles: true }));
      stt.value = "local:large-v3-turbo";
      stt.dispatchEvent(new Event("change", { bubbles: true }));
      flushSync();

      form.requestSubmit();
      await settle();

      expect(save).toHaveBeenCalledWith({
        planner_model: "gemini:gemini-2.5-flash",
        planner_base_url: null,
        stt_model: "local:large-v3-turbo",
      });
      expect(document.querySelector("[data-save-phase]")?.textContent).toContain("saved ✓");
    } finally {
      await unmount(component);
    }
  });

  it("supports custom vendor:model and requires a valid base URL for openai-compatible planners", async () => {
    vi.spyOn(desktopDriveApi, "getSettings").mockResolvedValue(baseListing);
    const save = vi.spyOn(desktopDriveApi, "saveSettings").mockResolvedValue({
      ...baseListing,
      planner_model: "openai-compatible:vision-1",
      planner_base_url: "https://planner.example.com/v1",
    });

    const component = mount(DesktopDriveSettings, { target: document.body });
    try {
      await settle();
      const planner = document.querySelector<HTMLSelectElement>("#desktopDrivePlanner");
      const form = document.querySelector<HTMLFormElement>("#desktopDriveSettingsForm");
      if (!planner || !form) throw new Error("missing form controls");

      planner.value = "__custom__";
      planner.dispatchEvent(new Event("change", { bubbles: true }));
      flushSync();

      const custom = document.querySelector<HTMLInputElement>("#desktopDriveCustomPlanner");
      if (!custom) throw new Error("missing custom planner input");
      custom.value = "openai-compatible:vision-1";
      custom.dispatchEvent(new Event("input", { bubbles: true }));
      flushSync();

      const urlInput = document.querySelector<HTMLInputElement>("#desktopDriveBaseUrl");
      expect(urlInput).not.toBeNull();

      // Submitting without a base URL shows an inline validation error and does not call the API.
      form.requestSubmit();
      await settle();
      expect(save).not.toHaveBeenCalled();
      expect(document.querySelector("#desktopDriveBaseUrl-error")?.textContent).toContain("base URL");

      if (!urlInput) throw new Error("missing base URL input");
      urlInput.value = "https://planner.example.com/v1";
      urlInput.dispatchEvent(new Event("input", { bubbles: true }));
      flushSync();

      form.requestSubmit();
      await settle();

      expect(save).toHaveBeenCalledWith({
        planner_model: "openai-compatible:vision-1",
        planner_base_url: "https://planner.example.com/v1",
        stt_model: "local:small",
      });
    } finally {
      await unmount(component);
    }
  });

  it("surfaces save errors through the save indicator", async () => {
    vi.spyOn(desktopDriveApi, "getSettings").mockResolvedValue(baseListing);
    vi.spyOn(desktopDriveApi, "saveSettings").mockRejectedValue(new Error("unsupported planner"));

    const component = mount(DesktopDriveSettings, { target: document.body });
    try {
      await settle();
      const stt = document.querySelector<HTMLSelectElement>("#desktopDriveStt");
      const form = document.querySelector<HTMLFormElement>("#desktopDriveSettingsForm");
      if (!stt || !form) throw new Error("missing controls");
      stt.value = "openai:gpt-4o-mini-transcribe";
      stt.dispatchEvent(new Event("change", { bubbles: true }));
      flushSync();

      form.requestSubmit();
      await settle();

      expect(document.querySelector("[data-save-phase]")?.getAttribute("data-save-phase")).toBe("error");
      expect(document.querySelector("[data-save-phase]")?.textContent).toContain("unsupported planner");
    } finally {
      await unmount(component);
    }
  });
});
