import type { StorageCleanupStatus } from "../lib/storage-cleanup-contracts";

export class StorageCleanupState {
  status = $state.raw<StorageCleanupStatus | null>(null);
  connections = $state(0);
  completions = $state(0);
  // REST requests use this to avoid overwriting newer WebSocket frames.
  wireRevision = 0;

  connected(): void {
    this.connections++;
  }

  receive(status: StorageCleanupStatus): void {
    const previous = this.status;
    if (previous?.started_at != null && status.started_at != null) {
      if (status.started_at < previous.started_at) return;
      if (status.started_at === previous.started_at && previous.finished_at != null) return;
    }
    this.wireRevision++;
    this.status = status;
    if (status.finished_at != null) this.completions++;
  }

  hydrate(status: StorageCleanupStatus, wireRevision: number): void {
    if (wireRevision === this.wireRevision) this.status = status;
  }
}

export const storageCleanup = new StorageCleanupState();
