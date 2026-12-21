import { storageCleanup } from "./storage-cleanup.svelte.js";
/** The room: lines, the active line, and everything on it.
 *  `#epoch` rises on line changes so late fetches cannot overwrite the chosen line. */

import { SvelteSet } from "svelte/reactivity";
import { api } from "../lib/api";
import { hierarchyApi } from "../lib/hierarchy-api";
import { toggleReaction } from "../lib/reaction-api";
import type {
  Attachment,
  ChatMessage,
  Conversation,
  LineLiveEvent,
  ReattachAction,
  ReattachOfferEvent,
  WireEvent,
} from "../lib/contracts";
import { session } from "./session.svelte.js";
import { sayOnLine } from "../lib/room-say";
import { sendFailures } from "./send-failures.svelte.js";
import { sendOffLine } from "../lib/offline-wire";
import type { WireIdentity } from "../lib/wire-commands";
import { approvals } from "./approvals.svelte";
import { writeSet } from "./write-set.svelte.js";
import { memoryRequest } from "./memory-request.svelte.js";
import { leavePendingBanners, openPendingBanners, resyncPendingBanners } from "./room-pending-sync.js";
import { onRoomWireEvent } from "./room-wire-events.js";
import { wire } from "./wire.svelte.js";
import type { WireContext } from "./wire.svelte.js";
import { clearConversationRoute, routedConversationId, setConversationRoute } from "../lib/routing";
import { isLive, withoutForgotten } from "../lib/attachments";
import { MessageHistory } from "./message-history.svelte";
import { lineLiveState } from "./line-live-state.svelte.js";
import { presenceSync } from "./presence-coordinator.svelte.js";
import { draft } from "./draft.svelte.js";
import { LinePins } from "./line-pins.svelte.js";
import type { ScreenShare } from "../lib/helper-api";

export interface RoomNotice {
  message: string;
  kind: "" | "error";
}

function ignoreBackgroundFailure(): void {
  // Best-effort refreshes already have a primary UI state to preserve.
}
class Room {
  conversations = $state<Conversation[]>([]);
  archived = $state<Conversation[]>([]);
  archiveOpen = $state(false);
  conversation = $state<Conversation | null>(null);
  attachments = $state<Attachment[]>([]);
  captains = $state<Record<string, string | null>>({});
  captainRevision = 0;
  reattachOffer = $state<ReattachOfferEvent | null>(null);
  screenShare = $state<ScreenShare | null>(null);
  history = new MessageHistory(() => session.handle);
  pins = new LinePins();
  replyTarget = $state.raw<ChatMessage | null>(null);
  attention = new SvelteSet<string>();
  #removed = new Set<string>();

  notice = $state<RoomNotice | null>(null);
  pendingMessages = $state<{ id: number; convId: string; body: string }[]>([]);
  #pendingSequence = 0;

  #epoch = 0;
  #noticeTimer: ReturnType<typeof setTimeout> | null = null;

  get identity(): WireIdentity {
    if (!session.handle) throw new Error("authentication is required before joining a line");
    return { clientId: session.clientId };
  }

  get messages(): ChatMessage[] {
    return this.history.messages;
  }

  set messages(messages: ChatMessage[]) {
    this.history.replace(messages);
  }

  // ── the list ───────────────────────────────────────────────────────────
  async loadConversations(): Promise<void> {
    const updated = await api.conversations();
    lineLiveState.reconcile(this.conversations, updated);
    this.conversations = updated;
    // Arriving on a deep link: the route named a line before the list existed.
    const routedId = routedConversationId();
    if (!routedId) return;
    const routed = this.conversations.find((conversation) => conversation.id === routedId);
    if (routed && this.conversation?.id !== routed.id) void this.open(routed, { fromRoute: true });
  }

  async loadArchived(): Promise<void> {
    this.archived = await api.conversations(true);
  }

  refreshArchiveIfOpen(): void {
    if (this.archiveOpen) void this.loadArchived().catch(ignoreBackgroundFailure);
  }

  async createConversation(name: string): Promise<void> {
    const created = await api.createConversation(name);
    await this.loadConversations();
    void this.open(created);
  }

