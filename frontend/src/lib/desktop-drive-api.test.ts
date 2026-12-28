import { afterEach, describe, expect, it, vi } from "vitest";
import { desktopDriveApi } from "./desktop-drive-api";
import {
  DesktopApprovalEventSchema,
  DesktopDriveSettingsListingSchema,
  DesktopStatusEventSchema,
  DesktopStatusResponseSchema,
  DesktopUtteranceResultSchema,
} from "./desktop-drive-contracts";
import {
  buildDecisionGroups,
  buildMotorGroups,
  buildPlannerGroups,
  buildRealtimeSttGroups,
  defaultRealtimeUrlFor,
  formatDecisionLabel,
  formatMotorLabel,
  formatPlannerLabel,
  formatStatusLabel,
  sortPendingApprovals,
  statusDotClass,
  validateDriveSettings,
} from "./desktop-drive-helpers";
import { DESKTOP_DRIVE_PROVIDERS } from "./desktop-drive-presets";
import { WireEventSchema } from "./events";

function jsonResponse(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("desktop-drive contracts", () => {
  it("validates GET /api/desktop/status and WebSocket desktop events", () => {
    const status = DesktopStatusResponseSchema.parse({
      type: "desktop_status",
      devices: [{ device_id: "dev-1", name: "Studio Mac", os: "darwin" }],
      active: {
        owner_label: "worker",
        device_id: "dev-1",
        conv_id: "conv-1",
        attachment_id: "att-1",
        session_id: "sess-1",
        line_name: "release",
        status: "driving",
        text: "Clicking Build",
      },
      pending: [
        {
          req_id: "req-1",
          reason: "Run desktop smoke check",
          owner_label: "tester",
          device_id: "dev-1",
          conv_id: "conv-2",
          attachment_id: "att-2",
        },
      ],
      settings: {
        planner_model: "openai:gpt-6-luna",
        planner_base_url: null,
        decision_model: "openai:gpt-6-luna",
        decision_base_url: null,
      },
    });
    expect(status.active?.paused_owner_label).toBeNull();
    expect(status.active?.status).toBe("driving");
    expect(status.active?.messages).toEqual([]);
    expect(status.settings.decision_model).toBe("openai:gpt-6-luna");
    expect(status.pending[0]?.req_id).toBe("req-1");

    const needsInputEvent = DesktopStatusEventSchema.parse({
      type: "desktop_status",
      devices: status.devices,
      active: {
        owner_label: "Human",
        paused_owner_label: "worker",
        device_id: "dev-1",
        conv_id: "conv-1",
        attachment_id: null,
        session_id: "sess-1",
        line_name: "release",
        status: "needs_input",
        text: "Which tab?",
        messages: [
          { role: "user", text: "close the tab", kind: "message", ts: 10 },
          { role: "assistant", text: "Which tab?", kind: "question", ts: 11 },
        ],
      },
      pending: [],
    });
    expect(needsInputEvent.active?.paused_owner_label).toBe("worker");
    expect(needsInputEvent.active?.status).toBe("needs_input");
    expect(needsInputEvent.active?.messages).toHaveLength(2);

    const wsStatus = WireEventSchema.parse({
      type: "desktop_status",
      devices: status.devices,
      active: null,
      pending: [],
    });
    expect(DesktopStatusEventSchema.parse(wsStatus).type).toBe("desktop_status");

    const wsApproval = WireEventSchema.parse({
      type: "desktop_approval",
      devices: status.devices,
      active: null,
      pending: status.pending,
    });
    expect(DesktopApprovalEventSchema.parse(wsApproval).pending).toHaveLength(1);
  });

  it("validates settings listing and utterance result payloads", () => {
    const listing = DesktopDriveSettingsListingSchema.parse({
      planner_model: "anthropic:claude-haiku-5-5",
      planner_base_url: null,
      decision_model: "gemini:gemini-decision-2",
      decision_base_url: null,
      providers: ["anthropic", "openai", "gemini"],
      available_planners: [
        "openai:gpt-6-luna",
        "anthropic:claude-haiku-5-5",
        "gemini:gemini-helium",
        "openai-compatible:local",
      ],
      decision_options: [
        { model: "openai:gpt-6-luna", available: true },
        { model: "gemini:gemini-decision-2", available: true },
        { model: "gemini:gemini-decision-1", available: true },
        { model: "openai-compatible:local", available: true },
        { model: "local", available: true },
      ],
      voice_preset: {
        name: "openai",
        kind: "openai-compatible",
        model: "gpt-transcribe",
        available: true,
        reason: null,
      },
    });
    expect(listing.voice_preset.model).toBe("gpt-transcribe");
    expect(listing.decision_options).toHaveLength(5);

    const result = DesktopUtteranceResultSchema.parse({
      ok: true,
      status: "done",
      summary: "Clicked Submit",
      said: ["Clicking Submit now"],
      actions: [{ verb: "click", args: { x: 100, y: 200, button: "left" } }],
      paused_by_user: false,
      user_clicks: [],
    });
    expect(result.actions).toHaveLength(1);
    expect(result.needs_input).toBe(false);

    const askResult = DesktopUtteranceResultSchema.parse({
      ok: true,
      status: "needs_input",
      summary: "Which workspace?",
      needs_input: true,
    });
    expect(askResult.needs_input).toBe(true);
  });
});

describe("desktopDriveApi serialization", () => {
  it("calls status, connect, disconnect, approve, and decline endpoints with exact paths", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        jsonResponse({
          type: "desktop_status",
          devices: [{ device_id: "d1", name: "Desk", os: "linux" }],
          active: null,
          pending: [],
          settings: {
            planner_model: "openai:gpt-6-luna",
            planner_base_url: null,
            decision_model: "openai:gpt-6-luna",
            decision_base_url: null,
          },
        }),
      )
      .mockResolvedValueOnce(
        jsonResponse({
          owner_label: "Human",
          device_id: "d1",
          conv_id: "line-1",
          attachment_id: null,
          session_id: "s1",
          line_name: "main",
          status: "idle",
          text: "Connected",
        }),
      )
      .mockResolvedValueOnce(jsonResponse({ ok: true, status: "disconnected" }))
      .mockResolvedValueOnce(
        jsonResponse({
          owner_label: "worker",
          device_id: "d1",
          conv_id: "line-1",
          attachment_id: "att-1",
          session_id: "s2",
          line_name: "main",
          status: "idle",
          text: "Connected",
        }),
      )
      .mockResolvedValueOnce(jsonResponse({ status: "declined" }));
    vi.stubGlobal("fetch", fetchMock);

    const status = await desktopDriveApi.status();
    expect(status.devices[0]?.device_id).toBe("d1");
    expect(fetchMock.mock.calls[0]?.[0]).toBe("/api/desktop/status");

    const session = await desktopDriveApi.connect({ device_id: "d1", conv_id: "line-1" });
    expect(session.session_id).toBe("s1");
    expect(fetchMock.mock.calls[1]?.[0]).toBe("/api/desktop/connect");
    expect(fetchMock.mock.calls[1]?.[1]?.method).toBe("POST");
    expect(fetchMock.mock.calls[1]?.[1]?.body).toBe(JSON.stringify({ device_id: "d1", conv_id: "line-1" }));

    const disconnected = await desktopDriveApi.disconnect();
    expect(disconnected.status).toBe("disconnected");
    expect(fetchMock.mock.calls[2]?.[0]).toBe("/api/desktop/disconnect");

    const approved = await desktopDriveApi.approve("req/1");
    expect(approved.session_id).toBe("s2");
    expect(fetchMock.mock.calls[3]?.[0]).toBe("/api/desktop/requests/req%2F1/approve");
    expect(fetchMock.mock.calls[3]?.[1]?.method).toBe("POST");

    const declined = await desktopDriveApi.decline("req-2");
    expect(declined.status).toBe("declined");
    expect(fetchMock.mock.calls[4]?.[0]).toBe("/api/desktop/requests/req-2");
    expect(fetchMock.mock.calls[4]?.[1]?.method).toBe("DELETE");
  });

  it("posts resume without a body", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      jsonResponse({
        owner_label: "agent",
        device_id: "d1",
        session_id: "s1",
        status: "idle",
        text: "Ready",
      }),
    );
    vi.stubGlobal("fetch", fetchMock);
    expect((await desktopDriveApi.resume()).paused_owner_label).toBeNull();
    expect(fetchMock.mock.calls[0]?.[0]).toBe("/api/desktop/resume");
    expect(fetchMock.mock.calls[0]?.[1]?.method).toBe("POST");
    expect(fetchMock.mock.calls[0]?.[1]?.body).toBeUndefined();
  });

  it("posts JSON text or raw audio to /api/desktop/utterance", async () => {
    const okResult = {
      ok: true,
      status: "done",
      summary: "Done",
      said: [],
      actions: [],
      paused_by_user: false,
      user_clicks: [],
    };
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse(okResult))
      .mockResolvedValueOnce(jsonResponse(okResult));
    vi.stubGlobal("fetch", fetchMock);

    const sessionId = "original/one";
    await desktopDriveApi.utteranceText("scroll down", { sessionId });
    expect(fetchMock.mock.calls[0]?.[0]).toBe("/api/desktop/utterance?session_id=original%2Fone");
    expect(fetchMock.mock.calls[0]?.[1]?.body).toBe(JSON.stringify({ text: "scroll down" }));

    const raw = new Blob([new Uint8Array([82, 73, 70, 70])]);
    await desktopDriveApi.utteranceAudio(raw, { sessionId });
    const body = fetchMock.mock.calls[1]?.[1]?.body;
    expect(body).toBeInstanceOf(Blob);
    expect((body as Blob).type).toBe("audio/wav");
    fetchMock.mockResolvedValueOnce(jsonResponse(okResult));
    const audio = new Blob(["speech"], { type: "audio/webm;codecs=opus" });
    const { signal } = new AbortController();
    await desktopDriveApi.utteranceAudio(audio, { sessionId, signal, handsFree: true });
    expect(fetchMock.mock.calls[2]?.[0]).toBe(
      "/api/desktop/utterance?session_id=original%2Fone&hands_free=true",
    );
    expect(fetchMock.mock.calls[2]?.[1]?.body).toBe(audio);
    expect(fetchMock.mock.calls[2]?.[1]?.signal).toBe(signal);
  });

  it("serializes only the DriveSettings fields on PUT /api/settings/desktop-drive", async () => {
    const listing = {
      planner_model: "openai-compatible:vision",
      planner_base_url: "https://planner.example.com/v1",
      decision_model: "openai-compatible:fast-judge",
      decision_base_url: "https://decisions.example.com/v1",
      realtime_stt_model: "openai-compatible:nvidia/nemotron-speech-streaming-en-0.6b",
      realtime_stt_base_url: "http://127.0.0.1:8124",
      realtime_stt_streaming: false,
      motor_model: "openai-compatible:my-vlm",
      motor_base_url: "http://127.0.0.1:9000",
      motor_options: [{ model: "same", available: true }],
      providers: ["openai", "gemini"],
      available_planners: ["openai:gpt-6-luna", "openai-compatible:local"],
      decision_options: [
        { model: "openai:gpt-6-luna", available: true },
        { model: "openai-compatible:local", available: true },
        { model: "local", available: true },
      ],
      realtime_stt_providers: ["openai"],
      realtime_stt_options: [
        { model: "off", available: true },
        { model: "openai:gpt-4o-transcribe", available: true },
        { model: "openai-compatible:nvidia/nemotron-speech-streaming-en-0.6b", available: true },
      ],
      voice_preset: {
        name: "openai",
        kind: "openai-compatible",
        model: "gpt-transcribe",
        available: true,
        reason: null,
      },
    };
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(jsonResponse(listing));
    vi.stubGlobal("fetch", fetchMock);

    // Passing a full listing object must strip extra keys because the server enforces extra="forbid".
    await desktopDriveApi.saveSettings(listing);
    expect(fetchMock.mock.calls[0]?.[0]).toBe("/api/settings/desktop-drive");
    expect(fetchMock.mock.calls[0]?.[1]?.method).toBe("PUT");
    const rawBody = fetchMock.mock.calls[0]?.[1]?.body;
    expect(typeof rawBody).toBe("string");
    expect(JSON.parse(rawBody as string)).toEqual({
      planner_model: "openai-compatible:vision",
      planner_base_url: "https://planner.example.com/v1",
      decision_model: "openai-compatible:fast-judge",
      decision_base_url: "https://decisions.example.com/v1",
      realtime_stt_model: "openai-compatible:nvidia/nemotron-speech-streaming-en-0.6b",
      realtime_stt_base_url: "http://127.0.0.1:8124",
      realtime_stt_streaming: false,
      motor_model: "openai-compatible:my-vlm",
      motor_base_url: "http://127.0.0.1:9000",
    });
  });
});

