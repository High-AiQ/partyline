import { mount, tick, unmount } from "svelte";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import StorageCleanup from "./StorageCleanup.svelte";
import { storageCleanupApi, type StoragePath } from "../../lib/storage-api";
import { ApiError } from "../../lib/http";
import type { StorageCleanupStatus } from "../../lib/storage-cleanup-contracts";
import { storageCleanup } from "../../state/storage-cleanup.svelte";

const idle: StorageCleanupStatus = {
  running: false,
  trigger: null,
  phase: "",
  processed: 0,
  total: 0,
  removed_count: 0,
  skipped_count: 0,
  freed_bytes: 0,
  started_at: null,
  finished_at: null,
  error: null,
};

beforeEach(() => {
  storageCleanup.status = null;
  storageCleanup.completions = 0;
  storageCleanup.connections = 0;
  storageCleanup.wireRevision = 0;
});

async function settle(): Promise<void> {
  for (let turn = 0; turn < 6; turn += 1) await tick();
}

afterEach(() => {
  vi.restoreAllMocks();
  document.body.replaceChildren();
});

it("cleans in one click and reports kept paths, reasons and idle lines", async () => {
  vi.spyOn(storageCleanupApi, "details").mockResolvedValue({
    cleanup_status: idle,
    kept: [{ path: "/repo/clone", reason: "independent nested repository", size_bytes: 2000 }],
    idle_lines: [{ id: "idle", name: "Old work", idle_since: 0, size_bytes: 5000 }],
  });
  const clean = vi.spyOn(storageCleanupApi, "cleanup").mockResolvedValue({
    removed: ["cache"],
    freed_bytes: 3000,
    skipped: [{ path: "/repo/clone", reason: "independent nested repository", size_bytes: 2000 }],
  });
  const refreshed = vi.fn();
  const component = mount(StorageCleanup, { target: document.body, props: { refreshed } });
  try {
    await settle();
    expect(document.body.textContent).toContain("On by default");
    expect(document.body.textContent).toContain("Old work · 5.0 KB");
    document.querySelector("button")?.click();
    await settle();
    expect(clean).toHaveBeenCalledTimes(1);
    expect(refreshed).toHaveBeenCalledTimes(1);
    expect(document.body.textContent).toContain("Net freed 3.0 KB");
    expect(document.body.textContent).toContain("independent nested repository · 1 item · 2.0 KB");
    expect(document.body.textContent).toContain("/repo/clone · 2.0 KB");
  } finally {
    await unmount(component);
  }
});

it("renders duplicate kept paths from aliased roots", async () => {
  const duplicate = { path: "/repo/same", reason: "kept for recovery", size_bytes: 1000 };
  vi.spyOn(storageCleanupApi, "details").mockResolvedValue({
    cleanup_status: idle,
    kept: [duplicate, duplicate],
    idle_lines: [],
  });
  vi.spyOn(storageCleanupApi, "cleanup").mockResolvedValue({
    removed: [],
    freed_bytes: 0,
    skipped: [duplicate, duplicate],
  });
  const component = mount(StorageCleanup, { target: document.body, props: { refreshed: vi.fn() } });
  try {
    await settle();
    expect(document.querySelectorAll("li")).toHaveLength(2);
    document.querySelector("button")?.click();
    await settle();
    expect(document.querySelectorAll("li")).toHaveLength(4);
    expect(document.body.textContent).toContain("Kept 2 items");
  } finally {
    await unmount(component);
  }
});

it("lists mirror and permission reasons in inventory and cleanup results", async () => {
  const kept = [
    { path: "/sessions/fence/old/git-123", reason: "cannot inspect mirror refs", size_bytes: 4000 },
    { path: "/repo/retired", reason: "/repo/retired/__pycache__: permission denied", size_bytes: 2000 },
  ];
  vi.spyOn(storageCleanupApi, "details").mockResolvedValue({ kept, idle_lines: [], cleanup_status: idle });
  vi.spyOn(storageCleanupApi, "cleanup").mockResolvedValue({ removed: [], freed_bytes: 0, skipped: kept });
  const component = mount(StorageCleanup, { target: document.body, props: { refreshed: vi.fn() } });
  try {
    await settle();
    expect(document.body.textContent).toContain("Kept worktrees, mirrors and orphans (2)");
    document.querySelector("button")?.click();
    await settle();
    for (const item of kept) {
      expect(document.body.textContent.split(item.reason)).toHaveLength(3);
    }
  } finally {
    await unmount(component);
  }
});