  // ── the line you are on ────────────────────────────────────────────────
  async open(conversation: Conversation, { fromRoute = false }: { fromRoute?: boolean } = {}): Promise<void> {
    const epoch = ++this.#epoch;
    const presenceFetch = presenceSync.open();
    if (!fromRoute) setConversationRoute(conversation.id);

    if (this.conversation && this.conversation.id !== conversation.id)
      sendFailures.dismiss(this.conversation.id);
    this.conversation = conversation;
    writeSet.activate(conversation.id);
    memoryRequest.activate(conversation.id);
    approvals.activate(conversation.id);
    draft.openLine(conversation.id);
    this.history.reset();
    this.replyTarget = null;
    this.pins.clear();
    this.attachments = [];
    this.attention.clear();
    this.#removed.clear();
    this.reattachOffer = null;
    this.screenShare = null;

    const boundLogin = session.loginIdentity();
    wire.connect(
      conversation.id,
      this.identity,
      (event, context) => {
        if (session.loginIdentity() === boundLogin) this.#onWireEvent(event, context);
      },
      () => {
        if (session.loginIdentity() === boundLogin) void this.resync().catch(ignoreBackgroundFailure);
      },
      (hello) => {
        if (session.loginIdentity() !== boundLogin) return;
        storageCleanup.connected();
        session.acceptHandshake(hello.version, hello.instance_name, hello.handle);
      },
    );

    let detail;
    try {
      detail = await api.conversation(conversation.id, false);
    } catch {
      // The line went away between being listed and being opened.
      if (epoch === this.#epoch) this.leave();
      return;
    }
    if (epoch !== this.#epoch) return;

    this.conversation = detail.conversation;
    this.attachments = withoutForgotten(detail.attachments, this.#removed);
    presenceSync.finish(presenceFetch, detail.presence, detail.working);
    this.history.seed(detail.messages, detail.has_more_messages);
    void this.#loadAttachmentGit(conversation.id, epoch).catch(ignoreBackgroundFailure);
    void this.pins.load(conversation.id).catch(ignoreBackgroundFailure);
    openPendingBanners(conversation.id);
    void this.loadConversations().catch(ignoreBackgroundFailure);
  }

  async resync(): Promise<void> {
    const conversation = this.conversation;
    if (!conversation) return;
    const epoch = this.#epoch;
    const afterId = this.history.newestId;
    const captainRevision = this.captainRevision;
    void hierarchyApi
      .lead(conversation.id)
      .then((lead) => {
        if (epoch === this.#epoch && captainRevision === this.captainRevision)
          this.setCaptain(conversation.id, lead.attachment_id);
      })
      .catch(ignoreBackgroundFailure);
    const [detail, presenceFetch] = await presenceSync.fetch(api.conversation(conversation.id, false));
    if (epoch !== this.#epoch) return;

    this.conversation = detail.conversation;
    this.attachments = withoutForgotten(detail.attachments, this.#removed);
    presenceSync.finish(presenceFetch, detail.presence, detail.working);
    this.history.merge(detail.messages);
    void this.#loadAttachmentGit(conversation.id, epoch).catch(ignoreBackgroundFailure);
    await this.history.catchUp(conversation.id, afterId);
    resyncPendingBanners(conversation.id);
  }

  async #loadAttachmentGit(conversationId: string, epoch: number): Promise<void> {
    const original = new Map(this.attachments.map((attachment) => [attachment.id, attachment]));
    const detail = await api.conversation(conversationId);
    if (epoch !== this.#epoch) return;
    const git = new Map(detail.attachments.map((attachment) => [attachment.id, attachment]));
    this.attachments = this.attachments.map((attachment) => {
      const refreshed = git.get(attachment.id);
      if (original.get(attachment.id) !== attachment || refreshed?.cwd !== attachment.cwd) return attachment;
      return { ...attachment, cwd_git: refreshed.cwd_git };
    });
  }

  async toggleReaction(messageId: number, emoji: string): Promise<void> {
    try {
      const message = await toggleReaction(messageId, emoji);
      this.history.updateReactions(message.id, message.reactions ?? []);
    } catch (failure: unknown) {
      this.showNotice(failure instanceof Error ? failure.message : "could not toggle reaction", "error");
    }
  }

  loadOlderMessages(): Promise<number> {
    const conversation = this.conversation;
    return conversation ? this.history.loadOlder(conversation.id) : Promise.resolve(0);
  }

  jumpToMessage(messageId: number): Promise<void> {
    const conversation = this.conversation;
    return conversation ? this.history.jumpAround(conversation.id, messageId) : Promise.resolve();
  }

  /** Step off the current line without choosing another. */
  leave({ clearRoute = true }: { clearRoute?: boolean } = {}): void {
    this.#epoch++;
    presenceSync.reset();
    wire.disconnect();
    if (this.conversation) sendFailures.dismiss(this.conversation.id);
    this.conversation = null;
    draft.leaveLine();
    this.history.reset();
    this.replyTarget = null;
    this.pins.clear();
    this.attachments = [];
    this.attention.clear();
    this.#removed.clear();
    this.reattachOffer = null;
    leavePendingBanners();
    if (clearRoute && routedConversationId()) clearConversationRoute();
  }

  /** The URL changed under us — Back, Forward, or a pasted link. */
  onRouteChange(): void {
    const id = routedConversationId();
    const target = id && this.conversations.find((c) => c.id === id);
    if (target) {
      if (this.conversation?.id !== target.id) void this.open(target, { fromRoute: true });
    } else if (this.conversation) {
      this.leave({ clearRoute: false });
    }
  }
  // ── talking ─────────────────────────────────────────────────────────
  async say(body: string): Promise<boolean> {
    const conversation = this.conversation;
    if (!conversation || !body.trim()) return false;
    const pending = { id: ++this.#pendingSequence, convId: conversation.id, body: body.trim() };
    this.pendingMessages = [...this.pendingMessages, pending];
    const target = this.replyTarget;
    this.replyTarget = null;
    const result = await sayOnLine(conversation.id, body, target?.id);
    this.pendingMessages = this.pendingMessages.filter((item) => item.id !== pending.id);
    if (!result.ok) {
      if (this.conversation?.id === conversation.id && !draft.text) this.replyTarget ??= target;
      if (result.error) this.showNotice(result.error, "error");
      return false;
    }
    sendFailures.sent(conversation.id);
    if (result.message && this.conversation?.id === conversation.id) this.absorb(result.message);
    return true;
  }
  /** Post to a line we are not on — see `sendOffLine`. */
  warn(convId: string, body: string): Promise<void> {
    return sendOffLine(convId, this.identity, body);
  }
  showNotice(message: string, kind: RoomNotice["kind"] = ""): void {
    this.notice = { message, kind };
    if (this.#noticeTimer !== null) clearTimeout(this.#noticeTimer);
    // no-poll (b): one-shot UI deadline; no state request
    this.#noticeTimer = setTimeout(() => {
      this.notice = null;
    }, 4200);
  }
  // ── server events ──────────────────────────────────────────────────────
  #onWireEvent(event: WireEvent, context: WireContext): void {
    onRoomWireEvent(this, event, context);
  }

  chooseReattach(action: ReattachAction): boolean {
    const offer = this.reattachOffer;
    return offer ? wire.chooseReattach(offer.token, action) : false;
  }

  /** Record an attachment from the socket or our POST's answer; keyed by id, so arriving twice is harmless. */
  upsertAttachment(attachment: Attachment): void {
    if (this.#removed.has(attachment.id)) return; // a late echo of a forgotten jack
    const index = this.attachments.findIndex((candidate) => candidate.id === attachment.id);
    if (index >= 0) this.attachments[index] = attachment;
    else this.attachments.push(attachment);
    // A process that has exited is no longer waiting on you.
    if (!isLive(attachment)) this.attention.delete(attachment.id);
    else if (this.conversation) sendFailures.attached(this.conversation.id);
  }

  /** Forget a jack; idempotent for the same reason `upsertAttachment` is. */
  removeAttachment(attachmentId: string): void {
    this.#removed.add(attachmentId);
    this.attachments = this.attachments.filter((candidate) => candidate.id !== attachmentId);
    this.attention.delete(attachmentId);
  }

  setCaptain(conversationId: string, attachmentId: string | null): void {
    this.captainRevision += 1;
    this.captains[conversationId] = attachmentId;
  }
  setLineLive(event: LineLiveEvent): void {
    this.conversations = lineLiveState.apply(this.conversations, event);
  }

  absorb(message: ChatMessage): void {
    this.history.merge([message]);
  }
}

export const room = new Room();
