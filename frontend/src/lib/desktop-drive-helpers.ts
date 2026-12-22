/** Pure helpers for desktop drive live transcription settings validation and status labels. */
import type {
  DesktopApproval,
  DesktopDevice,
  DesktopDriveSettings,
  DesktopDriveStatusPhase,
} from "./desktop-drive-contracts";

import { validateRealtimeStt } from "./desktop-drive-realtime";
export {
  DEFAULT_LOCAL_NEMOTRON_URL,
  LOCAL_NEMOTRON_MODEL,
  LOCAL_REALTIME_DEFAULTS,
  REALTIME_STT_CUSTOM_VALUE,
  REALTIME_STT_PRESETS,
  buildRealtimeSttGroups,
  defaultRealtimeUrlFor,
  formatRealtimeSttLabel,
  isCompatibleRealtimeStt,
  knownRealtimeSttModels,
  realtimeStateMeta,
  validateRealtimeStt,
  type RealtimeSttBadgeMeta,
  type RealtimeSttOptionGroup,
} from "./desktop-drive-realtime";

export interface DriveSettingsValidationErrors {
  realtime_stt_model?: string;
  realtime_stt_base_url?: string;
}

export function normalizeBaseUrl(raw: string | null | undefined): string | null {
  const trimmed = (raw ?? "").trim();
  return trimmed.length > 0 ? trimmed : null;
}

export function validateDriveSettings(
  draft: Pick<DesktopDriveSettings, "realtime_stt_model" | "realtime_stt_base_url">,
): DriveSettingsValidationErrors {
  return validateRealtimeStt(draft.realtime_stt_model, draft.realtime_stt_base_url);
}

const STATUS_LABELS: Record<DesktopDriveStatusPhase, string> = {
  idle: "Ready",
  listening: "Listening",
  thinking: "Thinking",
  driving: "Driving",
  paused: "Paused",
  needs_input: "Needs input",
  disconnected: "Disconnected",
};

export function formatStatusLabel(status: DesktopDriveStatusPhase): string {
  return STATUS_LABELS[status];
}

export function statusDotClass(status: DesktopDriveStatusPhase | undefined): string {
  switch (status) {
    case "idle":
      return "bg-green";
    case "driving":
    case "thinking":
      return "bg-copper animate-pulse-led";
    case "listening":
      return "bg-sky animate-pulse-led";
    case "paused":
      return "bg-gold";
    case "needs_input":
      return "bg-gold animate-pulse-led";
    default:
      return "bg-cream-faint";
  }
}

export function resolveDeviceName(
  devices: readonly DesktopDevice[],
  deviceId: string,
  fallbackDevices?: readonly { id: string; name: string }[],
): string {
  return (
    devices.find((d) => d.device_id === deviceId)?.name ??
    fallbackDevices?.find((d) => d.id === deviceId)?.name ??
    deviceId
  );
}

export function sortPendingApprovals(
  pending: readonly DesktopApproval[],
  currentConvId: string | null,
): DesktopApproval[] {
  if (!currentConvId) return [...pending];
  return [
    ...pending.filter((item) => item.conv_id === currentConvId),
    ...pending.filter((item) => item.conv_id !== currentConvId),
  ];
}
