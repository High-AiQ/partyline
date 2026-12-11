<script lang="ts">
  /** Every saved preset, editable. */
  import Modal from "../Modal.svelte";
  import PresetCard from "./PresetCard.svelte";
  import { filterPresets } from "../../lib/preset-search";
  import { session } from "../../state/session.svelte.js";

  interface Props {
    close: () => void;
  }

  let { close }: Props = $props();
  let query = $state("");
  const matchingIds = $derived(new Set(filterPresets(session.presets, query).map((preset) => preset.id)));

  function focusSearch(input: HTMLInputElement): void {
    input.focus({ preventScroll: true });
  }
</script>

<Modal title="presets" {close}>
  {#snippet tools()}
    {#if session.presets.length}
      <label class="sr-only" for="presetSearch">search presets</label>
      <input
        id="presetSearch"
        class="min-w-0 flex-1"
        type="search"
        autocomplete="off"
        placeholder="search presets"
        bind:value={query}
        {@attach focusSearch}
        onkeydown={(event) => {
          if (event.key !== "Escape" || !query || event.isComposing) return;
          event.preventDefault();
          event.stopPropagation();
          query = "";
        }}
      />
    {/if}
  {/snippet}
  {#if !session.presets.length}
    <div class="dialog-note">no presets yet — fill the attach form and hit save</div>
  {:else}
    <div class="dialog-note" role="status" hidden={matchingIds.size > 0}>
      no presets match “{query.trim()}”
    </div>
    {#each session.presets as preset (preset.id)}
      <div hidden={!matchingIds.has(preset.id)}>
        <PresetCard {preset} />
      </div>
    {/each}
  {/if}
</Modal>
