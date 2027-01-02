import { mount, unmount, type ComponentProps } from "svelte";
import { afterEach, describe, expect, it } from "vitest";
import CronLineIcon from "./CronLineIcon.svelte";

afterEach(() => {
  document.body.replaceChildren();
});

function renderIcon(props: ComponentProps<typeof CronLineIcon>) {
  const component = mount(CronLineIcon, { target: document.body, props });
  const marker = document.querySelector(".cron-line-icon");
  return { marker, stop: () => unmount(component) };
}

describe("CronLineIcon", () => {
  it("renders nothing when the conversation is not a cron subline", async () => {
    const { marker, stop } = renderIcon({ line: { cron_job_id: null } });
    try {
      expect(marker).toBeNull();
    } finally {
      await stop();
    }
  });

  it.each([
    [true, "success", "text-green", "Scheduled cron subline · last run: success"],
    [true, "warning", "text-gold", "Scheduled cron subline · last run: warning"],
    [true, "fail", "text-red", "Scheduled cron subline · last run: fail"],
    [true, "running", "text-copper-hot", "Scheduled cron subline · last run: running"],
    [false, "success", "text-cream-faint", "Scheduled cron subline (paused) · last run: success"],
    [true, null, "text-copper", "Scheduled cron subline"],
  ] as const)(
    "renders status tone and tooltip for enabled=%s status=%s",
    async (enabled, status, tone, label) => {
      const { marker, stop } = renderIcon({
        line: { cron_job_id: "job-1", cron_enabled: enabled, cron_last_status: status },
      });
      try {
        expect(marker).not.toBeNull();
        expect(marker?.classList.contains(tone)).toBe(true);
        expect(marker?.getAttribute("aria-label")).toBe(label);
        expect(marker?.querySelector("svg circle")).not.toBeNull();
      } finally {
        await stop();
      }
    },
  );
});
