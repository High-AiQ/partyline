import { mount, unmount } from "svelte";
import { afterEach, describe, expect, it, vi } from "vitest";
import LineNotificationsTab from "./LineNotificationsTab.svelte";
import { LineNotificationSettingsSchema, notificationsApi } from "../../lib/notifications-api";
import type { Conversation } from "../../lib/contracts";

const line: Conversation = {
  id: "line-1",
  name: "Operations",
  topic: "",
  created_at: 1,
  archived_at: null,
  live_count: 1,
};

function settingsWith(rateLimit: number) {
  return LineNotificationSettingsSchema.parse({
    config: {
      enabled: true,
      provider_id: "prov-1",
      topic: "alerts/ops",
      rate_limit_per_hour: rateLimit,
      updated_at: 1800000000,
    },
    default_topic: "partyline/operations/notify",
    providers: [{ id: "prov-1", name: "Primary", kind: "mqtt", enabled: true }],
    deliveries: [
      {
        id: 7,
        conv_id: "line-1",
        provider_id: "prov-1",
        severity: "info",
        title: "Job finished",
        status: "delivered",
        detail: "sent to broker",
        created_at: 1800000000,
      },
    ],
  });
}

function saveButton(): HTMLButtonElement {
  const btn = [...document.querySelectorAll("button")].find(
    (item) => item.textContent.trim() === "Save notifications",
  );
  if (!btn) throw new Error("missing save button");
  return btn;
}

afterEach(() => {
  vi.restoreAllMocks();
  document.body.replaceChildren();
});

describe("LineNotificationsTab", () => {
  it("edits rate limit from 10 to 0 via input event and saves integer 0", async () => {
    vi.spyOn(notificationsApi, "getLineSettings").mockResolvedValue(settingsWith(10));
    const updateSpy = vi.spyOn(notificationsApi, "updateLineSettings").mockResolvedValue(settingsWith(0));

    const comp = mount(LineNotificationsTab, {
      target: document.body,
      props: { conversation: line, close: vi.fn() },
    });
    try {
      await vi.waitFor(() => {
        expect(document.querySelector("#lineNotifRate")).not.toBeNull();
      });
      const rate = document.querySelector<HTMLInputElement>("#lineNotifRate");
      if (!rate) throw new Error("missing rate input");
      expect(rate.min).toBe("0");
      expect(rate.value).toBe("10");
      expect(document.querySelector<HTMLInputElement>("#lineNotifTopic")?.placeholder).toBe(
        "partyline/operations/notify",
      );
      expect(document.body.textContent).toContain("Job finished");
      expect(document.body.textContent).toContain("delivered");

      rate.value = "0";
      rate.dispatchEvent(new Event("input", { bubbles: true }));
      saveButton().click();

      await vi.waitFor(() => {
        expect(updateSpy).toHaveBeenCalledWith("line-1", {
          enabled: true,
          provider_id: "prov-1",
          topic: "alerts/ops",
          rate_limit_per_hour: 0,
        });
      });
    } finally {
      await unmount(comp);
    }
  });

  it("rejects an empty rate limit separately from 0 without calling PUT", async () => {
    vi.spyOn(notificationsApi, "getLineSettings").mockResolvedValue(settingsWith(10));
    const updateSpy = vi.spyOn(notificationsApi, "updateLineSettings").mockResolvedValue(settingsWith(10));

    const comp = mount(LineNotificationsTab, {
      target: document.body,
      props: { conversation: line, close: vi.fn() },
    });
    try {
      await vi.waitFor(() => {
        expect(document.querySelector("#lineNotifRate")).not.toBeNull();
      });
      const rate = document.querySelector<HTMLInputElement>("#lineNotifRate");
      if (!rate) throw new Error("missing rate input");
      rate.value = "";
      rate.dispatchEvent(new Event("input", { bubbles: true }));
      saveButton().click();

      await vi.waitFor(() => {
        expect(document.body.textContent).toContain(
          "Rate limit per hour must be an integer between 0 and 1000.",
        );
      });
      expect(updateSpy).not.toHaveBeenCalled();
    } finally {
      await unmount(comp);
    }
  });
});
