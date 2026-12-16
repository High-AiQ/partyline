import { flushSync, mount, unmount } from "svelte";
import { afterEach, describe, expect, it, vi } from "vitest";
import BulkJobProgress from "./BulkJobProgress.svelte";
import { ApiError, api } from "../../lib/api";
import { ArchiveResultSchema, ConversationSchema } from "../../lib/contracts";
import { bulkJobs } from "../../state/bulk-jobs.svelte";
import { room } from "../../state/room.svelte";

function line(id: string) {
  return ConversationSchema.parse({ id, name: `name-${id}`, topic: "", created_at: 1 });
}

function archived(id: string) {
  return ArchiveResultSchema.parse({
    ok: true,
    archived: true,
    stopped: [],
    archived_ids: [id],
    conversation: line(id),
  });
}

function gate<T>(): { promise: Promise<T>; resolve: (value: T) => void } {
  let resolve: (value: T) => void = () => undefined;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

function button(label: string): HTMLButtonElement {
  const found = [...document.querySelectorAll("button")].find((each) => each.textContent.includes(label));
  if (!found) throw new Error(`missing ${label} button`);
  return found;
}

describe("bulk job progress", () => {
  afterEach(async () => {
    await vi.waitFor(() => {
      expect(bulkJobs.active).toBe(false);
    });
    bulkJobs.dismiss();
    vi.restoreAllMocks();
    document.body.replaceChildren();
    room.conversations = [];
  });

  function stub(): void {
    vi.spyOn(room, "loadConversations").mockResolvedValue(undefined);
    vi.spyOn(room, "refreshArchiveIfOpen").mockImplementation(() => undefined);
    vi.spyOn(room, "showNotice").mockImplementation(() => undefined);
  }

  it("renders nothing when no job exists", async () => {
    const view = mount(BulkJobProgress, { target: document.body });
    try {
      expect(document.querySelector("#bulkJob")).toBeNull();
    } finally {
      await unmount(view);
    }
  });

  it("shows count, line in hand, progress and a cancel that disables once pressed", async () => {
    const lines = [line("a"), line("b")];
    room.conversations = lines;
    stub();
    const first = gate<ReturnType<typeof archived>>();
    const archive = vi.spyOn(api, "archiveConversation").mockReturnValueOnce(first.promise);
    const view = mount(BulkJobProgress, { target: document.body });
    try {
      bulkJobs.startBulkArchive(lines);
      await vi.waitFor(() => {
        expect(archive).toHaveBeenCalledTimes(1);
      });
      flushSync();
      const status = document.querySelector("#bulkJob");
      expect(status?.getAttribute("role")).toBe("status");
      expect(status?.getAttribute("aria-live")).toBe("polite");
      expect(status?.textContent).toContain("Archiving 0 / 2 lines…");
      expect(status?.textContent).toContain("name-a");
      expect(document.querySelector("[role=progressbar]")?.getAttribute("aria-valuenow")).toBe("0");
      expect(button("cancel").disabled).toBe(false);
      button("cancel").click();
      flushSync();
      expect(status?.textContent).toContain("Cancelling after current line…");
      expect(button("cancelling").disabled).toBe(true);
      first.resolve(archived("a"));
      await vi.waitFor(() => {
        expect(bulkJobs.status).toBe("cancelled");
      });
      flushSync();
      expect(archive).toHaveBeenCalledTimes(1);
      expect(document.querySelector("#bulkJob")?.textContent).toContain("Archived 1 of 2 lines (cancelled)");
    } finally {
      await unmount(view);
    }
  });

  it("lists failures and clears on dismiss", async () => {
    const lines = [line("a"), line("b")];
    room.conversations = lines;
    stub();
    vi.spyOn(api, "archiveConversation")
      .mockResolvedValueOnce(archived("a"))
      .mockRejectedValueOnce(new ApiError("line has uncommitted work", 409));
    const view = mount(BulkJobProgress, { target: document.body });
    try {
      bulkJobs.startBulkArchive(lines);
      await vi.waitFor(() => {
        expect(bulkJobs.status).toBe("done");
      });
      flushSync();
      const text = document.querySelector("#bulkJob")?.textContent ?? "";
      expect(text).toContain("Archived 1 of 2 lines · 1 failed");
      expect(text).toContain("name-b: line has uncommitted work");
      button("dismiss").click();
      flushSync();
      expect(document.querySelector("#bulkJob")).toBeNull();
    } finally {
      await unmount(view);
    }
  });

  it("lists identical failures without colliding", async () => {
    const lines = [line("a"), line("a2"), line("a3")].map((each) => ({ ...each, name: "same" }));
    room.conversations = lines;
    stub();
    vi.spyOn(api, "archiveConversation").mockRejectedValue(new ApiError("line has uncommitted work", 409));
    const view = mount(BulkJobProgress, { target: document.body });
    try {
      bulkJobs.startBulkArchive(lines);
      await vi.waitFor(() => {
        expect(bulkJobs.status).toBe("done");
      });
      flushSync();
      expect(document.querySelectorAll(".bulk-failures li")).toHaveLength(3);
    } finally {
      await unmount(view);
    }
  });

  it("labels a purge", async () => {
    const lines = [line("a"), line("b")];
    room.archived = lines;
    stub();
    vi.spyOn(room, "loadArchived").mockResolvedValue(undefined);
    const first = gate<{ ok: true; purged: true }>();
    vi.spyOn(api, "purgeConversation").mockReturnValueOnce(first.promise);
    const view = mount(BulkJobProgress, { target: document.body });
    try {
      bulkJobs.startBulkPurge(lines);
      await vi.waitFor(() => {
        expect(bulkJobs.currentName).toBe("name-a");
      });
      flushSync();
      expect(document.querySelector("#bulkJob")?.textContent).toContain("Purging 0 / 2 lines…");
      vi.spyOn(api, "purgeConversation").mockResolvedValue({ ok: true, purged: true });
      first.resolve({ ok: true, purged: true });
      await vi.waitFor(() => {
        expect(bulkJobs.active).toBe(false);
      });
    } finally {
      room.archived = [];
      await unmount(view);
    }
  });
});
