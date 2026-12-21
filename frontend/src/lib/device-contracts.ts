import { z } from "zod";

export const ScreenDeviceSchema = z.object({
  id: z.string(),
  name: z.string(),
  os: z.string(),
  online: z.boolean(),
  /** The version the connected helper reported; null while offline. */
  helper_version: z.string().nullable().optional(),
  /** True when the server's own (newer) version is ahead of the connected helper. */
  update_available: z.boolean().optional(),
  auto_update: z.boolean().optional(),
  updating: z.boolean().optional(),
});
export type ScreenDevice = z.infer<typeof ScreenDeviceSchema>;

export const DevicesSchema = z.object({ devices: z.array(ScreenDeviceSchema) });
