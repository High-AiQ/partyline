/** Account-scoped live desktop drive state, synced via REST bootstrap and WebSocket events. */
import { desktopDriveApi } from "../lib/desktop-drive-api";
import type {
  DesktopActiveSession,
  DesktopApproval,
  DesktopDevice,
  DesktopDriveSettings,
  DesktopUtteranceResult,
  DesktopWireEvent,
} from "../lib/desktop-drive-contracts";
import { session } from "./session.svelte.js";

function errorMessage(failure: unknown, fallback: string): string {
  return failure instanceof Error && failure.message ? failure.message : fallback;
}

export class DesktopDriveState {
  devices = $state<DesktopDevice[]>([]);
  active = $state<DesktopActiveSession | null>(null);
  pending = $state<DesktopApproval[]>([]);
  settings = $state<DesktopDriveSettings | null>(null);
  loaded = $state(false);
  barOpen = $state(true);
  connecting = $state(false);
  disconnecting = $state(false);
  sendingUtterance = $state(false);
  decidingReqId = $state<string | null>(null);
  error = $state<string | null>(null);
  approvalErrors = $state<Record<string, string>>({});
  lastResult = $state<DesktopUtteranceResult | null>(null);
  /** Incremented on reset() so pre-logout responses never leak into a later login. */
  #accountEpoch = 0;
  /** Incremented on authoritative WS snapshots and reset() so delayed REST replies cannot clobber them. */
  #mutationGeneration = 0;
  /** Incremented on every load(), WS snapshot, reset(), or accepted mutation so stale loads lose. */
  #loadGeneration = 0;

