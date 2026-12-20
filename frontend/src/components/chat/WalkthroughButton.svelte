<script lang="ts">
  import { room } from "../../state/room.svelte.js";
  import { session } from "../../state/session.svelte.js";
  import { walkthroughApi } from "../../lib/walkthrough-api";
  import { tooltip } from "../../lib/tooltip";

  let { online, onbegin }: { online: boolean; onbegin: () => void } = $props();
  const share = $derived(room.screenShare);
  const busy = $derived(share && share.status !== "declined");
  const reason = $derived(
    busy && share
      ? share.handle + " has a walkthrough in progress"
      : !online
        ? "Connect a computer to record a walkthrough"
        : "",
  );
  let error = $state("");
  async function stop(): Promise<void> {
    if (!share || !room.conversation) return;
    try {
      await walkthroughApi.stop(room.conversation.id, share.share_id);
    } catch {
      error = "Could not stop the walkthrough. Use the helper to stop recording.";
    }
  }
</script>

{#if busy && share?.handle === session.handle}
  <button type="button" onclick={() => void stop()}>Stop walkthrough</button>
  {#if error}<span role="alert">{error}</span>{/if}
{:else}
  <button
    type="button"
    class="grid size-11 flex-none place-items-center p-0"
    aria-label="Record a walkthrough"
    aria-disabled={Boolean(reason)}
    use:tooltip={{ label: reason || "Record a walkthrough" }}
    onclick={() => {
      if (!reason) onbegin();
    }}
  >
    <svg
      class="size-[18px] fill-none stroke-current stroke-[1.8] [stroke-linecap:round] [stroke-linejoin:round]"
      viewBox="0 0 24 24"
      aria-hidden="true"
    >
      <rect x="2" y="3" width="20" height="14" rx="2" />
      <path d="M8 21h8M12 17v4" />
      <circle cx="12" cy="10" r="2.5" class="fill-current stroke-none" />
    </svg>
  </button>
{/if}
