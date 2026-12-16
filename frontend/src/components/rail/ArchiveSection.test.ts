import { mount, unmount } from "svelte";
import { afterEach, describe, expect, it, vi } from "vitest";
import ArchiveSection from "./ArchiveSection.svelte";
import { api } from "../../lib/api";
import { bulkJobs } from "../../state/bulk-jobs.svelte";
import { room } from "../../state/room.svelte.js";

afterEach(() => {
  room.archived = [];
  document.body.replaceChildren();
});

describe("ArchiveSection purge all control", () => {
  it("is disabled when nothing is archived", async () => {
    room.archived = [];
    const section = mount(ArchiveSection, {
      target: document.body,
      props: {
        onpurge: vi.fn(),
        onpurgeall: vi.fn(),
      },
    });
    try {
      const button = document.querySelector("#purgeAllArchived");
      expect(button).toBeInstanceOf(HTMLButtonElement);
      if (!(button instanceof HTMLButtonElement)) throw new Error("missing button");
      expect(button.disabled).toBe(true);
    } finally {
      await unmount(section);
    }
  });

  it("is enabled when archived lines exist and triggers onpurgeall when clicked", async () => {
    room.archived = [
      {
        id: "archived-1",
        name: "Old Project",
        topic: "",
        created_at: 1,
        archived_at: 10,
        live_count: 0,
      },
    ];
    const onpurgeall = vi.fn();
    const section = mount(ArchiveSection, {
      target: document.body,
      props: {
        onpurge: vi.fn(),
        onpurgeall,
      },
    });
    try {
      const button = document.querySelector("#purgeAllArchived");
      expect(button).toBeInstanceOf(HTMLButtonElement);
      if (!(button instanceof HTMLButtonElement)) throw new Error("missing button");
      expect(button.disabled).toBe(false);
      button.click();
      expect(onpurgeall).toHaveBeenCalledTimes(1);
    } finally {
      await unmount(section);
    }
  });
});

describe("ArchiveSection while a bulk purge runs", () => {
  it("locks restore, delete forever and purge all until the purge ends", async () => {
    const rows = ["one", "two"].map((id) => ({
      id,
      name: `Old ${id}`,
      topic: "",
      created_at: 1,
      archived_at: 10,
      live_count: 0,
    }));
    room.archived = rows;
    vi.spyOn(room, "loadArchived").mockResolvedValue(undefined);
    vi.spyOn(room, "showNotice").mockImplementation(() => undefined);
    let release: () => void = () => undefined;
    const held = new Promise<{ ok: true; purged: true }>((done) => {
      release = () => {
        done({ ok: true, purged: true });
      };
    });
    vi.spyOn(api, "purgeConversation")
      .mockReturnValueOnce(held)
      .mockResolvedValue({ ok: true, purged: true });
    const section = mount(ArchiveSection, {
      target: document.body,
      props: { onpurge: vi.fn(), onpurgeall: vi.fn() },
    });
    try {
      const disabled = (selector: string): boolean[] =>
        [...document.querySelectorAll(selector)].map(
          (each) => each instanceof HTMLButtonElement && each.disabled,
        );
      expect(disabled(".restore")).toEqual([false, false]);
      bulkJobs.startBulkPurge(rows);
      await vi.waitFor(() => {
        expect(disabled(".restore")).toEqual([true, true]);
      });
      expect(disabled(".purge")).toEqual([true, true]);
      expect(disabled("#purgeAllArchived")).toEqual([true]);
      release();
      await vi.waitFor(() => {
        expect(bulkJobs.active).toBe(false);
      });
      await vi.waitFor(() => {
        expect(disabled(".restore")).toEqual([false, false]);
      });
    } finally {
      await unmount(section);
      vi.restoreAllMocks();
    }
  });
});
