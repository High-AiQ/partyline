<script lang="ts">
  import type { MessageReplyPreview } from "../../lib/reply-contracts";
  import { room } from "../../state/room.svelte.js";

  let { reply }: { reply: MessageReplyPreview } = $props();

  async function jump(): Promise<void> {
    try {
      await room.jumpToMessage(reply.id);
    } catch {
      room.showNotice("Original message unavailable", "error");
    }
  }
</script>

<button
  type="button"
  class="mb-1.5 block max-w-full rounded-r border-0 border-l-2 border-copper bg-ink-2 px-3 py-1.5 text-left text-xs tracking-normal text-cream-dim hover:bg-ink-3 hover:text-cream disabled:cursor-default disabled:opacity-80"
  disabled={reply.unavailable}
  onclick={() => void jump()}
>
  {#if reply.unavailable}
    Original message unavailable
  {:else}
    <span class="line-clamp-2 [overflow-wrap:anywhere]"
      ><span class="sr-only">Jump to message from </span><strong class="text-copper-hot"
        >{reply.sender}</strong
      >
      {reply.preview || (reply.attachment_label ?? "Attachment")}</span
    >
  {/if}
</button>
