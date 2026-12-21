import { mount, tick, unmount } from "svelte";
import { afterEach, expect, it, vi } from "vitest";
import { desktopDriveApi } from "../../lib/desktop-drive-api";
import {
  DesktopDriveRateSchema,
  DesktopDriveSettingsListingSchema,
  DesktopDriveUsageSummarySchema,
  DesktopStatusEventSchema,
} from "../../lib/desktop-drive-contracts";
import { desktopDrive } from "../../state/desktop-drive.svelte.js";
import DesktopDriveLiveBar from "../chat/DesktopDriveLiveBar.svelte";
import DesktopDriveSettings from "./DesktopDriveSettings.svelte";

const rate = { input_per_1m: 2, cached_per_1m: 0, output_per_1m: 0, audio_per_min: 0 };
const empty = {
  calls: 0,
  priced_calls: 0,
  unpriced_calls: 0,
  input_tokens: 0,
  cached_tokens: 0,
  output_tokens: 0,
  total_tokens: 0,
  cost_usd: 0,
  audio_seconds: 0,
  is_local: false,
};
const totals = { ...empty, calls: 1, unpriced_calls: 1, input_tokens: 48200, total_tokens: 48200 };
const summary = DesktopDriveUsageSummarySchema.parse({
  window: "7d",
  since: 2,
  totals,
  session: totals,
  by_role: { planner: totals, decision: empty, stt: empty },
  by_model: [{ ...totals, role: "planner", vendor: "openai", model: "gpt-6-luna", effective_rate: null }],
  custom_rates: {},
  default_rates: {},
});

async function settle(): Promise<void> {
  await tick();
  await tick();
}
afterEach(() => {
  desktopDrive.reset();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  document.body.replaceChildren();
});

it("validates usage and serializes window, rates, and owner reset", async () => {
  expect(DesktopDriveRateSchema.safeParse({ ...rate, audio_per_min: -1 }).success).toBe(false);
  expect(DesktopDriveUsageSummarySchema.safeParse({ ...summary, window: "all" }).success).toBe(false);
  const fetchMock = vi
    .fn<typeof fetch>()
    .mockResolvedValueOnce(Response.json(summary))
    .mockResolvedValueOnce(Response.json(summary))
    .mockResolvedValueOnce(Response.json({ ok: true }));
  vi.stubGlobal("fetch", fetchMock);
  expect(await desktopDriveApi.getUsage("7d")).toEqual(summary);
  const rates = { "openai:gpt-6-luna": rate };
  await desktopDriveApi.saveUsageRates(rates, "today");
  await desktopDriveApi.clearUsage();
  expect(fetchMock.mock.calls.map(([path]) => path)).toEqual([
    "/api/desktop/usage?window=7d",
    "/api/desktop/usage/rates?window=today",
    "/api/desktop/usage",
  ]);
  expect(fetchMock.mock.calls[1]?.[1]).toMatchObject({ method: "PUT", body: JSON.stringify({ rates }) });
  expect(fetchMock.mock.calls[2]?.[1]?.method).toBe("DELETE");
});

it("responds to live desktop status pushes including local and unpriced calls", async () => {
  const component = mount(DesktopDriveLiveBar, { target: document.body });
  const push = (usage: typeof totals): void => {
    desktopDrive.applyEvent(
      DesktopStatusEventSchema.parse({
        type: "desktop_status",
        devices: [],
        pending: [],
        active: {
          device_id: "d",
          owner_label: "Me",
          session_id: "s",
          status: "idle",
          text: "Connected",
          usage,
        },
      }),
    );
  };
  try {
    push(totals);
    await settle();
    expect(document.querySelector("[data-desktop-usage]")?.textContent).toContain(
      "1 call · 48.2k tok · +1 unpriced",
    );
    push({ ...empty, calls: 2, priced_calls: 2, is_local: true });
    await settle();
    expect(document.querySelector("[data-desktop-usage]")?.textContent).toContain("2 calls · $0.00 local");
  } finally {
    await unmount(component);
  }
});

it("edits a preset rate, switches windows, and confirms history reset inside settings", async () => {
  vi.spyOn(desktopDriveApi, "getSettings").mockResolvedValue(
    DesktopDriveSettingsListingSchema.parse({
      planner_model: "openai:gpt-6-luna",
      providers: [],
      available_planners: [],
      voice_preset: { name: "voice", kind: "local", available: true },
    }),
  );
  const get = vi.spyOn(desktopDriveApi, "getUsage").mockResolvedValue(summary);
  const rates = { "openai:gpt-6-luna": rate };
  const save = vi.spyOn(desktopDriveApi, "saveUsageRates").mockResolvedValue({
    ...summary,
    custom_rates: rates,
    totals: { ...totals, cost_usd: 0.0964, priced_calls: 1, unpriced_calls: 0 },
  });
  const clear = vi.spyOn(desktopDriveApi, "clearUsage").mockResolvedValue({ ok: true });
  const component = mount(DesktopDriveSettings, { target: document.body });
  try {
    await settle();
    const root = document.querySelector("#setting-desktop-drive-usage");
    if (!root) throw Error("missing usage");
    const button = (title: string) =>
      [...root.querySelectorAll("button")].find((item) => item.textContent.trim() === title);
    expect(root.textContent).toContain("1 unpriced call");
    button("30d")?.click();
    await settle();
    expect(get).toHaveBeenLastCalledWith("30d");
    root.querySelector("summary")?.click();
    const model = root.querySelector("select");
    const input = root.querySelector<HTMLInputElement>('input[type="number"]');
    if (!model || !input) throw Error("missing editor");
    model.value = "openai:gpt-6-luna";
    model.dispatchEvent(new Event("change", { bubbles: true }));
    await settle();
    input.value = "2";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    await settle();
    button("Save rate")?.click();
    await settle();
    expect(save).toHaveBeenCalledWith(rates, "30d");
    expect(root.textContent).toContain("$0.10");
    button("Reset history")?.click();
    await settle();
    expect(clear).not.toHaveBeenCalled();
    button("Clear all")?.click();
    await settle();
    expect(clear).toHaveBeenCalledOnce();
  } finally {
    await unmount(component);
  }
});
