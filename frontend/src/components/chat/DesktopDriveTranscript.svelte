<script lang="ts">
  /** Compact auto-scrolling conversation feed for live desktop drive sessions. */
  import type { DesktopChatEntry } from "../../lib/desktop-drive-contracts";

  interface Props {
    messages: readonly DesktopChatEntry[];
  }

  let { messages }: Props = $props();
  let feed = $state<HTMLDivElement | null>(null);

  $effect(() => {
    void messages.length;
    const tail = messages.at(-1);
    void tail?.ts;
    void tail?.text;
    if (feed) feed.scrollTop = feed.scrollHeight;
  });

  function entryMeta(entry: DesktopChatEntry): { label: string; rowClass: string; badgeClass: string } {
    if (entry.role === "user") {
      return {
        label: "You",
        rowClass: "border-line/70 bg-ink-2/75 text-cream",
        badgeClass: "text-sky",
      };
    }
    if (entry.kind === "question") {
      return {
        label: "Needs input",
        rowClass: "border-gold/50 bg-gold/10 text-cream",
        badgeClass: "text-gold",
      };
    }
    if (entry.kind === "error") {
      return {
        label: "Error",
        rowClass: "border-red/45 bg-red/10 text-red",
        badgeClass: "text-red",
      };
    }
    return {
      label: "Agent",
      rowClass: "border-line/60 bg-ink-3/65 text-cream",
      badgeClass: "text-green",
    };
  }
</script>

{#if messages.length > 0}
  <div
    bind:this={feed}
    data-desktop-transcript
    class="flex max-h-[180px] flex-col gap-1 overflow-y-auto rounded border border-line bg-ink/80 p-1.5 text-[11.5px]"
    role="log"
    aria-label="Desktop drive conversation"
    aria-live="polite"
  >
    {#each messages as entry, idx (`${String(entry.ts)}-${String(idx)}`)}
      {@const meta = entryMeta(entry)}
      <div
        class="flex items-baseline gap-2 rounded border px-2 py-1 leading-[1.35] {meta.rowClass}"
        data-desktop-chat-entry={entry.role === "user" ? "user" : entry.kind}
      >
        <span class="flex-none text-[10px] font-semibold uppercase tracking-[0.04em] {meta.badgeClass}">
          {meta.label}
        </span>
        <span class="min-w-0 flex-1 break-words whitespace-pre-wrap">{entry.text}</span>
      </div>
    {/each}
  </div>
{/if}
