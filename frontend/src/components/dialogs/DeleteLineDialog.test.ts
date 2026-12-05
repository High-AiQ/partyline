import { mount, unmount } from "svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { MockInstance } from "vitest";
import DeleteLineDialog from "./DeleteLineDialog.svelte";
import { api } from "../../lib/api";
import { ConversationDetailSchema, ConversationSchema } from "../../lib/contracts";
import { eraseConversation, erasePreview } from "../../lib/erase-api";
import { room } from "../../state/room.svelte";

vi.mock("../../lib/erase-api", () => ({
  eraseConversation: vi.fn(),
  erasePreview: vi.fn(),
}));

const erase = vi.mocked(eraseConversation);
const preview = vi.mocked(erasePreview);

function line(id: string, parentId: string | null) {
  return ConversationSchema.parse({ id, name: id, topic: "", created_at: 1, parent_id: parentId });
}

function detail(id: string) {
  return ConversationDetailSchema.parse({
    conversation: line(id, null),
    messages: [],
    attachments: [],
  });
}

function clean(ids: string[]) {
  return { lines: ids.map((id) => ({ id, name: id, git: null })) };
}

async function confirm(name: string): Promise<HTMLButtonElement> {
  const input = await vi.waitFor(() => {
    if (document.body.textContent.includes("checking what will be lost")) throw new Error("still checking");
    const el = document.querySelector("#confirmPhrase");
    if (!(el instanceof HTMLInputElement)) throw new Error("no confirm input");
    return el;
  });
  input.value = name;
  input.dispatchEvent(new Event("input"));
  return vi.waitFor(() => {
    const el = [...document.querySelectorAll("button")].find((b) => b.textContent.includes("delete forever"));
    if (!el || el.disabled) throw new Error("button not ready");
    return el;
  });
}

function open(conversation: ReturnType<typeof line>) {
  return mount(DeleteLineDialog, { target: document.body, props: { conversation, close: vi.fn() } });
}

let archivedLines: ReturnType<typeof line>[] = [];

