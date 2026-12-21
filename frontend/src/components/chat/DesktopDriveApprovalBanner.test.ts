import { mount, tick, unmount } from "svelte";
import { afterEach, describe, expect, it, vi } from "vitest";
import DesktopDriveApprovalBanner from "./DesktopDriveApprovalBanner.svelte";
import { desktopDriveApi } from "../../lib/desktop-drive-api";
import { ApiError } from "../../lib/http";
import { desktopDrive } from "../../state/desktop-drive.svelte.js";
import { room } from "../../state/room.svelte.js";

async function settle(): Promise<void> {
  for (let turn = 0; turn < 10; turn++) await tick();
}

afterEach(() => {
  desktopDrive.reset();
  room.conversation = null;
  room.conversations = [];
  vi.restoreAllMocks();
  document.body.replaceChildren();
});

describe("DesktopDriveApprovalBanner", () => {
  it("renders nothing when there are no pending desktop control requests", async () => {
    const component = mount(DesktopDriveApprovalBanner, { target: document.body });
    try {
      await settle();
      expect(document.querySelector("#desktopDriveApprovalBanner")).toBeNull();
    } finally {
      await unmount(component);
    }
  });

  it("displays agent, line name, target computer, and reason, prioritizing the open line", async () => {
    room.conversation = {
      id: "conv-open",
      name: "frontend-ui",
      topic: "",
      created_at: 1,
      archived_at: null,
      live_count: 1,
    };
    room.conversations = [
      room.conversation,
      { id: "conv-other", name: "qa-checks", topic: "", created_at: 2, archived_at: null, live_count: 1 },
    ];
    desktopDrive.devices = [{ device_id: "dev-1", name: "Studio Mac", os: "darwin" }];
    desktopDrive.pending = [
      {
        req_id: "req-other",
        reason: "Verify installer dialog",
        owner_label: "qa-bot",
        device_id: "dev-1",
        conv_id: "conv-other",
        attachment_id: "att-2",
      },
      {
        req_id: "req-open",
        reason: "Inspect live preview layout",
        owner_label: "impl-bot",
        device_id: "dev-1",
        conv_id: "conv-open",
        attachment_id: "att-1",
      },
    ];

    const component = mount(DesktopDriveApprovalBanner, { target: document.body });
    try {
      await settle();
      const rows = [...document.querySelectorAll("[data-desktop-approval-row]")];
      expect(rows).toHaveLength(2);
      expect(rows[0]?.getAttribute("data-desktop-approval-row")).toBe("req-open");
      expect(rows[0]?.textContent).toContain("@impl-bot");
      expect(rows[0]?.textContent).toContain("«frontend-ui»");
      expect(rows[0]?.textContent).toContain("this line");
      expect(rows[0]?.textContent).toContain("Studio Mac");
      expect(rows[0]?.textContent).toContain("Inspect live preview layout");

      expect(rows[1]?.getAttribute("data-desktop-approval-row")).toBe("req-other");
      expect(rows[1]?.textContent).toContain("@qa-bot");
      expect(rows[1]?.textContent).toContain("«qa-checks»");
    } finally {
      await unmount(component);
    }
  });

  it("approves or declines explicitly via the REST endpoints", async () => {
    desktopDrive.devices = [{ device_id: "dev-1", name: "Desk", os: "linux" }];
    desktopDrive.pending = [
      {
        req_id: "req-1",
        reason: "Run UI check",
        owner_label: "tester",
        device_id: "dev-1",
        conv_id: "conv-1",
        attachment_id: "att-1",
      },
      {
        req_id: "req-2",
        reason: "Capture screen state",
        owner_label: "helper",
        device_id: "dev-1",
        conv_id: "conv-2",
        attachment_id: "att-2",
      },
    ];
    const approve = vi.spyOn(desktopDriveApi, "approve").mockResolvedValue({
      owner_label: "tester",
      device_id: "dev-1",
      conv_id: "conv-1",
      attachment_id: "att-1",
      session_id: "sess-1",
      line_name: "qa",
      status: "idle",
      text: "Connected",
      caption: "",
      messages: [],
    });
    const decline = vi.spyOn(desktopDriveApi, "decline").mockResolvedValue({ status: "declined" });

    const component = mount(DesktopDriveApprovalBanner, { target: document.body });
    try {
      await settle();
      document.querySelector<HTMLButtonElement>('[data-desktop-approve="req-1"]')?.click();
      await settle();
      expect(approve).toHaveBeenCalledOnce();
      expect(approve.mock.calls[0]?.[0]).toBe("req-1");
      expect(typeof approve.mock.calls[0]?.[1]?.canRetry).toBe("function");
      expect(desktopDrive.active?.owner_label).toBe("tester");
      expect(document.querySelector('[data-desktop-approval-row="req-1"]')).toBeNull();

      document.querySelector<HTMLButtonElement>('[data-desktop-decline="req-2"]')?.click();
      await settle();
      expect(decline).toHaveBeenCalledOnce();
      expect(decline.mock.calls[0]?.[0]).toBe("req-2");
      expect(typeof decline.mock.calls[0]?.[1]?.canRetry).toBe("function");
      expect(document.querySelector("#desktopDriveApprovalBanner")).toBeNull();
    } finally {
      await unmount(component);
    }
  });

  it("displays an inline error when approval fails with 409 conflict", async () => {
    desktopDrive.pending = [
      {
        req_id: "req-conflict",
        reason: "Take over desktop",
        owner_label: "worker",
        device_id: "dev-1",
        conv_id: "conv-1",
        attachment_id: "att-1",
      },
    ];
    vi.spyOn(desktopDriveApi, "approve").mockRejectedValue(new ApiError("Desktop controlled by Human", 409));

    const component = mount(DesktopDriveApprovalBanner, { target: document.body });
    try {
      await settle();
      document.querySelector<HTMLButtonElement>('[data-desktop-approve="req-conflict"]')?.click();
      await settle();

      const alert = document.querySelector('[data-desktop-approval-error="req-conflict"]');
      expect(alert?.textContent).toContain("Desktop controlled by Human");
      expect(document.querySelector('[data-desktop-approval-row="req-conflict"]')).not.toBeNull();
    } finally {
      await unmount(component);
    }
  });
});
