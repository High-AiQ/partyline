import { ApiError, api } from "../../lib/api";
import { room } from "../../state/room.svelte.js";
import { attachmentLifecycleApi } from "../../lib/attachment-lifecycle-api";
import { session } from "../../state/session.svelte.js";
import { mount, tick, unmount } from "svelte";
import { afterEach, describe, expect, it, vi } from "vitest";
import JackCard from "./JackCard.svelte";
import { presence } from "../../state/presence.svelte.js";
import type { Attachment } from "../../lib/contracts";

const attachment: Attachment = {
  id: "att-sol",
  conv_id: "conv-1",
  name: "sol",
  adapter: "codex",
  command: ["codex"],
  cwd: "/tmp/work",
  status: "running",
  last_seen: 1,
  created_at: 1,
  cli_session: null,
  cwd_git: null,
};

afterEach(() => {
  presence.clear();
  session.adapters = [];
  vi.restoreAllMocks();
});

describe("JackCard working receipt", () => {
  it("shows and clears only for the matching attachment", async () => {
    const other: Attachment = { ...attachment, id: "att-other", name: "other" };
    const card = mount(JackCard, {
      target: document.body,
      props: { attachment, resumable: false, overridesBundled: false, onmention: vi.fn() },
    });
    const second = mount(JackCard, {
      target: document.body,
      props: { attachment: other, resumable: false, overridesBundled: false, onmention: vi.fn() },
    });
    try {
      expect(document.querySelectorAll(".working")).toHaveLength(0);

      presence.apply({ type: "working", attachment_id: "att-other", working: true });
      await tick();
      expect(document.querySelectorAll(".working")).toHaveLength(1);
      expect(document.body.textContent).toContain("other");
      const badges = [...document.querySelectorAll(".working")];
      const jackText = (node: Element): string => node.closest(".jack")?.textContent ?? "";
      expect(badges.every((node) => jackText(node).includes("other"))).toBe(true);
      expect(badges.some((node) => jackText(node).includes("sol"))).toBe(false);

      presence.apply({ type: "working", attachment_id: attachment.id, working: true });
      await tick();
      expect(document.querySelectorAll(".working")).toHaveLength(2);

      presence.apply({ type: "working", attachment_id: attachment.id, working: false });
      await tick();
      expect(document.querySelectorAll(".working")).toHaveLength(1);
    } finally {
      await unmount(card);
      await unmount(second);
    }
  });
});

describe("JackCard transcript activity", () => {
  it("shows activity during work and clears it on reset or idle", async () => {
    const card = mount(JackCard, {
      target: document.body,
      props: { attachment, resumable: false, overridesBundled: false, onmention: vi.fn() },
    });
    try {
      presence.apply({
        type: "working",
        attachment_id: attachment.id,
        working: true,
        phase: "working",
        activity_steps: 14,
        activity_label: "bash",
      });
      await tick();
      expect(document.body.textContent).toContain("14 steps · bash");
      presence.apply({
        type: "working",
        attachment_id: attachment.id,
        working: true,
        phase: "speaking",
        activity_steps: 0,
        activity_label: "",
      });
      await tick();
      expect(document.body.textContent).not.toContain("14 steps · bash");
      presence.apply({
        type: "working",
        attachment_id: attachment.id,
        working: false,
        phase: "idle",
        activity_steps: 0,
        activity_label: "",
      });
      await tick();
      expect(document.body.textContent).not.toContain("steps ·");
    } finally {
      await unmount(card);
    }
  });
});

