import { describe, expect, it } from "vitest";
import type { StoragePath } from "./storage-api";
import {
  PREVIEW_ITEMS,
  SHOW_MORE_STEP,
  bulkLabel,
  groupKept,
  groupTitle,
  nextShown,
  shownCount,
  unavailableMirrorCount,
} from "./storage-kept-groups";

const item = (
  path: string,
  reason: string,
  size_bytes = 1,
  extra: Partial<StoragePath> = {},
): StoragePath => ({
  path,
  reason,
  size_bytes,
  ...extra,
});

describe("groupKept", () => {
  it("groups identical reasons with a count and summed size", () => {
    const groups = groupKept([item("/a", "r1", 10), item("/b", "r2", 5), item("/c", "r1", 20)]);
    expect(groups.map((group) => [group.reason, group.count, group.sizeBytes])).toEqual([
      ["r1", 2, 30],
      ["r2", 1, 5],
    ]);
    expect(groups[0]?.items.map((entry) => entry.path)).toEqual(["/a", "/c"]);
  });

  it("titles a group with its reason, count and total size", () => {
    const [group] = groupKept([item("/a", "r", 1000), item("/b", "r", 2000)]);
    expect(group && groupTitle(group)).toBe("r · 2 items · 3.0 KB");
    const [single] = groupKept([item("/a", "r", 5)]);
    expect(single && groupTitle(single)).toBe("r · 1 item · 5 B");
  });

  it("keeps duplicate paths and returns nothing for nothing", () => {
    expect(groupKept([item("/a", "r"), item("/a", "r")])[0]?.count).toBe(2);
    expect(groupKept([])).toEqual([]);
  });

  it("leads with actionable groups, then the largest, then by reason", () => {
    const groups = groupKept([
      item("/1", "big"),
      item("/2", "big"),
      item("/3", "alpha"),
      item("/4", "removable", 1, { remove_anyway_allowed: true }),
      item("/5", "gone", 1, { unavailable_mirror: true }),
    ]);
    expect(groups.map((group) => group.reason)).toEqual(["gone", "removable", "big", "alpha"]);
    expect(groups[0]?.unavailableMirrors).toBe(1);
    expect(groups[1]?.removableAnyway).toBe(1);
  });
});

describe("unavailable mirrors", () => {
  it("counts only mirrors flagged as removable in bulk", () => {
    const items = [
      item("/a", "gone", 1, { unavailable_mirror: true }),
      item("/b", "gone"),
      item("/c", "other", 1, { unavailable_mirror: false }),
    ];
    expect(unavailableMirrorCount(items)).toBe(1);
    expect(bulkLabel(1)).toBe("Remove 1 unavailable mirror");
    expect(bulkLabel(5000)).toBe("Remove 5,000 unavailable mirrors");
  });
});

describe("bounded previews", () => {
  it("previews first, grows by fixed steps and never exceeds the total", () => {
    expect(shownCount(5, undefined, PREVIEW_ITEMS)).toBe(5);
    expect(shownCount(5000, undefined, PREVIEW_ITEMS)).toBe(PREVIEW_ITEMS);
    const once = nextShown(5000, undefined, PREVIEW_ITEMS);
    expect(once).toBe(PREVIEW_ITEMS + SHOW_MORE_STEP);
    expect(nextShown(130, once, PREVIEW_ITEMS)).toBe(130);
    expect(nextShown(5000, once, PREVIEW_ITEMS, 25)).toBe(once + 25);
  });
});
