import { flushSync, mount, tick, unmount } from "svelte";
import { afterEach, describe, expect, it, vi } from "vitest";
import DesktopDriveSettings from "./DesktopDriveSettings.svelte";
import { desktopDriveApi } from "../../lib/desktop-drive-api";
import type { DesktopDriveSettingsListing } from "../../lib/desktop-drive-contracts";
import { DESKTOP_DRIVE_PROVIDERS, REALTIME_STT_PRESETS } from "../../lib/desktop-drive-presets";
import { desktopDrive } from "../../state/desktop-drive.svelte.js";
import { pairedDevices } from "../../state/paired-devices.svelte.js";
import { settingsNav } from "../../state/settings-nav.svelte.js";
import { voicePresets } from "../../state/voice-presets.svelte.js";

const baseListing: DesktopDriveSettingsListing = {
  planner_model: "openai:gpt-6-luna",
  planner_base_url: null,
  decision_model: "openai:gpt-6-luna",
  decision_base_url: null,
  realtime_stt_model: "off",
  realtime_stt_base_url: null,
  realtime_stt_streaming: true,
  motor_model: "same",
  motor_base_url: null,
  motor_options: [
    { model: "same", available: true },
    { model: "openai:gpt-6-luna", available: true },
    { model: "openai:gpt-5.4-nano", available: true },
    { model: "gemini:gemini-4-hydrogen", available: true },
    { model: "openai-compatible:local", available: true },
  ],
  providers: ["openai", "gemini"],
  available_planners: [
    "openai:gpt-6-luna",
    "openai:gpt-6.1-terra",
    "gemini:gemini-helium",
    "openai-compatible:Qwen/Qwen3-VL-8B-Instruct-FP8",
    "openai-compatible:local",
  ],
  decision_options: [
    { model: "openai:gpt-6-luna", available: true },
    { model: "gemini:gemini-decision-2", available: true },
    { model: "gemini:gemini-decision-1", available: true },
    { model: "anthropic:claude-haiku-5-5", available: false },
    { model: "openrouter:anthropic/claude-haiku-5.5", available: false },
    { model: "openrouter:openai/gpt-6-luna", available: false },
    { model: "openai-compatible:local", available: true },
    { model: "local", available: true },
  ],
  realtime_stt_providers: ["openai", "gemini"],
  realtime_stt_options: [
    { model: "off", available: true },
    { model: "openai:gpt-realtime-2.1", available: true },
    { model: "openai:gpt-4o-transcribe", available: true },
    { model: "openai:gpt-transcribe", available: true },
    { model: "gemini:gemini-live-1", available: true },
    { model: "gemini:gemini-4-live", available: true },
    { model: "openai-compatible:nvidia/nemotron-speech-streaming-en-0.6b", available: true },
  ],
  realtime_stt_state: null,
  realtime_stt_states: {
    "openai-compatible:nvidia/nemotron-speech-streaming-en-0.6b": { state: "not_loaded", detail: null },
    "openai-compatible:Qwen/Qwen3-VL-8B-Instruct-FP8": { state: "not_loaded", detail: null },
  },
  voice_preset: {
    name: "openai",
    kind: "openai-compatible",
    model: "gpt-transcribe",
    available: true,
    reason: null,
  },
};

async function settle(): Promise<void> {
  for (let turn = 0; turn < 12; turn++) await tick();
}

afterEach(() => {
  desktopDrive.reset();
  pairedDevices.devices = [];
  settingsNav.close();
  voicePresets.reset();
  vi.restoreAllMocks();
  document.body.replaceChildren();
});

