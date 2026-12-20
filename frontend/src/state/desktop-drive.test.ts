import { afterEach, describe, expect, it, vi } from "vitest";
import { desktopDrive } from "./desktop-drive.svelte.js";
import { desktopDriveApi } from "../lib/desktop-drive-api";
import { ApiError } from "../lib/http";
import { WireEventSchema } from "../lib/events";
import { onRoomWireEvent, type RoomWireSink } from "./room-wire-events";
import { connectAccountWire } from "./account-wire.svelte.js";
import { wire } from "./wire.svelte.js";

function dummyRoomSink(): RoomWireSink {
  return {
    conversation: null,
    conversations: [],
    reattachOffer: null,
    screenShare: null,
    attachments: [],
    attention: { add: vi.fn(), delete: vi.fn() },
    archiveOpen: false,
    absorb: vi.fn(),
    upsertAttachment: vi.fn(),
    removeAttachment: vi.fn(),
    setCaptain: vi.fn(),
    setLineLive: vi.fn(),
    leave: vi.fn(),
    loadConversations: vi.fn().mockResolvedValue(undefined),
    refreshArchiveIfOpen: vi.fn(),
    history: { updateReactions: vi.fn() },
    pins: { replace: vi.fn() },
    showNotice: vi.fn(),
  };
}

afterEach(() => {
  desktopDrive.reset();
  vi.restoreAllMocks();
});

