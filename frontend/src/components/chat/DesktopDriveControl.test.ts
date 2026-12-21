import { flushSync, mount, tick, unmount } from "svelte";
import { afterEach, describe, expect, it, vi } from "vitest";
import DesktopDriveControl from "./DesktopDriveControl.svelte";
import { desktopDriveApi } from "../../lib/desktop-drive-api";
import { clearStoredTokens, storeTokens } from "../../lib/http";
import * as listener from "../../lib/voice-listener";
import { fakeAudioContext, fakeMicStream } from "../../lib/mic-fakes";
import { FakeVad } from "../../lib/vad-fakes";
import { MIC_CHANGED } from "../../lib/mic-device";
import { handsFree } from "../../state/hands-free.svelte.js";
import { wire } from "../../state/wire.svelte.js";
import { desktopDrive } from "../../state/desktop-drive.svelte.js";
import { room } from "../../state/room.svelte.js";
import { session } from "../../state/session.svelte.js";

async function settle(): Promise<void> {
  for (let turn = 0; turn < 10; turn++) await tick();
}

afterEach(() => {
  wire.ready = false;
  handsFree.update({ enabled: false, pauseMs: 1400 });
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
});

const micButton = () => document.querySelector<HTMLButtonElement>("[data-desktop-mic]");
const result = {
  ok: true,
  status: "done",
  summary: "Done",
  said: [],
  actions: [],
  paused_by_user: false,
  user_clicks: [],
};

async function listening() {
  session.acceptTokens({
    access_token: "access-a",
    refresh_token: "refresh-a",
    token_type: "bearer",
    user: { id: 1, email: "a@example.com", handle: "speaker" },
  });
  wire.ready = true;
  desktopDrive.active = {
    owner_label: "Human",
    device_id: "dev",
    conv_id: null,
    attachment_id: null,
    session_id: "original",
    line_name: null,
    status: "idle",
    text: "Connected",
  };
  handsFree.update({ pauseMs: 800 });
  const mic = fakeMicStream();
  const vads: FakeVad[] = [];
  vi.spyOn(listener, "browserListenerSources").mockReturnValue({
    getUserMedia: () => Promise.resolve(mic.stream),
    micDeviceId: () => null,
    createContext: fakeAudioContext,
    createVad: (options) => {
      const vad = new FakeVad(options);
      vads.push(vad);
      return Promise.resolve(vad);
    },
  });
  const send = vi.spyOn(desktopDriveApi, "utteranceAudio").mockResolvedValue(result);
  const component = mount(DesktopDriveControl, { target: document.body });
  await settle();
  micButton()?.click();
  await settle();
  const vad = vads[0];
  if (!vad) throw new Error("listener did not start");
  return { component, mic, vad, vads, send };
}

describe("desktop hands-free", () => {
  it("sends speech automatically and serializes overlapping takes across status changes", async () => {
    const { component, vad, send } = await listening();
    try {
      let finish!: () => void;
      send.mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            finish = () => {
              resolve(result);
            };
          }),
      );
      expect(vad.options.redemptionMs).toBe(800);
      expect(micButton()?.textContent).toContain("listening");
      await vad.frames(1, 20);
      expect(micButton()?.textContent).toContain("speech");
      await vad.frames(0, 30);
      expect(send).toHaveBeenCalledOnce();
      expect(send.mock.calls[0]?.[0].type).toBe("audio/wav");
      expect(send.mock.calls[0]?.[1].sessionId).toBe("original");
      expect(micButton()?.textContent).toContain("sending…");
      if (desktopDrive.active) desktopDrive.active = { ...desktopDrive.active, status: "driving" };
      await vad.frames(1, 20);
      await vad.frames(0, 30);
      expect(send).toHaveBeenCalledOnce();
      finish();
      await settle();
      expect(send).toHaveBeenCalledTimes(2);
      expect(vad.destroyed).toBe(false);
      micButton()?.click();
      await settle();
      expect(vad.destroyed).toBe(true);
    } finally {
      await unmount(component);
    }
  });

  it("reopens on microphone change and discards stale callbacks on unmount", async () => {
    const { component, mic, vad, vads, send } = await listening();
    window.dispatchEvent(new Event(MIC_CHANGED));
    await settle();
    expect(vad.destroyed).toBe(true);
    expect(mic.stop).toHaveBeenCalledOnce();
    expect(vads[1]?.listening).toBe(true);
    await unmount(component);
    expect(vads[1]?.destroyed).toBe(true);
    for (const stale of vads) void stale.options.onSpeechEnd?.(new Float32Array(16000));
    expect(send).not.toHaveBeenCalled();
  });

  it.each(["hide", "hidden", "session", "disconnect", "wire", "logout"])(
    "aborts requests and drops queued speech on %s",
    async (reason) => {
      const { component, vad, send, mic } = await listening();
      try {
        let finish!: () => void;
        send.mockImplementationOnce(
          () =>
            new Promise((resolve) => {
              finish = () => {
                resolve(result);
              };
            }),
        );
        for (let i = 0; i < 2; i++) void vad.options.onSpeechEnd?.(new Float32Array(16000));
        const options = send.mock.calls[0]?.[1];
        expect(options?.canRetry?.()).toBe(true);
        if (reason === "hide")
          document.querySelector<HTMLButtonElement>('[aria-label="Hide desktop control bar"]')?.click();
        if (reason === "hidden") {
          vi.spyOn(document, "hidden", "get").mockReturnValue(true);
          document.dispatchEvent(new Event("visibilitychange"));
        }
        if (reason === "session" && desktopDrive.active) desktopDrive.active.session_id = "replacement";
        if (reason === "disconnect") desktopDrive.active = null;
        if (reason === "wire") wire.ready = false;
        if (reason === "logout") session.clearSession();
        await settle();
        expect(mic.stop).toHaveBeenCalledOnce();
        expect(options?.signal?.aborted).toBe(true);
        expect(options?.canRetry?.()).toBe(false);
        finish();
        await settle();
        expect(send).toHaveBeenCalledOnce();
        expect(desktopDrive.lastResult).toBeNull();
      } finally {
        await unmount(component);
      }
    },
  );

  it("checks stored credentials even before a storage event arrives", async () => {
    const { component, vad, send } = await listening();
    try {
      storeTokens("access-b", "refresh-b");
      void vad.options.onSpeechEnd?.(new Float32Array(16000));
      expect(send).not.toHaveBeenCalled();
    } finally {
      await unmount(component);
    }
  });
});
