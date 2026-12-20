<script lang="ts">
  import type { ChatMessage } from "../../lib/contracts";
  import { replySnippet, wakesAuthor } from "../../lib/message-replies";
  import { room } from "../../state/room.svelte.js";
  import { draft } from "../../state/draft.svelte.js";

  let { target }: { target: ChatMessage } = $props();
  const snippet = $derived(replySnippet(target));
  const willWake = $derived(wakesAuthor(target, draft.text, room.attachments));
</script>

<div class="mb-2 flex items-center gap-2 rounded-r border-l-2 border-copper bg-ink-2 pl-3 pr-1 text-xs">
  <div class="min-w-0 flex-1 py-1.5" role="status">
    <div class="truncate text-cream-dim">
      <strong class="text-copper-hot">Replying to {target.sender}</strong>: {snippet}
    </div>
    {#if willWake}<div class="mt-0.5 truncate text-[11px] text-cream-dim">
        Wakes {target.sender} · mention someone to redirect
      </div>{/if}
  </div>
  <button
    type="button"
    aria-label="Cancel reply"
    class="size-9 shrink-0 rounded border-0 bg-transparent p-0 text-lg text-cream-dim hover:bg-ink-3 hover:text-cream"
    onclick={() => (room.replyTarget = null)}>×</button
  >
</div>
