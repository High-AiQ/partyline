import { desktopDriveApi, type UtteranceOptions } from "../lib/desktop-drive-api";
import type * as Desktop from "../lib/desktop-drive-contracts";
import { errorMessage, filterApprovalErrors } from "../lib/desktop-drive-state-helpers";
import { session } from "./session.svelte.js";
export class DesktopDriveState {
  devices = $state<Desktop.DesktopDevice[]>([]);
  active = $state<Desktop.DesktopActiveSession | null>(null);
  pending = $state<Desktop.DesktopApproval[]>([]);
  settings = $state<Desktop.DesktopDriveSettings | null>(null);
  realtimeSttStates = $state<Record<string, Desktop.DesktopRealtimeSttState>>({});
  loaded = $state(false);
  barOpen = $state(true);
  connecting = $state(false);
  disconnecting = $state(false);
  resuming = $state(false);
  sendingUtterance = $state(false);
  decidingReqId = $state<string | null>(null);
  error = $state<string | null>(null);
  approvalErrors = $state<Record<string, string>>({});
  lastResult = $state<Desktop.DesktopUtteranceResult | null>(null);
  #accountEpoch = 0;
  #mutationGeneration = 0;
  #loadGeneration = 0;
  #stateLogin: string | null = null;
  #sameLogin(accountEpoch: number, startedLogin: string): boolean {
    return accountEpoch === this.#accountEpoch && session.loginIdentity() === startedLogin;
  }
  #applySnapshot(
    snapshot: Pick<Desktop.DesktopWireEvent, "devices" | "active" | "pending" | "realtime_stt_states">,
    login: string,
  ): void {
    const wasActive = this.active !== null;
    this.#stateLogin = login;
    this.devices = snapshot.devices;
    this.active = snapshot.active;
    this.pending = snapshot.pending;
    if (snapshot.realtime_stt_states && Object.keys(snapshot.realtime_stt_states).length > 0) {
      this.realtimeSttStates = { ...this.realtimeSttStates, ...snapshot.realtime_stt_states };
    }
    this.loaded = true;
    if (!wasActive && snapshot.active) this.barOpen = true;
    if (!snapshot.active) this.lastResult = null;
    if (snapshot.active && ["thinking", "driving", "needs_input"].includes(snapshot.active.status))
      this.error = null;
    this.approvalErrors = filterApprovalErrors(this.approvalErrors, (key) =>
      this.pending.some((item) => item.req_id === key),
    );
  }
  async load(): Promise<void> {
    const accountEpoch = this.#accountEpoch;
    const startedLogin = session.loginIdentity();
    const loadGeneration = ++this.#loadGeneration;
    const snapshot = await desktopDriveApi.status({
      canRetry: () => this.#sameLogin(accountEpoch, startedLogin) && loadGeneration === this.#loadGeneration,
    });
    if (!this.#sameLogin(accountEpoch, startedLogin) || loadGeneration !== this.#loadGeneration) return;
    this.settings = snapshot.settings;
    this.#applySnapshot(snapshot, startedLogin);
  }
  applyEvent(event: Desktop.DesktopWireEvent, expectedLogin?: string): void {
    const currentLogin = session.loginIdentity();
    if (expectedLogin !== undefined && currentLogin !== expectedLogin) return;
    this.#mutationGeneration++;
    this.#loadGeneration++;
    this.#applySnapshot(event, expectedLogin ?? currentLogin);
  }
  async connect(
    deviceId?: string | null,
    convId?: string | null,
  ): Promise<Desktop.DesktopActiveSession | null> {
    if (this.connecting) return null;
    const accountEpoch = this.#accountEpoch;
    const startedLogin = session.loginIdentity();
    if (!(this.#stateLogin === null || this.#stateLogin === startedLogin)) return null;
    let attemptGeneration = this.#mutationGeneration;
    const stillDisconnected = (): boolean =>
      this.#sameLogin(accountEpoch, startedLogin) && this.active === null;
    const canRetry = (): boolean => {
      if (!stillDisconnected()) return false;
      attemptGeneration = this.#mutationGeneration;
      return true;
    };
    this.connecting = true;
    this.error = null;
    try {
      const payload: { device_id?: string | null; conv_id?: string | null } = {};
      if (deviceId !== undefined) payload.device_id = deviceId;
      if (convId !== undefined) payload.conv_id = convId;
      const connected = await desktopDriveApi.connect(payload, { canRetry });
      if (!this.#sameLogin(accountEpoch, startedLogin)) return null;
      if (attemptGeneration === this.#mutationGeneration) {
        this.#loadGeneration++;
        this.#stateLogin = startedLogin;
        this.active = connected;
        this.barOpen = true;
      }
      return connected;
    } catch (failure: unknown) {
      if (stillDisconnected()) this.error = errorMessage(failure, "Could not connect desktop control");
      return null;
    } finally {
      if (accountEpoch === this.#accountEpoch) this.connecting = false;
    }
  }
  async disconnect(): Promise<boolean> {
    if (this.disconnecting) return false;
    const accountEpoch = this.#accountEpoch;
    const startedLogin = session.loginIdentity();
    if (!(this.#stateLogin === null || this.#stateLogin === startedLogin)) return false;
    const mutationGeneration = this.#mutationGeneration;
    const targetSessionId = this.active?.session_id ?? null;
    const stillTarget = (): boolean =>
      this.#sameLogin(accountEpoch, startedLogin) &&
      (targetSessionId !== null
        ? this.active?.session_id === targetSessionId
        : mutationGeneration === this.#mutationGeneration && this.active === null);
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
      if (stillTarget()) this.error = errorMessage(failure, "Could not disconnect desktop control");
      return false;
    } finally {
      if (accountEpoch === this.#accountEpoch) this.disconnecting = false;
    }
  }
  async resume(): Promise<Desktop.DesktopActiveSession | null> {
    if (this.resuming || this.disconnecting) return null;
    const accountEpoch = this.#accountEpoch;
    const startedLogin = session.loginIdentity();
    const targetSessionId = this.active?.session_id;
    let attemptGeneration = this.#mutationGeneration;
    if (!targetSessionId || !(this.#stateLogin === null || this.#stateLogin === startedLogin)) return null;
    const stillTarget = (): boolean =>
      this.#sameLogin(accountEpoch, startedLogin) && this.active?.session_id === targetSessionId;
    const canRetry = (): boolean => {
      if (!stillTarget()) return false;
      attemptGeneration = this.#mutationGeneration;
      return true;
    };
    this.resuming = true;
    try {
      const resumed = await desktopDriveApi.resume({ canRetry });
      if (!stillTarget() || attemptGeneration !== this.#mutationGeneration) return null;
      this.#loadGeneration++;
      this.active = resumed;
      this.error = null;
      return resumed;
    } catch (failure: unknown) {
      if (stillTarget() && attemptGeneration === this.#mutationGeneration)
        this.error = errorMessage(failure, "Could not hand desktop control back");
      return null;
    } finally {
      if (accountEpoch === this.#accountEpoch) this.resuming = false;
    }
  }
  sendText(
    text: string,
    expectedSessionId?: string,
    expectedLogin?: string,
  ): Promise<Desktop.DesktopUtteranceResult | null> {
    const trimmed = text.trim();
    if (!trimmed) return Promise.resolve(null);
    return this.#runUtterance(
      (options) => desktopDriveApi.utteranceText(trimmed, options),
      "Could not send desktop instruction",
      expectedSessionId,
      expectedLogin,
    );
  }
  sendAudio(
    audio: Blob,
    expectedSessionId?: string,
    expectedLogin?: string,
    signal?: AbortSignal,
    handsFree?: boolean,
  ): Promise<Desktop.DesktopUtteranceResult | null> {
    return this.#runUtterance(
      (options) => desktopDriveApi.utteranceAudio(audio, { ...options, ...(handsFree && { handsFree }) }),
      "Could not send desktop voice instruction",
      expectedSessionId,
      expectedLogin,
      signal,
    );
  }
  async #runUtterance(
    call: (options: UtteranceOptions) => Promise<Desktop.DesktopUtteranceResult>,
    fallback: string,
    expectedSessionId?: string,
    expectedLogin?: string,
    signal?: AbortSignal,
  ): Promise<Desktop.DesktopUtteranceResult | null> {
    if (signal?.aborted || this.sendingUtterance) return null;
    const currentLogin = session.loginIdentity();
    const startedLogin = expectedLogin ?? currentLogin;
    if (currentLogin !== startedLogin || !(this.#stateLogin === null || this.#stateLogin === startedLogin))
      return null;
    const sessionId = expectedSessionId ?? this.active?.session_id ?? null;
    if (!sessionId || this.active?.session_id !== sessionId) return null;
    const accountEpoch = this.#accountEpoch;
    const stillSession = (): boolean =>
      !signal?.aborted &&
      this.#sameLogin(accountEpoch, startedLogin) &&
      this.active?.session_id === sessionId;
    this.sendingUtterance = true;
    this.error = null;
    try {
      const result = await call({ sessionId, canRetry: stillSession, ...(signal && { signal }) });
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
  approve(reqId: string): Promise<Desktop.DesktopActiveSession | null> {
    return this.#decide(reqId, true);
  }
  async decline(reqId: string): Promise<boolean> {
    return (await this.#decide(reqId, false)) !== null;
  }
  async #decide(reqId: string, approve: true): Promise<Desktop.DesktopActiveSession | null>;
  async #decide(reqId: string, approve: false): Promise<true | null>;
  async #decide(reqId: string, approve: boolean): Promise<Desktop.DesktopActiveSession | true | null> {
    if (this.decidingReqId !== null) return null;
    const accountEpoch = this.#accountEpoch;
    const startedLogin = session.loginIdentity();
    if (!(this.#stateLogin === null || this.#stateLogin === startedLogin)) return null;
    let attemptGeneration = this.#mutationGeneration;
    const stillPending = (): boolean => {
      const ok =
        this.#sameLogin(accountEpoch, startedLogin) &&
        (!approve || this.active === null) &&
        this.pending.some((item) => item.req_id === reqId);
      if (ok) attemptGeneration = this.#mutationGeneration;
      return ok;
    };
    this.decidingReqId = reqId;
    this.approvalErrors = filterApprovalErrors(this.approvalErrors, (key) => key !== reqId);
    try {
      let approved: Desktop.DesktopActiveSession | null = null;
      if (approve) approved = await desktopDriveApi.approve(reqId, { canRetry: stillPending });
      else await desktopDriveApi.decline(reqId, { canRetry: stillPending });
      if (!this.#sameLogin(accountEpoch, startedLogin)) return null;
      if (attemptGeneration === this.#mutationGeneration) {
        this.#loadGeneration++;
        this.pending = this.pending.filter((item) => item.req_id !== reqId);
        if (approved) {
          this.#stateLogin = startedLogin;
          this.active = approved;
          this.barOpen = true;
        }
      }
      return approved ?? true;
    } catch (failure: unknown) {
      if (this.#sameLogin(accountEpoch, startedLogin) && this.pending.some((item) => item.req_id === reqId)) {
        const verb = approve ? "approve" : "decline";
        this.approvalErrors = {
          ...this.approvalErrors,
          [reqId]: errorMessage(failure, `Could not ${verb} desktop control request`),
        };
      }
      return null;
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
    this.#stateLogin = null;
    this.devices = [];
    this.active = null;
    this.pending = [];
    this.settings = null;
    this.realtimeSttStates = {};
    this.loaded = false;
    this.barOpen = true;
    this.connecting = this.disconnecting = this.resuming = this.sendingUtterance = false;
    this.decidingReqId = this.error = this.lastResult = null;
    this.approvalErrors = {};
  }
}
export const desktopDrive = new DesktopDriveState();
