/** Group kept storage items by reason so thousands of entries stay scannable and bounded. */
import { humanSize } from "./files";
import type { StoragePath } from "./storage-api";

export const PREVIEW_ITEMS = 20;
export const PREVIEW_GROUPS = 25;
export const SHOW_MORE_STEP = 100;

export interface KeptGroup {
  reason: string;
  items: StoragePath[];
  count: number;
  sizeBytes: number;
  /** Ref-only mirrors whose owner is gone: one bulk request may clear them. */
  unavailableMirrors: number;
  /** Worktrees a person may remove individually after reading the reason. */
  removableAnyway: number;
}

/** Groups share a reason exactly; actionable groups lead, then the biggest. */
export function groupKept(items: readonly StoragePath[]): KeptGroup[] {
  const groups = new Map<string, KeptGroup>();
  for (const item of items) {
    let group = groups.get(item.reason);
    if (!group) {
      group = {
        reason: item.reason,
        items: [],
        count: 0,
        sizeBytes: 0,
        unavailableMirrors: 0,
        removableAnyway: 0,
      };
      groups.set(item.reason, group);
    }
    group.items.push(item);
    group.count += 1;
    group.sizeBytes += item.size_bytes;
    if (item.unavailable_mirror) group.unavailableMirrors += 1;
    if (item.remove_anyway_allowed) group.removableAnyway += 1;
  }
  const actionable = (group: KeptGroup): number =>
    group.unavailableMirrors + group.removableAnyway > 0 ? 1 : 0;
  return [...groups.values()].sort(
    (a, b) => actionable(b) - actionable(a) || b.count - a.count || a.reason.localeCompare(b.reason),
  );
}

export function unavailableMirrorCount(items: readonly StoragePath[]): number {
  return items.reduce((total, item) => total + (item.unavailable_mirror ? 1 : 0), 0);
}

/** How many entries to draw: a preview first, then fixed steps, never more than exist. */
export function shownCount(total: number, shown: number | undefined, preview: number): number {
  return Math.min(total, shown ?? preview);
}

export function nextShown(
  total: number,
  shown: number | undefined,
  preview: number,
  step: number = SHOW_MORE_STEP,
): number {
  return Math.min(total, shownCount(total, shown, preview) + step);
}

export function bulkLabel(count: number): string {
  return `Remove ${count.toLocaleString()} unavailable ${count === 1 ? "mirror" : "mirrors"}`;
}

export function groupTitle(group: KeptGroup): string {
  const noun = group.count === 1 ? "item" : "items";
  return `${group.reason} · ${group.count.toLocaleString()} ${noun} · ${humanSize(group.sizeBytes)}`;
}
