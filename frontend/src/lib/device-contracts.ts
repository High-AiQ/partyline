import { z } from "zod";

export const ScreenMonitorSchema = z.object({
  id: z.union([z.string(), z.number().int()]),
  x: z.number().int(),
  y: z.number().int(),
  width: z.number().int().positive(),
  height: z.number().int().positive(),
  scale: z.number().positive(),
  primary: z.boolean(),
});
export type ScreenMonitor = z.infer<typeof ScreenMonitorSchema>;

export const ScreenDeviceSchema = z.object({
  id: z.string(),
  name: z.string(),
  os: z.string(),
  online: z.boolean(),
  monitors: z.array(ScreenMonitorSchema),
  /** The version the connected helper reported; null while offline. */
  helper_version: z.string().nullable().optional(),
  /** True when the server's own (newer) version is ahead of the connected helper. */
  update_available: z.boolean().optional(),
  auto_update: z.boolean().optional(),
  updating: z.boolean().optional(),
});
export type ScreenDevice = z.infer<typeof ScreenDeviceSchema>;

export const DevicesSchema = z.object({ devices: z.array(ScreenDeviceSchema) });