describe("delete line dialog", () => {
  let archive: MockInstance<typeof api.archiveConversation>;

  beforeEach(() => {
    vi.spyOn(api, "conversation").mockImplementation((id) => Promise.resolve(detail(id)));
    archivedLines = [];
    vi.spyOn(api, "conversations").mockImplementation(() => Promise.resolve(archivedLines));
    vi.spyOn(room, "loadConversations").mockResolvedValue(undefined);
    archive = vi.spyOn(api, "archiveConversation");
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.clearAllMocks();
    document.body.innerHTML = "";
    room.notice = null;
  });

  it("erases the whole tree for good from one checkbox, never archiving", async () => {
    room.conversations = [line("root", null), line("kid", "root"), line("grandkid", "kid")];
    preview.mockResolvedValue(clean(["root", "kid", "grandkid"]));
    erase.mockResolvedValue({ ok: true, purged: ["grandkid", "kid", "root"], worktrees_kept: [] });
    const dialog = open(line("root", null));
    try {
      await vi.waitFor(() => {
        expect(document.querySelector(".dialog-check input")).not.toBeNull();
      });
      expect(document.body.textContent).toContain("also permanently delete its 2 child lines");
      const box = document.querySelector(".dialog-check input");
      if (!(box instanceof HTMLInputElement)) throw new Error("no checkbox");
      box.click();
      await vi.waitFor(() => {
        expect(preview).toHaveBeenCalledTimes(2);
      });
      const button = await confirm("root");
      button.click();
      await vi.waitFor(() => {
        expect(erase).toHaveBeenCalledWith("root", true);
      });
      await vi.waitFor(() => {
        expect(room.notice).not.toBeNull();
      });
      expect(archive).not.toHaveBeenCalled();
      expect(room.notice?.message).toBe("line deleted permanently");
    } finally {
      void unmount(dialog);
    }
  });

  it("keeps the confirmation away while the preview for a changed target set loads", async () => {
    room.conversations = [line("root", null), line("kid", "root")];
    let release: (value: ReturnType<typeof clean>) => void = () => undefined;
    preview.mockResolvedValueOnce(clean(["root"]));
    preview.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          release = resolve;
        }),
    );
    const dialog = open(line("root", null));
    try {
      await confirm("root");
      const box = document.querySelector(".dialog-check input");
      if (!(box instanceof HTMLInputElement)) throw new Error("no checkbox");
      box.click();
      await vi.waitFor(() => {
        expect(document.body.textContent).toContain("checking what will be lost");
      });
      expect(
        [...document.querySelectorAll("button")].some((b) => b.textContent.includes("delete forever")),
      ).toBe(false);
      release(clean(["root", "kid"]));
      await confirm("root");
      expect(document.body.textContent).not.toContain("checking what will be lost");
    } finally {
      void unmount(dialog);
    }
  });

  it("offers an archived child line, previews it, and erases it only when asked", async () => {
    room.conversations = [line("root", null)];
    archivedLines = [line("old", "root")];
    preview.mockResolvedValue(clean(["root"]));
    erase.mockResolvedValue({ ok: true, purged: ["old", "root"], worktrees_kept: [] });
    const dialog = open(line("root", null));
    try {
      await vi.waitFor(() => {
        expect(document.body.textContent).toContain("also permanently delete its 1 child line (1 archived)");
      });
      const box = document.querySelector(".dialog-check input");
      if (!(box instanceof HTMLInputElement)) throw new Error("no checkbox");
      box.click();
      await vi.waitFor(() => {
        expect(preview).toHaveBeenCalledWith("root", true);
      });
      (await confirm("root")).click();
      await vi.waitFor(() => {
        expect(erase).toHaveBeenCalledWith("root", true);
      });
    } finally {
      void unmount(dialog);
    }
  });

  it("says plainly on the button that deleting cannot be undone", async () => {
    room.conversations = [line("solo", null)];
    preview.mockResolvedValue(clean(["solo"]));
    const dialog = open(line("solo", null));
    try {
      const button = await confirm("solo");
      expect(button.textContent).toContain("delete forever");
      expect(button.textContent).toContain("cannot be undone");
      expect(document.body.textContent).toContain("permanently erases");
    } finally {
      void unmount(dialog);
    }
  });

  it("shows uncommitted changes and unmerged commits before confirming", async () => {
    room.conversations = [line("solo", null)];
    preview.mockResolvedValue({
      lines: [
        {
          id: "solo",
          name: "solo",
          git: {
            unmerged_commits: ["abc one", "def two"],
            commits_truncated: false,
            tracked: { count: 2 },
            untracked: { count: 1 },
          },
        },
      ],
    });
    const dialog = open(line("solo", null));
    try {
      await vi.waitFor(() => {
        expect(document.body.textContent).toContain("unsaved work that will be lost");
      });
      expect(document.body.textContent).toContain("3 uncommitted files");
      expect(document.body.textContent).toContain("2 commits not merged");
    } finally {
      void unmount(dialog);
    }
  });

  it("stays quiet about unsaved work when the line has none", async () => {
    room.conversations = [line("solo", null)];
    preview.mockResolvedValue(clean(["solo"]));
    const dialog = open(line("solo", null));
    try {
      await confirm("solo");
      expect(document.body.textContent).not.toContain("unsaved work");
      expect(document.body.textContent).not.toContain("could not check");
    } finally {
      void unmount(dialog);
    }
  });

  it("still lets the person delete when the unsaved-work check fails", async () => {
    room.conversations = [line("solo", null)];
    preview.mockRejectedValue(new Error("too many files"));
    erase.mockResolvedValue({ ok: true, purged: ["solo"], worktrees_kept: [] });
    const dialog = open(line("solo", null));
    try {
      const button = await confirm("solo");
      expect(document.body.textContent).toContain("could not check for unsaved work");
      button.click();
      await vi.waitFor(() => {
        expect(erase).toHaveBeenCalledWith("solo", false);
      });
    } finally {
      void unmount(dialog);
    }
  });

  it("leaves the open line when it was erased as a child, and names a kept worktree", async () => {
    room.conversations = [line("root", null), line("kid", "root")];
    preview.mockResolvedValue(clean(["root", "kid"]));
    erase.mockResolvedValue({
      ok: true,
      purged: ["kid", "root"],
      worktrees_kept: [{ id: "kid", reason: "unmerged commits" }],
    });
    const leave = vi.spyOn(room, "leave").mockImplementation(() => undefined);
    room.conversation = line("kid", "root");
    const dialog = open(line("root", null));
    try {
      await vi.waitFor(() => {
        expect(document.querySelector(".dialog-check input")).not.toBeNull();
      });
      const box = document.querySelector(".dialog-check input");
      if (!(box instanceof HTMLInputElement)) throw new Error("no checkbox");
      box.click();
      await vi.waitFor(() => {
        expect(preview).toHaveBeenCalledTimes(2);
      });
      const button = await confirm("root");
      button.click();
      await vi.waitFor(() => {
        expect(room.notice).not.toBeNull();
      });
      expect(leave).toHaveBeenCalled();
      expect(room.notice?.message).toBe("line deleted permanently; a worktree was kept (unmerged commits)");
    } finally {
      void unmount(dialog);
    }
  });
});
