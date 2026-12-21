import { flushSync } from "svelte";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useAccountWire } from "./account-wire.svelte.js";
import { clearStoredTokens, storeTokens } from "../lib/http";
import { desktopDrive } from "./desktop-drive.svelte.js";
import { room } from "./room.svelte.js";
import { session } from "./session.svelte.js";
import { wire } from "./wire.svelte.js";

afterEach(() => {
  desktopDrive.reset();
  session.clearSession();
  clearStoredTokens();
  room.conversation = null;
  vi.restoreAllMocks();
});

describe("useAccountWire login identity binding", () => {
  it("reconnects the account wire on signed-in to signed-in account switches and cross-tab replacements", () => {
    const connect = vi.spyOn(wire, "connect").mockImplementation(() => undefined);
    room.conversation = null;
    session.acceptTokens({
      access_token: "tok-a",
      refresh_token: "ref-a",
      token_type: "bearer",
      user: { id: 1, email: "a@example.com", handle: "alice" },
    });

    const cleanup = $effect.root(() => {
      useAccountWire();
    });
    try {
      flushSync();
      expect(connect).toHaveBeenCalledTimes(1);

      // Direct signed-in -> signed-in switch in the same tab.
      session.acceptTokens({
        access_token: "tok-b",
        refresh_token: "ref-b",
        token_type: "bearer",
        user: { id: 2, email: "b@example.com", handle: "bob" },
      });
      flushSync();
      expect(connect).toHaveBeenCalledTimes(2);

      // Cross-tab replacement in localStorage while signedIn stays true.
      storeTokens("tok-c", "ref-c");
      session.syncStoredLogin();
      flushSync();
      expect(connect).toHaveBeenCalledTimes(3);
    } finally {
      cleanup();
    }
  });
});