describe("JackCard badge treatments", () => {
  function mountCard(overrides: Partial<Attachment> = {}) {
    return mount(JackCard, {
      target: document.body,
      props: {
        attachment: { ...attachment, ...overrides },
        resumable: false,
        overridesBundled: false,
        onmention: vi.fn(),
      },
    });
  }

  it("shows a thin advisory memory meter for a sampled live process", async () => {
    const card = mountCard({
      memory_usage_bytes: 3 * 1024 ** 3,
      memory_raw_bytes: 4 * 1024 ** 3,
      memory_anon_bytes: 2 * 1024 ** 3,
      memory_file_bytes: 1024 ** 3,
      memory_kernel_bytes: 1024 ** 3,
      memory_cap_bytes: 4 * 1024 ** 3,
      memory_percent: 75,
    });
    await tick();
    try {
      const meter = document.querySelector('[role="meter"][aria-label="memory usage"]');
      expect(meter?.getAttribute("aria-valuenow")).toBe("75");
      expect(meter?.firstElementChild?.getAttribute("style")).toContain("75%");
      const describedBy = meter?.getAttribute("aria-describedby");
      const label = describedBy ? document.getElementById(describedBy)?.textContent : "";
      expect(label).toContain("4096 MiB in use");
      expect(label).toContain("2048 MiB anonymous + 1024 MiB kernel");
      expect(label).toContain("1024 MiB file cache, reclaimable");
    } finally {
      await unmount(card);
    }
  });

  it("solidifies the dot when speaking but keeps the working label", async () => {
    const card = mountCard();
    try {
      presence.apply({
        type: "working",
        attachment_id: attachment.id,
        working: true,
        phase: "speaking",
        completion: "receipt",
        since: Date.now() / 1000,
        turn: 1,
        revision: 2,
      });
      await tick();
      const badge = document.querySelector(".working");
      expect(badge?.textContent).toContain("working…");
      expect(badge?.className).toContain("none");
      expect(badge?.className).toContain("filled");
    } finally {
      await unmount(card);
    }
  });

  it("keeps an aged receipt turn working rather than guessing stalled", async () => {
    const card = mountCard();
    try {
      presence.apply({
        type: "working",
        attachment_id: attachment.id,
        working: true,
        phase: "working",
        completion: "receipt",
        since: 1,
        turn: 1,
        revision: 2,
      });
      await tick();
      const badge = document.querySelector(".working");
      expect(badge?.textContent).toContain("working…");
      expect(badge?.textContent).not.toContain("stalled?");
      expect(badge?.className).toContain("filled");
      expect(badge?.className).toContain("live");
    } finally {
      await unmount(card);
    }
  });

  it("renders an aged none adapter hollow, still working, with the guess explained", async () => {
    const card = mountCard();
    try {
      presence.apply({
        type: "working",
        attachment_id: attachment.id,
        working: true,
        phase: "working",
        completion: "none",
        since: 1,
        turn: 1,
        revision: 2,
      });
      await tick();
      const badge = document.querySelector(".working");
      expect(badge?.textContent).toContain("working…");
      expect(badge?.className).toContain("hollow");
      const describedBy = badge?.getAttribute("aria-describedby");
      expect(describedBy).toBeTruthy();
      badge?.dispatchEvent(new MouseEvent("mouseenter"));
      const description = describedBy ? document.getElementById(describedBy) : null;
      expect(description?.textContent ?? "").toContain("no turn-end signal");
    } finally {
      await unmount(card);
    }
  });

  it("renders the reserved quiet guess as done, never as confident work", async () => {
    const card = mountCard();
    try {
      presence.apply({
        type: "working",
        attachment_id: attachment.id,
        working: false,
        phase: "quiet",
        completion: "none",
        since: 1,
        turn: 1,
        revision: 2,
      });
      await tick();
      const badge = document.querySelector(".working");
      expect(badge?.textContent).toContain("done?");
      expect(badge?.className).toContain("hollow");
    } finally {
      await unmount(card);
    }
  });

  it("shows no badge on a jack that is not live", async () => {
    const card = mountCard({ status: "exited" });
    try {
      presence.apply({ type: "working", attachment_id: attachment.id, working: true });
      await tick();
      expect(document.querySelectorAll(".working")).toHaveLength(0);
    } finally {
      await unmount(card);
    }
  });
});

describe("JackCard cwd git identity", () => {
  function mountCard(dirty: boolean) {
    return mount(JackCard, {
      target: document.body,
      props: {
        attachment: { ...attachment, cwd_git: { sha: "d87b3ae", dirty } },
        resumable: false,
        overridesBundled: false,
        onmention: vi.fn(),
      },
    });
  }

  it("shows the short SHA and whether the attached cwd is dirty", async () => {
    const card = mountCard(true);
    try {
      const state = document.querySelector(".git-state");
      expect(state?.textContent).toContain("git d87b3ae · dirty");
      expect(state?.classList.contains("dirty")).toBe(true);
    } finally {
      await unmount(card);
    }
  });

  it("labels a clean cwd without dirty treatment", async () => {
    const card = mountCard(false);
    try {
      const state = document.querySelector(".git-state");
      expect(state?.textContent).toContain("git d87b3ae · clean");
      expect(state?.classList.contains("dirty")).toBe(false);
    } finally {
      await unmount(card);
    }
  });
});

