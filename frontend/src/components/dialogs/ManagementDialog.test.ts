import { mount, unmount } from "svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ManagementDialog from "./ManagementDialog.svelte";
import { api } from "../../lib/api";
import { orchestratorApi } from "../../lib/orchestrator-api";
import { hierarchyApi } from "../../lib/hierarchy-api";
import { ConversationDetailSchema } from "../../lib/contracts";
import { room } from "../../state/room.svelte";

beforeEach(() => {
  vi.spyOn(api, "presets").mockResolvedValue([]);
});

function detailWith(parentId: string | null) {
  return ConversationDetailSchema.parse({
    conversation: {
      id: "child",
      name: "Child",
      topic: "",
      created_at: 1,
      parent_id: parentId,
    },
    messages: [],
    attachments: [],
  });
}

describe("management dialog captain control", () => {
  it("shows the saved captain mode on mount and after reopening", async () => {
    const initial = detailWith(null);
    let persisted = initial;
    vi.spyOn(api, "conversation").mockImplementation(() => Promise.resolve(persisted));
    vi.spyOn(hierarchyApi, "lead").mockResolvedValue({ attachment_id: null });
    vi.spyOn(room, "loadConversations").mockResolvedValue();
    const save = vi.spyOn(orchestratorApi, "setStyle").mockImplementation((_id, style) => {
      persisted = { ...initial, conversation: { ...initial.conversation, ...style } };
      return Promise.resolve(persisted.conversation);
    });

    for (const [label, nextValue] of [
      ["Coordination only", "true"],
      ["Can edit & delegate", "false"],
      ["Coordination only", null],
    ] as const) {
      const dialog = mount(ManagementDialog, {
        target: document.body,
        props: { conversation: initial.conversation, close: vi.fn() },
      });
      try {
        const select = await vi.waitFor(() => {
          const mode = document.querySelector("#captainMode");
          if (!(mode instanceof HTMLSelectElement)) throw new Error("missing captain mode");
          return mode;
        });
        expect(select.selectedIndex !== -1).toBe(true);
        expect(select.options[select.selectedIndex]?.text).toBe(label);
        if (nextValue !== null) {
          select.value = nextValue;
          select.dispatchEvent(new Event("change", { bubbles: true }));
          [...document.querySelectorAll("button")]
            .find((button) => button.textContent.trim() === "save captain policy")
            ?.click();
          await vi.waitFor(() => {
            expect(document.body.textContent).toContain("captain policy saved");
          });
          expect(save).toHaveBeenLastCalledWith(
            initial.conversation.id,
            expect.objectContaining({ captain_can_implement: nextValue === "true" }),
          );
        }
      } finally {
        await unmount(dialog);
      }
    }
  });

  it("appoints the chosen live process as captain", async () => {
    vi.spyOn(api, "conversation").mockResolvedValue(detailWith(null));
    vi.spyOn(hierarchyApi, "lead").mockResolvedValue({ attachment_id: null });
    const appoint = vi.spyOn(hierarchyApi, "appoint").mockResolvedValue({ attachment_id: "att-1" });
    room.attachments = [
      {
        id: "att-1",
        conv_id: "child",
        name: "sol",
        adapter: "codex",
        command: [],
        cwd: "/",
        status: "running",
        last_seen: 0,
        created_at: 1,
        cli_session: null,
        cwd_git: null,
      },
    ];
    const dialog = mount(ManagementDialog, {
      target: document.body,
      props: { conversation: detailWith(null).conversation, close: vi.fn() },
    });
    try {
      await vi.waitFor(() => {
        expect(document.querySelector("#captain")).not.toBeNull();
      });
      const select = document.querySelector("#captain");
      if (!(select instanceof HTMLSelectElement)) throw new Error("no captain select");
      select.value = "att-1";
      select.dispatchEvent(new Event("change"));
      const button = [...document.querySelectorAll("button")].find((b) =>
        b.textContent.includes("appoint captain"),
      );
      if (!button) throw new Error("no appoint button");
      button.click();
      await vi.waitFor(() => {
        expect(appoint).toHaveBeenCalledWith("child", "att-1", {
          captain_mode: "orchestrator",
          default_review_policy: "captain",
          captain_can_implement: false,
          default_verification_scope: "full_integration",
          min_verification_scope: "affected_checks",
          min_review_policy: "none",
          require_new_tests: false,
        });
      });
    } finally {
      await unmount(dialog);
    }
  });

  it("sends the unsaved captain style with the appointment", async () => {
    vi.spyOn(api, "conversation").mockResolvedValue(detailWith(null));
    vi.spyOn(hierarchyApi, "lead").mockResolvedValue({ attachment_id: null });
    const appoint = vi.spyOn(hierarchyApi, "appoint").mockResolvedValue({ attachment_id: "att-1" });
    const save = vi.spyOn(orchestratorApi, "setStyle");
    room.attachments = [
      {
        id: "att-1",
        conv_id: "child",
        name: "sol",
        adapter: "codex",
        command: [],
        cwd: "/",
        status: "running",
        last_seen: 0,
        created_at: 1,
        cli_session: null,
        cwd_git: null,
      },
    ];
    const dialog = mount(ManagementDialog, {
      target: document.body,
      props: { conversation: detailWith(null).conversation, close: vi.fn() },
    });
    try {
      await vi.waitFor(() => {
        expect(document.querySelector("#defaultReviewPolicy")).not.toBeNull();
        expect(document.querySelector("#captainStyle")).toBeNull();
      });
      expect(document.body.textContent).toContain("save captain policy");
      const choices: [string, string][] = [
        ["#captain", "att-1"],
        ["#captainMode", "true"],
        ["#defaultReviewPolicy", "none"],
        ["#minimumReviewPolicy", "captain"],
        ["#defaultVerification", "visual_manual"],
        ["#minimumVerification", "full_integration"],
      ];
      for (const [id, value] of choices) {
        const field = document.querySelector(id);
        if (!(field instanceof HTMLSelectElement)) throw new Error(`missing ${id}`);
        field.value = value;
        field.dispatchEvent(new Event("change", { bubbles: true }));
      }
      document.querySelector<HTMLInputElement>("#requireNewTests")?.click();
      document.querySelector<HTMLButtonElement>("#appointCaptain")?.click();
      await vi.waitFor(() => {
        expect(appoint).toHaveBeenCalledWith("child", "att-1", {
          captain_mode: "orchestrator",
          default_review_policy: "captain",
          captain_can_implement: true,
          default_verification_scope: "full_integration",
          min_verification_scope: "full_integration",
          min_review_policy: "captain",
          require_new_tests: true,
        });
      });
      expect(save).not.toHaveBeenCalled();
    } finally {
      await unmount(dialog);
    }
  });
});

