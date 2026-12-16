/**
 * One background batch of line archives or purges.
 *
 * A confirmation dialog hands its lines here and closes at once; the batch then
 * runs one line at a time so the rest of the app stays usable. The order is
 * frozen when the job starts (deepest first, so a parent never precedes its own
 * descendants), a cancel is honoured between lines — never mid-request — and a
 * failing line is recorded without stopping the others. Only one job runs at a
 * time; a finished job that failed or was cancelled stays until dismissed.
 *
 * A job belongs to the sign-in that started it, in any tab: if the person signs
 * out or in as someone else, the queued requests are dropped rather than sent
 * under the next login. List
 * refreshes run beside the batch, never in front of it, so the counters and the
 * final state are published the moment the requests settle.
 */
import { ApiError, api } from "../lib/api";
import { readSessionId } from "../lib/session-id";
import { archiveOrder } from "../lib/bulk-select";
import type { Conversation } from "../lib/contracts";
import { room } from "./room.svelte";

export type BulkJobKind = "archive" | "purge";
export type BulkJobStatus = "idle" | "running" | "cancelling" | "done" | "cancelled";

function plural(count: number): string {
  return `${String(count)} line${count === 1 ? "" : "s"}`;
}

/** Background refreshes must never break the batch they report on. */
function ignore(): void {
  // The next refresh, or the next job step, will catch up.
}

class BulkJobs {
  status = $state<BulkJobStatus>("idle");
  kind = $state<BulkJobKind>("archive");
  total = $state(0);
  completed = $state(0);
  succeeded = $state(0);
  failed = $state<string[]>([]);
  currentName = $state("");
  cancelRequested = $state(false);

  /** A batch is in flight: nothing else bulk may start. */
  get active(): boolean {
    return this.status === "running" || this.status === "cancelling";
  }

  /** A finished batch that is still on screen waiting to be dismissed. */
  get finished(): boolean {
    return this.status === "done" || this.status === "cancelled";
  }

  /** `Archived 5 of 12 lines (cancelled)` / `Purged 10 of 12 lines · 2 failed`. */
  get summary(): string {
    const verb = this.kind === "archive" ? "Archived" : "Purged";
    const base = `${verb} ${String(this.succeeded)} of ${plural(this.total)}`;
    const parts = [this.status === "cancelled" ? `${base} (cancelled)` : base];
    if (this.failed.length) parts.push(`${String(this.failed.length)} failed`);
    return parts.join(" · ");
  }

  /** Archive these lines deepest first. Returns false when a job is already running. */
  startBulkArchive(lines: readonly Conversation[], ondone?: () => void): boolean {
    if (!this.#begin("archive", lines)) return false;
    ondone?.();
    const order = archiveOrder(new Set(lines.map((line) => line.id)), [...room.conversations, ...lines]);
    void this.#run(order, lines, async (id, live) => {
      const result = await api.archiveConversation(id);
      const gone = result.archived_ids.length ? result.archived_ids : [id];
      if (live() && room.conversation && gone.includes(room.conversation.id)) room.leave();
      this.#refresh(this.#reloadLines);
    });
    return true;
  }

  /** Delete these archived lines for good, children first. */
  startBulkPurge(conversations: readonly Conversation[]): boolean {
    if (!this.#begin("purge", conversations)) return false;
    const order = archiveOrder(new Set(conversations.map((line) => line.id)), [
      ...room.archived,
      ...conversations,
    ]);
    void this.#run(order, conversations, async (id) => {
      await api.purgeConversation(id);
      this.#refresh(this.#reloadArchive);
    });
    return true;
  }

  /** Stop before the next line; the request already in flight finishes. */
  cancel(): void {
    if (this.status !== "running") return;
    this.cancelRequested = true;
    this.status = "cancelling";
  }

  /** Clear a finished or cancelled summary. */
  dismiss(): void {
    if (this.finished) this.#reset();
  }

  #reset(): void {
    this.status = "idle";
    this.total = 0;
    this.completed = 0;
    this.succeeded = 0;
    this.failed = [];
    this.currentName = "";
    this.cancelRequested = false;
  }

  #begin(kind: BulkJobKind, lines: readonly Conversation[]): boolean {
    if (this.active) {
      room.showNotice("another bulk archive or purge is still running", "error");
      return false;
    }
    if (!lines.length) return false;
    this.#reset();
    this.kind = kind;
    this.total = lines.length;
    this.status = "running";
    return true;
  }

  readonly #reloadLines = (): Promise<void> => room.loadConversations();
  readonly #reloadArchive = (): Promise<void> => room.loadArchived();
  #pending = new Set<() => Promise<void>>();
  #refreshing = false;

  /** Reload a list beside the batch; reloads asked for meanwhile collapse into one more. */
  #refresh(reload: () => Promise<void>): void {
    this.#pending.add(reload);
    if (this.#refreshing) return;
    this.#refreshing = true;
    void (async () => {
      for (const next of this.#pending) {
        this.#pending.delete(next);
        await next().catch(ignore);
      }
      this.#refreshing = false;
    })();
  }

  async #run(
    order: readonly string[],
    lines: readonly Conversation[],
    step: (id: string, live: () => boolean) => Promise<void>,
  ): Promise<void> {
    const started = readSessionId();
    const live = (): boolean => readSessionId() === started;
    const names = new Map(lines.map((line) => [line.id, line.name]));
    for (const id of order) {
      if (this.cancelRequested || !live()) break;
      const name = names.get(id) ?? id;
      this.currentName = name;
      try {
        await step(id, live);
        this.succeeded += 1;
      } catch (error: unknown) {
        const reason = error instanceof ApiError ? error.message : "could not finish";
        this.failed = [...this.failed, `${name}: ${reason}`];
      }
      this.completed += 1;
    }
    if (!live()) {
      this.#reset();
      return;
    }
    this.#finish();
  }

  #finish(): void {
    const cut = this.cancelRequested && this.completed < this.total;
    this.currentName = "";
    if (this.kind === "archive") {
      this.#refresh(this.#reloadLines);
      room.refreshArchiveIfOpen();
    } else {
      this.#refresh(this.#reloadArchive);
    }
    if (!cut && !this.failed.length) {
      const message = `${plural(this.succeeded)} ${this.kind === "archive" ? "archived" : "purged"}`;
      this.#reset();
      room.showNotice(message);
      return;
    }
    this.status = cut ? "cancelled" : "done";
  }
}

export const bulkJobs = new BulkJobs();
