/** Authenticated REST client for live desktop drive sessions, approvals, and settings. */
import { request } from "./http";
import {
  DesktopActiveSessionSchema,
  DesktopDriveUsageSummarySchema,
  DesktopDriveResetSchema,
  DesktopDeclineResponseSchema,
  DesktopDisconnectResponseSchema,
  DesktopDriveSettingsListingSchema,
  DesktopStatusResponseSchema,
  DesktopUtteranceResultSchema,
} from "./desktop-drive-contracts";
import type {
  DesktopActiveSession,
  DesktopDriveRate,
  DesktopDriveUsageWindow,
  DesktopDriveUsageSummary,
  DesktopConnectRequest,
  DesktopDeclineResponse,
  DesktopDisconnectResponse,
  DesktopDriveSettings,
  DesktopDriveSettingsListing,
  DesktopStatusResponse,
  DesktopUtteranceResult,
} from "./desktop-drive-contracts";

export interface DesktopDriveCallOptions {
  canRetry?: () => boolean;
  signal?: AbortSignal;
}

export interface UtteranceOptions extends DesktopDriveCallOptions {
  sessionId: string;
  handsFree?: boolean;
}

function utterancePath({ sessionId, handsFree }: UtteranceOptions): string {
  const suffix = handsFree ? "&hands_free=true" : "";
  return `/api/desktop/utterance?session_id=${encodeURIComponent(sessionId)}${suffix}`;
}

function retryOption(options?: DesktopDriveCallOptions): { canRetry?: () => boolean } {
  return options?.canRetry ? { canRetry: options.canRetry } : {};
}

export const desktopDriveApi = {
  status: (options?: DesktopDriveCallOptions): Promise<DesktopStatusResponse> =>
    request("/api/desktop/status", {
      schema: DesktopStatusResponseSchema,
      fallback: "could not load desktop control status",
      ...retryOption(options),
    }),

  connect: (
    body: DesktopConnectRequest = {},
    options?: DesktopDriveCallOptions,
  ): Promise<DesktopActiveSession> =>
    request("/api/desktop/connect", {
      schema: DesktopActiveSessionSchema,
      method: "POST",
      body,
      fallback: "could not connect desktop control",
      ...retryOption(options),
    }),

  resume: (options?: DesktopDriveCallOptions): Promise<DesktopActiveSession> =>
    request("/api/desktop/resume", {
      schema: DesktopActiveSessionSchema,
      method: "POST",
      fallback: "could not hand desktop control back",
      ...retryOption(options),
    }),

  disconnect: (options?: DesktopDriveCallOptions): Promise<DesktopDisconnectResponse> =>
    request("/api/desktop/disconnect", {
      schema: DesktopDisconnectResponseSchema,
      method: "POST",
      fallback: "could not disconnect desktop control",
      ...retryOption(options),
    }),

  utteranceText: (text: string, options: UtteranceOptions): Promise<DesktopUtteranceResult> =>
    request(utterancePath(options), {
      schema: DesktopUtteranceResultSchema,
      method: "POST",
      body: { text },
      fallback: "could not send desktop instruction",
      ...retryOption(options),
    }),

  utteranceAudio: (audio: Blob, options: UtteranceOptions): Promise<DesktopUtteranceResult> => {
    const body = audio.type.startsWith("audio/") ? audio : new Blob([audio], { type: "audio/wav" });
    return request(utterancePath(options), {
      schema: DesktopUtteranceResultSchema,
      method: "POST",
      form: body,
      ...(options.signal ? { signal: options.signal } : {}),
      fallback: "could not send desktop voice instruction",
      ...retryOption(options),
    });
  },

  approve: (reqId: string, options?: DesktopDriveCallOptions): Promise<DesktopActiveSession> =>
    request(`/api/desktop/requests/${encodeURIComponent(reqId)}/approve`, {
      schema: DesktopActiveSessionSchema,
      method: "POST",
      fallback: "could not approve desktop control request",
      ...retryOption(options),
    }),

  decline: (reqId: string, options?: DesktopDriveCallOptions): Promise<DesktopDeclineResponse> =>
    request(`/api/desktop/requests/${encodeURIComponent(reqId)}`, {
      schema: DesktopDeclineResponseSchema,
      method: "DELETE",
      fallback: "could not decline desktop control request",
      ...retryOption(options),
    }),

  getUsage: (window: DesktopDriveUsageWindow = "7d"): Promise<DesktopDriveUsageSummary> =>
    request(`/api/desktop/usage?window=${window}`, {
      schema: DesktopDriveUsageSummarySchema,
      fallback: "Could not load desktop usage",
    }),
  saveUsageRates: (
    rates: Record<string, DesktopDriveRate>,
    window: DesktopDriveUsageWindow = "7d",
  ): Promise<DesktopDriveUsageSummary> =>
    request(`/api/desktop/usage/rates?window=${window}`, {
      schema: DesktopDriveUsageSummarySchema,
      method: "PUT",
      body: { rates },
      fallback: "Could not save model rates",
    }),
  clearUsage: () =>
    request("/api/desktop/usage", {
      schema: DesktopDriveResetSchema,
      method: "DELETE",
      fallback: "Could not clear desktop usage",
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
        decision_model: settings.decision_model,
        decision_base_url: settings.decision_base_url,
        realtime_stt_model: settings.realtime_stt_model,
        realtime_stt_base_url: settings.realtime_stt_base_url,
        realtime_stt_streaming: settings.realtime_stt_streaming,
        motor_model: settings.motor_model,
        motor_base_url: settings.motor_base_url,
      },
      fallback: "could not save desktop control settings",
    }),
};