describe("JackCard lifecycle actions", () => {
  function mountCard(overrides: Partial<Attachment> = {}) {
    return mount(JackCard, {
      target: document.body,
      props: {
        attachment: { ...attachment, ...overrides },
        resumable: false,
        overridesBundled: false,
        onmention: vi.fn(),
      },
    });
  }

  it("hides peek for raw and restarts stopped raw through resume", async () => {
    session.adapters = [
      {
        id: "raw",
        name: "Raw",
        description: "",
        command: ["sh"],
        requires: [],
        capabilities: { listens: false },
        source: "bundled",
        overrides_bundled: false,
        update_command: null,
        compact_paste: null,
      },
    ];
    const liveCard = mountCard({ adapter: "raw" });
    expect(document.querySelector(".peek-btn")).toBeNull();
    expect(document.querySelector(".restart-btn")).toBeNull();
    await unmount(liveCard);
    const fresh = vi.spyOn(attachmentLifecycleApi, "fresh");
    const resume = vi.spyOn(api, "resume").mockResolvedValue({ ...attachment, adapter: "raw" });
    const card = mountCard({ adapter: "raw", status: "exited" });
    try {
      expect(document.querySelector(".fresh-btn")).toBeNull();
      expect(document.querySelector(".edit-btn")?.textContent).toContain("edit command");
      const restart = document.querySelector<HTMLButtonElement>(".restart-btn");
      expect(restart?.textContent).toContain("↻ restart");
      restart?.click();
      await tick();
      expect(resume).toHaveBeenCalledWith(attachment.id);
      expect(fresh).not.toHaveBeenCalled();
    } finally {
      await unmount(card);
    }
  });

  it("keeps a failed restart visible on the card and in the notice", async () => {
    session.adapters = [
      {
        id: "raw",
        name: "Raw",
        description: "",
        command: ["sh"],
        requires: [],
        capabilities: { listens: false },
        source: "bundled",
        overrides_bundled: false,
        update_command: null,
        compact_paste: null,
      },
    ];
    vi.spyOn(api, "resume").mockRejectedValue(new ApiError("process control refused", 403));
    const card = mountCard({ adapter: "raw", status: "exited" });
    try {
      document.querySelector<HTMLButtonElement>(".restart-btn")?.click();
      await vi.waitFor(() => {
        expect(document.querySelector(".action-error")?.textContent).toContain("process control refused");
      });
      expect(room.notice).toEqual({ message: "process control refused", kind: "error" });
    } finally {
      await unmount(card);
      room.notice = null;
    }
  });

  it("offers only detach while the process is live", async () => {
    const card = mountCard();
    try {
      expect(document.querySelector("[aria-label='detach sol']")).not.toBeNull();
      expect(document.querySelector(".fresh-btn")).toBeNull();
      expect(document.querySelector(".remove-btn")).toBeNull();
    } finally {
      await unmount(card);
    }
  });

  it("offers start fresh and remove from roster once the process has stopped", async () => {
    const card = mountCard({ status: "detached" });
    try {
      expect(document.querySelector("[aria-label='detach sol']")).toBeNull();
      expect(document.querySelector(".fresh-btn")?.textContent).toContain("start fresh");
      expect(document.querySelector("[aria-label='remove sol from roster']")).not.toBeNull();
    } finally {
      await unmount(card);
    }
  });
});

describe("JackCard captain status", () => {
  it("renders one unmistakable captain badge only on the appointed card", async () => {
    const other: Attachment = { ...attachment, id: "att-other", name: "other" };
    const captainCard = mount(JackCard, {
      target: document.body,
      props: {
        attachment,
        resumable: false,
        overridesBundled: false,
        captain: true,
        onmention: vi.fn(),
      },
    });
    const otherCard = mount(JackCard, {
      target: document.body,
      props: {
        attachment: other,
        resumable: false,
        overridesBundled: false,
        captain: false,
        onmention: vi.fn(),
      },
    });
    try {
      expect(document.querySelectorAll(".captain-badge")).toHaveLength(1);
      expect(document.querySelector(".captain-badge")?.closest(".jack")?.textContent).toContain("sol");
      expect(document.querySelector(".captain-badge")?.getAttribute("aria-label")).toBe(
        "captain for this line",
      );
    } finally {
      await unmount(captainCard);
      await unmount(otherCard);
    }
  });
});

