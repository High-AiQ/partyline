import { afterEach, expect, it, vi } from "vitest";
import { WireEventSchema } from "../lib/events";
import { onRoomWireEvent } from "./room-wire-events";
import { room } from "./room.svelte.js";
import { pairedDevices } from "./paired-devices.svelte.js";
import { helperApi } from "../lib/helper-api";

afterEach(() => {
  pairedDevices.devices = [];
  vi.restoreAllMocks();
});

it("applies a socket snapshot without fetching screen state", () => {
  const devices = vi.spyOn(helperApi, "devices");
  const event = WireEventSchema.parse({
    type: "screen_snapshot",
    devices: [{ id: "d", name: "Desk", os: "test", online: true, monitors: [] }],
  });
  onRoomWireEvent(room, event, { wasReady: true, claimRejected: false, rejectClaim: vi.fn() });
  expect(pairedDevices.devices[0]?.id).toBe("d");
  expect(devices).not.toHaveBeenCalled();
});
