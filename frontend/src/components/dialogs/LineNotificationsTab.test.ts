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

afterEach(() => {
  vi.restoreAllMocks();
  document.body.replaceChildren();
});

describe("LineNotificationsTab", () => {
  it("decodes backend config/providers/deliveries shape and preserves rate limit 0", async () => {
    const backendPayload = LineNotificationSettingsSchema.parse({
      config: {
        enabled: true,
        provider_id: "prov-1",
        topic: "alerts/ops",
        rate_limit_per_hour: 0,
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
    vi.spyOn(notificationsApi, "getLineSettings").mockResolvedValue(backendPayload);
    const updateSpy = vi.spyOn(notificationsApi, "updateLineSettings").mockResolvedValue(backendPayload);

    const comp = mount(LineNotificationsTab, {
      target: document.body,
      props: { conversation: line, close: vi.fn() },
    });
    try {
      await vi.waitFor(() => {
        expect(document.querySelector("#lineNotifRate")).not.toBeNull();
      });
      const rate = document.querySelector<HTMLInputElement>("#lineNotifRate");
      expect(rate?.min).toBe("0");
      expect(rate?.value).toBe("0");
      expect(document.querySelector<HTMLInputElement>("#lineNotifTopic")?.placeholder).toBe(
        "partyline/operations/notify",
      );
      expect(document.body.textContent).toContain("Job finished");
      expect(document.body.textContent).toContain("delivered");

      const saveBtn = [...document.querySelectorAll("button")].find(
        (btn) => btn.textContent.trim() === "Save notifications",
      );
      if (!saveBtn) throw new Error("missing save button");
      saveBtn.click();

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
});
