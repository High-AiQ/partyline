<script lang="ts">
  /**
   * Delete a line for good, and stop whatever is running on it.
   *
   * Nothing here can be recovered afterwards, so the dialog says what would be
   * lost: running processes, uncommitted changes, and commits that exist only
   * on the line. The warning button is the reason this is not a `confirm()`: an
   * agent mid-task loses its work when its line goes, and it can only save that
   * work if somebody tells it to first.
   */
  import Modal from "../Modal.svelte";
  import ConfirmForm from "./ConfirmForm.svelte";
  import { ApiError, api } from "../../lib/api";
  import { isLive } from "../../lib/attachments";
  import type { Attachment, Conversation } from "../../lib/contracts";
  import { eraseConversation, erasePreview } from "../../lib/erase-api";
  import type { ErasePreview } from "../../lib/erase-api";
  import { descendantLineIds } from "../../lib/line-hierarchy";
  import { room } from "../../state/room.svelte.js";

  interface Props {
    conversation: Conversation;
    close: () => void;
  }

  let { conversation, close }: Props = $props();

  let loading = $state(true);
  let failed = $state(false);
  let live = $state<Attachment[]>([]);
  let preview = $state<ErasePreview | null>(null);
  let previewFailed = $state(false);

  let warning = $state(false);
  let warned = $state(false);
  let warnError = $state("");
  // A parent cannot be deleted out from under its children, so a root with
  // children offers the whole tree in one checkbox instead of a refusal.
  // Archived child lines are erased with their parent too, so they count, and are shown in the preview.
  let archivedLines = $state<Conversation[]>([]);
  const liveChildIds = $derived(descendantLineIds(conversation.id, room.conversations));
  const childIds = $derived(descendantLineIds(conversation.id, [...room.conversations, ...archivedLines]));
  const archivedChildCount = $derived(childIds.length - liveChildIds.length);
  let includeChildren = $state<boolean>(false);

  // Changing the checkbox changes what will be erased, so the confirmation stays out of reach until the
  // new target set has been read; an answer for an older set is dropped.
  let checking = $state(true);
  let archivedKnown = $state(false);

  // Archived children are not in the live list; without them the person could not see what else goes.
  $effect(() => {
    api
      .conversations(true)
      .then(
        (list) => {
          archivedLines = list;
        },
        () => {
          archivedLines = [];
        },
      )
      .finally(() => {
        archivedKnown = true;
      });
  });

  $effect(() => {
    const targetIds = includeChildren ? [conversation.id, ...liveChildIds] : [conversation.id];
    const withChildren = includeChildren;
    let current = true;
    checking = true;
    // The unsaved-work check is advice, not a gate: when it cannot run (too many
    // files to inspect, a git failure) the delete is still the person's call.
    const checked = erasePreview(conversation.id, withChildren).then(
      (result) => {
        if (current) {
          preview = result;
          previewFailed = false;
        }
      },
      () => {
        if (current) {
          preview = null;
          previewFailed = true;
        }
      },
    );
    Promise.all([Promise.all(targetIds.map((id) => api.conversation(id))), checked])
      .then(([details]) => {
        if (current) live = details.flatMap((detail) => detail.attachments.filter(isLive));
      })
      .catch(() => {
        if (current) failed = true;
      })
      .finally(() => {
        if (current) {
          loading = false;
          checking = false;
        }
      });
    return () => {
      current = false;
    };
  });

  const plural = (count: number, noun: string) => `${String(count)} ${noun}${count === 1 ? "" : "s"}`;

  const atRisk = $derived(
    (preview?.lines ?? []).flatMap((line) => {
      const uncommitted = (line.git?.tracked?.count ?? 0) + (line.git?.untracked?.count ?? 0);
      const unmerged = line.git?.unmerged_commits.length ?? 0;
      const found = [
        uncommitted ? plural(uncommitted, "uncommitted file") : "",
        unmerged ? `${plural(unmerged, "commit")}${line.git?.commits_truncated ? "+" : ""} not merged` : "",
      ].filter(Boolean);
      return found.length ? [{ id: line.id, text: `${line.name}: ${found.join(" · ")}` }] : [];
    }),
  );

  async function warn() {
    warning = true;
    warnError = "";
    try {
      await room.warn(
        conversation.id,
        "@all this line is being deleted soon. Please commit your work and post status.",
      );
      warned = true;
    } catch (error: unknown) {
      warnError = error instanceof ApiError ? error.message : "could not send warning";
    } finally {
      warning = false;
    }
  }

  async function remove() {
    const result = await eraseConversation(conversation.id, includeChildren);
    close();
    const gone = new Set(result.purged);
    if (room.conversation && gone.has(room.conversation.id)) room.leave();
    await room.loadConversations();
    let message = "line deleted permanently";
    const kept = result.worktrees_kept[0];
    if (kept) message += `; a worktree was kept (${kept.reason})`;
    room.showNotice(message);
  }
</script>

<Modal title="delete line · {conversation.name}" {close}>
  {#if loading}
    <p class="dialog-text">Loading the line’s live processes…</p>
  {:else if failed}
    <p class="line-status error">Could not load this line. Try again.</p>
  {:else}
    <p class="dialog-text">
      Deleting this line stops its attached processes and permanently erases its messages, uploads, notes,
      task records and worktree. It cannot be undone.
    </p>

    {#if childIds.length}
      <label class="dialog-check">
        <input type="checkbox" bind:checked={includeChildren} />
        also permanently delete its {childIds.length} child line{childIds.length === 1
          ? ""
          : "s"}{archivedChildCount ? ` (${String(archivedChildCount)} archived)` : ""} and stop their processes
      </label>
      {#if !includeChildren}
        <div class="dialog-note">child lines must be deleted or unlinked first</div>
      {/if}
    {/if}

    <div class="live-list">
      {#if live.length}
        <div class="dialog-note">running processes — warning them first is recommended</div>
        {#each live as attachment (attachment.id)}
          <div class="live-item"><span class="led running"></span><span>@{attachment.name}</span></div>
        {/each}
        <button type="button" class="primary" disabled={warning || warned} onclick={warn}>
          {warned ? "warning sent" : warning ? "sending warning…" : "warn processes first"}
        </button>
      {:else}
        <div class="dialog-note">no running processes are attached</div>
      {/if}
    </div>

    {#if previewFailed}
      <div class="dialog-note">could not check for unsaved work — assume there may be some</div>
    {:else if atRisk.length}
      <div class="live-list at-risk">
        <div class="dialog-note">unsaved work that will be lost</div>
        {#each atRisk as line (line.id)}
          <div class="live-item"><span class="led starting"></span><span>{line.text}</span></div>
        {/each}
      </div>
    {/if}

    {#if warned}
      <div class="line-status warn-sent">The warning was posted to the line.</div>
    {:else if warnError}
      <div class="line-status error">{warnError}</div>
    {/if}

    {#if checking || !archivedKnown}
      <div class="dialog-note">checking what will be lost…</div>
    {:else}
      <ConfirmForm
        phrase={conversation.name}
        prompt="type the line name to delete it permanently"
        label="delete forever — cannot be undone"
        busyLabel="deleting…"
        onconfirm={remove}
        oncancel={close}
      />
    {/if}
  {/if}
</Modal>
