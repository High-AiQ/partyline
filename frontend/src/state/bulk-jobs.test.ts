import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, api } from "../lib/api";
import { ArchiveResultSchema, ConversationSchema, PurgeResultSchema } from "../lib/contracts";
import { bulkJobs } from "./bulk-jobs.svelte";
import { room } from "./room.svelte";
import { clearStoredTokens, storeTokens } from "../lib/http";
import { session } from "./session.svelte";

function line(id: string, parentId: string | null = null) {
  return ConversationSchema.parse({ id, name: `name-${id}`, topic: "", created_at: 1, parent_id: parentId });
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

function purged() {
  return PurgeResultSchema.parse({ ok: true, purged: true });
}

/** A promise settled by hand, so a test can sit "in flight" on one line. */
function gate<T>(): { promise: Promise<T>; resolve: (value: T) => void } {
  let resolve: (value: T) => void = () => undefined;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

async function settle(): Promise<void> {
  await vi.waitFor(() => {
    expect(bulkJobs.active).toBe(false);
  });
}

function stubRoom() {
  return {
    loadConversations: vi.spyOn(room, "loadConversations").mockResolvedValue(undefined),
    refreshArchiveIfOpen: vi.spyOn(room, "refreshArchiveIfOpen").mockImplementation(() => undefined),
    loadArchived: vi.spyOn(room, "loadArchived").mockResolvedValue(undefined),
    notice: vi.spyOn(room, "showNotice").mockImplementation(() => undefined),
  };
}

describe("bulk jobs", () => {
  afterEach(async () => {
    await settle();
    bulkJobs.dismiss();
    vi.restoreAllMocks();
    room.conversations = [];
    room.archived = [];
    room.conversation = null;
  });

  it("archives deepest first, one line at a time, and clears itself with a notice", async () => {
    const lines = [line("root"), line("kid", "root"), line("solo")];
    room.conversations = lines;
    const stubs = stubRoom();
    const onDone = vi.fn();
    const archive = vi.spyOn(api, "archiveConversation").mockImplementation((id) => {
      expect(bulkJobs.status).toBe("running");
      return Promise.resolve(archived(id));
    });
    expect(bulkJobs.startBulkArchive(lines, onDone)).toBe(true);
    expect(onDone).toHaveBeenCalledTimes(1);
    expect(bulkJobs.total).toBe(3);
    await settle();
    expect(archive.mock.calls).toEqual([["kid"], ["root"], ["solo"]]);
    expect(bulkJobs.status).toBe("idle");
    expect(stubs.notice).toHaveBeenCalledWith("3 lines archived");
    expect(stubs.loadConversations).toHaveBeenCalled();
  });

  it("reports live progress and the line in hand", async () => {
    const lines = [line("a"), line("b")];
    room.conversations = lines;
    stubRoom();
    const first = gate<ReturnType<typeof archived>>();
    const second = gate<ReturnType<typeof archived>>();
    vi.spyOn(api, "archiveConversation")
      .mockReturnValueOnce(first.promise)
      .mockReturnValueOnce(second.promise);
    bulkJobs.startBulkArchive(lines);
    await vi.waitFor(() => {
      expect(bulkJobs.currentName).toBe("name-a");
    });
    expect(bulkJobs.completed).toBe(0);
    first.resolve(archived("a"));
    await vi.waitFor(() => {
      expect(bulkJobs.currentName).toBe("name-b");
    });
    expect(bulkJobs.completed).toBe(1);
    expect(bulkJobs.succeeded).toBe(1);
    second.resolve(archived("b"));
    await settle();
  });

  it("cancels between lines without touching the remaining ones", async () => {
    const lines = [line("a"), line("b"), line("c")];
    room.conversations = lines;
    const stubs = stubRoom();
    const first = gate<ReturnType<typeof archived>>();
    const archive = vi.spyOn(api, "archiveConversation").mockReturnValueOnce(first.promise);
    bulkJobs.startBulkArchive(lines);
    await vi.waitFor(() => {
      expect(archive).toHaveBeenCalledTimes(1);
    });
    bulkJobs.cancel();
    expect(bulkJobs.status).toBe("cancelling");
    expect(bulkJobs.cancelRequested).toBe(true);
    first.resolve(archived("a"));
    await vi.waitFor(() => {
      expect(bulkJobs.status).toBe("cancelled");
    });
    expect(archive).toHaveBeenCalledTimes(1);
    expect(bulkJobs.summary).toBe("Archived 1 of 3 lines (cancelled)");
    expect(stubs.loadConversations).toHaveBeenCalled();
    expect(stubs.refreshArchiveIfOpen).toHaveBeenCalled();
    bulkJobs.dismiss();
    expect(bulkJobs.status).toBe("idle");
  });

  it("collects failures without stopping the rest", async () => {
    const lines = [line("a"), line("b"), line("c")];
    room.conversations = lines;
    const stubs = stubRoom();
    vi.spyOn(api, "archiveConversation")
      .mockResolvedValueOnce(archived("a"))
      .mockRejectedValueOnce(new ApiError("line has uncommitted work", 409))
      .mockResolvedValueOnce(archived("c"));
    bulkJobs.startBulkArchive(lines);
    await vi.waitFor(() => {
      expect(bulkJobs.status).toBe("done");
    });
    expect(bulkJobs.succeeded).toBe(2);
    expect(bulkJobs.failed).toEqual(["name-b: line has uncommitted work"]);
    expect(bulkJobs.summary).toBe("Archived 2 of 3 lines · 1 failed");
    expect(stubs.notice).not.toHaveBeenCalled();
    bulkJobs.dismiss();
    expect(bulkJobs.failed).toEqual([]);
    expect(bulkJobs.total).toBe(0);
  });

  it("leaves the open line once it is archived", async () => {
    const lines = [line("open"), line("other")];
    room.conversations = lines;
    room.conversation = lines[0] ?? null;
    stubRoom();
    const leave = vi.spyOn(room, "leave").mockImplementation(() => undefined);
    vi.spyOn(api, "archiveConversation").mockImplementation((id) => Promise.resolve(archived(id)));
    bulkJobs.startBulkArchive(lines);
    await settle();
    expect(leave).toHaveBeenCalledTimes(1);
  });

  it("refuses a second job while one is running", async () => {
    const lines = [line("a"), line("b")];
    room.conversations = lines;
    const stubs = stubRoom();
    const first = gate<ReturnType<typeof archived>>();
    vi.spyOn(api, "archiveConversation").mockReturnValueOnce(first.promise);
    const purge = vi.spyOn(api, "purgeConversation");
    expect(bulkJobs.startBulkArchive(lines)).toBe(true);
    expect(bulkJobs.startBulkPurge([line("x"), line("y")])).toBe(false);
    expect(purge).not.toHaveBeenCalled();
    expect(stubs.notice).toHaveBeenCalledWith(expect.stringContaining("still running"), "error");
    expect(bulkJobs.kind).toBe("archive");
    vi.spyOn(api, "archiveConversation").mockResolvedValue(archived("b"));
    first.resolve(archived("a"));
    await settle();
  });

  it("purges children first, one line at a time, and refreshes the archive", async () => {
    const lines = [line("root"), line("kid", "root")];
    room.archived = lines;
    const stubs = stubRoom();
    const purge = vi.spyOn(api, "purgeConversation").mockImplementation(() => Promise.resolve(purged()));
    expect(bulkJobs.startBulkPurge(lines)).toBe(true);
    expect(bulkJobs.kind).toBe("purge");
    await settle();
    expect(purge.mock.calls).toEqual([["kid"], ["root"]]);
    expect(stubs.loadArchived).toHaveBeenCalled();
    expect(stubs.notice).toHaveBeenCalledWith("2 lines purged");
  });

  it("stops a purge on cancel and reports the true counts", async () => {
    const lines = [line("a"), line("b"), line("c")];
    room.archived = lines;
    stubRoom();
    const first = gate<ReturnType<typeof purged>>();
    const purge = vi.spyOn(api, "purgeConversation").mockReturnValueOnce(first.promise);
    bulkJobs.startBulkPurge(lines);
    await vi.waitFor(() => {
      expect(purge).toHaveBeenCalledTimes(1);
    });
    bulkJobs.cancel();
    first.resolve(purged());
    await vi.waitFor(() => {
      expect(bulkJobs.status).toBe("cancelled");
    });
    expect(purge).toHaveBeenCalledTimes(1);
    expect(bulkJobs.summary).toBe("Purged 1 of 3 lines (cancelled)");
  });

  it("finishes as done when the last line was already in flight at cancel", async () => {
    const lines = [line("a")];
    room.conversations = lines;
    stubRoom();
    const only = gate<ReturnType<typeof archived>>();
    vi.spyOn(api, "archiveConversation").mockReturnValueOnce(only.promise);
    bulkJobs.startBulkArchive(lines);
    await vi.waitFor(() => {
      expect(bulkJobs.currentName).toBe("name-a");
    });
    bulkJobs.cancel();
    only.resolve(archived("a"));
    await settle();
    expect(bulkJobs.status).toBe("idle");
  });

  describe("when the login changes", () => {
    afterEach(() => {
      clearStoredTokens();
      room.conversation = null;
    });

    async function interrupted(change: () => void): Promise<{ archived: number; left: number }> {
      const lines = [line("a"), line("b"), line("c")];
      room.conversations = lines;
      stubRoom();
      storeTokens("access", "refresh");
      const first = gate<ReturnType<typeof archived>>();
      const archive = vi.spyOn(api, "archiveConversation").mockReturnValueOnce(first.promise);
      const leave = vi.spyOn(room, "leave").mockImplementation(() => undefined);
      room.conversation = lines[0] ?? null;
      bulkJobs.startBulkArchive(lines);
      await vi.waitFor(() => {
        expect(archive).toHaveBeenCalledTimes(1);
      });
      change();
      first.resolve(archived("a"));
      await vi.waitFor(() => {
        expect(bulkJobs.status).toBe("idle");
      });
      return { archived: archive.mock.calls.length, left: leave.mock.calls.length };
    }

    it("drops the queued lines once the person signs out", async () => {
      const { archived, left } = await interrupted(() => {
        session.logout();
      });
      expect(archived).toBe(1);
      expect(left).toBe(0);
      expect(bulkJobs.failed).toEqual([]);
    });

    it("drops the queued lines when another tab signs in as someone else", async () => {
      const { archived } = await interrupted(() => {
        storeTokens("access-other", "refresh-other");
      });
      expect(archived).toBe(1);
    });
  });

  it("publishes counts and the final state without waiting on list reloads", async () => {
    const lines = [line("a"), line("b")];
    room.conversations = lines;
    stubRoom();
    const stuck = gate<undefined>();
    vi.spyOn(room, "loadConversations").mockReturnValue(stuck.promise);
    vi.spyOn(api, "archiveConversation")
      .mockResolvedValueOnce(archived("a"))
      .mockRejectedValueOnce(new ApiError("line has uncommitted work", 409));
    bulkJobs.startBulkArchive(lines);
    await vi.waitFor(() => {
      expect(bulkJobs.status).toBe("done");
    });
    expect(bulkJobs.completed).toBe(2);
    expect(bulkJobs.succeeded).toBe(1);
    stuck.resolve(undefined);
  });

  it("reaches cancelled even while a list reload is still pending", async () => {
    const lines = [line("a"), line("b")];
    room.conversations = lines;
    stubRoom();
    const stuck = gate<undefined>();
    vi.spyOn(room, "loadConversations").mockReturnValue(stuck.promise);
    const first = gate<ReturnType<typeof archived>>();
    vi.spyOn(api, "archiveConversation").mockReturnValueOnce(first.promise);
    bulkJobs.startBulkArchive(lines);
    await vi.waitFor(() => {
      expect(bulkJobs.currentName).toBe("name-a");
    });
    bulkJobs.cancel();
    first.resolve(archived("a"));
    await vi.waitFor(() => {
      expect(bulkJobs.status).toBe("cancelled");
    });
    expect(bulkJobs.summary).toBe("Archived 1 of 2 lines (cancelled)");
    stuck.resolve(undefined);
  });

  it("ignores cancel and dismiss when there is nothing to act on", () => {
    bulkJobs.cancel();
    bulkJobs.dismiss();
    expect(bulkJobs.status).toBe("idle");
    expect(bulkJobs.cancelRequested).toBe(false);
  });
});
