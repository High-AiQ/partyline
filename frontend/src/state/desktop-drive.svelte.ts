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
  #generation = 0;

  async load(): Promise<void> {
    const generation = ++this.#generation;
    const snapshot = await desktopDriveApi.status();
    if (generation !== this.#generation) return;
    const wasActive = this.active !== null;
    this.devices = snapshot.devices;
    this.active = snapshot.active;
    this.pending = snapshot.pending;
    this.settings = snapshot.settings;
    this.loaded = true;
    if (!wasActive && snapshot.active) this.barOpen = true;
    this.#pruneApprovalErrors();
  }

  applyEvent(event: DesktopWireEvent): void {
    this.#generation++;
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
    this.connecting = true;
    this.error = null;
    try {
      const payload: { device_id?: string | null; conv_id?: string | null } = {};
      if (deviceId !== undefined) payload.device_id = deviceId;
      if (convId !== undefined) payload.conv_id = convId;
      const session = await desktopDriveApi.connect(payload);
      this.active = session;
      this.barOpen = true;
      return session;
    } catch (failure: unknown) {
      this.error = errorMessage(failure, "Could not connect desktop control");
      return null;
    } finally {
      this.connecting = false;
    }
  }

  async disconnect(): Promise<boolean> {
    if (this.disconnecting) return false;
    this.disconnecting = true;
    this.error = null;
    try {
      await desktopDriveApi.disconnect();
      this.active = null;
      this.lastResult = null;
      return true;
    } catch (failure: unknown) {
      this.error = errorMessage(failure, "Could not disconnect desktop control");
      return false;
    } finally {
      this.disconnecting = false;
    }
  }

  async sendText(text: string): Promise<DesktopUtteranceResult | null> {
    const trimmed = text.trim();
    if (!trimmed || this.sendingUtterance) return null;
    this.sendingUtterance = true;
    this.error = null;
    try {
      const result = await desktopDriveApi.utteranceText(trimmed);
      this.lastResult = result;
      if (!result.ok && result.summary) this.error = result.summary;
      return result;
    } catch (failure: unknown) {
      this.error = errorMessage(failure, "Could not send desktop instruction");
      return null;
    } finally {
      this.sendingUtterance = false;
    }
  }

  async sendAudio(wav: Blob): Promise<DesktopUtteranceResult | null> {
    if (this.sendingUtterance) return null;
    this.sendingUtterance = true;
    this.error = null;
    try {
      const result = await desktopDriveApi.utteranceAudio(wav);
      this.lastResult = result;
      if (!result.ok && result.summary) this.error = result.summary;
      return result;
    } catch (failure: unknown) {
      this.error = errorMessage(failure, "Could not send desktop voice instruction");
      return null;
    } finally {
      this.sendingUtterance = false;
    }
  }

  async approve(reqId: string): Promise<DesktopActiveSession | null> {
    if (this.decidingReqId !== null) return null;
    this.decidingReqId = reqId;
    this.#clearApprovalError(reqId);
    try {
      const session = await desktopDriveApi.approve(reqId);
      this.active = session;
      this.pending = this.pending.filter((item) => item.req_id !== reqId);
      this.barOpen = true;
      return session;
    } catch (failure: unknown) {
      this.approvalErrors = {
        ...this.approvalErrors,
        [reqId]: errorMessage(failure, "Could not approve desktop control request"),
      };
      return null;
    } finally {
      this.decidingReqId = null;
    }
  }

  async decline(reqId: string): Promise<boolean> {
    if (this.decidingReqId !== null) return false;
    this.decidingReqId = reqId;
    this.#clearApprovalError(reqId);
    try {
      await desktopDriveApi.decline(reqId);
      this.pending = this.pending.filter((item) => item.req_id !== reqId);
      return true;
    } catch (failure: unknown) {
      this.approvalErrors = {
        ...this.approvalErrors,
        [reqId]: errorMessage(failure, "Could not decline desktop control request"),
      };
      return false;
    } finally {
      this.decidingReqId = null;
    }
  }

  clearError(): void {
    this.error = null;
  }

  reset(): void {
    this.#generation++;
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