it("keeps actionable failures separate from thousands of protected mirrors", async () => {
  const kept = [{ path: "/fence/broken/git-123", reason: "cannot inspect mirror refs", size_bytes: 100 }];
  const summaries = [{ owner_id: "root", name: "Root", count: 3000, reason: "line still exists" }];
  vi.spyOn(storageCleanupApi, "details").mockResolvedValue({
    kept,
    idle_lines: [],
    cleanup_status: idle,
    retained_mirrors: summaries,
  });
  vi.spyOn(storageCleanupApi, "cleanup").mockResolvedValue({
    removed: [],
    freed_bytes: 0,
    skipped: kept,
    retained_mirrors: summaries,
  });
  const component = mount(StorageCleanup, { target: document.body, props: { refreshed: vi.fn() } });
  try {
    await settle();
    expect(document.querySelectorAll("li")).toHaveLength(2);
    document.querySelector("button")?.click();
    await settle();
    expect(document.querySelectorAll("li")).toHaveLength(3);
    expect(document.body.textContent).toContain("Kept 1 items");
    expect(document.body.textContent).toContain("Protected mirrors (3000)");
    expect(document.body.textContent).toContain("Root · 3000 mirrors — line still exists");
    expect(document.body.textContent).toContain("Net freed 0 B");
  } finally {
    await unmount(component);
  }
});

it("requires an explicit per-worktree choice to remove noncache ignored files", async () => {
  const kept = [
    {
      path: "/repo/ignored",
      reason: "ignored files outside known caches: 1 paths, 12 bytes; profile",
      size_bytes: 12,
      remove_anyway_allowed: true,
    },
    { path: "/repo/independent", reason: "independent repository", size_bytes: 8 },
  ];
  vi.spyOn(storageCleanupApi, "details").mockResolvedValue({ kept, idle_lines: [], cleanup_status: idle });
  const cleanup = vi.spyOn(storageCleanupApi, "cleanup").mockResolvedValue({
    removed: [],
    freed_bytes: 0,
    skipped: kept,
  });
  const component = mount(StorageCleanup, { target: document.body, props: { refreshed: vi.fn() } });
  try {
    await settle();
    document.querySelector("button")?.click();
    await settle();
    expect(cleanup).toHaveBeenLastCalledWith([]);
    const overrides = Array.from(document.querySelectorAll("button")).filter((button) =>
      button.textContent.includes("Remove anyway"),
    );
    expect(overrides).toHaveLength(2);
    expect(document.body.textContent).toContain("Ignored files will be deleted.");
    overrides[0]?.click();
    await settle();
    expect(cleanup).toHaveBeenLastCalledWith(["/repo/ignored"]);
  } finally {
    await unmount(component);
  }
});

it("hydrates startup progress, disables both actions and refreshes when the sweep finishes", async () => {
  const active: StorageCleanupStatus = {
    ...idle,
    trigger: "startup",
    started_at: 1,
    running: true,
    phase: "worktrees",
    processed: 142,
    total: 5000,
    removed_count: 84,
    freed_bytes: 1_200_000_000,
  };
  const kept = [
    { path: "/repo/ignored", reason: "ignored files", size_bytes: 20, remove_anyway_allowed: true },
  ];
  const load = vi
    .spyOn(storageCleanupApi, "details")
    .mockResolvedValueOnce({ kept, idle_lines: [], cleanup_status: active })
    .mockResolvedValueOnce({
      kept: [],
      idle_lines: [],
      cleanup_status: { ...active, running: false, finished_at: 2, removed_count: 85 },
    });
  const refreshed = vi.fn();
  const component = mount(StorageCleanup, { target: document.body, props: { refreshed } });
  try {
    await settle();
    expect(document.body.textContent).toContain("Startup cleanup running");
    expect(document.body.textContent).toContain("worktrees 142 / 5,000");
    expect(document.body.textContent).toContain("84 removed · 1.2 GB freed");
    expect([...document.querySelectorAll("button")].map((button) => button.disabled)).toEqual([true, true]);
    storageCleanup.receive({ ...active, processed: 143 });
    await settle();
    expect(document.body.textContent).toContain("worktrees 143 / 5,000");
    expect(load).toHaveBeenCalledTimes(1);
    storageCleanup.receive({ ...active, running: false, finished_at: 2, removed_count: 85 });
    await settle();
    expect(load).toHaveBeenCalledTimes(2);
    expect(refreshed).toHaveBeenCalledOnce();
    expect(document.body.textContent).toContain("Net freed 1.2 GB · removed 85 items.");
    expect(document.querySelector("button")?.disabled).toBe(false);
    expect(document.body.textContent).not.toContain("Remove anyway");
  } finally {
    await unmount(component);
  }
});

