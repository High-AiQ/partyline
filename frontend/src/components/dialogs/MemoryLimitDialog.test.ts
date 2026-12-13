import { mount, tick, unmount } from "svelte";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Attachment } from "../../lib/contracts";
import { ApiError } from "../../lib/http";
import { memoryApi, type MemorySettings } from "../../lib/memory-api";
import MemoryLimitDialog from "./MemoryLimitDialog.svelte";

const attachment: Attachment = {
  id: "a",
  conv_id: "c",
  name: "worker",
  adapter: "raw",
  command: ["cat"],
  cwd: "/tmp",
  status: "running",
  last_seen: 0,
  created_at: 0,
  cli_session: null,
  cwd_git: null,
  memory_usage_bytes: 1024 ** 3,
};
const settings: MemorySettings = {
  configured_limit: "8G",
  effective_limit: "8G",
  default_limit: "4G",
  maximum_bytes: 8 * 1024 ** 3,
  live: true,
  applied_live: null,
  last_incident: null,
};
afterEach(() => vi.restoreAllMocks());
async function open(data = settings) {
  vi.spyOn(memoryApi, "get").mockResolvedValue(data);
  const close = vi.fn();
  const dialog = mount(MemoryLimitDialog, { target: document.body, props: { attachment, close } });
  await tick();
  await Promise.resolve();
  await tick();
  return { dialog, close };
}
function submit() {
  document.querySelector("form")?.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
}
describe("memory allowance dialog", () => {
  it("shows live details, filters presets and saves normalized input", async () => {
    const set = vi.spyOn(memoryApi, "set").mockResolvedValue(settings);
    const { dialog, close } = await open();
    try {
      expect(document.body.textContent).toContain("immediately");
      expect(document.body.textContent).toContain("Live usage: 1G");
      expect(document.body.textContent).not.toContain("24G");
      const input = document.querySelector<HTMLInputElement>("#memory-limit");
      if (!input) throw new Error("missing input");
      input.value = " 2g ";
      input.dispatchEvent(new Event("input", { bubbles: true }));
      submit();
      await tick();
      await Promise.resolve();
      expect(set).toHaveBeenCalledWith("a", "2G");
      expect(close).toHaveBeenCalledOnce();
    } finally {
      await unmount(dialog);
    }
  });
  it("validates input and shows API failures", async () => {
    const set = vi.spyOn(memoryApi, "set").mockRejectedValue(new ApiError("budget full", 409));
    const { dialog } = await open({ ...settings, live: false });
    try {
      expect(document.body.textContent).toContain("next resume or start");
      const input = document.querySelector<HTMLInputElement>("#memory-limit");
      if (!input) throw new Error("missing input");
      input.value = "0G";
      input.dispatchEvent(new Event("input", { bubbles: true }));
      submit();
      await tick();
      expect(document.body.textContent).toContain("Enter a positive size");
      expect(set).not.toHaveBeenCalled();
      input.value = "2G";
      input.dispatchEvent(new Event("input", { bubbles: true }));
      submit();
      await tick();
      await Promise.resolve();
      await tick();
      expect(document.body.textContent).toContain("budget full");
    } finally {
      await unmount(dialog);
    }
  });
  it("resets an override", async () => {
    const set = vi.spyOn(memoryApi, "set").mockResolvedValue(settings);
    const { dialog } = await open();
    try {
      const button = [...document.querySelectorAll("button")].find((item) =>
        item.textContent.includes("Use default"),
      );
      button?.click();
      await tick();
      await Promise.resolve();
      expect(set).toHaveBeenCalledWith("a", null);
    } finally {
      await unmount(dialog);
    }
  });
  it("closes without creating an override when the default is unchanged", async () => {
    const set = vi.spyOn(memoryApi, "set");
    const { dialog, close } = await open({ ...settings, configured_limit: null, effective_limit: "4G" });
    try {
      submit();
      await tick();
      expect(set).not.toHaveBeenCalled();
      expect(close).toHaveBeenCalledOnce();
    } finally {
      await unmount(dialog);
    }
  });
});