describe("JackCard bridge badge", () => {
  const bridge = {
    bridge_id: "b1",
    peer_name: "fable",
    peer_attachment_id: "att-fable",
    peer_conv_id: "conv-2",
    peer_conv_name: "tool",
  };

  it("shows the badge with its label only while the process is an ambassador", async () => {
    const card = mount(JackCard, {
      target: document.body,
      props: { attachment, resumable: false, overridesBundled: false, onmention: vi.fn() },
    });
    try {
      expect(document.querySelector(".bridge-badge")).toBeNull();
    } finally {
      await unmount(card);
    }
    const bridged = mount(JackCard, {
      target: document.body,
      props: {
        attachment: { ...attachment, bridge },
        resumable: false,
        overridesBundled: false,
        onmention: vi.fn(),
      },
    });
    try {
      const badge = document.querySelector(".bridge-badge");
      expect(badge?.textContent).toContain("⇄ bridge");
      expect(badge?.getAttribute("aria-label")).toBe("bridged with @fable on «tool»");
    } finally {
      await unmount(bridged);
    }
  });
});

describe("JackCard agent-control badge", () => {
  const screenShare = (control: NonNullable<typeof room.screenShare>["control"]) => ({
    share_id: "s",
    handle: "alice",
    device_name: "DESKTOP-4",
    status: "active" as const,
    region: { x: 0, y: 0, width: 10, height: 10 },
    control,
  });

  it("badges only the holder and clears the moment control is revoked or the share ends", async () => {
    const other: Attachment = { ...attachment, id: "att-other", name: "other" };
    const props = { resumable: false, overridesBundled: false, onmention: vi.fn() };
    const holder = mount(JackCard, { target: document.body, props: { attachment, ...props } });
    const bystander = mount(JackCard, { target: document.body, props: { attachment: other, ...props } });
    try {
      room.screenShare = screenShare({ status: "active", holder: "sol", actions: 5 });
      await tick();
      const badges = [...document.querySelectorAll(".control-badge")];
      expect(badges).toHaveLength(1);
      expect(badges[0]?.closest(".jack")?.textContent).toContain("sol");
      expect(badges[0]?.getAttribute("aria-label")).toBe("Controlling DESKTOP-4 (5 actions)");

      room.screenShare = screenShare({ status: "revoked", holder: "sol", actions: 5 });
      await tick();
      expect(document.querySelectorAll(".control-badge")).toHaveLength(0);

      room.screenShare = screenShare({ status: "active", holder: "sol", actions: 6 });
      await tick();
      expect(document.querySelectorAll(".control-badge")).toHaveLength(1);
      room.screenShare = null;
      await tick();
      expect(document.querySelectorAll(".control-badge")).toHaveLength(0);
    } finally {
      room.screenShare = null;
      await unmount(holder);
      await unmount(bystander);
    }
  });

  it("does not badge a stopped process of the same name", async () => {
    const stopped: Attachment = { ...attachment, status: "exited" };
    const card = mount(JackCard, {
      target: document.body,
      props: { attachment: stopped, resumable: true, overridesBundled: false, onmention: vi.fn() },
    });
    try {
      room.screenShare = screenShare({ status: "active", holder: "sol", actions: 1 });
      await tick();
      expect(document.querySelectorAll(".control-badge")).toHaveLength(0);
    } finally {
      room.screenShare = null;
      await unmount(card);
    }
  });
});

describe("memory allowance control", () => {
  it.each(["running", "exited"] as const)("opens from a %s card and labels overrides", async (status) => {
    const card = mount(JackCard, {
      target: document.body,
      props: {
        attachment: { ...attachment, status, memory_limit: "8G" },
        resumable: false,
        overridesBundled: false,
        onmention: vi.fn(),
      },
    });
    try {
      await tick();
      const button = document.querySelector<HTMLButtonElement>(
        '[aria-label="adjust memory allowance for sol"]',
      );
      expect(button?.textContent).toContain("mem · 8G");
      button?.click();
      const { dialogs } = await import("../../state/dialogs.svelte.js");
      expect(dialogs.stack.at(-1)?.props.attachment).toMatchObject({ memory_limit: "8G", status });
      dialogs.closeAll();
    } finally {
      await unmount(card);
    }
  });
});
