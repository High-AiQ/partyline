import { mount, unmount, tick } from "svelte";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, ApiError } from "../../lib/api";
import { ConversationSchema } from "../../lib/contracts";
import { orchestratorApi } from "../../lib/orchestrator-api";
import { PresetSchema } from "../../lib/preset-contracts";
import CaptainStyleSection from "./CaptainStyleSection.svelte";
import TaskHistorySetting from "./TaskHistorySetting.svelte";
import TaskStatusChip from "../rail/TaskStatusChip.svelte";
import TaskLineHeader from "../chat/TaskLineHeader.svelte";
import { room } from "../../state/room.svelte";

const root = ConversationSchema.parse({ id: "root", name: "Root", topic: "", created_at: 1 });
const reviewer = PresetSchema.parse({
  id: "reviewer",
  title: "Independent reviewer",
  name: "inspector",
  adapter: "codex",
  command: "codex",
  created_at: 1,
  can_manage: true,
});
const implementer = { ...reviewer, id: "builder", name: "builder", title: "Builder", can_manage: false };

function select(id: string, value: string): void {
  const field = document.querySelector(id);
  if (!(field instanceof HTMLSelectElement)) throw new Error(`missing ${id}`);
  field.value = value;
  field.dispatchEvent(new Event("change", { bubbles: true }));
}

afterEach(() => {
  vi.restoreAllMocks();
  room.conversations = [];
  room.conversation = null;
  document.body.replaceChildren();
});