it("recovers a conflict and reloads storage when the wire reconnects", async () => {
  const active: StorageCleanupStatus = { ...idle, started_at: 1, trigger: "manual", running: true };
  const load = vi
    .spyOn(storageCleanupApi, "details")
    .mockResolvedValueOnce({ kept: [], idle_lines: [], cleanup_status: idle })
    .mockResolvedValueOnce({ kept: [], idle_lines: [], cleanup_status: active })
    .mockResolvedValueOnce({
      kept: [],
      idle_lines: [],
      cleanup_status: { ...active, running: false, finished_at: 2 },
    });
  vi.spyOn(storageCleanupApi, "cleanup").mockRejectedValue(
    new ApiError("storage cleanup is already running", 409),
  );
  const refreshed = vi.fn();
  const component = mount(StorageCleanup, { target: document.body, props: { refreshed } });
  try {
    await settle();
    document.querySelector("button")?.click();
    await settle();
    expect(document.body.textContent).toContain("Cleaning up");
    expect(document.querySelector("button")?.disabled).toBe(true);
    storageCleanup.connected();
    await settle();
    expect(load).toHaveBeenCalledTimes(3);
    expect(refreshed).toHaveBeenCalledOnce();
    expect(document.querySelector("button")?.disabled).toBe(false);
  } finally {
    await unmount(component);
  }
});

const GONE = "owning repository is unavailable; mirror refs retained";

function mirrors(count: number): StoragePath[] {
  return Array.from({ length: count }, (_, index) => ({
    path: `/fence/line-${String(index)}/git-0123456789abcdef`,
    reason: GONE,
    size_bytes: 100,
    unavailable_mirror: true,
  }));
}

it("groups thousands of kept mirrors under one reason with a bounded preview", async () => {
  const kept = [
    ...mirrors(5000),
    {
      path: "/repo/ignored",
      reason: "ignored files outside known caches: 1 paths, 12 bytes; profile",
      size_bytes: 12,
      remove_anyway_allowed: true,
    },
  ];
  vi.spyOn(storageCleanupApi, "details").mockResolvedValue({ kept, idle_lines: [], cleanup_status: idle });
  const component = mount(StorageCleanup, { target: document.body, props: { refreshed: vi.fn() } });
  try {
    await settle();
    expect(document.querySelectorAll("li")).toHaveLength(21);
    expect(document.body.textContent).toContain(`${GONE} · 5,000 items · 500.0 KB`);
    expect(document.body.textContent).toContain("and 4,980 more");
    expect(document.body.textContent).toContain("Remove anyway");
    const more = [...document.querySelectorAll("button")].find((button) =>
      button.textContent.includes("Show 100 more"),
    );
    more?.click();
    await settle();
    expect(document.querySelectorAll("li")).toHaveLength(121);
  } finally {
    await unmount(component);
  }
});

it("offers one bulk action for unavailable mirrors and respects the single-flight guard", async () => {
  const kept = [
    ...mirrors(3),
    {
      path: "/fence/p/git-1",
      reason: "owning repository is unavailable; mirror contains private objects",
      size_bytes: 9,
    },
  ];
  vi.spyOn(storageCleanupApi, "details").mockResolvedValue({ kept, idle_lines: [], cleanup_status: idle });
  const cleanup = vi.spyOn(storageCleanupApi, "cleanup").mockResolvedValue({
    removed: mirrors(3).map((item) => item.path),
    freed_bytes: 300,
    skipped: [],
  });
  const component = mount(StorageCleanup, { target: document.body, props: { refreshed: vi.fn() } });
  try {
    await settle();
    const bulk = [...document.querySelectorAll("button")].filter((button) =>
      button.textContent.includes("Remove 3 unavailable mirrors"),
    );
    expect(bulk).toHaveLength(1);
    expect(document.body.textContent).toContain("mirror contains private objects · 1 item");
    bulk[0]?.click();
    await settle();
    expect(cleanup).toHaveBeenCalledExactlyOnceWith([], true);
    expect(document.body.textContent).toContain("Net freed 300 B");
  } finally {
    await unmount(component);
  }
});

it("disables the bulk action while a sweep runs", async () => {
  const active: StorageCleanupStatus = { ...idle, started_at: 1, trigger: "manual", running: true };
  vi.spyOn(storageCleanupApi, "details").mockResolvedValue({
    kept: mirrors(2),
    idle_lines: [],
    cleanup_status: active,
  });
  const cleanup = vi.spyOn(storageCleanupApi, "cleanup");
  const component = mount(StorageCleanup, { target: document.body, props: { refreshed: vi.fn() } });
  try {
    await settle();
    const bulk = [...document.querySelectorAll("button")].find((button) =>
      button.textContent.includes("unavailable mirrors"),
    );
    expect(bulk?.disabled).toBe(true);
    bulk?.click();
    await settle();
    expect(cleanup).not.toHaveBeenCalled();
  } finally {
    await unmount(component);
  }
});