afterEach(() => {
  vi.restoreAllMocks();
  room.conversations = [];
  room.conversation = null;
});

describe("management dialog parent control", () => {
  it("offers only unlink once a parent is set, and never re-points it", async () => {
    vi.spyOn(api, "conversation").mockResolvedValue(detailWith("parent"));
    vi.spyOn(hierarchyApi, "lead").mockResolvedValue({ attachment_id: null });
    const saveParent = vi.spyOn(hierarchyApi, "setParent").mockResolvedValue({
      id: "child",
      name: "Child",
      topic: "",
      created_at: 1,
      archived_at: null,
      live_count: 0,
      parent_id: null,
    });
    vi.spyOn(room, "loadConversations").mockResolvedValue();
    const component = mount(ManagementDialog, {
      target: document.body,
      props: { conversation: detailWith("parent").conversation, close: vi.fn() },
    });
    try {
      await vi.waitFor(() => {
        expect(document.body.textContent).toContain("unlink parent");
      });
      expect(document.querySelector("#parentLine")).toBeNull();
      expect(document.querySelector("#captainStyle")).toBeNull();
      expect([...document.querySelectorAll("button")].some((b) => b.textContent === "save parent")).toBe(
        false,
      );
      const unlink = [...document.querySelectorAll("button")].find(
        (button) => button.textContent === "unlink parent",
      );
      unlink?.click();
      await vi.waitFor(() => {
        expect(saveParent).toHaveBeenCalledWith("child", null);
      });
    } finally {
      await unmount(component);
    }
  });

  it("sets a parent for an independent line", async () => {
    vi.spyOn(api, "conversation").mockResolvedValue(detailWith(null));
    vi.spyOn(hierarchyApi, "lead").mockResolvedValue({ attachment_id: null });
    const saveParent = vi.spyOn(hierarchyApi, "setParent").mockResolvedValue({
      id: "child",
      name: "Child",
      topic: "",
      created_at: 1,
      archived_at: null,
      live_count: 0,
      parent_id: "parent",
    });
    vi.spyOn(room, "loadConversations").mockResolvedValue();
    room.conversations = [detailWith(null).conversation].map((c) => ({ ...c, id: "parent", name: "Parent" }));
    const component = mount(ManagementDialog, {
      target: document.body,
      props: { conversation: detailWith(null).conversation, close: vi.fn() },
    });
    try {
      await vi.waitFor(() => {
        expect(document.querySelector("#parentLine")).not.toBeNull();
      });
      const select = document.querySelector("#parentLine");
      if (!(select instanceof HTMLSelectElement)) throw new Error("missing parent select");
      select.value = "parent";
      select.dispatchEvent(new Event("change", { bubbles: true }));
      const save = [...document.querySelectorAll("button")].find(
        (button) => button.textContent === "save parent",
      );
      save?.click();
      await vi.waitFor(() => {
        expect(saveParent).toHaveBeenCalledWith("child", "parent");
      });
    } finally {
      await unmount(component);
    }
  });

  it("does not offer empty replacement values when management failed to load", async () => {
    vi.spyOn(api, "conversation").mockRejectedValue(new Error("offline"));
    const component = mount(ManagementDialog, {
      target: document.body,
      props: { conversation: detailWith("parent").conversation, close: vi.fn() },
    });
    try {
      await vi.waitFor(() => {
        expect(document.body.textContent).toContain("could not load management");
      });
      expect(document.querySelector("#parentLine")).toBeNull();
    } finally {
      await unmount(component);
    }
  });

  it("switches across General, Cron Jobs, Notifications, and Bridge tabs", async () => {
    vi.spyOn(api, "conversation").mockResolvedValue(detailWith(null));
    vi.spyOn(hierarchyApi, "lead").mockResolvedValue({ attachment_id: null });
    const component = mount(ManagementDialog, {
      target: document.body,
      props: { conversation: detailWith(null).conversation, close: vi.fn() },
    });
    try {
      const tabs = [...document.querySelectorAll<HTMLButtonElement>("[role='tab']")];
      expect(tabs.map((tab) => tab.textContent.trim())).toEqual([
        "General",
        "Cron Jobs",
        "Notifications",
        "Bridge",
      ]);
      tabs[0]?.focus();
      tabs[0]?.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true }));
      await vi.waitFor(() => {
        expect(document.querySelector("#mgmt-tab-cron")?.getAttribute("aria-selected")).toBe("true");
        expect(document.querySelector("#mgmt-panel-cron")).not.toBeNull();
      });
      document.querySelector<HTMLButtonElement>("#mgmt-tab-notifications")?.click();
      await vi.waitFor(() => {
        expect(document.querySelector("#mgmt-panel-notifications")).not.toBeNull();
      });
      document.querySelector<HTMLButtonElement>("#mgmt-tab-bridge")?.click();
      await vi.waitFor(() => {
        expect(document.querySelector("#mgmt-panel-bridge")).not.toBeNull();
      });
    } finally {
      await unmount(component);
    }
  });
});