describe("desktop-drive helpers", () => {
  it("groups planner, decision, motor, and realtime STT presets with configuration and availability", () => {
    const listing = {
      planner_model: "gemini:gemini-helium",
      planner_base_url: null,
      decision_model: "gemini:gemini-decision-2",
      decision_base_url: null,
      realtime_stt_model: "off",
      realtime_stt_base_url: null,
      realtime_stt_streaming: true,
      motor_model: "same",
      motor_base_url: null,
      motor_options: [
        { model: "same", available: true },
        { model: "openai:gpt-6-luna", available: false },
        { model: "gemini:gemini-4-hydrogen", available: true },
        { model: "openai-compatible:local", available: true },
      ],
      providers: ["gemini"],
      available_planners: [
        "gemini:gemini-helium",
        "openai-compatible:Qwen/Qwen3-VL-8B-Instruct-FP8",
        "openai-compatible:local",
      ],
      decision_options: [
        { model: "openai:gpt-6-luna", available: false },
        { model: "gemini:gemini-decision-2", available: true },
        { model: "openai-compatible:local", available: true },
        { model: "local", available: true },
      ],
      realtime_stt_providers: ["gemini"],
      realtime_stt_options: [
        { model: "off", available: true },
        { model: "openai:gpt-4o-transcribe", available: false },
        { model: "gemini:gemini-4-live", available: true },
        { model: "openai-compatible:nvidia/nemotron-speech-streaming-en-0.6b", available: true },
      ],
      voice_preset: {
        name: "faster-whisper",
        kind: "faster-whisper",
        model: "small",
        available: true,
        reason: null,
      },
    };
    const plannerGroups = buildPlannerGroups(listing);
    expect(plannerGroups[0]?.provider).toBe("gemini");
    const compatPlanner = plannerGroups.find((g) => g.provider === "openai-compatible");
    expect(compatPlanner?.models).toContain("openai-compatible:Qwen/Qwen3-VL-8B-Instruct-FP8");
    expect(compatPlanner?.models).not.toContain("openai-compatible:Qwen/Qwen3-VL-4B-Instruct");
    expect(compatPlanner?.models).toContain("openai-compatible:local");

    const decisionGroups = buildDecisionGroups(listing);
    expect(decisionGroups.find((g) => g.provider === "gemini")?.configured).toBe(true);
    expect(decisionGroups.find((g) => g.provider === "openai")?.configured).toBe(false);

    const motorGroups = buildMotorGroups(listing);
    expect(motorGroups.cloud.find((o) => o.model === "gemini:gemini-4-hydrogen")?.available).toBe(true);
    expect(motorGroups.cloud.find((o) => o.model === "openai:gpt-6-luna")?.available).toBe(false);
    expect(motorGroups.compatible.map((o) => o.model)).toContain("openai-compatible:local");

    const groups = buildRealtimeSttGroups(listing);
    expect(groups.map((g) => g.provider)).toEqual(["off", "openai", "gemini", "openai-compatible"]);
    expect(groups.find((g) => g.provider === "openai")?.configured).toBe(false);
    expect(groups.find((g) => g.provider === "gemini")?.configured).toBe(true);
    expect(groups.find((g) => g.provider === "openai-compatible")?.configured).toBe(true);
  });

  it("validates planner, decision, motor, and realtime STT model formats and base URL constraints", () => {
    const validBase = {
      planner_model: "openai:gpt-6-luna",
      planner_base_url: null,
      decision_model: "local",
      decision_base_url: null,
      realtime_stt_model: "off",
      realtime_stt_base_url: null,
      realtime_stt_streaming: true,
      motor_model: "same",
      motor_base_url: null,
    };

    // Built-in local Qwen3-VL-8B preset allows omitted base URL and defaults to :8125; 4B is not built-in.
    expect(defaultRealtimeUrlFor("openai-compatible:Qwen/Qwen3-VL-8B-Instruct-FP8")).toBe(
      "http://127.0.0.1:8125",
    );
    expect(defaultRealtimeUrlFor("openai-compatible:Qwen/Qwen3-VL-4B-Instruct")).toBeNull();
    expect(
      validateDriveSettings({
        ...validBase,
        planner_model: "openai-compatible:Qwen/Qwen3-VL-8B-Instruct-FP8",
        planner_base_url: null,
      }),
    ).toEqual({});
    expect(
      validateDriveSettings({
        ...validBase,
        planner_model: "openai-compatible:Qwen/Qwen3-VL-4B-Instruct",
        planner_base_url: null,
      }).planner_base_url,
    ).toBeTruthy();

    // Arbitrary or generic openai-compatible planners require a base URL.
    expect(
      validateDriveSettings({
        ...validBase,
        planner_model: "openai-compatible:custom",
        planner_base_url: null,
      }).planner_base_url,
    ).toBeTruthy();
    expect(
      validateDriveSettings({
        ...validBase,
        planner_model: "openai-compatible:local",
        planner_base_url: null,
      }).planner_base_url,
    ).toBeTruthy();
    expect(
      validateDriveSettings({
        ...validBase,
        planner_model: "bogus:model",
      }).planner_model,
    ).toBeTruthy();

    expect(
      validateDriveSettings({
        ...validBase,
        decision_model: "openai-compatible:local",
        decision_base_url: null,
      }).decision_base_url,
    ).toBeTruthy();
    expect(
      validateDriveSettings({
        ...validBase,
        decision_model: "openai-compatible:local",
        decision_base_url: "https://user:pass@decisions.example.com/v1",
      }).decision_base_url,
    ).toBeTruthy();

    expect(
      validateDriveSettings({
        ...validBase,
        realtime_stt_model: "openai-compatible:custom-asr",
        realtime_stt_base_url: null,
      }).realtime_stt_base_url,
    ).toBeTruthy();
    expect(
      validateDriveSettings({
        ...validBase,
        realtime_stt_model: "openai-compatible:nvidia/nemotron-speech-streaming-en-0.6b",
        realtime_stt_base_url: "ws://user:pass@127.0.0.1:8124",
      }).realtime_stt_base_url,
    ).toBeTruthy();
    expect(
      validateDriveSettings({
        ...validBase,
        realtime_stt_model: "bogus:model",
      }).realtime_stt_model,
    ).toBeTruthy();

    expect(
      validateDriveSettings({
        ...validBase,
        motor_model: "openai-compatible:custom",
        motor_base_url: null,
      }).motor_base_url,
    ).toBeTruthy();
    expect(
      validateDriveSettings({
        ...validBase,
        motor_model: "openai-compatible:custom",
        motor_base_url: "ws://127.0.0.1:9000",
      }).motor_base_url,
    ).toBeTruthy();
    expect(
      validateDriveSettings({
        ...validBase,
        motor_model: "bogus:model",
      }).motor_model,
    ).toBeTruthy();

    expect(
      validateDriveSettings({
        planner_model: "openai-compatible:local",
        planner_base_url: "https://planner.example.com/v1",
        decision_model: "anthropic:claude-haiku-5-5",
        decision_base_url: null,
        realtime_stt_model: "openai-compatible:nvidia/nemotron-speech-streaming-en-0.6b",
        realtime_stt_base_url: "ws://127.0.0.1:8124",
        realtime_stt_streaming: true,
        motor_model: "openai-compatible:my-vlm",
        motor_base_url: "http://127.0.0.1:9000",
      }),
    ).toEqual({});
  });

  it("formats status, planner, decision, and motor labels and sorts current-line approvals first", () => {
    expect(formatStatusLabel("idle")).toBe("Ready");
    expect(formatStatusLabel("driving")).toBe("Driving");
    expect(formatStatusLabel("needs_input")).toBe("Needs input");
    expect(statusDotClass("needs_input")).toContain("bg-gold");
    expect(formatPlannerLabel("openai-compatible:Qwen/Qwen3-VL-8B-Instruct-FP8")).toContain(
      "Local Qwen3-VL 8B",
    );
    expect(formatPlannerLabel("openai-compatible:Qwen/Qwen3-VL-4B-Instruct")).toContain("(custom URL)");
    expect(formatDecisionLabel({ model: "local", available: true })).toContain("offline heuristics");
    expect(formatDecisionLabel({ model: "openai-compatible:local", available: true })).toContain(
      "custom URL",
    );
    expect(formatDecisionLabel({ model: "openai:gpt-6-luna", available: false })).toContain(
      "OpenAI key not configured",
    );
    expect(formatMotorLabel("same")).toContain("Same as planner");
    expect(formatMotorLabel("openai-compatible:local")).toContain("custom URL");

    const sorted = sortPendingApprovals(
      [
        {
          req_id: "r1",
          reason: "other",
          owner_label: "a",
          device_id: "d",
          conv_id: "c2",
          attachment_id: null,
        },
        {
          req_id: "r2",
          reason: "here",
          owner_label: "b",
          device_id: "d",
          conv_id: "c1",
          attachment_id: null,
        },
      ],
      "c1",
    );
    expect(sorted.map((item) => item.req_id)).toEqual(["r2", "r1"]);

    const openrouter = DESKTOP_DRIVE_PROVIDERS.find((p) => p.id === "openrouter");
    expect(openrouter?.suggestedModel).toBe("openrouter:qwen/qwen4-35b-a3b");
    expect(openrouter?.models).toEqual([
      "openrouter:qwen/qwen4-35b-a3b",
      "openrouter:deepseek/deepseek-v4.1-flash-1214",
      "openrouter:google/gemini-4-hydrogen",
      "openrouter:anthropic/claude-haiku-5.5",
      "openrouter:openai/gpt-6-luna",
      "openrouter:google/gemini-helium",
    ]);
  });
});
