<script lang="ts">
  /** Explicit human approval banner for pending desktop control requests across the account. */
  import { desktopDrive } from "../../state/desktop-drive.svelte.js";
  import { pairedDevices } from "../../state/paired-devices.svelte.js";
  import { room } from "../../state/room.svelte.js";
  import { resolveDeviceName, sortPendingApprovals } from "../../lib/desktop-drive-helpers";

  const currentConvId = $derived(room.conversation?.id ?? null);
  const ordered = $derived(sortPendingApprovals(desktopDrive.pending, currentConvId));

  function lineLabel(convId: string | null): string | null {
    if (!convId) return null;
    if (room.conversation?.id === convId) return room.conversation.name;
    const match = room.conversations.find((item) => item.id === convId);
    return match ? match.name : convId;
  }
</script>

{#if ordered.length > 0}
  <div
    id="desktopDriveApprovalBanner"
    class="flex max-h-[38dvh] flex-col gap-1.5 overflow-y-auto border-b border-copper/45 bg-copper/10 px-3 py-2 font-mono text-[11px] leading-[1.4] text-cream"
    role="region"
    aria-label="Desktop control approval pending"
  >
    <strong class="font-semibold uppercase tracking-[0.08em] text-copper-hot">
      desktop control approval ({ordered.length})
    </strong>

    {#each ordered as req (req.req_id)}
      {@const lineName = lineLabel(req.conv_id)}
      {@const deviceName = resolveDeviceName(desktopDrive.devices, req.device_id, pairedDevices.devices)}
      {@const isCurrentLine = Boolean(currentConvId && req.conv_id === currentConvId)}
      {@const deciding = desktopDrive.decidingReqId !== null}
      {@const rowError = desktopDrive.approvalErrors[req.req_id]}
      <div
        data-desktop-approval-row={req.req_id}
        class="flex flex-col gap-1 rounded border border-copper/25 bg-ink-2/75 px-2.5 py-1.5"
      >
        <div class="flex flex-wrap items-center gap-2">
          <span class="min-w-0 flex-1 break-words text-cream">
            <strong class="font-semibold text-copper-hot">@{req.owner_label}</strong>
            {#if lineName}
              <span> on «{lineName}»</span>
            {/if}
            {#if isCurrentLine}
              <span
                class="ml-1 inline-block rounded border border-copper/45 bg-copper/15 px-1.5 py-0 text-[9.5px] uppercase tracking-[0.05em] text-copper-hot"
              >
                this line
              </span>
            {/if}
            <span> requests control of <strong>{deviceName}</strong></span>
            <span class="text-cream-dim"> — {req.reason}</span>
          </span>

          <div class="flex flex-none items-center gap-1.5">
            <button
              type="button"
              data-desktop-approve={req.req_id}
              class="flex-none rounded-[3px] border border-green/55 bg-green/10 px-2 py-[2px] text-[10.5px] text-green hover:border-green hover:bg-green hover:text-ink disabled:opacity-40"
              disabled={deciding}
              onclick={() => {
                void desktopDrive.approve(req.req_id);
              }}
            >
              {desktopDrive.decidingReqId === req.req_id ? "Working…" : "Approve"}
            </button>
            <button
              type="button"
              data-desktop-decline={req.req_id}
              class="flex-none rounded-[3px] border border-red/55 bg-red/10 px-2 py-[2px] text-[10.5px] text-red hover:border-red hover:bg-red hover:text-ink disabled:opacity-40"
              disabled={deciding}
              onclick={() => {
                void desktopDrive.decline(req.req_id);
              }}
            >
              Decline
            </button>
          </div>
        </div>

        {#if rowError}
          <p role="alert" data-desktop-approval-error={req.req_id} class="text-[10.5px] text-red">
            {rowError}
          </p>
        {/if}
      </div>
    {/each}
  </div>
{/if}
