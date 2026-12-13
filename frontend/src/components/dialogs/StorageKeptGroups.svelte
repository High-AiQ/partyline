<script lang="ts">
  import { humanSize } from "../../lib/files";
  import type { StoragePath } from "../../lib/storage-api";
  import {
    PREVIEW_GROUPS,
    PREVIEW_ITEMS,
    SHOW_MORE_STEP,
    bulkLabel,
    groupKept,
    groupTitle,
    nextShown,
    shownCount,
    unavailableMirrorCount,
  } from "../../lib/storage-kept-groups";

  let {
    items,
    disabled,
    onremove,
    onbulk,
  }: {
    items: StoragePath[];
    disabled: boolean;
    onremove: (path: string) => void;
    /** Only the live inventory offers the bulk action; a finished run's list does not. */
    onbulk?: () => void;
  } = $props();

  const groups = $derived(groupKept(items));
  const bulk = $derived(unavailableMirrorCount(items));
  const limits = $state<Record<string, number>>({});
  let groupLimit = $state<number | undefined>(undefined);
  function showMore(reason: string, total: number): void {
    limits[reason] = nextShown(total, limits[reason], PREVIEW_ITEMS);
  }

  function showMoreReasons(): void {
    groupLimit = nextShown(groups.length, groupLimit, PREVIEW_GROUPS, PREVIEW_GROUPS);
  }

  const groupsShown = $derived(shownCount(groups.length, groupLimit, PREVIEW_GROUPS));
</script>

{#if onbulk && bulk > 0}
  <div class="flex flex-wrap items-center gap-2 py-1">
    <button type="button" {disabled} onclick={onbulk}>{bulkLabel(bulk)}</button>
    <span>
      Their repository is gone. Only ref pointers are deleted; mirrors holding private objects stay.
    </span>
  </div>
{/if}
{#each groups.slice(0, groupsShown) as group (group.reason)}
  {@const shown = shownCount(group.count, limits[group.reason], PREVIEW_ITEMS)}
  <section class="py-1">
    <p class="font-medium break-words">{groupTitle(group)}</p>
    <ul class="ml-3">
      {#each group.items.slice(0, shown) as item, index (index)}
        <li class="py-0.5 break-words">
          {item.path} · {humanSize(item.size_bytes)}
          {#if item.remove_anyway_allowed}
            <button
              type="button"
              {disabled}
              onclick={() => {
                onremove(item.path);
              }}>Remove anyway<span class="sr-only"> {item.path}</span></button
            >
            <span>Ignored files will be deleted.</span>
          {/if}
        </li>
      {/each}
    </ul>
    {#if shown < group.count}
      <p class="ml-3 py-0.5">
        and {(group.count - shown).toLocaleString()} more
        <button
          type="button"
          onclick={() => {
            showMore(group.reason, group.count);
          }}
          >Show {Math.min(SHOW_MORE_STEP, group.count - shown).toLocaleString()} more<span class="sr-only">
            for {group.reason}</span
          ></button
        >
      </p>
    {/if}
  </section>
{/each}
{#if groupsShown < groups.length}
  <p class="py-1">
    and {(groups.length - groupsShown).toLocaleString()} more reasons
    <button type="button" onclick={showMoreReasons}>Show more reasons</button>
  </p>
{/if}
