/** Authenticated REST client for live desktop drive sessions, approvals, and settings. */
import { request } from "./http";
import {
  DesktopActiveSessionSchema,
  DesktopDeclineResponseSchema,
  DesktopDisconnectResponseSchema,
  DesktopDriveSettingsListingSchema,
  DesktopStatusResponseSchema,
  DesktopUtteranceResultSchema,
} from "./desktop-drive-contracts";
import type {
  DesktopActiveSession,
  DesktopConnectRequest,
  DesktopDeclineResponse,
  DesktopDisconnectResponse,
  DesktopDriveSettings,
  DesktopDriveSettingsListing,
  DesktopStatusResponse,
  DesktopUtteranceResult,
} from "./desktop-drive-contracts";

export const desktopDriveApi = {
  status: (): Promise<DesktopStatusResponse> =>
    request("/api/desktop/status", {
      schema: DesktopStatusResponseSchema,
      fallback: "could not load desktop control status",
    }),

  connect: (body: DesktopConnectRequest = {}): Promise<DesktopActiveSession> =>
    request("/api/desktop/connect", {
      schema: DesktopActiveSessionSchema,
      method: "POST",
      body,
      fallback: "could not connect desktop control",
    }),

  disconnect: (): Promise<DesktopDisconnectResponse> =>
    request("/api/desktop/disconnect", {
      schema: DesktopDisconnectResponseSchema,
      method: "POST",
      fallback: "could not disconnect desktop control",
    }),

  utteranceText: (text: string): Promise<DesktopUtteranceResult> =>
    request("/api/desktop/utterance", {
      schema: DesktopUtteranceResultSchema,
      method: "POST",
      body: { text },
      fallback: "could not send desktop instruction",
    }),

  utteranceAudio: (audio: Blob): Promise<DesktopUtteranceResult> => {
    const wav = audio.type.startsWith("audio/") ? audio : new Blob([audio], { type: "audio/wav" });
    return request("/api/desktop/utterance", {
      schema: DesktopUtteranceResultSchema,
      method: "POST",
      form: wav,
      fallback: "could not send desktop voice instruction",
    });
  },

  approve: (reqId: string): Promise<DesktopActiveSession> =>
    request(`/api/desktop/requests/${encodeURIComponent(reqId)}/approve`, {
      schema: DesktopActiveSessionSchema,
      method: "POST",
      fallback: "could not approve desktop control request",
    }),

  decline: (reqId: string): Promise<DesktopDeclineResponse> =>
    request(`/api/desktop/requests/${encodeURIComponent(reqId)}`, {
      schema: DesktopDeclineResponseSchema,
      method: "DELETE",
      fallback: "could not decline desktop control request",
    }),

  getSettings: (): Promise<DesktopDriveSettingsListing> =>
    request("/api/settings/desktop-drive", {
      schema: DesktopDriveSettingsListingSchema,
      fallback: "could not load desktop control settings",
    }),

  saveSettings: (settings: DesktopDriveSettings): Promise<DesktopDriveSettingsListing> =>
    request("/api/settings/desktop-drive", {
      schema: DesktopDriveSettingsListingSchema,
      method: "PUT",
      body: {
        planner_model: settings.planner_model,
        planner_base_url: settings.planner_base_url,
        stt_model: settings.stt_model,
      },
      fallback: "could not save desktop control settings",
    }),
};
