import { mount, unmount } from "svelte";
import { afterEach, describe, expect, it, vi } from "vitest";
import PurgeLineDialog from "./PurgeLineDialog.svelte";
import { api } from "../../lib/api";
import { ConversationSchema } from "../../lib/contracts";
import { room } from "../../state/room.svelte";

describe("purge line dialog", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    document.body.innerHTML = "";
  });

  it("purges an archived line through the existing purge route", async () => {
    const purge = vi.spyOn(api, "purgeConversation").mockResolvedValue({ ok: true, purged: true });
    vi.spyOn(room, "loadArchived").mockResolvedValue(undefined);
    const close = vi.fn();
    const conversation = ConversationSchema.parse({ id: "old", name: "old", topic: "", created_at: 1 });
    const dialog = mount(PurgeLineDialog, { target: document.body, props: { conversation, close } });
    try {
      expect(document.body.textContent).toContain("It cannot be undone");
      const input = document.querySelector("#confirmPhrase");
      if (!(input instanceof HTMLInputElement)) throw new Error("no confirm input");
      input.value = "old";
      input.dispatchEvent(new Event("input"));
      const button = await vi.waitFor(() => {
        const el = [...document.querySelectorAll("button")].find((b) =>
          b.textContent.includes("delete forever"),
        );
        if (!el || el.disabled) throw new Error("button not ready");
        return el;
      });
      button.click();
      await vi.waitFor(() => {
        expect(purge).toHaveBeenCalledWith("old");
        expect(close).toHaveBeenCalled();
      });
    } finally {
      void unmount(dialog);
    }
  });
});
