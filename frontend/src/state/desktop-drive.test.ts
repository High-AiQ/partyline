import { afterEach, describe, expect, it, vi } from "vitest";
import { desktopDrive } from "./desktop-drive.svelte.js";
import { desktopDriveApi } from "../lib/desktop-drive-api";
import { ApiError, clearStoredTokens, storeTokens } from "../lib/http";
import { WireEventSchema } from "../lib/events";
import { onRoomWireEvent, type RoomWireSink } from "./room-wire-events";
import { connectAccountWire } from "./account-wire.svelte.js";
import { session } from "./session.svelte.js";
import { wire } from "./wire.svelte.js";

function dummyRoomSink(): RoomWireSink {
  return {
    conversation: null,
    conversations: [],
    reattachOffer: null,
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
  session.clearSession();
  clearStoredTokens();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("desktopDrive reactive store", () => {
  it("resumes, handles errors, rejects concurrent calls and ignores stale sessions", async () => {
    const active = {
      owner_label: "Human",
      paused_owner_label: "agent",
      device_id: "d",
      conv_id: null,
      attachment_id: null,
      session_id: "s",
      line_name: null,
      status: "idle" as const,
      text: "",
      caption: "",
      messages: [],
    };
    desktopDrive.active = active;
    const resumed = { ...active, owner_label: "agent", paused_owner_label: null };
    const call = vi
      .spyOn(desktopDriveApi, "resume")
      .mockResolvedValueOnce(resumed)
      .mockRejectedValueOnce(new Error("failed"));
    expect(await desktopDrive.resume()).toEqual(resumed);
    expect(desktopDrive.active).toEqual(resumed);
    desktopDrive.active = active;
    expect(await desktopDrive.resume()).toBeNull();
    expect(desktopDrive.error).toBe("failed");
    let resolve!: (value: typeof resumed) => void;
    call.mockReturnValueOnce(
      new Promise((done) => {
        resolve = done;
      }),
    );
    const pending = desktopDrive.resume();
    expect(await desktopDrive.resume()).toBeNull();
    desktopDrive.active = { ...active, session_id: "other" };
    resolve(resumed);
    expect(await pending).toBeNull();
    expect(desktopDrive.active.session_id).toBe("other");
    call.mockReturnValueOnce(
      new Promise((done) => {
        resolve = done;
      }),
    );
    desktopDrive.active = active;
    const late = desktopDrive.resume();
    desktopDrive.applyEvent({ type: "desktop_status", devices: [], active: resumed, pending: [] });
    desktopDrive.applyEvent({ type: "desktop_status", devices: [], active, pending: [] });
    resolve(resumed);
    expect(await late).toBeNull();
    expect(desktopDrive.active).toEqual(active);
    desktopDrive.disconnecting = true;
    expect(await desktopDrive.resume()).toBeNull();
    desktopDrive.disconnecting = false;
    call.mockReturnValueOnce(
      new Promise((done) => {
        resolve = done;
      }),
    );
    const old = desktopDrive.resume();
    desktopDrive.reset();
    resolve(resumed);
    expect(await old).toBeNull();
    expect(desktopDrive.active).toBeNull();
  });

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
      settings: {
        planner_model: "openai:gpt-6-luna",
        planner_base_url: null,
        decision_model: "openai:gpt-6-luna",
        decision_base_url: null,
        realtime_stt_model: "off",
        realtime_stt_base_url: null,
        realtime_stt_streaming: true,
        motor_model: "same",
        motor_base_url: null,
      },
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
      caption: "",
      messages: [],
    });
    vi.spyOn(desktopDriveApi, "utteranceText").mockResolvedValue({
      ok: true,
      status: "done",
      summary: "Done",
      said: [],
      actions: [],
      paused_by_user: false,
      needs_input: false,
      user_clicks: [],
    });
    vi.spyOn(desktopDriveApi, "utteranceAudio").mockResolvedValue({
      ok: false,
      status: "error",
      summary: "Could not transcribe audio",
      said: [],
      actions: [],
      paused_by_user: false,
      needs_input: false,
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
      caption: "",
      messages: [],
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
        caption: "",
        messages: [],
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
        caption: "",
        messages: [],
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
      caption: "",
      messages: [],
    });
    const result = await approving;

    expect(result).toBeNull();
    expect(desktopDrive.active?.session_id).toBe("sess-new");
    expect(desktopDrive.active?.owner_label).toBe("NewHuman");
  });

  it("does not replay WAV utterance after a 401 refresh if WS replaced the session during refresh", async () => {
    const user = { id: 1, email: "a@example.com", handle: "alice" };
    session.acceptTokens({
      access_token: "access-1",
      refresh_token: "refresh-1",
      token_type: "bearer",
      user,
    });
    desktopDrive.active = {
      owner_label: "alice",
      device_id: "dev-a",
      conv_id: "c1",
      attachment_id: null,
      session_id: "sess-a",
      line_name: "ops",
      status: "idle",
      text: "Ready on A",
      caption: "",
      messages: [],
    };

    const fetchMock = vi.fn((path: string) => {
      if (path === "/api/auth/refresh") {
        // WS replaces session A with session B while auth refresh is in flight.
        desktopDrive.applyEvent({
          type: "desktop_status",
          devices: [{ device_id: "dev-b", name: "Desk B", os: "darwin" }],
          active: {
            owner_label: "alice",
            device_id: "dev-b",
            conv_id: "c1",
            attachment_id: null,
            session_id: "sess-b",
            line_name: "ops",
            status: "idle",
            text: "Ready on B",
            caption: "",
            messages: [],
          },
          pending: [],
        });
        return Promise.resolve(
          new Response(
            JSON.stringify({
              access_token: "access-2",
              refresh_token: "refresh-2",
              token_type: "bearer",
              user,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      return Promise.resolve(
        new Response(JSON.stringify({ detail: "expired" }), {
          status: 401,
          headers: { "Content-Type": "application/json" },
        }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const res = await desktopDrive.sendAudio(new Blob(["RIFF"], { type: "audio/wav" }), "sess-a");
    expect(res).toBeNull();
    expect(fetchMock.mock.calls.map(([path]) => path)).toEqual([
      "/api/desktop/utterance?session_id=sess-a",
      "/api/auth/refresh",
    ]);
    expect(desktopDrive.active).toMatchObject({ session_id: "sess-b" });
    expect(desktopDrive.error).toBeNull();
  });

  it("preserves automatic 401 refresh and retries WAV utterance when the session is unchanged", async () => {
    const user = { id: 1, email: "a@example.com", handle: "alice" };
    session.acceptTokens({
      access_token: "access-1",
      refresh_token: "refresh-1",
      token_type: "bearer",
      user,
    });
    desktopDrive.active = {
      owner_label: "alice",
      device_id: "dev-a",
      conv_id: "c1",
      attachment_id: null,
      session_id: "sess-a",
      line_name: "ops",
      status: "idle",
      text: "Ready on A",
      caption: "",
      messages: [],
    };

    let utteranceCalls = 0;
    const fetchMock = vi.fn((path: string) => {
      if (path === "/api/auth/refresh") {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              access_token: "access-2",
              refresh_token: "refresh-2",
              token_type: "bearer",
              user,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      utteranceCalls++;
      if (utteranceCalls === 1) {
        return Promise.resolve(
          new Response(JSON.stringify({ detail: "expired" }), {
            status: 401,
            headers: { "Content-Type": "application/json" },
          }),
        );
      }
      return Promise.resolve(
        new Response(
          JSON.stringify({
            ok: true,
            status: "done",
            summary: "Done",
            said: [],
            actions: [],
            paused_by_user: false,
            user_clicks: [],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const res = await desktopDrive.sendAudio(new Blob(["RIFF"], { type: "audio/wav" }), "sess-a");
    expect(res?.ok).toBe(true);
    expect(fetchMock.mock.calls.map(([path]) => path)).toEqual([
      "/api/desktop/utterance?session_id=sess-a",
      "/api/auth/refresh",
      "/api/desktop/utterance?session_id=sess-a",
    ]);
  });

  it("does not replay disconnect after a 401 refresh if WS replaced the session during refresh", async () => {
    const user = { id: 1, email: "a@example.com", handle: "alice" };
    session.acceptTokens({
      access_token: "access-1",
      refresh_token: "refresh-1",
      token_type: "bearer",
      user,
    });
    desktopDrive.active = {
      owner_label: "alice",
      device_id: "dev-a",
      conv_id: "c1",
      attachment_id: null,
      session_id: "sess-a",
      line_name: "ops",
      status: "idle",
      text: "Ready on A",
      caption: "",
      messages: [],
    };

    const fetchMock = vi.fn((path: string) => {
      if (path === "/api/auth/refresh") {
        desktopDrive.applyEvent({
          type: "desktop_status",
          devices: [{ device_id: "dev-b", name: "Desk B", os: "darwin" }],
          active: {
            owner_label: "alice",
            device_id: "dev-b",
            conv_id: "c1",
            attachment_id: null,
            session_id: "sess-b",
            line_name: "ops",
            status: "idle",
            text: "Ready on B",
            caption: "",
            messages: [],
          },
          pending: [],
        });
        return Promise.resolve(
          new Response(
            JSON.stringify({
              access_token: "access-2",
              refresh_token: "refresh-2",
              token_type: "bearer",
              user,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      return Promise.resolve(
        new Response(JSON.stringify({ detail: "expired" }), {
          status: 401,
          headers: { "Content-Type": "application/json" },
        }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const stopped = await desktopDrive.disconnect();
    expect(stopped).toBe(false);
    expect(fetchMock.mock.calls.map(([path]) => path)).toEqual([
      "/api/desktop/disconnect",
      "/api/auth/refresh",
    ]);
    expect(desktopDrive.active).toMatchObject({ session_id: "sess-b" });
    expect(desktopDrive.error).toBeNull();
  });

  it("drops stale status responses and account-wire events when another tab replaces the stored login", async () => {
    session.acceptTokens({
      access_token: "access-a",
      refresh_token: "refresh-a",
      token_type: "bearer",
      user: { id: 1, email: "a@example.com", handle: "alice" },
    });

    const connect = vi.spyOn(wire, "connect").mockImplementation(() => undefined);
    connectAccountWire({ clientId: "tab" }, vi.fn());
    const onAccountEvent = connect.mock.calls[0]?.[2];
    if (!onAccountEvent) throw new Error("missing account event handler");

    let resolveStatus!: (value: Awaited<ReturnType<typeof desktopDriveApi.status>>) => void;
    vi.spyOn(desktopDriveApi, "status").mockReturnValue(
      new Promise((resolve) => {
        resolveStatus = resolve;
      }),
    );

    const loading = desktopDrive.load();

    // Another tab replaces the stored login directly (signed-in -> signed-in, no sign-out edge).
    storeTokens("access-b", "refresh-b");

    // Stale REST snapshot from login A must not install.
    resolveStatus({
      type: "desktop_status",
      devices: [{ device_id: "dev-a", name: "Alice Mac", os: "darwin" }],
      active: {
        owner_label: "alice",
        device_id: "dev-a",
        conv_id: "c1",
        attachment_id: null,
        session_id: "sess-a",
        line_name: "alice-line",
        status: "idle",
        text: "Alice secret",
        caption: "",
        messages: [],
      },
      pending: [],
      settings: {
        planner_model: "openai:gpt-6-luna",
        planner_base_url: null,
        decision_model: "openai:gpt-6-luna",
        decision_base_url: null,
        realtime_stt_model: "off",
        realtime_stt_base_url: null,
        realtime_stt_streaming: true,
        motor_model: "same",
        motor_base_url: null,
      },
    });
    await loading;
    expect(desktopDrive.devices).toEqual([]);
    expect(desktopDrive.active).toBeNull();

    // Stale WS event from login A's account wire must also be dropped.
    onAccountEvent(
      WireEventSchema.parse({
        type: "desktop_status",
        devices: [{ device_id: "dev-a", name: "Alice Mac", os: "darwin" }],
        active: null,
        pending: [],
      }),
      { wasReady: true, claimRejected: false, rejectClaim: vi.fn() },
    );
    expect(desktopDrive.devices).toEqual([]);

    // Syncing the stored login updates authKey so signed-in -> signed-in transitions reset & reconnect.
    const previousAuthKey = session.authKey;
    session.syncStoredLogin();
    expect(session.authKey).not.toBe(previousAuthKey);
  });

  it("blocks commands for earlier login state before the first POST when shared credentials change", async () => {
    session.acceptTokens({
      access_token: "access-a",
      refresh_token: "refresh-a",
      token_type: "bearer",
      user: { id: 1, email: "a@example.com", handle: "alice" },
    });
    desktopDrive.applyEvent({
      type: "desktop_status",
      devices: [{ device_id: "dev-a", name: "Alice Mac", os: "darwin" }],
      active: {
        owner_label: "alice",
        device_id: "dev-a",
        conv_id: "c1",
        attachment_id: null,
        session_id: "sess-a",
        line_name: "ops",
        status: "idle",
        text: "Connected",
        caption: "",
        messages: [],
      },
      pending: [],
    });

    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    // Another tab replaces shared credentials before any storage event arrives.
    storeTokens("access-b", "refresh-b");

    const audioRes = await desktopDrive.sendAudio(new Blob(["RIFF"], { type: "audio/wav" }), "sess-a");
    const disconnectRes = await desktopDrive.disconnect();
    expect(audioRes).toBeNull();
    expect(disconnectRes).toBe(false);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("retries disconnect after a 401 refresh through HUD updates for the same session", async () => {
    const user = { id: 1, email: "a@example.com", handle: "alice" };
    session.acceptTokens({
      access_token: "access-1",
      refresh_token: "refresh-1",
      token_type: "bearer",
      user,
    });
    desktopDrive.applyEvent({
      type: "desktop_status",
      devices: [{ device_id: "dev-a", name: "Desk A", os: "linux" }],
      active: {
        owner_label: "alice",
        device_id: "dev-a",
        conv_id: "c1",
        attachment_id: null,
        session_id: "sess-a",
        line_name: "ops",
        status: "driving",
        text: "Clicking button",
        caption: "",
        messages: [],
      },
      pending: [],
    });

    let disconnectCalls = 0;
    const fetchMock = vi.fn((path: string) => {
      if (path === "/api/auth/refresh") {
        // Routine HUD status update for the SAME session arrives during refresh.
        desktopDrive.applyEvent({
          type: "desktop_status",
          devices: [{ device_id: "dev-a", name: "Desk A", os: "linux" }],
          active: {
            owner_label: "alice",
            device_id: "dev-a",
            conv_id: "c1",
            attachment_id: null,
            session_id: "sess-a",
            line_name: "ops",
            status: "driving",
            text: "Typing query",
            caption: "",
            messages: [],
          },
          pending: [],
        });
        return Promise.resolve(
          new Response(
            JSON.stringify({
              access_token: "access-2",
              refresh_token: "refresh-2",
              token_type: "bearer",
              user,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      disconnectCalls++;
      if (disconnectCalls === 1) {
        return Promise.resolve(
          new Response(JSON.stringify({ detail: "expired" }), {
            status: 401,
            headers: { "Content-Type": "application/json" },
          }),
        );
      }
      return Promise.resolve(
        new Response(JSON.stringify({ ok: true, status: "disconnected" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const stopped = await desktopDrive.disconnect();
    expect(stopped).toBe(true);
    expect(fetchMock.mock.calls.map(([path]) => path)).toEqual([
      "/api/desktop/disconnect",
      "/api/auth/refresh",
      "/api/desktop/disconnect",
    ]);
    expect(desktopDrive.active).toBeNull();
  });

  it("preserves newer WS disconnect and HUD snapshots when Connect or Approve HTTP replies arrive late", async () => {
    const dev = { device_id: "dev-a", name: "Desk A", os: "linux" };
    const readySession = {
      owner_label: "Human",
      device_id: "dev-a",
      conv_id: "c1",
      attachment_id: null,
      session_id: "sess-1",
      line_name: "ops",
      status: "idle" as const,
      text: "Connected",
      caption: "",
      messages: [],
    };

    // 1. Delayed Connect after WS reported helper disconnected (active: null).
    let resolveConnect1!: (s: typeof readySession) => void;
    vi.spyOn(desktopDriveApi, "connect").mockReturnValueOnce(
      new Promise((resolve) => {
        resolveConnect1 = resolve;
      }),
    );
    const c1 = desktopDrive.connect("dev-a", "c1");
    desktopDrive.applyEvent({ type: "desktop_status", devices: [dev], active: null, pending: [] });
    resolveConnect1(readySession);
    await c1;
    expect(desktopDrive.active).toBeNull();

    // 2. Delayed Connect after WS reported same-session driving/HUD update.
    let resolveConnect2!: (s: typeof readySession) => void;
    vi.spyOn(desktopDriveApi, "connect").mockReturnValueOnce(
      new Promise((resolve) => {
        resolveConnect2 = resolve;
      }),
    );
    const c2 = desktopDrive.connect("dev-a", "c1");
    desktopDrive.applyEvent({
      type: "desktop_status",
      devices: [dev],
      active: { ...readySession, status: "driving", text: "Clicking Submit" },
      pending: [],
    });
    resolveConnect2(readySession);
    await c2;
    expect(desktopDrive.active).toMatchObject({
      session_id: "sess-1",
      status: "driving",
      text: "Clicking Submit",
    });

    // 3. Delayed Approve after WS reported helper disconnected (active: null).
    desktopDrive.applyEvent({
      type: "desktop_approval",
      devices: [dev],
      active: null,
      pending: [
        {
          req_id: "req-1",
          reason: "Run test",
          owner_label: "agent",
          device_id: "dev-a",
          conv_id: "c1",
          attachment_id: "att-1",
        },
      ],
    });
    let resolveApprove1!: (s: typeof readySession) => void;
    vi.spyOn(desktopDriveApi, "approve").mockReturnValueOnce(
      new Promise((resolve) => {
        resolveApprove1 = resolve;
      }),
    );
    const a1 = desktopDrive.approve("req-1");
    desktopDrive.applyEvent({ type: "desktop_status", devices: [dev], active: null, pending: [] });
    resolveApprove1({ ...readySession, session_id: "sess-2", owner_label: "agent" });
    await a1;
    expect(desktopDrive.active).toBeNull();

    // 4. Delayed Approve after WS reported same-session driving/HUD update.
    desktopDrive.applyEvent({
      type: "desktop_approval",
      devices: [dev],
      active: null,
      pending: [
        {
          req_id: "req-2",
          reason: "Run test",
          owner_label: "agent",
          device_id: "dev-a",
          conv_id: "c1",
          attachment_id: "att-1",
        },
      ],
    });
    let resolveApprove2!: (s: typeof readySession) => void;
    vi.spyOn(desktopDriveApi, "approve").mockReturnValueOnce(
      new Promise((resolve) => {
        resolveApprove2 = resolve;
      }),
    );
    const a2 = desktopDrive.approve("req-2");
    desktopDrive.applyEvent({
      type: "desktop_status",
      devices: [dev],
      active: {
        ...readySession,
        session_id: "sess-3",
        owner_label: "agent",
        status: "driving",
        text: "Typing command",
      },
      pending: [],
    });
    resolveApprove2({ ...readySession, session_id: "sess-3", owner_label: "agent" });
    await a2;
    expect(desktopDrive.active).toMatchObject({
      session_id: "sess-3",
      status: "driving",
      text: "Typing command",
    });
  });

  it("syncs needs_input phase and conversation messages via desktop_status and clears stale errors", () => {
    desktopDrive.error = "Previous error";
    desktopDrive.applyEvent(
      WireEventSchema.parse({
        type: "desktop_status",
        devices: [{ device_id: "d1", name: "Workstation", os: "linux" }],
        active: {
          owner_label: "Human",
          device_id: "d1",
          conv_id: "c1",
          attachment_id: null,
          session_id: "sess-conv",
          line_name: "ops",
          status: "needs_input",
          text: "Which account should I open?",
          messages: [
            { role: "user", text: "open my inbox", kind: "message", ts: 1 },
            { role: "assistant", text: "Which account should I open?", kind: "question", ts: 2 },
          ],
        },
        pending: [],
      }) as Parameters<typeof desktopDrive.applyEvent>[0],
    );

    expect(desktopDrive.active?.status).toBe("needs_input");
    expect(desktopDrive.active?.messages).toHaveLength(2);
    expect(desktopDrive.error).toBeNull();
  });

  it("syncs realtime_stt_states across desktop_status events and resets cleanly", () => {
    const model = "openai-compatible:nvidia/nemotron-speech-streaming-en-0.6b";
    desktopDrive.applyEvent(
      WireEventSchema.parse({
        type: "desktop_status",
        devices: [],
        active: null,
        pending: [],
        realtime_stt_states: { [model]: { state: "loading", detail: "Loading speech model…" } },
      }) as Parameters<typeof desktopDrive.applyEvent>[0],
    );
    expect(desktopDrive.realtimeSttStates[model]).toEqual({
      state: "loading",
      detail: "Loading speech model…",
    });

    desktopDrive.applyEvent(
      WireEventSchema.parse({
        type: "desktop_status",
        devices: [],
        active: null,
        pending: [],
        realtime_stt_states: { [model]: { state: "loaded", detail: null } },
      }) as Parameters<typeof desktopDrive.applyEvent>[0],
    );
    expect(desktopDrive.realtimeSttStates[model]).toEqual({ state: "loaded", detail: null });

    desktopDrive.reset();
    expect(desktopDrive.realtimeSttStates).toEqual({});
  });
});
