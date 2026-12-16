<script lang="ts">
  /**
   * Archive several lines at once.
   *
   * One typed word stands in for typing every line name: the list above the
   * form is the thing being confirmed. Exactly those lines are archived, deepest
   * first, one at a time, never with include_children. Several lines are handed
   * to the background job and this dialog closes at once, so a long batch never
   * locks the screen; a single line is archived here and a failure keeps the
   * dialog open for a retry.
   */
  import Modal from "../Modal.svelte";
  import ConfirmForm from "./ConfirmForm.svelte";
  import { ApiError, api } from "../../lib/api";
  import { isLive } from "../../lib/attachments";
  import type { Attachment, Conversation } from "../../lib/contracts";
  import { bulkJobs } from "../../state/bulk-jobs.svelte";
  import { room } from "../../state/room.svelte.js";

  interface Props {
    lines: Conversation[];
    close: () => void;
    ondone?: () => void;
  }

  let { lines, close, ondone }: Props = $props();

  let live = $state<Attachment[]>([]);

  $effect(() => {
    Promise.all(lines.map((line) => api.conversation(line.id)))
      .then((details) => {
        live = details.flatMap((detail) => detail.attachments.filter(isLive));
      })
      .catch(() => {
        live = [];
      });
  });

  async function archiveOne(line: Conversation): Promise<void> {
    try {
      const result = await api.archiveConversation(line.id);
      const gone = result.archived_ids.length ? result.archived_ids : [line.id];
      if (room.conversation && gone.includes(room.conversation.id)) room.leave();
    } catch (error: unknown) {
      throw new Error(`${line.name}: ${error instanceof ApiError ? error.message : "could not archive"}`, {
        cause: error,
      });
    }
    await room.loadConversations();
    room.refreshArchiveIfOpen();
    close();
    ondone?.();
    room.showNotice("1 line archived");
  }

  async function archiveAll(): Promise<void> {
    const [only] = lines;
    if (lines.length === 1 && only) return archiveOne(only);
    bulkJobs.startBulkArchive(lines, ondone);
    close();
  }
</script>

<Modal title="archive {lines.length} line{lines.length === 1 ? '' : 's'}" {close}>
  <p class="dialog-text">
    Archiving these lines removes them from the sidebar and stops their attached processes. They stay
    recoverable from the archive.
  </p>
  <div class="live-list">
    {#each lines as line (line.id)}
      <div class="live-item"><span>{line.name}</span></div>
    {/each}
  </div>
  {#if live.length}
    <div class="dialog-note">
      {live.length} running process{live.length === 1 ? "" : "es"} will be stopped:
      {live.map((attachment) => `@${attachment.name}`).join(", ")}
    </div>
  {/if}
  <ConfirmForm
    phrase="confirm"
    prompt="type confirm to archive these lines"
    label="archive lines"
    busyLabel="removing…"
    onconfirm={archiveAll}
    oncancel={close}
  />
</Modal>
