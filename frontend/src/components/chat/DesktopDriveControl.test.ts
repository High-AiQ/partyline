import { flushSync, mount, tick, unmount } from "svelte";
import { afterEach, describe, expect, it, vi } from "vitest";
import DesktopDriveControl from "./DesktopDriveControl.svelte";
import { desktopDriveApi } from "../../lib/desktop-drive-api";
import { clearStoredTokens, storeTokens } from "../../lib/http";
import * as walkthroughAudio from "../../lib/walkthrough-audio";
import { desktopDrive } from "../../state/desktop-drive.svelte.js";
import { room } from "../../state/room.svelte.js";
import { session } from "../../state/session.svelte.js";

async function settle(): Promise<void> {
  for (let turn = 0; turn < 10; turn++) await tick();
}

afterEach(() => {
  desktopDrive.reset();
  session.clearSession();
  clearStoredTokens();
  room.conversation = null;
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  document.body.replaceChildren();
});

describe("DesktopDriveControl", () => {
  it("renders nothing when no drive-capable computer is online and no session is active", async () => {
    const component = mount(DesktopDriveControl, { target: document.body });
    try {
      await settle();
      expect(document.querySelector("[data-desktop-drive-control]")).toBeNull();
    } finally {
      await unmount(component);
    }
  });

  it("connects in 1 click when a single drive-capable computer is online", async () => {
    room.conversation = {
      id: "conv-1",
      name: "ops",
      topic: "",
      created_at: 1,
      archived_at: null,
      live_count: 0,
    };
    desktopDrive.devices = [{ device_id: "dev-1", name: "Studio", os: "darwin" }];
    const connect = vi.spyOn(desktopDriveApi, "connect").mockResolvedValue({
      owner_label: "Human",
      device_id: "dev-1",
      conv_id: "conv-1",
      attachment_id: null,
      session_id: "sess-1",
      line_name: "ops",
      status: "idle",
      text: "Connected",
    });

    const component = mount(DesktopDriveControl, { target: document.body });
    try {
      await settle();
      const button = document.querySelector<HTMLButtonElement>("[data-desktop-connect]");
      expect(button?.textContent).toContain("Connect");
      button?.click();
      await settle();

      expect(connect).toHaveBeenCalledOnce();
      expect(connect.mock.calls[0]?.[0]).toEqual({ device_id: "dev-1", conv_id: "conv-1" });
      expect(typeof connect.mock.calls[0]?.[1]?.canRetry).toBe("function");
      expect(document.querySelector("[data-desktop-status-pill]")?.textContent).toContain("Ready");
      expect(document.querySelector("[data-desktop-hud-text]")?.textContent).toContain("Connected");
    } finally {
      await unmount(component);
    }
  });

  it("shows a device picker popover when multiple drive-capable computers are online", async () => {
    desktopDrive.devices = [
      { device_id: "dev-1", name: "Laptop", os: "darwin" },
      { device_id: "dev-2", name: "Workstation", os: "linux" },
    ];
    const connect = vi.spyOn(desktopDriveApi, "connect").mockResolvedValue({
      owner_label: "Human",
      device_id: "dev-2",
      conv_id: null,
      attachment_id: null,
      session_id: "sess-2",
      line_name: null,
      status: "idle",
      text: "Connected",
    });

    const component = mount(DesktopDriveControl, { target: document.body });
    try {
      await settle();
      const trigger = document.querySelector<HTMLButtonElement>("[data-desktop-connect-picker]");
      trigger?.click();
      flushSync();

      const menu = document.querySelector("[data-desktop-device-menu]");
      expect(menu?.textContent).toContain("Laptop");
      expect(menu?.textContent).toContain("Workstation");

      document.querySelector<HTMLButtonElement>('[data-desktop-device-option="dev-2"]')?.click();
      await settle();

      expect(connect).toHaveBeenCalledOnce();
      expect(connect.mock.calls[0]?.[0]).toEqual({ device_id: "dev-2", conv_id: null });
      expect(typeof connect.mock.calls[0]?.[1]?.canRetry).toBe("function");
      expect(document.querySelector("[data-desktop-device-menu]")).toBeNull();
    } finally {
      await unmount(component);
    }
  });

  it("shows live status, submits text utterances, collapses the bar, and disconnects agent sessions", async () => {
    desktopDrive.devices = [{ device_id: "dev-1", name: "Workstation", os: "linux" }];
    desktopDrive.active = {
      owner_label: "builder",
      device_id: "dev-1",
      conv_id: "conv-1",
      attachment_id: "att-1",
      session_id: "sess-3",
      line_name: "release",
      status: "driving",
      text: "Clicking Run Tests",
    };

    const utterance = vi.spyOn(desktopDriveApi, "utteranceText").mockResolvedValue({
      ok: true,
      status: "done",
      summary: "Scrolled down",
      said: [],
      actions: [],
      paused_by_user: false,
      user_clicks: [],
    });
    const disconnect = vi
      .spyOn(desktopDriveApi, "disconnect")
      .mockResolvedValue({ ok: true, status: "disconnected" });

    const component = mount(DesktopDriveControl, { target: document.body });
    try {
      await settle();
      expect(document.querySelector("[data-desktop-status-pill]")?.textContent).toContain("Driving");
      expect(document.querySelector("[data-desktop-status-pill]")?.textContent).toContain("builder");
      expect(document.querySelector("[data-desktop-hud-text]")?.textContent).toContain("Clicking Run Tests");

      const input = document.querySelector<HTMLInputElement>("#desktopDriveUtterance");
      const form = document.querySelector<HTMLFormElement>("[data-desktop-utterance-form]");
      if (!input || !form) throw new Error("missing utterance controls");
      input.value = "scroll down";
      input.dispatchEvent(new Event("input", { bubbles: true }));
      flushSync();
      form.requestSubmit();
      await settle();

      expect(utterance).toHaveBeenCalledOnce();
      expect(utterance.mock.calls[0]?.[0]).toBe("scroll down");
      expect(typeof utterance.mock.calls[0]?.[1]?.canRetry).toBe("function");
      expect(input.value).toBe("");

      // Toggle live bar collapsed and re-expanded via the status pill.
      document.querySelector<HTMLButtonElement>("[data-desktop-status-pill]")?.click();
      flushSync();
      expect(document.querySelector("#desktopDriveLiveBar")).toBeNull();

      document.querySelector<HTMLButtonElement>("[data-desktop-status-pill]")?.click();
      flushSync();
      expect(document.querySelector("#desktopDriveLiveBar")).not.toBeNull();

      // 1-click disconnect revokes even an agent-owned session immediately.
      document.querySelector<HTMLButtonElement>("[data-desktop-disconnect]")?.click();
      await settle();
      expect(disconnect).toHaveBeenCalledOnce();
      expect(desktopDrive.active).toBeNull();
    } finally {
      await unmount(component);
    }
  });

  it("drops a voice take if the active session switches while WAV conversion is in flight", async () => {
    const trackStop = vi.fn();
    const fakeStream = { getTracks: () => [{ stop: trackStop, label: "Test Mic" }] };
    let recorderState = "inactive";
    class FakeMediaRecorder {
      static isTypeSupported = () => true;
      state = "inactive";
      mimeType = "audio/webm";
      ondataavailable: ((event: { data: Blob }) => void) | null = null;
      onstop: (() => void) | null = null;
      onerror: (() => void) | null = null;
      start(): void {
        this.state = "recording";
        recorderState = this.state;
      }
      stop(): void {
        if (this.state === "inactive") return;
        this.state = "inactive";
        recorderState = this.state;
        this.ondataavailable?.({ data: new Blob(["webm"], { type: "audio/webm" }) });
        this.onstop?.();
      }
    }

    vi.stubGlobal("MediaRecorder", FakeMediaRecorder);
    Object.defineProperty(navigator, "mediaDevices", {
      value: { getUserMedia: vi.fn().mockResolvedValue(fakeStream) },
      configurable: true,
    });

    let resolveWav!: (blob: Blob) => void;
    let capturedSignal: AbortSignal | undefined;
    vi.spyOn(walkthroughAudio, "walkthroughWav").mockImplementation((_blob, signal) => {
      capturedSignal = signal;
      return new Promise((resolve) => {
        resolveWav = resolve;
      });
    });
    const postAudio = vi.spyOn(desktopDriveApi, "utteranceAudio").mockResolvedValue({
      ok: true,
      status: "done",
      summary: "Done",
      said: [],
      actions: [],
      paused_by_user: false,
      user_clicks: [],
    });

    desktopDrive.devices = [
      { device_id: "dev-1", name: "Desk A", os: "linux" },
      { device_id: "dev-2", name: "Desk B", os: "darwin" },
    ];
    desktopDrive.active = {
      owner_label: "Human",
      device_id: "dev-1",
      conv_id: "conv-1",
      attachment_id: null,
      session_id: "sess-a",
      line_name: "ops",
      status: "idle",
      text: "Connected",
    };

    const component = mount(DesktopDriveControl, { target: document.body });
    try {
      await settle();
      document.querySelector<HTMLButtonElement>("[data-desktop-mic]")?.click();
      await settle();
      expect(recorderState).toBe("recording");

      // Stop mic: WAV conversion starts for sess-a.
      document.querySelector<HTMLButtonElement>("[data-desktop-mic]")?.click();
      await settle();
      expect(capturedSignal?.aborted).toBe(false);

      // Switch to a replacement session on another device before WAV conversion resolves.
      desktopDrive.applyEvent({
        type: "desktop_status",
        devices: desktopDrive.devices,
        active: {
          owner_label: "Human",
          device_id: "dev-2",
          conv_id: "conv-1",
          attachment_id: null,
          session_id: "sess-b",
          line_name: "ops",
          status: "idle",
          text: "Connected to Desk B",
        },
        pending: [],
      });
      await settle();
      expect(capturedSignal?.aborted).toBe(true);

      resolveWav(new Blob(["RIFF"], { type: "audio/wav" }));
      await settle();

      expect(postAudio).not.toHaveBeenCalled();
    } finally {
      await unmount(component);
    }
  });

  it("cancels an active microphone recording when Hide collapses the live bar", async () => {
    const trackStop = vi.fn();
    const fakeStream = { getTracks: () => [{ stop: trackStop, label: "Test Mic" }] };
    let stopCalled = false;
    class FakeMediaRecorder {
      static isTypeSupported = () => true;
      state = "inactive";
      mimeType = "audio/wav";
      ondataavailable: ((event: { data: Blob }) => void) | null = null;
      onstop: (() => void) | null = null;
      onerror: (() => void) | null = null;
      start(): void {
        this.state = "recording";
      }
      stop(): void {
        stopCalled = true;
        this.state = "inactive";
        this.ondataavailable?.({ data: new Blob(["RIFF"], { type: "audio/wav" }) });
        this.onstop?.();
      }
    }

    vi.stubGlobal("MediaRecorder", FakeMediaRecorder);
    Object.defineProperty(navigator, "mediaDevices", {
      value: { getUserMedia: vi.fn().mockResolvedValue(fakeStream) },
      configurable: true,
    });
    const postAudio = vi.spyOn(desktopDriveApi, "utteranceAudio").mockResolvedValue({
      ok: true,
      status: "done",
      summary: "Done",
      said: [],
      actions: [],
      paused_by_user: false,
      user_clicks: [],
    });

    desktopDrive.devices = [{ device_id: "dev-1", name: "Desk", os: "linux" }];
    desktopDrive.active = {
      owner_label: "Human",
      device_id: "dev-1",
      conv_id: "conv-1",
      attachment_id: null,
      session_id: "sess-a",
      line_name: "ops",
      status: "idle",
      text: "Connected",
    };

    const component = mount(DesktopDriveControl, { target: document.body });
    try {
      await settle();
      document.querySelector<HTMLButtonElement>("[data-desktop-mic]")?.click();
      await settle();
      expect(document.querySelector("[data-desktop-mic]")?.textContent).toContain("Stop mic");

      // Hiding the live bar must cancel the recording and never submit the cancelled take.
      document.querySelector<HTMLButtonElement>('button[aria-label="Hide desktop control bar"]')?.click();
      await settle();

      expect(document.querySelector("#desktopDriveLiveBar")).toBeNull();
      expect(stopCalled).toBe(true);
      expect(trackStop).toHaveBeenCalled();
      expect(postAudio).not.toHaveBeenCalled();
    } finally {
      await unmount(component);
    }
  });

  it("does not post a voice take if shared credentials change during WAV conversion before storage fires", async () => {
    session.acceptTokens({
      access_token: "access-a",
      refresh_token: "refresh-a",
      token_type: "bearer",
      user: { id: 1, email: "a@example.com", handle: "alice" },
    });
    const fakeStream = { getTracks: () => [{ stop: vi.fn(), label: "Test Mic" }] };
    class FakeMediaRecorder {
      static isTypeSupported = () => true;
      state = "inactive";
      mimeType = "audio/webm";
      ondataavailable: ((event: { data: Blob }) => void) | null = null;
      onstop: (() => void) | null = null;
      onerror: (() => void) | null = null;
      start(): void {
        this.state = "recording";
      }
      stop(): void {
        if (this.state === "inactive") return;
        this.state = "inactive";
        this.ondataavailable?.({ data: new Blob(["webm"], { type: "audio/webm" }) });
        this.onstop?.();
      }
    }

    vi.stubGlobal("MediaRecorder", FakeMediaRecorder);
    Object.defineProperty(navigator, "mediaDevices", {
      value: { getUserMedia: vi.fn().mockResolvedValue(fakeStream) },
      configurable: true,
    });

    let resolveWav!: (blob: Blob) => void;
    vi.spyOn(walkthroughAudio, "walkthroughWav").mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveWav = resolve;
        }),
    );
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    desktopDrive.applyEvent({
      type: "desktop_status",
      devices: [{ device_id: "dev-a", name: "Alice Mac", os: "darwin" }],
      active: {
        owner_label: "alice",
        device_id: "dev-a",
        conv_id: "conv-1",
        attachment_id: null,
        session_id: "sess-a",
        line_name: "ops",
        status: "idle",
        text: "Connected",
      },
      pending: [],
    });

    const component = mount(DesktopDriveControl, { target: document.body });
    try {
      await settle();
      document.querySelector<HTMLButtonElement>("[data-desktop-mic]")?.click();
      await settle();
      // Stop recording -> WAV conversion begins under login A.
      document.querySelector<HTMLButtonElement>("[data-desktop-mic]")?.click();
      await settle();

      // Another tab replaces shared credentials before any storage event is delivered.
      storeTokens("access-b", "refresh-b");

      resolveWav(new Blob(["RIFF"], { type: "audio/wav" }));
      await settle();

      expect(fetchMock).not.toHaveBeenCalled();
    } finally {
      await unmount(component);
    }
  });
});