describe("orchestrator controls", () => {
  it("loads presets and saves the effective captain policy", async () => {
    vi.spyOn(api, "presets").mockResolvedValue([
      implementer,
      reviewer,
      { ...implementer, id: "emitter", name: "emitter", title: "Emitter", emitter: true },
    ]);
    const updated = { ...root, captain_mode: "orchestrator" as const, default_review_policy: "inspector" };
    const save = vi.spyOn(orchestratorApi, "setStyle").mockResolvedValue(updated);
    const onupdate = vi.fn().mockResolvedValue(undefined);
    const component = mount(CaptainStyleSection, {
      target: document.body,
      props: {
        conversation: root,
        review: "captain",
        showSave: true,
        onupdate,
      },
    });
    try {
      await tick();
      expect(document.querySelector("#captainStyle")).toBeNull();
      await tick();
      await vi.waitFor(() => {
        expect(document.body.textContent).toContain("Independent reviewer");
      });
      const review = document.querySelector<HTMLSelectElement>("#defaultReviewPolicy");
      const floor = document.querySelector<HTMLSelectElement>("#minimumReviewPolicy");
      expect(review?.value).toBe("captain");
      expect(Array.from(review?.options ?? [], (option) => option.value)).toEqual([
        "none",
        "captain",
        "inspector",
      ]);
      expect(Array.from(floor?.options ?? [], (option) => [option.value, option.text])).toEqual([
        ["none", "No review required"],
        ["captain", "Review required (captain or separate reviewer)"],
        ["preset", "Separate reviewer required"],
      ]);
      select("#defaultReviewPolicy", "none");
      await tick();
      select("#minimumReviewPolicy", "captain");
      await tick();
      expect(review?.value).toBe("captain");
      select("#minimumReviewPolicy", "preset");
      await tick();
      expect(review?.value).toBe("inspector");
      select("#captainMode", "true");
      select("#defaultVerification", "affected_checks");
      select("#minimumVerification", "affected_checks");
      const requireTests = document.querySelector<HTMLInputElement>("#requireNewTests");
      if (!requireTests) throw new Error("missing require new tests toggle");
      requireTests.click();
      document.querySelector<HTMLButtonElement>("button")?.click();
      await vi.waitFor(() => {
        expect(save).toHaveBeenCalledWith("root", {
          captain_mode: "orchestrator",
          default_review_policy: "inspector",
          captain_can_implement: true,
          default_verification_scope: "affected_checks",
          min_verification_scope: "affected_checks",
          min_review_policy: "preset",
          require_new_tests: true,
        });
      });
      await vi.waitFor(() => {
        expect(onupdate).toHaveBeenCalledWith(updated);
      });
    } finally {
      await unmount(component);
    }
  });

  it("keeps the saved review option and normalizes a legacy floor", async () => {
    vi.spyOn(api, "presets").mockResolvedValue([reviewer, implementer]);
    const conversation = ConversationSchema.parse({
      ...root,
      default_review_policy: "builder",
      min_review_policy: "former-reviewer",
    });
    const component = mount(CaptainStyleSection, {
      target: document.body,
      props: { conversation, review: "builder", showSave: true, onupdate: vi.fn() },
    });
    try {
      await vi.waitFor(() => {
        expect(document.body.textContent).toContain("Independent reviewer");
      });
      expect(document.querySelector<HTMLSelectElement>("#minimumReviewPolicy")?.value).toBe("preset");
      const selected = document.querySelector<HTMLSelectElement>("#defaultReviewPolicy")?.selectedOptions[0];
      expect(selected?.value).toBe("builder");
    } finally {
      await unmount(component);
    }
  });

  it("explains how to satisfy a separate reviewer floor when no reviewer preset exists", async () => {
    vi.spyOn(api, "presets").mockResolvedValue([implementer]);
    const component = mount(CaptainStyleSection, {
      target: document.body,
      props: { conversation: root, review: "none", showSave: true, onupdate: vi.fn() },
    });
    try {
      await vi.waitFor(() => {
        expect(document.querySelector<HTMLSelectElement>("#minimumReviewPolicy")?.disabled).toBe(false);
      });
      select("#minimumReviewPolicy", "preset");
      await tick();
      expect(document.querySelector("#reviewerPresetHint")?.textContent).toContain(
        "Add a preset that can manage a line to use this floor.",
      );
      expect(document.querySelector<HTMLButtonElement>("button")?.disabled).toBe(true);
    } finally {
      await unmount(component);
    }
  });

  it("loads retention off and restores it when a toggle write fails", async () => {
    vi.spyOn(orchestratorApi, "history").mockResolvedValue({ enabled: false });
    const save = vi.spyOn(orchestratorApi, "setHistory").mockRejectedValue(new ApiError("cannot save", 500));
    const component = mount(TaskHistorySetting, { target: document.body });
    try {
      const checkbox = document.querySelector<HTMLInputElement>("#autoCleanTaskHistory");
      if (!checkbox) throw new Error("missing toggle");
      await vi.waitFor(() => {
        expect(checkbox.disabled).toBe(false);
      });
      expect(checkbox.checked).toBe(false);
      checkbox.click();
      await vi.waitFor(() => {
        expect(document.body.textContent).toContain("cannot save");
      });
      expect(save).toHaveBeenCalledWith(true);
      expect(checkbox.checked).toBe(false);
      save.mockResolvedValue({ enabled: true });
      checkbox.click();
      await vi.waitFor(() => {
        expect(checkbox.disabled).toBe(false);
      });
      expect(checkbox.checked).toBe(true);
    } finally {
      await unmount(component);
    }
  });

  it.each(["implementing", "idle", "in_review", "approved", "done", "blocked"] as const)(
    "renders %s and live task participants",
    async (status) => {
      const line = {
        ...root,
        id: "task",
        task_status: status,
        task_round: 7,
        task_root_name: "Root",
        task_implementer_name: "builder",
        task_reviewer_name: "inspector",
      };
      room.conversation = line;
      room.conversations = [line];
      const chip = mount(TaskStatusChip, { target: document.body, props: { status, round: 7 } });
      const header = mount(TaskLineHeader, { target: document.body });
      try {
        expect(document.querySelector(".task-status")?.textContent).toContain(
          status === "in_review" ? "in review · round 7" : status,
        );
        expect(document.querySelector("#task-header")?.textContent.replace(/\s+/g, " ")).toContain(
          "task of «Root» · implementer: builder · reviewer: inspector",
        );
        room.conversations = [{ ...line, task_reviewer_name: "inspector-2" }];
        await tick();
        expect(document.querySelector("#task-header")?.textContent.replace(/\s+/g, " ")).toContain(
          "inspector-2",
        );
      } finally {
        await unmount(chip);
        await unmount(header);
      }
    },
  );

  it("offers restart reviewer only while a task is in review and posts the action", async () => {
    const restart = vi.spyOn(orchestratorApi, "restartReviewer").mockResolvedValue({ conv_id: "task" });
    const line = { ...root, id: "task", task_status: "in_review" as const, task_round: 2 };
    room.conversation = line;
    room.conversations = [line];
    const header = mount(TaskLineHeader, { target: document.body });
    try {
      const button = document.querySelector("#restart-reviewer");
      if (!(button instanceof HTMLButtonElement)) throw new Error("missing restart button");
      button.click();
      await tick();
      expect(restart).toHaveBeenCalledWith("task");
      room.conversations = [{ ...line, task_status: "approved" as const }];
      await tick();
      expect(document.querySelector("#restart-reviewer")).toBeNull();
    } finally {
      await unmount(header);
    }
  });

  it("lists the reviewed repositories only when a review covers several", async () => {
    const line = {
      ...root,
      id: "task",
      task_status: "in_review" as const,
      task_repositories: ["/repos/platform@aaaaaaaaaaaa", "/repos/backend@bbbbbbbbbbbb"],
    };
    room.conversation = line;
    room.conversations = [line];
    const header = mount(TaskLineHeader, { target: document.body });
    try {
      expect(document.querySelector("#task-repositories")?.textContent).toContain(
        "/repos/backend@bbbbbbbbbbbb",
      );
      room.conversations = [{ ...line, task_repositories: ["/repos/platform@aaaaaaaaaaaa"] }];
      await tick();
      expect(document.querySelector("#task-repositories")).toBeNull();
    } finally {
      await unmount(header);
    }
  });
});
