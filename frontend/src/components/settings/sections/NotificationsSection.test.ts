import { mount, unmount } from "svelte";
import { afterEach, describe, expect, it, vi } from "vitest";
import NotificationsSection from "./NotificationsSection.svelte";
import { notificationsApi, type NotificationProviderView } from "../../../lib/notifications-api";

function makeProvider(overrides: Partial<NotificationProviderView> = {}): NotificationProviderView {
  return {
    id: "prov-1",
    name: "Primary Broker",
    kind: "mqtt",
    enabled: true,
    config: {
      host: "broker.example.net",
      port: 1883,
      username: "partyline",
      password_env: "PARTYLINE_SECRET_MQTT_PASSWORD",
      topic_prefix: "partyline",
      qos: 1,
      retain: false,
      tls: false,
      timeout_s: 10,
    },
    secret_set: true,
    created_at: 100,
    updated_at: 100,
    ...overrides,
  };
}

function buttonByText(label: string, root: ParentNode = document): HTMLButtonElement {
  const found = [...root.querySelectorAll("button")].find((btn) => btn.textContent.trim() === label);
  if (!found) throw new Error(`button not found: ${label}`);
  return found;
}

afterEach(() => {
  vi.restoreAllMocks();
  document.body.replaceChildren();
});

describe("NotificationsSection", () => {
  it("lists providers with badges and shows test feedback inline", async () => {
    vi.spyOn(notificationsApi, "listProviders").mockResolvedValue({
      providers: [
        makeProvider(),
        makeProvider({
          id: "prov-2",
          name: "Alert Webhook",
          kind: "webhook",
          enabled: false,
          secret_set: false,
          config: { url: "https://notify.example.net/hook", secret_env: "PARTYLINE_SECRET_WEBHOOK_TOKEN" },
        }),
      ],
      available_secret_envs: ["PARTYLINE_SECRET_MQTT_PASSWORD", "PARTYLINE_SECRET_WEBHOOK_TOKEN"],
    });
    const testSpy = vi.spyOn(notificationsApi, "testProvider").mockResolvedValue({
      ok: true,
      provider_id: "prov-1",
      provider_name: "Primary Broker",
      kind: "mqtt",
      target: "broker.example.net:1883",
      detail: "published test payload",
    });

    const comp = mount(NotificationsSection, { target: document.body });
    try {
      await vi.waitFor(() => {
        expect(document.querySelector("[data-provider-card='prov-1']")).not.toBeNull();
      });
      const mqttCard = document.querySelector("[data-provider-card='prov-1']");
      const hookCard = document.querySelector("[data-provider-card='prov-2']");
      expect(mqttCard?.textContent).toContain("MQTT");
      expect(mqttCard?.textContent).toContain("enabled");
      expect(mqttCard?.textContent).toContain("secret set");
      expect(hookCard?.textContent).toContain("Webhook");
      expect(hookCard?.textContent).toContain("disabled");
      expect(hookCard?.textContent).toContain("secret unset");
      expect(document.body.textContent).toContain("PARTYLINE_SECRET_*");

      buttonByText("Send test", mqttCard ?? document).click();
      await vi.waitFor(() => {
        expect(testSpy).toHaveBeenCalledWith("prov-1");
        expect(document.querySelector("[data-test-feedback='prov-1']")?.textContent).toContain(
          "published test payload",
        );
      });
    } finally {
      await unmount(comp);
    }
  });

  it("creates a webhook provider and populates the secret env datalist", async () => {
    vi.spyOn(notificationsApi, "listProviders").mockResolvedValue({
      providers: [],
      available_secret_envs: ["PARTYLINE_SECRET_HOOK_TOKEN"],
    });
    const createSpy = vi.spyOn(notificationsApi, "createProvider").mockResolvedValue(
      makeProvider({
        id: "prov-new",
        name: "Ops Hook",
        kind: "webhook",
        config: { url: "https://hooks.example.net/alerts", secret_env: "PARTYLINE_SECRET_HOOK_TOKEN" },
      }),
    );

    const comp = mount(NotificationsSection, { target: document.body });
    try {
      await vi.waitFor(() => {
        expect(document.body.textContent).toContain("No notification providers configured yet.");
      });
      buttonByText("Add provider").click();
      await vi.waitFor(() => {
        expect(document.querySelector("#notifProvName")).not.toBeNull();
      });

      const options = [...document.querySelectorAll("#notification-secret-envs option")].map((opt) =>
        opt.getAttribute("value"),
      );
      expect(options).toEqual(["PARTYLINE_SECRET_HOOK_TOKEN"]);

      const name = document.querySelector<HTMLInputElement>("#notifProvName");
      const kind = document.querySelector<HTMLSelectElement>("#notifProvKind");
      if (!name || !kind) throw new Error("missing form controls");
      name.value = "Ops Hook";
      name.dispatchEvent(new Event("input", { bubbles: true }));
      kind.value = "webhook";
      kind.dispatchEvent(new Event("change", { bubbles: true }));

      await vi.waitFor(() => {
        expect(document.querySelector("#notifWebhookUrl")).not.toBeNull();
      });
      const url = document.querySelector<HTMLInputElement>("#notifWebhookUrl");
      const secretEnv = document.querySelector<HTMLInputElement>("#notifWebhookSecretEnv");
      if (!url || !secretEnv) throw new Error("missing webhook controls");
      url.value = "https://hooks.example.net/alerts";
      url.dispatchEvent(new Event("input", { bubbles: true }));
      secretEnv.value = "PARTYLINE_SECRET_HOOK_TOKEN";
      secretEnv.dispatchEvent(new Event("input", { bubbles: true }));

      buttonByText("create provider").click();
      await vi.waitFor(() => {
        expect(createSpy).toHaveBeenCalledTimes(1);
        expect(document.querySelector("[data-provider-card='prov-new']")).not.toBeNull();
      });
      const payload = createSpy.mock.calls[0]?.[0];
      expect(payload?.name).toBe("Ops Hook");
      expect(payload?.kind).toBe("webhook");
      expect(payload?.enabled).toBe(true);
      expect(payload?.config.url).toBe("https://hooks.example.net/alerts");
      expect(payload?.config.secret_env).toBe("PARTYLINE_SECRET_HOOK_TOKEN");
    } finally {
      await unmount(comp);
    }
  });

  it("deletes a provider after confirmation", async () => {
    vi.spyOn(notificationsApi, "listProviders").mockResolvedValue({
      providers: [makeProvider()],
      available_secret_envs: [],
    });
    const deleteSpy = vi.spyOn(notificationsApi, "deleteProvider").mockResolvedValue({ ok: true });

    const comp = mount(NotificationsSection, { target: document.body });
    try {
      await vi.waitFor(() => {
        expect(document.querySelector("[data-provider-card='prov-1']")).not.toBeNull();
      });
      buttonByText("Delete").click();
      await vi.waitFor(() => {
        expect(buttonByText("Confirm delete")).toBeDefined();
      });
      buttonByText("Confirm delete").click();
      await vi.waitFor(() => {
        expect(deleteSpy).toHaveBeenCalledWith("prov-1");
        expect(document.querySelector("[data-provider-card='prov-1']")).toBeNull();
      });
    } finally {
      await unmount(comp);
    }
  });
});
