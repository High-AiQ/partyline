import { mount, tick, unmount } from "svelte";
import { afterEach, expect, it, vi } from "vitest";
import ComputersSection from "../components/settings/sections/ComputersSection.svelte";
import { connectAccountWire } from "./account-wire.svelte.js";
import { clearStoredTokens } from "../lib/http";
import { desktopDrive } from "./desktop-drive.svelte.js";
import { room } from "./room.svelte.js";
import { session } from "./session.svelte.js";
import { voicePresets } from "./voice-presets.svelte.js";
import { pairedDevices } from "./paired-devices.svelte.js";
import { wire } from "./wire.svelte.js";
import { WireEventSchema } from "../lib/events";

afterEach(() => {
  voicePresets.reset();
  pairedDevices.devices = [];
  desktopDrive.reset();
  session.clearSession();
  clearStoredTokens();
  vi.restoreAllMocks();
});

it("populates the home page and computer settings without an open line", async () => {
  room.conversation = null;
  const component = mount(ComputersSection, { target: document.body });
  const connect = vi.spyOn(wire, "connect").mockImplementation(() => undefined);
  connectAccountWire({ clientId: "tab" }, vi.fn());
  expect(connect.mock.calls[0]?.[0]).toBe("~account");
  const onEvent = connect.mock.calls[0]?.[2];
  if (!onEvent) throw new Error("missing account event handler");
  onEvent(
    WireEventSchema.parse({
      type: "screen_snapshot",
      devices: [{ id: "d", name: "Desk", os: "test", online: true, monitors: [] }],
      share: null,
    }),
    { wasReady: true, claimRejected: false, rejectClaim: vi.fn() },
  );
  expect(pairedDevices.devices[0]?.id).toBe("d");
  await tick();
  expect(document.body.textContent).toContain("Desk (online)");
  await unmount(component);
});

it("receives recognizer settings over the account wire without opening a second socket", () => {
  const connect = vi.spyOn(wire, "connect").mockImplementation(() => undefined);
  connectAccountWire({ clientId: "tab" }, vi.fn());
  const onEvent = connect.mock.calls[0]?.[2];
  if (!onEvent) throw new Error("missing account event handler");
  onEvent(
    WireEventSchema.parse({ type: "asr_presets_changed", settings: { default: "pushed", presets: [] } }),
    { wasReady: true, claimRejected: false, rejectClaim: vi.fn() },
  );
  expect(voicePresets.settings?.default).toBe("pushed");
  expect(connect).toHaveBeenCalledOnce();
});
