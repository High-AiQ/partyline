import { pairedDevices } from "./paired-devices.svelte.js";
/**
 * The authenticated operator, and the things that belong to the server rather
 * than to a line: the adapter registry, saved presets, and version badge.
 */

import type { PresetStatus } from "../lib/preset-contracts";
import { api } from "../lib/api";
import type { Adapter, AuthTokenResponse, AuthUser, Preset } from "../lib/contracts";
import {
  clearStoredTokens,
  configureAuthHandlers,
  isAuthStorageKey,
  readAccessToken,
  storeTokens,
} from "../lib/http";
import { readOrMintClientId } from "../lib/identity";
import { readSessionId } from "../lib/session-id";
import { desktopDrive } from "./desktop-drive.svelte.js";
import { voicePresets } from "./voice-presets.svelte.js";

class Session {
  user = $state<AuthUser | null>(null);
  authReady = $state(false);
  loginId = $state<string | null>(readSessionId());
  clientId = readOrMintClientId();
  version = $state<string | null>(null);
  instanceName = $state<string | null>(null);

  adapters = $state<Adapter[]>([]);
  presets = $state<Preset[]>([]);

  get handle(): string | null {
    return this.user?.handle ?? null;
  }

  get signedIn(): boolean {
    return this.authReady && this.user !== null;
  }

  /** Changes on sign-in, sign-out, and cross-tab signed-in → signed-in account switches. */
  get authKey(): string | null {
    if (!this.signedIn || !this.user) return null;
    return `${this.loginId ?? ""}:${String(this.user.id)}`;
  }

  /** Live login identity (stored session id + user id) for cross-tab staleness guards. */
  loginIdentity(): string {
    return `${readSessionId() ?? ""}:${this.user ? String(this.user.id) : ""}`;
  }

  syncStoredLogin(): void {
    const next = readSessionId();
    if (next !== this.loginId) {
      this.loginId = next;
      pairedDevices.devices = [];
      desktopDrive.reset();
    }
  }

  async register(email: string, password: string, handle: string): Promise<void> {
    this.acceptTokens(await api.register({ email, password, handle }));
  }

  async login(email: string, password: string): Promise<void> {
    this.acceptTokens(await api.login({ email, password }));
  }

  async changeHandle(handle: string): Promise<void> {
    this.user = await api.changeHandle({ handle });
  }

  /** Validate a cached access token without letting an old request clobber a
   *  login that completed while `/me` was in flight. */
  async loadCurrentUser(): Promise<void> {
    const startedWith = readAccessToken();
    const startedSessionId = readSessionId();
    if (!startedWith) {
      this.user = null;
      this.loginId = null;
      this.authReady = true;
      return;
    }
    try {
      const user = await api.me();
      if (readAccessToken() === startedWith && readSessionId() === startedSessionId) {
        if (this.user && this.user.id !== user.id) {
          pairedDevices.devices = [];
          desktopDrive.reset();
        }
        this.loginId = startedSessionId;
        this.user = user;
      }
    } catch {
      // The transport clears only on an unrecoverable 401. A network or
      // contract failure must not destroy a still-valid persisted session.
    } finally {
      this.authReady = true;
    }
  }

  logout(): void {
    this.clearSession();
  }

  acceptTokens(tokens: AuthTokenResponse): void {
    const previousLogin = this.loginId;
    const previousUserId = this.user?.id ?? null;
    storeTokens(tokens.access_token, tokens.refresh_token);
    this.loginId = readSessionId();
    if (
      (previousLogin !== null && previousLogin !== this.loginId) ||
      (previousUserId !== null && previousUserId !== tokens.user.id)
    ) {
      pairedDevices.devices = [];
      desktopDrive.reset();
    }
    this.user = tokens.user;
    this.authReady = true;
  }

  clearSession(): void {
    clearStoredTokens();
    this.loginId = null;
    pairedDevices.devices = [];
    desktopDrive.reset();
    this.user = null;
    this.authReady = true;
  }

  async loadVersion(): Promise<void> {
    try {
      const identity = await api.version();
      this.version = identity.version;
      this.instanceName = identity.instance_name;
    } catch {
      /* the badge is decoration; a server too sick to answer will say so elsewhere */
    }
  }

  /** The release the socket just told us it is. Required on every hello, so
   *  there is no "leave whatever the badge already said" branch — keeping one
   *  is how the badge stayed on `v0.21.1` against a `v0.21.3` server. */
  acceptServerVersion(version: string): void {
    this.version = version;
  }

  /** Everything a handshake makes stale. The adapter list follows the same
   *  rule as the version badge: every handshake may follow a server whose
   *  adapters changed — an import, a reload, a restart onto a new release —
   *  and a Python-only release deliberately reloads no tab, so mount-time
   *  state would otherwise be the only state a document ever has. A picker
   *  omitting an adapter the server had offered for an hour was this
   *  staleness, observed live. */
  acceptHandshake(version: string, instanceName: string | null, handle: string): void {
    this.acceptServerVersion(version);
    this.instanceName = instanceName;
    if (this.user && this.user.handle !== handle) this.user = { ...this.user, handle };
    void this.loadAdapters();
    // A restart may have added recognizers: the mic follows the server too.
    voicePresets.ensure();
  }

  async loadAdapters(): Promise<void> {
    try {
      this.adapters = await api.adapters();
    } catch {
      this.adapters = [];
    }
  }

  async refreshPresets(): Promise<PresetStatus> {
    const [presets, status] = await Promise.all([api.presets(), api.presetStatus()]);
    this.presets = presets;
    return status;
  }

  async loadPresets(): Promise<void> {
    try {
      this.presets = await api.presets();
    } catch {
      this.presets = [];
    }
  }
}

export const session = new Session();

configureAuthHandlers({
  onRefreshed: (tokens) => {
    session.user = tokens.user;
  },
  onSessionCleared: () => {
    session.clearSession();
  },
});

// Tokens are shared between tabs; keep the in-memory user equally shared.
// Storage events fire only in the other documents, never the writer itself.
if (typeof window !== "undefined") {
  window.addEventListener("storage", (event) => {
    if (event.storageArea === localStorage && isAuthStorageKey(event.key)) {
      session.syncStoredLogin();
      void session.loadCurrentUser();
    }
  });
}
