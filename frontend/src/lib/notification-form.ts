/** Form state and payload conversion helpers for MQTT and webhook notification providers. */
import type {
  NotificationProviderKind,
  NotificationProviderPayload,
  NotificationProviderView,
} from "./notifications-api";

export interface NotificationProviderDraft {
  name: string;
  kind: NotificationProviderKind;
  enabled: boolean;
  // MQTT
  host: string;
  port: string;
  username: string;
  password_env: string;
  topic_prefix: string;
  qos: "0" | "1";
  retain: boolean;
  tls: boolean;
  // Webhook
  url: string;
  secret_env: string;
  auth_header: string;
  auth_prefix: string;
  headersText: string;
  // Shared
  timeout_s: string;
}

function asString(value: unknown, fallback = ""): string {
  return typeof value === "string" ? value : typeof value === "number" ? String(value) : fallback;
}

function asBoolean(value: unknown, fallback = false): boolean {
  return typeof value === "boolean" ? value : fallback;
}

export function formatHeadersText(raw: unknown): string {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return "";
  return Object.entries(raw as Record<string, unknown>)
    .filter((entry): entry is [string, string] => typeof entry[1] === "string")
    .map(([key, val]) => `${key}: ${val}`)
    .join("\n");
}

export function parseHeadersText(text: string): Record<string, string> {
  const headers: Record<string, string> = {};
  for (const line of text.split(/\r?\n/)) {
    const trimmed = line.trim();
    if (!trimmed) continue;
    const colon = trimmed.indexOf(":");
    if (colon <= 0) continue;
    const key = trimmed.slice(0, colon).trim();
    const val = trimmed.slice(colon + 1).trim();
    if (key) headers[key] = val;
  }
  return headers;
}

export function emptyProviderDraft(kind: NotificationProviderKind = "mqtt"): NotificationProviderDraft {
  return {
    name: "",
    kind,
    enabled: true,
    host: "",
    port: "1883",
    username: "",
    password_env: "",
    topic_prefix: "partyline",
    qos: "1",
    retain: false,
    tls: false,
    url: "",
    secret_env: "",
    auth_header: "Authorization",
    auth_prefix: "Bearer ",
    headersText: "",
    timeout_s: "10",
  };
}

export function draftFromProvider(provider: NotificationProviderView): NotificationProviderDraft {
  const cfg = provider.config;
  const qosValue = cfg.qos === 0 || cfg.qos === "0" ? "0" : "1";
  return {
    name: provider.name,
    kind: provider.kind,
    enabled: provider.enabled,
    host: asString(cfg.host),
    port: asString(cfg.port, "1883"),
    username: asString(cfg.username),
    password_env: asString(cfg.password_env),
    topic_prefix: asString(cfg.topic_prefix, "partyline"),
    qos: qosValue,
    retain: asBoolean(cfg.retain, false),
    tls: asBoolean(cfg.tls, false),
    url: asString(cfg.url),
    secret_env: asString(cfg.secret_env),
    auth_header: asString(cfg.auth_header, "Authorization"),
    auth_prefix: asString(cfg.auth_prefix, "Bearer "),
    headersText: formatHeadersText(cfg.headers),
    timeout_s: asString(cfg.timeout_s, "10"),
  };
}

export function draftToProviderPayload(draft: NotificationProviderDraft): NotificationProviderPayload {
  const timeout = Number(draft.timeout_s);
  const timeoutS = Number.isFinite(timeout) && timeout > 0 ? timeout : 10;
  if (draft.kind === "mqtt") {
    const portNum = Number(draft.port);
    return {
      name: draft.name.trim(),
      kind: "mqtt",
      enabled: draft.enabled,
      config: {
        host: draft.host.trim(),
        port: Number.isInteger(portNum) && portNum > 0 ? portNum : 1883,
        username: draft.username.trim(),
        password_env: draft.password_env.trim(),
        topic_prefix: draft.topic_prefix.trim() || "partyline",
        qos: draft.qos === "0" ? 0 : 1,
        retain: draft.retain,
        tls: draft.tls,
        timeout_s: timeoutS,
      },
    };
  }
  return {
    name: draft.name.trim(),
    kind: "webhook",
    enabled: draft.enabled,
    config: {
      url: draft.url.trim(),
      secret_env: draft.secret_env.trim(),
      auth_header: draft.auth_header.trim(),
      auth_prefix: draft.auth_prefix,
      headers: parseHeadersText(draft.headersText),
      timeout_s: timeoutS,
    },
  };
}

export function validateProviderDraft(draft: NotificationProviderDraft): string | null {
  if (!draft.name.trim()) return "Provider name is required.";
  if (draft.kind === "mqtt") {
    if (!draft.host.trim()) return "MQTT broker host is required.";
    const port = Number(draft.port);
    if (!Number.isInteger(port) || port < 1 || port > 65535) return "Port must be between 1 and 65535.";
  } else {
    const url = draft.url.trim();
    if (!url || !/^https?:\/\//i.test(url)) return "Webhook URL must start with http:// or https://.";
  }
  return null;
}
