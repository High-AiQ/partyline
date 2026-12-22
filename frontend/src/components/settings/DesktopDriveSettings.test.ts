import { flushSync, mount, tick, unmount } from "svelte";
import { afterEach, describe, expect, it, vi } from "vitest";
import DesktopDriveSettings from "./DesktopDriveSettings.svelte";
import { desktopDriveApi } from "../../lib/desktop-drive-api";
import type { DesktopDriveSettingsListing } from "../../lib/desktop-drive-contracts";
import { REALTIME_STT_PRESETS } from "../../lib/desktop-drive-presets";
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
  motor_options: [{ model: "same", available: true }],
  providers: ["openai", "gemini"],
  available_planners: ["openai:gpt-6-luna", "gemini:gemini-helium"],
  decision_options: [
    { model: "openai:gpt-6-luna", available: true },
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
  it("renders only Live speech, Voice fallback, and Paired computers without Planner, Motor, Decision, or Usage", async () => {
    pairedDevices.devices = [{ id: "d1", name: "Desk", os: "linux", online: true }];
    vi.spyOn(desktopDriveApi, "getSettings").mockResolvedValue(baseListing);
    const component = mount(DesktopDriveSettings, { target: document.body });
    try {
      await settle();
      expect(document.querySelector("#setting-desktop-drive-planner")).toBeNull();
      expect(document.querySelector("#setting-desktop-drive-motor")).toBeNull();
      expect(document.querySelector("#setting-desktop-drive-decision")).toBeNull();
      expect(document.querySelector("#setting-desktop-drive-usage")).toBeNull();
      expect(document.querySelector("#desktopDrivePlanner")).toBeNull();
      expect(document.querySelector("#desktopDriveMotor")).toBeNull();
      expect(document.querySelector("#desktopDriveDecision")).toBeNull();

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

  it("configures Local Nemotron, speech mode toggle, and saves while preserving backend planner/decision/motor fields", async () => {
    const customBackendListing: DesktopDriveSettingsListing = {
      ...baseListing,
      planner_model: "openai-compatible:vision-1",
      planner_base_url: "https://planner.example.com/v1",
      decision_model: "gemini:gemini-decision-2",
      decision_base_url: null,
      motor_model: "openai-compatible:my-vlm",
      motor_base_url: "http://127.0.0.1:9000",
    };
    vi.spyOn(desktopDriveApi, "getSettings").mockResolvedValue(customBackendListing);
    const save = vi.spyOn(desktopDriveApi, "saveSettings").mockResolvedValue({
      ...customBackendListing,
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

      // Choose send-when-done-talking, edit the speech URL, and save.
      modes[1]?.click();
      flushSync();
      if (!urlInput) throw new Error("missing URL control");
      urlInput.value = "ws://127.0.0.1:8124";
      urlInput.dispatchEvent(new Event("input", { bubbles: true }));
      flushSync();

      form.requestSubmit();
      await settle();
      expect(save).toHaveBeenCalledWith({
        planner_model: "openai-compatible:vision-1",
        planner_base_url: "https://planner.example.com/v1",
        decision_model: "gemini:gemini-decision-2",
        decision_base_url: null,
        realtime_stt_model: "openai-compatible:nvidia/nemotron-speech-streaming-en-0.6b",
        realtime_stt_base_url: "ws://127.0.0.1:8124",
        realtime_stt_streaming: false,
        motor_model: "openai-compatible:my-vlm",
        motor_base_url: "http://127.0.0.1:9000",
      });
      expect(document.querySelector("[data-save-phase]")?.textContent).toContain("saved ✓");
      expect(document.querySelector("[title]")).toBeNull();
    } finally {
      await unmount(component);
    }
  });

  it("validates custom OpenAI-compatible realtime STT models and base URLs", async () => {
    vi.spyOn(desktopDriveApi, "getSettings").mockResolvedValue(baseListing);
    const save = vi.spyOn(desktopDriveApi, "saveSettings").mockResolvedValue({
      ...baseListing,
      realtime_stt_model: "openai-compatible:custom-asr",
      realtime_stt_base_url: "https://asr.example.com/v1",
    });

    const component = mount(DesktopDriveSettings, { target: document.body });
    try {
      await settle();
      const realtime = document.querySelector<HTMLSelectElement>("#desktopDriveRealtimeStt");
      const form = document.querySelector<HTMLFormElement>("#desktopDriveSettingsForm");
      if (!realtime || !form) throw new Error("missing form controls");

      realtime.value = "__custom__";
      realtime.dispatchEvent(new Event("change", { bubbles: true }));
      flushSync();

      const customInput = document.querySelector<HTMLInputElement>("#desktopDriveCustomRealtimeStt");
      if (!customInput) throw new Error("missing custom input");
      customInput.value = "openai-compatible:custom-asr";
      customInput.dispatchEvent(new Event("input", { bubbles: true }));
      flushSync();

      form.requestSubmit();
      await settle();
      expect(save).not.toHaveBeenCalled();
      expect(document.querySelector("#desktopDriveRealtimeSttBaseUrl-error")?.textContent).toContain(
        "base URL",
      );

      const urlInput = document.querySelector<HTMLInputElement>("#desktopDriveRealtimeSttBaseUrl");
      if (!urlInput) throw new Error("missing base URL input");
      urlInput.value = "ftp://nope";
      urlInput.dispatchEvent(new Event("input", { bubbles: true }));
      flushSync();

      form.requestSubmit();
      await settle();
      expect(save).not.toHaveBeenCalled();
      expect(document.querySelector("#desktopDriveRealtimeSttBaseUrl-error")?.textContent).toContain(
        "HTTP(S) or WS(S)",
      );

      urlInput.value = "https://asr.example.com/v1";
      urlInput.dispatchEvent(new Event("input", { bubbles: true }));
      flushSync();

      form.requestSubmit();
      await settle();
      expect(save).toHaveBeenCalledWith({
        planner_model: "openai:gpt-6-luna",
        planner_base_url: null,
        decision_model: "openai:gpt-6-luna",
        decision_base_url: null,
        realtime_stt_model: "openai-compatible:custom-asr",
        realtime_stt_base_url: "https://asr.example.com/v1",
        realtime_stt_streaming: true,
        motor_model: "same",
        motor_base_url: null,
      });
    } finally {
      await unmount(component);
    }
  });

  it("does not block saving live speech settings when backend holds legacy planner or motor fields", async () => {
    const legacyListing: DesktopDriveSettingsListing = {
      ...baseListing,
      planner_model: "openai-compatible:legacy-planner",
      planner_base_url: null,
      motor_model: "openai-compatible:legacy-motor",
      motor_base_url: null,
    };
    vi.spyOn(desktopDriveApi, "getSettings").mockResolvedValue(legacyListing);
    const save = vi.spyOn(desktopDriveApi, "saveSettings").mockResolvedValue({
      ...legacyListing,
      realtime_stt_model: "openai:gpt-realtime-2.1",
    });

    const component = mount(DesktopDriveSettings, { target: document.body });
    try {
      await settle();
      const realtime = document.querySelector<HTMLSelectElement>("#desktopDriveRealtimeStt");
      const form = document.querySelector<HTMLFormElement>("#desktopDriveSettingsForm");
      if (!realtime || !form) throw new Error("missing controls");

      realtime.value = "openai:gpt-realtime-2.1";
      realtime.dispatchEvent(new Event("change", { bubbles: true }));
      flushSync();

      form.requestSubmit();
      await settle();

      expect(save).toHaveBeenCalledWith({
        planner_model: "openai-compatible:legacy-planner",
        planner_base_url: null,
        decision_model: "openai:gpt-6-luna",
        decision_base_url: null,
        realtime_stt_model: "openai:gpt-realtime-2.1",
        realtime_stt_base_url: null,
        realtime_stt_streaming: true,
        motor_model: "openai-compatible:legacy-motor",
        motor_base_url: null,
      });
    } finally {
      await unmount(component);
    }
  });

  it("surfaces save errors through the save indicator", async () => {
    vi.spyOn(desktopDriveApi, "getSettings").mockResolvedValue(baseListing);
    vi.spyOn(desktopDriveApi, "saveSettings").mockRejectedValue(new Error("unsupported realtime stt"));

    const component = mount(DesktopDriveSettings, { target: document.body });
    try {
      await settle();
      const realtime = document.querySelector<HTMLSelectElement>("#desktopDriveRealtimeStt");
      const form = document.querySelector<HTMLFormElement>("#desktopDriveSettingsForm");
      if (!realtime || !form) throw new Error("missing controls");
      realtime.value = "gemini:gemini-4-live";
      realtime.dispatchEvent(new Event("change", { bubbles: true }));
      flushSync();

      form.requestSubmit();
      await settle();

      expect(document.querySelector("[data-save-phase]")?.getAttribute("data-save-phase")).toBe("error");
      expect(document.querySelector("[data-save-phase]")?.textContent).toContain("unsupported realtime stt");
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

      // Make an unsaved live transcription edit before switching to Voice.
      const realtime = document.querySelector<HTMLSelectElement>("#desktopDriveRealtimeStt");
      if (!realtime) throw new Error("missing realtime select");
      realtime.value = "openai:gpt-realtime-2.1";
      realtime.dispatchEvent(new Event("change", { bubbles: true }));
      flushSync();

      settingsNav.show("voice");
      await settle();
      settingsNav.show("desktop-drive");
      await settle();

      expect(getSettings).toHaveBeenCalledTimes(2);
      expect(document.querySelector("[data-voice-preset-status]")?.textContent).toContain("local-whisper");
      expect(document.querySelector("[data-voice-preset-status]")?.textContent).toContain("large-v3-turbo");
      expect(document.querySelector<HTMLSelectElement>("#desktopDriveRealtimeStt")?.value).toBe(
        "openai:gpt-realtime-2.1",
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
      expect(document.querySelector<HTMLSelectElement>("#desktopDriveRealtimeStt")?.value).toBe(
        "openai:gpt-realtime-2.1",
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

  it("exposes working live multimodal presets and gates cloud options by configured provider keys", async () => {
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
