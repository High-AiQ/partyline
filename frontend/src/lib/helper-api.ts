/** Pairing and frame contracts for the native screen helper. */

import { z } from "zod";
import { request } from "./http";
import { ScreenShareSchema, type ScreenRegion } from "./walkthrough-capture";
import { DevicesSchema } from "./device-contracts";
export type { ScreenDevice, ScreenMonitor } from "./device-contracts";
export type { ScreenShare } from "./walkthrough-capture";

const PairCodeSchema = z.object({ code: z.string(), expires_in: z.number() });
const HelperInstallerSchema = z.object({
  version: z.string(),
  filename: z.string(),
  url: z.string(),
  releases_url: z.string(),
});
export type HelperInstaller = z.infer<typeof HelperInstallerSchema>;
const PairClaimSchema = z.object({ device_id: z.string(), token: z.string() });
const StartSchema = z.object({ share_id: z.string(), status: z.string() });

export const helperApi = {
  current: (convId: string) =>
    request("/api/screen/shares?conv_id=" + encodeURIComponent(convId), {
      schema: z.object({ share: ScreenShareSchema.nullable() }),
    }),
  devices: (convId?: string) =>
    request("/api/screen/devices" + (convId ? "?conv_id=" + encodeURIComponent(convId) : ""), {
      schema: DevicesSchema,
    }),
  /** The Windows installer of the helper version this server ships; the server owns the URL. */
  installer: () => request("/api/screen/helper-installer", { schema: HelperInstallerSchema }),
  pair: (convId?: string) =>
    request("/api/screen/pair" + (convId ? "?conv_id=" + encodeURIComponent(convId) : ""), {
      schema: PairCodeSchema,
      method: "POST",
    }),
  claim: (code: string, device_name: string, os: string) =>
    request("/api/screen/pair/claim", {
      schema: PairClaimSchema,
      method: "POST",
      body: { code, device_name, os },
    }),
  autoUpdate: (deviceId: string, enabled: boolean) =>
    request(`/api/screen/devices/${encodeURIComponent(deviceId)}/auto-update`, {
      schema: z.object({ ok: z.literal(true) }),
      method: "PUT",
      body: { enabled },
    }),
  revoke: (deviceId: string) =>
    request("/api/screen/devices/" + encodeURIComponent(deviceId), {
      schema: z.object({ ok: z.literal(true) }),
      method: "DELETE",
    }),
  start: (convId: string, device_id: string, region: ScreenRegion) =>
    request("/api/screen/shares?conv_id=" + encodeURIComponent(convId), {
      schema: StartSchema,
      method: "POST",
      fallback: "the computer could not start sharing",
      body: { device_id, region, walkthrough: true },
    }),
};
