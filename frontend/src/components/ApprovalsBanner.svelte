<script lang="ts">
  /** Every line's one-click approvals banner: every pending person-decision
   * in its subtree, listed with Approve, Decline, and optional Diff preview.
   * Fed by the approvals store; the wire's request events refresh it. */
  import { approvals } from "../state/approvals.svelte.js";

  let expandedDiffs = $state<Record<string, boolean>>({});

  function itemKey(item: (typeof approvals.items)[number]): string {
    return item.conv_id + item.kind + item.request_id;
  }

  function decide(item: (typeof approvals.items)[number], approve: boolean): void {
    void approvals.decide(item, approve);
  }

  function toggleDiff(key: string): void {
    expandedDiffs = { ...expandedDiffs, [key]: !expandedDiffs[key] };
  }
</script>

{#if approvals.items.length > 0}
  <div
    id="approvalsPending"
    class="flex max-h-[38dvh] flex-col gap-1 overflow-y-auto border-b px-3 py-2 font-mono text-[11px] leading-[1.35] text-copper border-[rgb(190_123_74/0.36)] bg-[rgb(190_123_74/0.08)]"
    role="region"
    aria-label="Approvals pending"
  >
    <strong class="font-semibold uppercase tracking-[0.08em]">
      approvals pending ({approvals.items.length})
    </strong>
    {#each approvals.items as item (itemKey(item))}
      {@const key = itemKey(item)}
      {@const hasDiff = Boolean(item.diff?.trim())}
      {@const diffOpen = Boolean(expandedDiffs[key])}
      <div data-approval-row class="flex flex-col gap-1">
        <div class="flex items-center gap-2">
          <span class="truncate">
            {item.kind} on «{item.line}» from @{item.requester} — {item.detail}
          </span>
          {#if hasDiff}
            <button
              type="button"
              class="flex-none rounded-[3px] border border-copper/55 bg-copper/10 px-2 py-[2px] text-[10px] text-copper-hot hover:bg-copper/25"
              aria-expanded={diffOpen}
              onclick={() => {
                toggleDiff(key);
              }}
            >
              Diff
            </button>
          {/if}
          <button
            type="button"
            class="flex-none rounded-[3px] border border-emerald/55 bg-emerald/10 px-2 py-[2px] text-[10px] text-emerald hover:bg-emerald/25 disabled:opacity-40"
            disabled={approvals.deciding}
            onclick={() => {
              decide(item, true);
            }}
          >
            Approve
          </button>
          <button
            type="button"
            class="flex-none rounded-[3px] border border-red/55 bg-red/10 px-2 py-[2px] text-[10px] text-red hover:bg-red/25 disabled:opacity-40"
            disabled={approvals.deciding}
            onclick={() => {
              decide(item, false);
            }}
          >
            Decline
          </button>
        </div>
        {#if hasDiff && diffOpen}
          <pre
            data-approval-diff
            class="max-h-40 overflow-auto rounded border border-line bg-ink p-2 font-mono text-[10.5px] leading-[1.4] whitespace-pre text-cream-dim">{item.diff}</pre>
        {/if}
      </div>
    {/each}
  </div>
{/if}
