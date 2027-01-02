<script lang="ts">
  /** Pending cron approval list with Approve / Decline and expandable diff preview. */
  import type { CronApproval } from "../../lib/cron-api";

  interface Props {
    approvals: CronApproval[];
    busyId: string | null;
    ondecide: (item: CronApproval, approve: boolean) => void;
  }

  let { approvals, busyId, ondecide }: Props = $props();
  let expandedDiffs = $state<Record<string, boolean>>({});

  const approvalKey = (item: CronApproval): string => item.id ?? item.request_id ?? "";
</script>

{#if approvals.length > 0}
  <section
    class="flex flex-col gap-2 rounded-md border border-copper/45 bg-copper/10 p-3"
    aria-label="Pending cron approvals"
  >
    <h3 class="text-[11px] font-semibold uppercase tracking-[0.08em] text-copper-hot">
      Pending approvals ({approvals.length})
    </h3>
    {#each approvals as item (approvalKey(item))}
      {@const key = approvalKey(item)}
      <div
        class="flex flex-col gap-1.5 rounded border border-copper/30 bg-ink-2/80 p-2.5"
        data-cron-approval={key}
      >
        <div class="flex flex-wrap items-center justify-between gap-2">
          <span class="text-[12px] text-cream">
            {item.action ?? "change"}{item.requester ? ` from @${item.requester}` : ""} — {item.detail ??
              item.summary ??
              "proposed cron edit"}
          </span>
          <div class="flex flex-wrap gap-1.5">
            {#if item.diff}
              <button
                type="button"
                aria-expanded={Boolean(expandedDiffs[key])}
                onclick={() => {
                  expandedDiffs = { ...expandedDiffs, [key]: !expandedDiffs[key] };
                }}
              >
                Diff
              </button>
            {/if}
            <button
              type="button"
              disabled={busyId === key}
              onclick={() => {
                ondecide(item, true);
              }}
            >
              Approve
            </button>
            <button
              type="button"
              class="danger"
              disabled={busyId === key}
              onclick={() => {
                ondecide(item, false);
              }}
            >
              Decline
            </button>
          </div>
        </div>
        {#if item.diff && expandedDiffs[key]}
          <pre
            class="max-h-48 overflow-auto rounded border border-line bg-ink p-2 font-mono text-[10.5px] text-cream-dim">{item.diff}</pre>
        {/if}
      </div>
    {/each}
  </section>
{/if}
