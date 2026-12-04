import { afterEach, describe, expect, it, vi } from "vitest";
import { eraseConversation, erasePreview } from "./erase-api";

function response(body: unknown): Pick<Response, "ok" | "status" | "json"> {
  return { ok: true, status: 200, json: () => Promise.resolve(body) };
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("erase api", () => {
  it("deletes through the permanent route, with children only when asked", async () => {
    const fetch = vi.fn().mockResolvedValue(response({ ok: true, purged: ["a"], worktrees_kept: [] }));
    vi.stubGlobal("fetch", fetch);
    await eraseConversation("a", false);
    await eraseConversation("a", true);
    const calls = (fetch.mock.calls as [string, { method: string }][]).map(([url, init]) => [
      url,
      init.method,
    ]);
    expect(calls).toEqual([
      ["/api/conversations/a/erase", "DELETE"],
      ["/api/conversations/a/erase?include_children=true", "DELETE"],
    ]);
  });

  it("reads the unsaved-work evidence from the retirement preview", async () => {
    const lines = [{ id: "a", name: "a", git: { unmerged_commits: ["x"], tracked: { count: 1 } }, extra: 1 }];
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response({ lines, preview_token: "t" })));
    const preview = await erasePreview("a", true);
    expect(preview.lines[0]?.git?.unmerged_commits).toEqual(["x"]);
    expect(preview.lines[0]?.git?.tracked?.count).toBe(1);
  });
});
