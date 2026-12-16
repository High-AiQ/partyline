import { mount, unmount } from "svelte";
import { afterEach, describe, expect, it, vi } from "vitest";
import PurgeAllDialog from "./PurgeAllDialog.svelte";
import { api } from "../../lib/api";
import { bulkJobs } from "../../state/bulk-jobs.svelte";
import { room } from "../../state/room.svelte.js";
import type { Conversation } from "../../lib/contracts";

function makeConv(id: string, name: string): Conversation {
  return {
    id,
    name,
    topic: "",
    created_at: 100,
    archived_at: 200,
    live_count: 0,
  };
}

function clickPurge(): void {
  const button = [...document.querySelectorAll("button")].find((b) => b.textContent.includes("purge all"));
  if (!(button instanceof HTMLButtonElement)) throw new Error("missing purge all button");
  button.click();
}

describe("PurgeAllDialog", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    document.body.replaceChildren();
  });

  it("renders confirmation text with count, names, and permanent deletion warning", async () => {
    const convs = [makeConv("c1", "First Line"), makeConv("c2", "Second Line")];
    const close = vi.fn();
    const dialog = mount(PurgeAllDialog, {
      target: document.body,
      props: { conversations: convs, close },
    });

    try {
      const text = document.body.textContent;
      expect(text).toContain("2 archived lines");
      expect(text).toContain("First Line");
      expect(text).toContain("Second Line");
      expect(text.toLowerCase()).toContain("messages, files, and worktrees are deleted and cannot be undone");
    } finally {
      await unmount(dialog);
    }
  });

  it("hands several lines to the background job and closes at once", async () => {
    const convs = [makeConv("c1", "First Line"), makeConv("c2", "Second Line")];
    const close = vi.fn();
    const start = vi.spyOn(bulkJobs, "startBulkPurge").mockReturnValue(true);
    const purgeAll = vi.spyOn(api, "purgeArchivedConversations");
    const dialog = mount(PurgeAllDialog, {
      target: document.body,
      props: { conversations: convs, close },
    });

    try {
      clickPurge();
      await vi.waitFor(() => {
        expect(close).toHaveBeenCalledTimes(1);
      });
      expect(start).toHaveBeenCalledWith(convs);
      expect(purgeAll).not.toHaveBeenCalled();
    } finally {
      await unmount(dialog);
    }
  });

  it("deletes a single line in the dialog without a background job", async () => {
    const convs = [makeConv("c1", "First Line")];
    const close = vi.fn();
    const start = vi.spyOn(bulkJobs, "startBulkPurge");
    const purge = vi.spyOn(api, "purgeConversation").mockResolvedValue({ ok: true, purged: true });
    const loadArchivedSpy = vi.spyOn(room, "loadArchived").mockResolvedValue();
    const noticeSpy = vi.spyOn(room, "showNotice").mockReturnValue();
    const dialog = mount(PurgeAllDialog, {
      target: document.body,
      props: { conversations: convs, close },
    });

    try {
      clickPurge();
      await vi.waitFor(() => {
        expect(noticeSpy).toHaveBeenCalledWith("purged 1 line");
      });
      expect(purge).toHaveBeenCalledWith("c1");
      expect(close).toHaveBeenCalledTimes(1);
      expect(loadArchivedSpy).toHaveBeenCalledTimes(1);
      expect(start).not.toHaveBeenCalled();
    } finally {
      await unmount(dialog);
    }
  });
});
