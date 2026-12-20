import { afterEach, expect, it, vi } from "vitest";
import { WireEventSchema } from "../lib/events";
import { onRoomWireEvent } from "./room-wire-events";
import { room } from "./room.svelte.js";
import { pairedDevices } from "./paired-devices.svelte.js";
import { helperApi } from "../lib/helper-api";

afterEach(() => {
  pairedDevices.devices = [];
  room.screenShare = null;
  vi.restoreAllMocks();
});

it("applies a socket snapshot without fetching screen state", () => {
  const devices = vi.spyOn(helperApi, "devices");
  const current = vi.spyOn(helperApi, "current");
  const event = WireEventSchema.parse({
    type: "screen_snapshot",
    devices: [{ id: "d", name: "Desk", os: "test", online: true, monitors: [] }],
    share: {
      share_id: "s",
      handle: "alice",
      device_name: "Desk",
      status: "active",
      region: { x: 0, y: 0, width: 1, height: 1 },
    },
  });
  onRoomWireEvent(room, event, { wasReady: true, claimRejected: false, rejectClaim: vi.fn() });
  expect(pairedDevices.devices[0]?.id).toBe("d");
  expect(room.screenShare?.share_id).toBe("s");
  expect(devices).not.toHaveBeenCalled();
  expect(current).not.toHaveBeenCalled();
});