describe("desktopDrive reactive store", () => {
  it("loads initial snapshot and lets fresher WebSocket events win over stale loads", async () => {
    let resolveLoad!: (value: Awaited<ReturnType<typeof desktopDriveApi.status>>) => void;
    vi.spyOn(desktopDriveApi, "status").mockReturnValue(
      new Promise((resolve) => {
        resolveLoad = resolve;
      }),
    );

    const loading = desktopDrive.load();
    desktopDrive.applyEvent(
      WireEventSchema.parse({
        type: "desktop_status",
        devices: [{ device_id: "d2", name: "Fresh Mac", os: "darwin" }],
        active: null,
        pending: [],
      }) as Parameters<typeof desktopDrive.applyEvent>[0],
    );

    resolveLoad({
      type: "desktop_status",
      devices: [{ device_id: "d1", name: "Stale Box", os: "linux" }],
      active: null,
      pending: [],
      settings: { planner_model: "openai:gpt-5.4-mini", planner_base_url: null, stt_model: "local:small" },
    });
    await loading;

    expect(desktopDrive.devices.map((device) => device.name)).toEqual(["Fresh Mac"]);
  });

  it("receives desktop_status and desktop_approval events on both room and account wires", () => {
    const statusEvent = WireEventSchema.parse({
      type: "desktop_status",
      devices: [{ device_id: "d1", name: "Workstation", os: "linux" }],
      active: {
        owner_label: "Human",
        device_id: "d1",
        conv_id: "c1",
        attachment_id: null,
        session_id: "sess-1",
        line_name: "ops",
        status: "thinking",
        text: "Thinking",
      },
      pending: [],
    });
    onRoomWireEvent(dummyRoomSink(), statusEvent, {
      wasReady: true,
      claimRejected: false,
      rejectClaim: vi.fn(),
    });
    expect(desktopDrive.active?.status).toBe("thinking");
    expect(desktopDrive.devices[0]?.name).toBe("Workstation");

    const connect = vi.spyOn(wire, "connect").mockImplementation(() => undefined);
    connectAccountWire({ clientId: "tab" }, vi.fn());
    const onAccountEvent = connect.mock.calls[0]?.[2];
    if (!onAccountEvent) throw new Error("missing account event handler");

    onAccountEvent(
      WireEventSchema.parse({
        type: "desktop_approval",
        devices: [{ device_id: "d1", name: "Workstation", os: "linux" }],
        active: null,
        pending: [
          {
            req_id: "req-9",
            reason: "Inspect build UI",
            owner_label: "builder",
            device_id: "d1",
            conv_id: "c1",
            attachment_id: "att-1",
          },
        ],
      }),
      { wasReady: true, claimRejected: false, rejectClaim: vi.fn() },
    );

    expect(desktopDrive.active).toBeNull();
    expect(desktopDrive.pending[0]?.req_id).toBe("req-9");
  });

  it("records inline approval errors on 409 conflict and prunes them when requests clear", async () => {
    desktopDrive.pending = [
      {
        req_id: "req-1",
        reason: "Click deploy",
        owner_label: "agent",
        device_id: "d1",
        conv_id: "c1",
        attachment_id: "att-1",
      },
    ];
    vi.spyOn(desktopDriveApi, "approve").mockRejectedValue(new ApiError("Desktop controlled by Human", 409));

    const approved = await desktopDrive.approve("req-1");
    expect(approved).toBeNull();
    expect(desktopDrive.approvalErrors["req-1"]).toBe("Desktop controlled by Human");
    expect(desktopDrive.pending).toHaveLength(1);

    desktopDrive.applyEvent({
      type: "desktop_approval",
      devices: [],
      active: null,
      pending: [],
    });
    expect(desktopDrive.approvalErrors).toEqual({});
  });

  it("handles connect, sendText, sendAudio, and disconnect cleanly", async () => {
    vi.spyOn(desktopDriveApi, "connect").mockResolvedValue({
      owner_label: "Human",
      device_id: "d1",
      conv_id: "c1",
      attachment_id: null,
      session_id: "s1",
      line_name: "dev",
      status: "idle",
      text: "Connected",
    });
    vi.spyOn(desktopDriveApi, "utteranceText").mockResolvedValue({
      ok: true,
      status: "done",
      summary: "Done",
      said: [],
      actions: [],
      paused_by_user: false,
      user_clicks: [],
    });
    vi.spyOn(desktopDriveApi, "utteranceAudio").mockResolvedValue({
      ok: false,
      status: "error",
      summary: "Could not transcribe audio",
      said: [],
      actions: [],
      paused_by_user: false,
      user_clicks: [],
    });
    vi.spyOn(desktopDriveApi, "disconnect").mockResolvedValue({ ok: true, status: "disconnected" });

    await desktopDrive.connect("d1", "c1");
    expect(desktopDrive.active?.session_id).toBe("s1");

    const textResult = await desktopDrive.sendText("  click OK  ");
    expect(textResult?.ok).toBe(true);
    expect(desktopDrive.error).toBeNull();

    const audioResult = await desktopDrive.sendAudio(new Blob(["wav"], { type: "audio/wav" }));
    expect(audioResult?.ok).toBe(false);
    expect(desktopDrive.error).toBe("Could not transcribe audio");

    const stopped = await desktopDrive.disconnect();
    expect(stopped).toBe(true);
    expect(desktopDrive.active).toBeNull();
  });

  it("does not let a delayed disconnect erase a newer WebSocket session", async () => {
    desktopDrive.active = {
      owner_label: "Human",
      device_id: "d1",
      conv_id: "c1",
      attachment_id: null,
      session_id: "sess-1",
      line_name: "ops",
      status: "idle",
      text: "Connected",
    };

    let resolveDisconnect!: (value: { ok: true; status: "disconnected" }) => void;
    vi.spyOn(desktopDriveApi, "disconnect").mockReturnValue(
      new Promise((resolve) => {
        resolveDisconnect = resolve;
      }),
    );

    const disconnecting = desktopDrive.disconnect();
    desktopDrive.applyEvent({
      type: "desktop_status",
      devices: [{ device_id: "d2", name: "Studio", os: "darwin" }],
      active: {
        owner_label: "Human",
        device_id: "d2",
        conv_id: "c1",
        attachment_id: null,
        session_id: "sess-2",
        line_name: "ops",
        status: "idle",
        text: "Connected to Studio",
      },
      pending: [],
    });

    resolveDisconnect({ ok: true, status: "disconnected" });
    await disconnecting;

    expect(desktopDrive.active).toMatchObject({ session_id: "sess-2", device_id: "d2" });
  });

  it("ignores a pre-reset approval completion after logout and next login", async () => {
    desktopDrive.pending = [
      {
        req_id: "req-old",
        reason: "Old account task",
        owner_label: "old-agent",
        device_id: "d-old",
        conv_id: "c-old",
        attachment_id: "att-old",
      },
    ];

    let resolveApprove!: (value: Awaited<ReturnType<typeof desktopDriveApi.approve>>) => void;
    vi.spyOn(desktopDriveApi, "approve").mockReturnValue(
      new Promise((resolve) => {
        resolveApprove = resolve;
      }),
    );

    const approving = desktopDrive.approve("req-old");
    desktopDrive.reset();
    desktopDrive.applyEvent({
      type: "desktop_status",
      devices: [{ device_id: "d-new", name: "New Desk", os: "linux" }],
      active: {
        owner_label: "NewHuman",
        device_id: "d-new",
        conv_id: "c-new",
        attachment_id: null,
        session_id: "sess-new",
        line_name: "new-line",
        status: "idle",
        text: "Ready on New Desk",
      },
      pending: [],
    });

    resolveApprove({
      owner_label: "old-agent",
      device_id: "d-old",
      conv_id: "c-old",
      attachment_id: "att-old",
      session_id: "sess-old",
      line_name: "old-line",
      status: "idle",
      text: "Old secret text",
    });
    const result = await approving;

    expect(result).toBeNull();
    expect(desktopDrive.active?.session_id).toBe("sess-new");
    expect(desktopDrive.active?.owner_label).toBe("NewHuman");
  });
});