  #sameLogin(accountEpoch: number, startedLogin: string): boolean {
    return accountEpoch === this.#accountEpoch && session.loginIdentity() === startedLogin;
  }

  async load(): Promise<void> {
    const accountEpoch = this.#accountEpoch;
    const startedLogin = session.loginIdentity();
    const loadGeneration = ++this.#loadGeneration;
    const snapshot = await desktopDriveApi.status({
      canRetry: () => this.#sameLogin(accountEpoch, startedLogin) && loadGeneration === this.#loadGeneration,
    });
    if (!this.#sameLogin(accountEpoch, startedLogin) || loadGeneration !== this.#loadGeneration) return;
    const wasActive = this.active !== null;
    this.devices = snapshot.devices;
    this.active = snapshot.active;
    this.pending = snapshot.pending;
    this.settings = snapshot.settings;
    this.loaded = true;
    if (!wasActive && snapshot.active) this.barOpen = true;
    if (!snapshot.active) this.lastResult = null;
    this.#pruneApprovalErrors();
  }

  applyEvent(event: DesktopWireEvent, expectedLogin?: string): void {
    if (expectedLogin !== undefined && session.loginIdentity() !== expectedLogin) return;
    this.#mutationGeneration++;
    this.#loadGeneration++;
    const wasActive = this.active !== null;
    this.devices = event.devices;
    this.active = event.active;
    this.pending = event.pending;
    this.loaded = true;
    if (!wasActive && event.active) this.barOpen = true;
    if (!event.active) this.lastResult = null;
    this.#pruneApprovalErrors();
  }

  async connect(deviceId?: string | null, convId?: string | null): Promise<DesktopActiveSession | null> {
    if (this.connecting) return null;
    const accountEpoch = this.#accountEpoch;
    const startedLogin = session.loginIdentity();
    const mutationGeneration = this.#mutationGeneration;
    this.connecting = true;
    this.error = null;
    try {
      const payload: { device_id?: string | null; conv_id?: string | null } = {};
      if (deviceId !== undefined) payload.device_id = deviceId;
      if (convId !== undefined) payload.conv_id = convId;
      const connected = await desktopDriveApi.connect(payload, {
        canRetry: () =>
          this.#sameLogin(accountEpoch, startedLogin) &&
          mutationGeneration === this.#mutationGeneration &&
          this.active === null,
      });
      if (!this.#sameLogin(accountEpoch, startedLogin)) return null;
      if (mutationGeneration === this.#mutationGeneration) {
        this.#loadGeneration++;
        this.active = connected;
        this.barOpen = true;
      }
      return connected;
    } catch (failure: unknown) {
      if (this.#sameLogin(accountEpoch, startedLogin) && mutationGeneration === this.#mutationGeneration) {
        this.error = errorMessage(failure, "Could not connect desktop control");
      }
      return null;
    } finally {
      if (accountEpoch === this.#accountEpoch) this.connecting = false;
    }
  }

  async disconnect(): Promise<boolean> {
    if (this.disconnecting) return false;
    const accountEpoch = this.#accountEpoch;
    const startedLogin = session.loginIdentity();
    const mutationGeneration = this.#mutationGeneration;
    const targetSessionId = this.active?.session_id ?? null;
    const stillTarget = (): boolean =>
      this.#sameLogin(accountEpoch, startedLogin) &&
      mutationGeneration === this.#mutationGeneration &&
      (targetSessionId === null || this.active?.session_id === targetSessionId);
    this.disconnecting = true;
    this.error = null;
    try {
      await desktopDriveApi.disconnect({ canRetry: stillTarget });
      if (!this.#sameLogin(accountEpoch, startedLogin)) return false;
      if (stillTarget()) {
        this.#loadGeneration++;
        this.active = null;
        this.lastResult = null;
      }
      return true;
    } catch (failure: unknown) {
      if (stillTarget()) {
        this.error = errorMessage(failure, "Could not disconnect desktop control");
      }
      return false;
    } finally {
      if (accountEpoch === this.#accountEpoch) this.disconnecting = false;
    }
  }

  sendText(text: string, expectedSessionId?: string): Promise<DesktopUtteranceResult | null> {
    const trimmed = text.trim();
    if (!trimmed) return Promise.resolve(null);
    return this.#runUtterance(
      (canRetry) => desktopDriveApi.utteranceText(trimmed, { canRetry }),
      "Could not send desktop instruction",
      expectedSessionId,
    );
  }

  sendAudio(wav: Blob, expectedSessionId?: string): Promise<DesktopUtteranceResult | null> {
    return this.#runUtterance(
      (canRetry) => desktopDriveApi.utteranceAudio(wav, { canRetry }),
      "Could not send desktop voice instruction",
      expectedSessionId,
    );
  }

  async #runUtterance(
    call: (canRetry: () => boolean) => Promise<DesktopUtteranceResult>,
    fallback: string,
    expectedSessionId?: string,
  ): Promise<DesktopUtteranceResult | null> {
    if (this.sendingUtterance) return null;
    const sessionId = expectedSessionId ?? this.active?.session_id ?? null;
    if (expectedSessionId !== undefined && this.active?.session_id !== expectedSessionId) return null;
    const accountEpoch = this.#accountEpoch;
    const startedLogin = session.loginIdentity();
    const stillSession = (): boolean =>
      this.#sameLogin(accountEpoch, startedLogin) && this.active?.session_id === sessionId;
    this.sendingUtterance = true;
    this.error = null;
    try {
      const result = await call(stillSession);
      if (!stillSession()) return null;
      this.lastResult = result;
      if (!result.ok && result.summary) this.error = result.summary;
      return result;
    } catch (failure: unknown) {
      if (stillSession()) this.error = errorMessage(failure, fallback);
      return null;
    } finally {
      if (accountEpoch === this.#accountEpoch) this.sendingUtterance = false;
    }
  }

  async approve(reqId: string): Promise<DesktopActiveSession | null> {
    if (this.decidingReqId !== null) return null;
    const accountEpoch = this.#accountEpoch;
    const startedLogin = session.loginIdentity();
    const mutationGeneration = this.#mutationGeneration;
    const stillPending = (): boolean =>
      this.#sameLogin(accountEpoch, startedLogin) &&
      mutationGeneration === this.#mutationGeneration &&
      this.pending.some((item) => item.req_id === reqId);
    this.decidingReqId = reqId;
    this.#clearApprovalError(reqId);
    try {
      const approved = await desktopDriveApi.approve(reqId, { canRetry: stillPending });
      if (!this.#sameLogin(accountEpoch, startedLogin)) return null;
      if (mutationGeneration === this.#mutationGeneration) {
        this.#loadGeneration++;
        this.active = approved;
        this.pending = this.pending.filter((item) => item.req_id !== reqId);
        this.barOpen = true;
      }
      return approved;
    } catch (failure: unknown) {
      if (this.#sameLogin(accountEpoch, startedLogin) && this.pending.some((item) => item.req_id === reqId)) {
        this.approvalErrors = {
          ...this.approvalErrors,
          [reqId]: errorMessage(failure, "Could not approve desktop control request"),
        };
      }
      return null;
    } finally {
      if (accountEpoch === this.#accountEpoch) this.decidingReqId = null;
    }
  }

  async decline(reqId: string): Promise<boolean> {
    if (this.decidingReqId !== null) return false;
    const accountEpoch = this.#accountEpoch;
    const startedLogin = session.loginIdentity();
    const mutationGeneration = this.#mutationGeneration;
    const stillPending = (): boolean =>
      this.#sameLogin(accountEpoch, startedLogin) &&
      mutationGeneration === this.#mutationGeneration &&
      this.pending.some((item) => item.req_id === reqId);
    this.decidingReqId = reqId;
    this.#clearApprovalError(reqId);
    try {
      await desktopDriveApi.decline(reqId, { canRetry: stillPending });
      if (!this.#sameLogin(accountEpoch, startedLogin)) return false;
      if (mutationGeneration === this.#mutationGeneration) {
        this.#loadGeneration++;
        this.pending = this.pending.filter((item) => item.req_id !== reqId);
      }
      return true;
    } catch (failure: unknown) {
      if (this.#sameLogin(accountEpoch, startedLogin) && this.pending.some((item) => item.req_id === reqId)) {
        this.approvalErrors = {
          ...this.approvalErrors,
          [reqId]: errorMessage(failure, "Could not decline desktop control request"),
        };
      }
      return false;
    } finally {
      if (accountEpoch === this.#accountEpoch) this.decidingReqId = null;
    }
  }

  clearError(): void {
    this.error = null;
  }

  reset(): void {
    this.#accountEpoch++;
    this.#mutationGeneration++;
    this.#loadGeneration++;
    this.devices = [];
    this.active = null;
    this.pending = [];
    this.settings = null;
    this.loaded = false;
    this.barOpen = true;
    this.connecting = false;
    this.disconnecting = false;
    this.sendingUtterance = false;
    this.decidingReqId = null;
    this.error = null;
    this.approvalErrors = {};
    this.lastResult = null;
  }

  #clearApprovalError(reqId: string): void {
    if (!(reqId in this.approvalErrors)) return;
    const next: Record<string, string> = {};
    for (const [key, value] of Object.entries(this.approvalErrors)) {
      if (key !== reqId) next[key] = value;
    }
    this.approvalErrors = next;
  }

  #pruneApprovalErrors(): void {
    const entries = Object.entries(this.approvalErrors).filter(([key]) =>
      this.pending.some((item) => item.req_id === key),
    );
    if (entries.length !== Object.keys(this.approvalErrors).length) {
      this.approvalErrors = Object.fromEntries(entries);
    }
  }
}

export const desktopDrive = new DesktopDriveState();
