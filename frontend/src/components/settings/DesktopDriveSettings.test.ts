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
  it("loads planner, decision, read-only voice preset, and paired computers without duplicate STT", async () => {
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
      expect(document.querySelector("#desktopDriveStt")).toBeNull();
      expect(document.querySelector("[data-voice-preset-status]")?.textContent).toContain("gpt-transcribe");
      expect(document.querySelector('[data-provider-status="openai"]')?.textContent).toContain("API key set");
      expect(document.querySelector('[data-provider-status="anthropic"]')?.textContent).toContain("no key");
      expect(document.querySelector<HTMLSelectElement>("#desktopDrivePlanner")?.value).toBe(
        "openai:gpt-6-luna",
      );
      expect(document.querySelector<HTMLSelectElement>("#desktopDriveDecision")?.value).toBe(
        "openai:gpt-6-luna",
      );
      expect(document.querySelector("#setting-screen-devices")?.textContent).toContain("Desk (online)");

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

  it("edits planner and decision models and saves them with feedback", async () => {
    vi.spyOn(desktopDriveApi, "getSettings").mockResolvedValue(baseListing);
    const save = vi.spyOn(desktopDriveApi, "saveSettings").mockResolvedValue({
      ...baseListing,
      planner_model: "gemini:gemini-helium",
      decision_model: "gemini:gemini-decision-2",
    });

    const component = mount(DesktopDriveSettings, { target: document.body });
    try {
      await settle();
      const planner = document.querySelector<HTMLSelectElement>("#desktopDrivePlanner");
      const decision = document.querySelector<HTMLSelectElement>("#desktopDriveDecision");
      const form = document.querySelector<HTMLFormElement>("#desktopDriveSettingsForm");
      if (!planner || !decision || !form) throw new Error("missing form controls");

      planner.value = "gemini:gemini-helium";
      planner.dispatchEvent(new Event("change", { bubbles: true }));
      decision.value = "gemini:gemini-decision-2";
      decision.dispatchEvent(new Event("change", { bubbles: true }));
      flushSync();

      form.requestSubmit();
      await settle();

      expect(save).toHaveBeenCalledWith({
        planner_model: "gemini:gemini-helium",
        planner_base_url: null,
        decision_model: "gemini:gemini-decision-2",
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

  it("supports custom vendor:model and compatible base URLs for both planner and decision", async () => {
    vi.spyOn(desktopDriveApi, "getSettings").mockResolvedValue(baseListing);
    const save = vi.spyOn(desktopDriveApi, "saveSettings").mockResolvedValue({
      ...baseListing,
      planner_model: "openai-compatible:vision-1",
      planner_base_url: "https://planner.example.com/v1",
      decision_model: "openai-compatible:fast-judge",
      decision_base_url: "https://decisions.example.com/v1",
    });

    const component = mount(DesktopDriveSettings, { target: document.body });
    try {
      await settle();
      const planner = document.querySelector<HTMLSelectElement>("#desktopDrivePlanner");
      const decision = document.querySelector<HTMLSelectElement>("#desktopDriveDecision");
      const form = document.querySelector<HTMLFormElement>("#desktopDriveSettingsForm");
      if (!planner || !decision || !form) throw new Error("missing form controls");

      planner.value = "__custom__";
      planner.dispatchEvent(new Event("change", { bubbles: true }));
      decision.value = "__custom__";
      decision.dispatchEvent(new Event("change", { bubbles: true }));
      flushSync();

      const customPlanner = document.querySelector<HTMLInputElement>("#desktopDriveCustomPlanner");
      const customDecision = document.querySelector<HTMLInputElement>("#desktopDriveCustomDecision");
      if (!customPlanner || !customDecision) throw new Error("missing custom inputs");
      customPlanner.value = "openai-compatible:vision-1";
      customPlanner.dispatchEvent(new Event("input", { bubbles: true }));
      customDecision.value = "openai-compatible:fast-judge";
      customDecision.dispatchEvent(new Event("input", { bubbles: true }));
      flushSync();

      form.requestSubmit();
      await settle();
      expect(save).not.toHaveBeenCalled();
      expect(document.querySelector("#desktopDriveBaseUrl-error")?.textContent).toContain("base URL");
      expect(document.querySelector("#desktopDriveDecisionBaseUrl-error")?.textContent).toContain("base URL");

      const plannerUrl = document.querySelector<HTMLInputElement>("#desktopDriveBaseUrl");
      const decisionUrl = document.querySelector<HTMLInputElement>("#desktopDriveDecisionBaseUrl");
      if (!plannerUrl || !decisionUrl) throw new Error("missing base URL inputs");
      plannerUrl.value = "https://planner.example.com/v1";
      plannerUrl.dispatchEvent(new Event("input", { bubbles: true }));
      decisionUrl.value = "https://decisions.example.com/v1";
      decisionUrl.dispatchEvent(new Event("input", { bubbles: true }));
      flushSync();

      form.requestSubmit();
      await settle();

      expect(save).toHaveBeenCalledWith({
        planner_model: "openai-compatible:vision-1",
        planner_base_url: "https://planner.example.com/v1",
        decision_model: "openai-compatible:fast-judge",
        decision_base_url: "https://decisions.example.com/v1",
        realtime_stt_model: "off",
        realtime_stt_base_url: null,
        realtime_stt_streaming: true,
        motor_model: "same",
        motor_base_url: null,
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

  it("refreshes the voice summary when returning from Settings → Voice without resetting unsaved drafts", async () => {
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

      // Make an unsaved planner edit before switching to Voice.
      const planner = document.querySelector<HTMLSelectElement>("#desktopDrivePlanner");
      if (!planner) throw new Error("missing planner select");
      planner.value = "gemini:gemini-helium";
      planner.dispatchEvent(new Event("change", { bubbles: true }));
      flushSync();

      settingsNav.show("voice");
      await settle();
      settingsNav.show("desktop-drive");
      await settle();

      expect(getSettings).toHaveBeenCalledTimes(2);
      expect(document.querySelector("[data-voice-preset-status]")?.textContent).toContain("local-whisper");
      expect(document.querySelector("[data-voice-preset-status]")?.textContent).toContain("large-v3-turbo");
      expect(document.querySelector<HTMLSelectElement>("#desktopDrivePlanner")?.value).toBe(
        "gemini:gemini-helium",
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

      // While the refresh GET is still in flight, a newer Voice update arrives over the socket.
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

      // Releasing the older GET must NOT revert the Voice summary to the stale preset.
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

  it("configures Live transcription for Local Nemotron, speech mode, and the real-time motor model", async () => {
    vi.spyOn(desktopDriveApi, "getSettings").mockResolvedValue(baseListing);
    const save = vi.spyOn(desktopDriveApi, "saveSettings").mockResolvedValue({
      ...baseListing,
      realtime_stt_model: "openai-compatible:nvidia/nemotron-speech-streaming-en-0.6b",
      realtime_stt_base_url: "ws://127.0.0.1:8124",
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
      expect(document.querySelector("#setting-desktop-drive-realtime-stt")?.textContent).toContain(
        "Live transcription",
      );

      // Selecting Local Nemotron auto-fills http://127.0.0.1:8124, shows Not loaded, and reveals Speech mode.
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
      expect(document.querySelector("[data-speech-mode]")?.textContent).toContain(
        "Streaming (live captions)",
      );
      expect(document.querySelector("[data-speech-mode]")?.textContent).toContain(
        "Send when done talking (after a brief pause)",
      );
      expect(document.querySelector("[data-speech-mode]")?.textContent).toContain("reconnect Desktop Drive");
      expect(modes[0]?.checked).toBe(true);

      // WebSocket state transitions update the Settings badge live with zero polling.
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
      expect(document.querySelector("[data-realtime-stt-state]")?.textContent).toContain("Loading…");

      // Choose send-when-done-talking and a custom compatible motor model; edit the speech URL; save.
      modes[1]?.click();
      flushSync();
      const motor = document.querySelector<HTMLSelectElement>("#desktopDriveMotor");
      if (!motor || !urlInput) throw new Error("missing motor or URL controls");
      expect(motor.value).toBe("same");
      expect(document.querySelector("#desktopDriveMotorBaseUrl")).toBeNull();
      motor.value = "__custom__";
      motor.dispatchEvent(new Event("change", { bubbles: true }));
      flushSync();
      const customMotor = document.querySelector<HTMLInputElement>("#desktopDriveCustomMotor");
      if (!customMotor) throw new Error("missing custom motor input");
      customMotor.value = "openai-compatible:my-vlm";
      customMotor.dispatchEvent(new Event("input", { bubbles: true }));
      flushSync();
      const motorUrl = document.querySelector<HTMLInputElement>("#desktopDriveMotorBaseUrl");
      if (!motorUrl) throw new Error("missing motor URL input");
      motorUrl.value = "http://127.0.0.1:9000";
      motorUrl.dispatchEvent(new Event("input", { bubbles: true }));
      flushSync();
      desktopDrive.applyEvent({
        type: "desktop_status",
        devices: [],
        active: null,
        pending: [],
        realtime_stt_states: {
          "openai-compatible:my-vlm": { state: "loaded", detail: null },
        },
      });
      await settle();
      expect(document.querySelector("[data-motor-state]")?.getAttribute("data-motor-state")).toBe("loaded");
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
        motor_model: "openai-compatible:my-vlm",
        motor_base_url: "http://127.0.0.1:9000",
      });
      expect(document.querySelector("[title]")).toBeNull();
    } finally {
      await unmount(component);
    }
  });

  it("keeps a saved openai-compatible:local motor model editable under Custom", async () => {
    vi.spyOn(desktopDriveApi, "getSettings").mockResolvedValue({
      ...baseListing,
      motor_model: "openai-compatible:local",
      motor_base_url: "http://127.0.0.1:9000",
    });
    const component = mount(DesktopDriveSettings, { target: document.body });
    try {
      await settle();
      const motor = document.querySelector<HTMLSelectElement>("#desktopDriveMotor");
      expect(motor?.value).toBe("__custom__");
      expect(motor?.selectedIndex).toBeGreaterThanOrEqual(0);
      expect(document.querySelector<HTMLInputElement>("#desktopDriveCustomMotor")?.value).toBe(
        "openai-compatible:local",
      );
    } finally {
      await unmount(component);
    }
  });

  it("offers fast cloud and custom motor models and rejects invalid motor URLs", async () => {
    vi.spyOn(desktopDriveApi, "getSettings").mockResolvedValue({
      ...baseListing,
      motor_options: baseListing.motor_options.map((o) =>
        o.model === "gemini:gemini-4-hydrogen" ? { ...o, available: false } : o,
      ),
    });
    const save = vi.spyOn(desktopDriveApi, "saveSettings").mockResolvedValue(baseListing);
    const component = mount(DesktopDriveSettings, { target: document.body });
    try {
      await settle();
      const motor = document.querySelector<HTMLSelectElement>("#desktopDriveMotor");
      const form = document.querySelector<HTMLFormElement>("#desktopDriveSettingsForm");
      if (!motor || !form) throw new Error("missing motor controls");
      const options = new Map([...motor.querySelectorAll("option")].map((opt) => [opt.value, opt]));
      expect(options.get("same")?.textContent).toBe("Same as planner (default)");
      expect(options.has("openai-compatible:Qwen/Qwen3-VL-4B-Instruct")).toBe(false);
      expect(document.body.textContent).not.toContain("Qwen3-VL");
      expect(document.body.textContent).not.toContain("Local RTX 4090");
      expect(options.get("openai:gpt-5.4-nano")?.disabled).toBe(false);
      expect(options.get("gemini:gemini-4-hydrogen")?.disabled).toBe(true);

      motor.value = "__custom__";
      motor.dispatchEvent(new Event("change", { bubbles: true }));
      flushSync();
      const custom = document.querySelector<HTMLInputElement>("#desktopDriveCustomMotor");
      if (!custom) throw new Error("missing custom motor input");
      custom.value = "openai-compatible:my-vlm";
      custom.dispatchEvent(new Event("input", { bubbles: true }));
      flushSync();
      const url = document.querySelector<HTMLInputElement>("#desktopDriveMotorBaseUrl");
      if (!url) throw new Error("missing motor URL input");
      url.value = "ftp://nope";
      url.dispatchEvent(new Event("input", { bubbles: true }));
      flushSync();
      form.requestSubmit();
      await settle();
      expect(save).not.toHaveBeenCalled();
      expect(document.querySelector("#setting-desktop-drive-motor")?.textContent).toContain(
        "HTTP(S) base URL",
      );

      url.value = "http://127.0.0.1:9000";
      url.dispatchEvent(new Event("input", { bubbles: true }));
      flushSync();
      form.requestSubmit();
      await settle();
      expect(save).toHaveBeenCalledWith(
        expect.objectContaining({
          motor_model: "openai-compatible:my-vlm",
          motor_base_url: "http://127.0.0.1:9000",
        }),
      );
    } finally {
      await unmount(component);
    }
  });

  it("keeps gpt-6-luna as suggested OpenAI planner and exposes working live multimodal presets", async () => {
    const openaiMeta = DESKTOP_DRIVE_PROVIDERS.find((p) => p.id === "openai");
    expect(openaiMeta?.suggestedModel).toBe("openai:gpt-6-luna");
    expect(openaiMeta?.models[0]).toBe("openai:gpt-6-luna");
    expect(openaiMeta?.models).toContain("openai:gpt-6.1-terra");
    const presetModels = REALTIME_STT_PRESETS.flatMap((group) => [...group.models]);
    expect(presetModels).toContain("openai:gpt-realtime-2.1");
    expect(presetModels).toContain("gemini:gemini-live-1");
    expect(presetModels).toContain("gemini:gemini-4-live");
    expect(presetModels).not.toContain("gemini:gemini-live-duplex-1");

    vi.spyOn(desktopDriveApi, "getSettings").mockResolvedValue({
      ...baseListing,
      planner_model: "openai:gpt-6-luna",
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

    // With Gemini configured and OpenAI absent, Gemini Live is enabled/saveable and OpenAI is disabled.
    const geminiListing: DesktopDriveSettingsListing = {
      ...baseListing,
      providers: ["gemini"],
      realtime_stt_providers: ["gemini"],
      realtime_stt_options: [
        { model: "off", available: true },
        { model: "openai:gpt-realtime-2.1", available: false },
        { model: "openai:gpt-4o-transcribe", available: false },
        { model: "openai:gpt-transcribe", available: false },
        { model: "gemini:gemini-live-1", available: true },
        { model: "gemini:gemini-4-live", available: true },
        { model: "openai-compatible:nvidia/nemotron-speech-streaming-en-0.6b", available: true },
      ],
    };
    vi.spyOn(desktopDriveApi, "getSettings").mockResolvedValue(geminiListing);
    const save = vi.spyOn(desktopDriveApi, "saveSettings").mockResolvedValue({
      ...geminiListing,
      realtime_stt_model: "gemini:gemini-4-live",
    });
    const gemComponent = mount(DesktopDriveSettings, { target: document.body });
    try {
      await settle();
      const realtime = document.querySelector<HTMLSelectElement>("#desktopDriveRealtimeStt");
      const form = document.querySelector<HTMLFormElement>("#desktopDriveSettingsForm");
      if (!realtime || !form) throw new Error("missing realtime controls");
      const optionByValue = new Map([...realtime.querySelectorAll("option")].map((opt) => [opt.value, opt]));
      expect(optionByValue.get("openai:gpt-realtime-2.1")?.disabled).toBe(true);
      expect(optionByValue.get("openai:gpt-realtime-2.1")?.textContent).toContain(
        "OpenAI key not configured",
      );
      expect(optionByValue.get("gemini:gemini-4-live")?.disabled).toBe(false);
      expect(optionByValue.get("gemini:gemini-4-live")?.textContent).toContain("API key set");

      realtime.value = "gemini:gemini-4-live";
      realtime.dispatchEvent(new Event("change", { bubbles: true }));
      flushSync();

      form.requestSubmit();
      await settle();
      expect(save).toHaveBeenCalledWith({
        planner_model: "openai:gpt-6-luna",
        planner_base_url: null,
        decision_model: "openai:gpt-6-luna",
        decision_base_url: null,
        realtime_stt_model: "gemini:gemini-4-live",
        realtime_stt_base_url: null,
        realtime_stt_streaming: true,
        motor_model: "same",
        motor_base_url: null,
      });
    } finally {
      await unmount(gemComponent);
    }
  });
});