describe("DesktopDriveSettings", () => {
  it("renders Planner, Decision, and Motor pickers alongside Live transcription, Voice fallback, and Paired computers without Usage", async () => {
    pairedDevices.devices = [{ id: "d1", name: "Desk", os: "linux", online: true }];
    vi.spyOn(desktopDriveApi, "getSettings").mockResolvedValue(baseListing);
    const component = mount(DesktopDriveSettings, { target: document.body });
    try {
      await settle();
      expect(document.querySelector("#setting-desktop-drive-planner")?.textContent).toContain(
        "Planner model",
      );
      expect(document.querySelector("#setting-desktop-drive-decision")?.textContent).toContain(
        "Decision model",
      );
      expect(document.querySelector("#setting-desktop-drive-motor")?.textContent).toContain("Motor model");
      expect(document.querySelector("#setting-desktop-drive-usage")).toBeNull();

      expect(document.querySelector('[data-provider-status="openai"]')?.textContent).toContain("API key set");
      expect(document.querySelector('[data-provider-status="anthropic"]')?.textContent).toContain("no key");
      const planner = document.querySelector<HTMLSelectElement>("#desktopDrivePlanner");
      expect(planner?.value).toBe("openai:gpt-6-luna");
      const plannerOptions = new Map(
        [...(planner?.querySelectorAll("option") ?? [])].map((opt) => [opt.value, opt]),
      );
      expect(plannerOptions.get("openai-compatible:Qwen/Qwen3-VL-8B-Instruct-FP8")?.textContent).toContain(
        "Local Qwen3-VL 8B",
      );
      expect(plannerOptions.has("openai-compatible:Qwen/Qwen3-VL-4B-Instruct")).toBe(false);

      expect(document.querySelector<HTMLSelectElement>("#desktopDriveDecision")?.value).toBe(
        "openai:gpt-6-luna",
      );
      expect(document.querySelector<HTMLSelectElement>("#desktopDriveMotor")?.value).toBe("same");
      expect(document.querySelector("#setting-desktop-drive-realtime-stt")?.textContent).toContain(
        "Live transcription",
      );
      expect(document.querySelector<HTMLSelectElement>("#desktopDriveRealtimeStt")?.value).toBe("off");
      expect(document.querySelector("[data-voice-preset-status]")?.textContent).toContain("gpt-transcribe");
      expect(document.querySelector("#setting-screen-devices")?.textContent).toContain("Desk (online)");

      const saveBtn = document.querySelector<HTMLButtonElement>('button[type="submit"]');
      expect(saveBtn?.disabled).toBe(true);

      const voiceButton = [...document.querySelectorAll("button")].find((btn) =>
        btn.textContent.includes("Settings → Voice"),
      );
      expect(voiceButton).toBeTruthy();
      voiceButton?.click();
      expect(settingsNav.section).toBe("voice");
    } finally {
      await unmount(component);
    }
  });

  it("selects local Qwen3-VL presets, auto-fills :8125, shows supervisor state badge, and saves full DriveSettings", async () => {
    vi.spyOn(desktopDriveApi, "getSettings").mockResolvedValue(baseListing);
    const save = vi.spyOn(desktopDriveApi, "saveSettings").mockResolvedValue({
      ...baseListing,
      planner_model: "openai-compatible:Qwen/Qwen3-VL-8B-Instruct-FP8",
      planner_base_url: "http://127.0.0.1:8125",
    });

    const component = mount(DesktopDriveSettings, { target: document.body });
    try {
      await settle();
      const planner = document.querySelector<HTMLSelectElement>("#desktopDrivePlanner");
      const form = document.querySelector<HTMLFormElement>("#desktopDriveSettingsForm");
      const saveBtn = document.querySelector<HTMLButtonElement>('button[type="submit"]');
      if (!planner || !form || !saveBtn) throw new Error("missing planner controls");

      planner.value = "openai-compatible:Qwen/Qwen3-VL-8B-Instruct-FP8";
      planner.dispatchEvent(new Event("change", { bubbles: true }));
      flushSync();

      const urlInput = document.querySelector<HTMLInputElement>("#desktopDriveBaseUrl");
      expect(urlInput?.value).toBe("http://127.0.0.1:8125");
      expect(urlInput?.placeholder).toBe("http://127.0.0.1:8125");
      expect(saveBtn.disabled).toBe(false);
      expect(document.querySelector("[data-planner-state]")?.getAttribute("data-planner-state")).toBe(
        "not_loaded",
      );

      // WebSocket state transitions update the Planner supervisor badge live.
      desktopDrive.applyEvent({
        type: "desktop_status",
        devices: [],
        active: null,
        pending: [],
        realtime_stt_states: {
          "openai-compatible:Qwen/Qwen3-VL-8B-Instruct-FP8": {
            state: "loading",
            detail: "Starting local planner…",
          },
        },
      });
      await settle();
      expect(document.querySelector("[data-planner-state]")?.getAttribute("data-planner-state")).toBe(
        "loading",
      );
      expect(document.querySelector("[data-planner-state]")?.textContent).toContain("Loading…");

      desktopDrive.applyEvent({
        type: "desktop_status",
        devices: [],
        active: null,
        pending: [],
        realtime_stt_states: {
          "openai-compatible:Qwen/Qwen3-VL-8B-Instruct-FP8": {
            state: "loaded",
            detail: null,
          },
        },
      });
      await settle();
      expect(document.querySelector("[data-planner-state]")?.getAttribute("data-planner-state")).toBe(
        "loaded",
      );

      // Clearing the URL input for Qwen3-VL still auto-fills http://127.0.0.1:8125 on submit.
      if (!urlInput) throw new Error("missing planner base URL input");
      urlInput.value = "";
      urlInput.dispatchEvent(new Event("input", { bubbles: true }));
      flushSync();

      form.requestSubmit();
      await settle();
      expect(save).toHaveBeenCalledWith({
        planner_model: "openai-compatible:Qwen/Qwen3-VL-8B-Instruct-FP8",
        planner_base_url: "http://127.0.0.1:8125",
        decision_model: "openai:gpt-6-luna",
        decision_base_url: null,
        realtime_stt_model: "off",
        realtime_stt_base_url: null,
        realtime_stt_streaming: true,
        motor_model: "same",
        motor_base_url: null,
      });
      expect(document.querySelector("[data-save-phase]")?.textContent).toContain("saved ✓");
    } finally {
      await unmount(component);
    }
  });

  it("surfaces supervisor error detail for Qwen3-VL-8B", async () => {
    vi.spyOn(desktopDriveApi, "getSettings").mockResolvedValue({
      ...baseListing,
      realtime_stt_states: {
        ...baseListing.realtime_stt_states,
        "openai-compatible:Qwen/Qwen3-VL-8B-Instruct-FP8": {
          state: "error",
          detail: "Local planner exited before becoming ready",
        },
      },
    });
    const save = vi.spyOn(desktopDriveApi, "saveSettings").mockResolvedValue({
      ...baseListing,
      planner_model: "openai-compatible:Qwen/Qwen3-VL-8B-Instruct-FP8",
      planner_base_url: "http://127.0.0.1:8125",
    });

    const component = mount(DesktopDriveSettings, { target: document.body });
    try {
      await settle();
      const planner = document.querySelector<HTMLSelectElement>("#desktopDrivePlanner");
      const form = document.querySelector<HTMLFormElement>("#desktopDriveSettingsForm");
      if (!planner || !form) throw new Error("missing planner controls");

      planner.value = "openai-compatible:Qwen/Qwen3-VL-8B-Instruct-FP8";
      planner.dispatchEvent(new Event("change", { bubbles: true }));
      flushSync();

      expect(document.querySelector<HTMLInputElement>("#desktopDriveBaseUrl")?.value).toBe(
        "http://127.0.0.1:8125",
      );
      expect(document.querySelector("[data-planner-state]")?.getAttribute("data-planner-state")).toBe(
        "error",
      );
      expect(document.querySelector("[data-planner-state-detail]")?.textContent).toContain(
        "Local planner exited before becoming ready",
      );

      form.requestSubmit();
      await settle();
      expect(save).toHaveBeenCalledWith(
        expect.objectContaining({
          planner_model: "openai-compatible:Qwen/Qwen3-VL-8B-Instruct-FP8",
          planner_base_url: "http://127.0.0.1:8125",
        }),
      );
    } finally {
      await unmount(component);
    }
  });

  it("validates required Base URL for arbitrary openai-compatible:custom planner, decision, and motor models", async () => {
    vi.spyOn(desktopDriveApi, "getSettings").mockResolvedValue(baseListing);
    const save = vi.spyOn(desktopDriveApi, "saveSettings").mockResolvedValue({
      ...baseListing,
      planner_model: "openai-compatible:custom",
      planner_base_url: "https://planner.example.com/v1",
      decision_model: "openai-compatible:fast-judge",
      decision_base_url: "https://decisions.example.com/v1",
      motor_model: "openai-compatible:my-vlm",
      motor_base_url: "http://127.0.0.1:9000",
    });

    const component = mount(DesktopDriveSettings, { target: document.body });
    try {
      await settle();
      const planner = document.querySelector<HTMLSelectElement>("#desktopDrivePlanner");
      const decision = document.querySelector<HTMLSelectElement>("#desktopDriveDecision");
      const motor = document.querySelector<HTMLSelectElement>("#desktopDriveMotor");
      const form = document.querySelector<HTMLFormElement>("#desktopDriveSettingsForm");
      if (!planner || !decision || !motor || !form) throw new Error("missing form controls");

      planner.value = "__custom__";
      planner.dispatchEvent(new Event("change", { bubbles: true }));
      decision.value = "__custom__";
      decision.dispatchEvent(new Event("change", { bubbles: true }));
      motor.value = "__custom__";
      motor.dispatchEvent(new Event("change", { bubbles: true }));
      flushSync();

      const customPlanner = document.querySelector<HTMLInputElement>("#desktopDriveCustomPlanner");
      const customDecision = document.querySelector<HTMLInputElement>("#desktopDriveCustomDecision");
      const customMotor = document.querySelector<HTMLInputElement>("#desktopDriveCustomMotor");
      if (!customPlanner || !customDecision || !customMotor) throw new Error("missing custom inputs");
      customPlanner.value = "openai-compatible:custom";
      customPlanner.dispatchEvent(new Event("input", { bubbles: true }));
      customDecision.value = "openai-compatible:fast-judge";
      customDecision.dispatchEvent(new Event("input", { bubbles: true }));
      customMotor.value = "openai-compatible:my-vlm";
      customMotor.dispatchEvent(new Event("input", { bubbles: true }));
      flushSync();

      form.requestSubmit();
      await settle();
      expect(save).not.toHaveBeenCalled();
      expect(document.querySelector("#desktopDriveBaseUrl-error")?.textContent).toContain("base URL");
      expect(document.querySelector("#desktopDriveDecisionBaseUrl-error")?.textContent).toContain("base URL");
      expect(document.querySelector("#desktopDriveMotorBaseUrl-error")?.textContent).toContain("base URL");

      const plannerUrl = document.querySelector<HTMLInputElement>("#desktopDriveBaseUrl");
      const decisionUrl = document.querySelector<HTMLInputElement>("#desktopDriveDecisionBaseUrl");
      const motorUrl = document.querySelector<HTMLInputElement>("#desktopDriveMotorBaseUrl");
      if (!plannerUrl || !decisionUrl || !motorUrl) throw new Error("missing base URL inputs");
      plannerUrl.value = "https://planner.example.com/v1";
      plannerUrl.dispatchEvent(new Event("input", { bubbles: true }));
      decisionUrl.value = "https://decisions.example.com/v1";
      decisionUrl.dispatchEvent(new Event("input", { bubbles: true }));
      motorUrl.value = "http://127.0.0.1:9000";
      motorUrl.dispatchEvent(new Event("input", { bubbles: true }));
      flushSync();

      form.requestSubmit();
      await settle();
      expect(save).toHaveBeenCalledWith({
        planner_model: "openai-compatible:custom",
        planner_base_url: "https://planner.example.com/v1",
        decision_model: "openai-compatible:fast-judge",
        decision_base_url: "https://decisions.example.com/v1",
        realtime_stt_model: "off",
        realtime_stt_base_url: null,
        realtime_stt_streaming: true,
        motor_model: "openai-compatible:my-vlm",
        motor_base_url: "http://127.0.0.1:9000",
      });
    } finally {
      await unmount(component);
    }
  });

  it("changes Decision and Motor models including openai-compatible:local and saves cleanly", async () => {
    vi.spyOn(desktopDriveApi, "getSettings").mockResolvedValue({
      ...baseListing,
      motor_options: baseListing.motor_options.map((o) =>
        o.model === "gemini:gemini-4-hydrogen" ? { ...o, available: false } : o,
      ),
    });
    const save = vi.spyOn(desktopDriveApi, "saveSettings").mockResolvedValue({
      ...baseListing,
      decision_model: "gemini:gemini-decision-2",
      motor_model: "openai-compatible:local",
      motor_base_url: "http://127.0.0.1:9100",
    });

    const component = mount(DesktopDriveSettings, { target: document.body });
    try {
      await settle();
      const decision = document.querySelector<HTMLSelectElement>("#desktopDriveDecision");
      const motor = document.querySelector<HTMLSelectElement>("#desktopDriveMotor");
      const form = document.querySelector<HTMLFormElement>("#desktopDriveSettingsForm");
      if (!decision || !motor || !form) throw new Error("missing controls");

      const motorOpts = new Map([...motor.querySelectorAll("option")].map((opt) => [opt.value, opt]));
      expect(motorOpts.get("same")?.textContent).toBe("Same as planner (default)");
      expect(motorOpts.get("openai:gpt-6-luna")?.disabled).toBe(false);
      expect(motorOpts.get("gemini:gemini-4-hydrogen")?.disabled).toBe(true);
      expect(motorOpts.get("openai-compatible:local")?.disabled).toBe(false);

      decision.value = "gemini:gemini-decision-2";
      decision.dispatchEvent(new Event("change", { bubbles: true }));
      motor.value = "openai-compatible:local";
      motor.dispatchEvent(new Event("change", { bubbles: true }));
      flushSync();

      const motorUrl = document.querySelector<HTMLInputElement>("#desktopDriveMotorBaseUrl");
      if (!motorUrl) throw new Error("missing motor base URL input");
      motorUrl.value = "http://127.0.0.1:9100";
      motorUrl.dispatchEvent(new Event("input", { bubbles: true }));
      flushSync();

      form.requestSubmit();
      await settle();
      expect(save).toHaveBeenCalledWith({
        planner_model: "openai:gpt-6-luna",
        planner_base_url: null,
        decision_model: "gemini:gemini-decision-2",
        decision_base_url: null,
        realtime_stt_model: "off",
        realtime_stt_base_url: null,
        realtime_stt_streaming: true,
        motor_model: "openai-compatible:local",
        motor_base_url: "http://127.0.0.1:9100",
      });
      expect(document.querySelector("[data-save-phase]")?.textContent).toContain("saved ✓");
    } finally {
      await unmount(component);
    }
  });

  it("configures Local Nemotron, speech mode toggle, and saves cleanly", async () => {
    vi.spyOn(desktopDriveApi, "getSettings").mockResolvedValue(baseListing);
    const save = vi.spyOn(desktopDriveApi, "saveSettings").mockResolvedValue({
      ...baseListing,
      realtime_stt_model: "openai-compatible:nvidia/nemotron-speech-streaming-en-0.6b",
      realtime_stt_base_url: "ws://127.0.0.1:8124",
      realtime_stt_streaming: false,
    });

    const component = mount(DesktopDriveSettings, { target: document.body });
    try {
      await settle();
      const realtime = document.querySelector<HTMLSelectElement>("#desktopDriveRealtimeStt");
      const form = document.querySelector<HTMLFormElement>("#desktopDriveSettingsForm");
      if (!realtime || !form) throw new Error("missing realtime controls");
      expect(realtime.value).toBe("off");
      expect(document.querySelector("[data-speech-mode]")).toBeNull();
      expect(document.body.textContent).not.toContain("Voxtral");

      realtime.value = "openai-compatible:nvidia/nemotron-speech-streaming-en-0.6b";
      realtime.dispatchEvent(new Event("change", { bubbles: true }));
      flushSync();

      const urlInput = document.querySelector<HTMLInputElement>("#desktopDriveRealtimeSttBaseUrl");
      expect(urlInput?.value).toBe("http://127.0.0.1:8124");
      expect(
        document.querySelector("[data-realtime-stt-state]")?.getAttribute("data-realtime-stt-state"),
      ).toBe("not_loaded");
      const modes = document.querySelectorAll<HTMLInputElement>('[data-speech-mode] input[type="radio"]');
      expect(modes).toHaveLength(2);
      expect(modes[0]?.checked).toBe(true);

      desktopDrive.applyEvent({
        type: "desktop_status",
        devices: [],
        active: null,
        pending: [],
        realtime_stt_states: {
          "openai-compatible:nvidia/nemotron-speech-streaming-en-0.6b": {
            state: "loading",
            detail: "Loading speech model…",
          },
        },
      });
      await settle();
      expect(
        document.querySelector("[data-realtime-stt-state]")?.getAttribute("data-realtime-stt-state"),
      ).toBe("loading");

      modes[1]?.click();
      flushSync();
      if (!urlInput) throw new Error("missing URL control");
      urlInput.value = "ws://127.0.0.1:8124";
      urlInput.dispatchEvent(new Event("input", { bubbles: true }));
      flushSync();

      form.requestSubmit();
      await settle();
      expect(save).toHaveBeenCalledWith({
        planner_model: "openai:gpt-6-luna",
        planner_base_url: null,
        decision_model: "openai:gpt-6-luna",
        decision_base_url: null,
        realtime_stt_model: "openai-compatible:nvidia/nemotron-speech-streaming-en-0.6b",
        realtime_stt_base_url: "ws://127.0.0.1:8124",
        realtime_stt_streaming: false,
        motor_model: "same",
        motor_base_url: null,
      });
      expect(document.querySelector("[data-save-phase]")?.textContent).toContain("saved ✓");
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
      const decision = document.querySelector<HTMLSelectElement>("#desktopDriveDecision");
      const form = document.querySelector<HTMLFormElement>("#desktopDriveSettingsForm");
      if (!decision || !form) throw new Error("missing controls");
      decision.value = "local";
      decision.dispatchEvent(new Event("change", { bubbles: true }));
      flushSync();

      form.requestSubmit();
      await settle();

      expect(document.querySelector("[data-save-phase]")?.getAttribute("data-save-phase")).toBe("error");
      expect(document.querySelector("[data-save-phase]")?.textContent).toContain("unsupported planner");
    } finally {
      await unmount(component);
    }
  });

  it("refreshes summary metadata when returning from Settings → Voice without resetting unsaved drafts", async () => {
    const updatedListing: DesktopDriveSettingsListing = {
      ...baseListing,
      voice_preset: {
        name: "local-whisper",
        kind: "faster-whisper",
        model: "large-v3-turbo",
        available: true,
        reason: null,
      },
    };
    const getSettings = vi
      .spyOn(desktopDriveApi, "getSettings")
      .mockResolvedValueOnce(baseListing)
      .mockResolvedValueOnce(updatedListing);

    settingsNav.show("desktop-drive");
    const component = mount(DesktopDriveSettings, { target: document.body });
    try {
      await settle();
      expect(document.querySelector("[data-voice-preset-status]")?.textContent).toContain("gpt-transcribe");

      // Make unsaved planner, decision, and motor edits before switching to Voice.
      const planner = document.querySelector<HTMLSelectElement>("#desktopDrivePlanner");
      const decision = document.querySelector<HTMLSelectElement>("#desktopDriveDecision");
      const motor = document.querySelector<HTMLSelectElement>("#desktopDriveMotor");
      if (!planner || !decision || !motor) throw new Error("missing model selects");
      planner.value = "gemini:gemini-helium";
      planner.dispatchEvent(new Event("change", { bubbles: true }));
      decision.value = "local";
      decision.dispatchEvent(new Event("change", { bubbles: true }));
      motor.value = "openai:gpt-5.4-nano";
      motor.dispatchEvent(new Event("change", { bubbles: true }));
      flushSync();

      settingsNav.show("voice");
      await settle();
      settingsNav.show("desktop-drive");
      await settle();

      expect(getSettings).toHaveBeenCalledTimes(2);
      expect(document.querySelector("[data-voice-preset-status]")?.textContent).toContain("local-whisper");
      expect(document.querySelector<HTMLSelectElement>("#desktopDrivePlanner")?.value).toBe(
        "gemini:gemini-helium",
      );
      expect(document.querySelector<HTMLSelectElement>("#desktopDriveDecision")?.value).toBe("local");
      expect(document.querySelector<HTMLSelectElement>("#desktopDriveMotor")?.value).toBe(
        "openai:gpt-5.4-nano",
      );

      // Live voice preset pushes also update the summary immediately.
      voicePresets.receive({
        default: "live-asr",
        presets: [
          {
            name: "live-asr",
            kind: "openai-compatible",
            source: "database",
            editable: true,
            overrides_config: false,
            is_default: true,
            can_be_default: true,
            available: true,
            model: "gpt-transcribe",
            fields: {},
          },
        ],
      });
      await settle();
      expect(document.querySelector("[data-voice-preset-status]")?.textContent).toContain("live-asr");
      expect(document.querySelector<HTMLSelectElement>("#desktopDrivePlanner")?.value).toBe(
        "gemini:gemini-helium",
      );
    } finally {
      await unmount(component);
    }
  });

  it("rebases untouched fields saved externally on refresh without reverting them on a motor-only save", async () => {
    const externallyUpdated: DesktopDriveSettingsListing = {
      ...baseListing,
      decision_model: "gemini:gemini-decision-2",
      decision_base_url: null,
    };
    vi.spyOn(desktopDriveApi, "getSettings")
      .mockResolvedValueOnce(baseListing)
      .mockResolvedValueOnce(externallyUpdated);
    const save = vi.spyOn(desktopDriveApi, "saveSettings").mockResolvedValue({
      ...externallyUpdated,
      motor_model: "openai:gpt-5.4-nano",
    });

    settingsNav.show("desktop-drive");
    const component = mount(DesktopDriveSettings, { target: document.body });
    try {
      await settle();
      expect(document.querySelector<HTMLSelectElement>("#desktopDriveDecision")?.value).toBe(
        "openai:gpt-6-luna",
      );

      // Switch to Voice while another tab saves Decision externally, then return.
      settingsNav.show("voice");
      await settle();
      settingsNav.show("desktop-drive");
      await settle();

      expect(document.querySelector<HTMLSelectElement>("#desktopDriveDecision")?.value).toBe(
        "gemini:gemini-decision-2",
      );

      // Make a motor-only edit and submit; Decision must keep the external value.
      const motor = document.querySelector<HTMLSelectElement>("#desktopDriveMotor");
      const form = document.querySelector<HTMLFormElement>("#desktopDriveSettingsForm");
      if (!motor || !form) throw new Error("missing motor or form controls");
      motor.value = "openai:gpt-5.4-nano";
      motor.dispatchEvent(new Event("change", { bubbles: true }));
      flushSync();

      form.requestSubmit();
      await settle();
      expect(save).toHaveBeenCalledWith({
        planner_model: "openai:gpt-6-luna",
        planner_base_url: null,
        decision_model: "gemini:gemini-decision-2",
        decision_base_url: null,
        realtime_stt_model: "off",
        realtime_stt_base_url: null,
        realtime_stt_streaming: true,
        motor_model: "openai:gpt-5.4-nano",
        motor_base_url: null,
      });
    } finally {
      await unmount(component);
    }
  });

  it("rebases external realtime model/URL changes independently of a Speech mode edit", async () => {
    const initial: DesktopDriveSettingsListing = {
      ...baseListing,
      realtime_stt_model: "openai:gpt-realtime-2.1",
      realtime_stt_base_url: null,
      realtime_stt_streaming: true,
    };
    const externallyUpdated: DesktopDriveSettingsListing = {
      ...initial,
      realtime_stt_model: "openai-compatible:nvidia/nemotron-speech-streaming-en-0.6b",
      realtime_stt_base_url: "ws://127.0.0.1:8124",
    };
    vi.spyOn(desktopDriveApi, "getSettings")
      .mockResolvedValueOnce(initial)
      .mockResolvedValueOnce(externallyUpdated);
    const save = vi.spyOn(desktopDriveApi, "saveSettings").mockResolvedValue({
      ...externallyUpdated,
      realtime_stt_streaming: false,
    });

    settingsNav.show("desktop-drive");
    const component = mount(DesktopDriveSettings, { target: document.body });
    try {
      await settle();
      const modes = document.querySelectorAll<HTMLInputElement>('[data-speech-mode] input[type="radio"]');
      expect(modes).toHaveLength(2);
      expect(modes[0]?.checked).toBe(true);

      // Edit only Speech mode, switch to Voice while another tab changes realtime model/URL, then return.
      modes[1]?.click();
      flushSync();
      settingsNav.show("voice");
      await settle();
      settingsNav.show("desktop-drive");
      await settle();

      expect(document.querySelector<HTMLSelectElement>("#desktopDriveRealtimeStt")?.value).toBe(
        "openai-compatible:nvidia/nemotron-speech-streaming-en-0.6b",
      );
      expect(document.querySelector<HTMLInputElement>("#desktopDriveRealtimeSttBaseUrl")?.value).toBe(
        "ws://127.0.0.1:8124",
      );
      const updatedModes = document.querySelectorAll<HTMLInputElement>(
        '[data-speech-mode] input[type="radio"]',
      );
      expect(updatedModes[1]?.checked).toBe(true);

      const form = document.querySelector<HTMLFormElement>("#desktopDriveSettingsForm");
      if (!form) throw new Error("missing form");
      form.requestSubmit();
      await settle();
      expect(save).toHaveBeenCalledWith({
        planner_model: "openai:gpt-6-luna",
        planner_base_url: null,
        decision_model: "openai:gpt-6-luna",
        decision_base_url: null,
        realtime_stt_model: "openai-compatible:nvidia/nemotron-speech-streaming-en-0.6b",
        realtime_stt_base_url: "ws://127.0.0.1:8124",
        realtime_stt_streaming: false,
        motor_model: "same",
        motor_base_url: null,
      });
    } finally {
      await unmount(component);
    }
  });

  it("keeps a newer live Voice socket update when an older in-flight GET resolves later", async () => {
    let resolveRefresh!: (value: DesktopDriveSettingsListing) => void;
    const staleRefresh = new Promise<DesktopDriveSettingsListing>((resolve) => {
      resolveRefresh = resolve;
    });
    vi.spyOn(desktopDriveApi, "getSettings")
      .mockResolvedValueOnce(baseListing)
      .mockReturnValueOnce(staleRefresh);

    settingsNav.show("desktop-drive");
    const component = mount(DesktopDriveSettings, { target: document.body });
    try {
      await settle();
      settingsNav.show("voice");
      await settle();
      settingsNav.show("desktop-drive");
      await settle();

      voicePresets.receive({
        default: "Review-New",
        presets: [
          {
            name: "Review-New",
            kind: "openai-compatible",
            source: "database",
            editable: true,
            overrides_config: false,
            is_default: true,
            can_be_default: true,
            available: true,
            model: "gpt-transcribe",
            fields: {},
          },
        ],
      });
      await settle();
      expect(document.querySelector("[data-voice-preset-status]")?.textContent).toContain("Review-New");

      resolveRefresh({
        ...baseListing,
        voice_preset: {
          name: "Review-Voice",
          kind: "faster-whisper",
          model: "small",
          available: true,
          reason: null,
        },
      });
      await settle();
      expect(document.querySelector("[data-voice-preset-status]")?.textContent).toContain("Review-New");
      expect(document.querySelector("[data-voice-preset-status]")?.textContent).not.toContain("Review-Voice");
    } finally {
      await unmount(component);
    }
  });

  it("keeps OpenAI planner metadata and gates live multimodal presets by configured provider keys", async () => {
    const openaiMeta = DESKTOP_DRIVE_PROVIDERS.find((p) => p.id === "openai");
    expect(openaiMeta?.suggestedModel).toBe("openai:gpt-6-luna");
    expect(openaiMeta?.models[0]).toBe("openai:gpt-6-luna");
    const presetModels = REALTIME_STT_PRESETS.flatMap((group) => [...group.models]);
    expect(presetModels).toContain("openai:gpt-realtime-2.1");
    expect(presetModels).toContain("gemini:gemini-live-1");
    expect(presetModels).toContain("gemini:gemini-4-live");
    expect(presetModels).not.toContain("gemini:gemini-live-duplex-1");

    vi.spyOn(desktopDriveApi, "getSettings").mockResolvedValue({
      ...baseListing,
      providers: ["openai"],
      realtime_stt_providers: ["openai"],
      realtime_stt_options: [
        { model: "off", available: true },
        { model: "openai:gpt-realtime-2.1", available: true },
        { model: "openai:gpt-4o-transcribe", available: true },
        { model: "openai:gpt-transcribe", available: true },
        { model: "gemini:gemini-live-1", available: false },
        { model: "gemini:gemini-4-live", available: false },
        { model: "openai-compatible:nvidia/nemotron-speech-streaming-en-0.6b", available: true },
      ],
    });
    const component = mount(DesktopDriveSettings, { target: document.body });
    try {
      await settle();
      const realtime = document.querySelector<HTMLSelectElement>("#desktopDriveRealtimeStt");
      const optionByValue = new Map(
        [...(realtime?.querySelectorAll("option") ?? [])].map((opt) => [opt.value, opt]),
      );
      expect(optionByValue.get("openai:gpt-realtime-2.1")?.disabled).toBe(false);
      expect(optionByValue.get("openai:gpt-realtime-2.1")?.textContent).toContain("API key set");
      expect(optionByValue.get("gemini:gemini-live-1")?.disabled).toBe(true);
      expect(optionByValue.get("gemini:gemini-live-1")?.textContent).toContain("Gemini key not configured");
      expect(optionByValue.get("gemini:gemini-4-live")?.disabled).toBe(true);
      expect(optionByValue.get("gemini:gemini-4-live")?.textContent).toContain("Gemini key not configured");
    } finally {
      await unmount(component);
    }
  });
});
