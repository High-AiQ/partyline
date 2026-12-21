/** Pairing contracts for the native screen helper. */

import { z } from "zod";
import { request } from "./http";
import { DevicesSchema } from "./device-contracts";
export type { ScreenDevice } from "./device-contracts";

const PairCodeSchema = z.object({ code: z.string(), expires_in: z.number() });
const HelperInstallerSchema = z.object({
  version: z.string(),
  filename: z.string(),
  url: z.string(),
  releases_url: z.string(),
});
export type HelperInstaller = z.infer<typeof HelperInstallerSchema>;
const PairClaimSchema = z.object({ device_id: z.string(), token: z.string() });

export const helperApi = {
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
};
