<script lang="ts">
  import type { Preset } from "../../lib/preset-contracts";
  import { filterPresets } from "../../lib/preset-search";
  import { isEmitter } from "../../lib/preset-traits";

  interface Props {
    presets: readonly Preset[];
    selectedId: string;
    onselect: (id: string) => void;
  }

  let { presets, selectedId, onselect }: Props = $props();
  const listId = "aPreset-options";
  const none = "— none —";
  let root: HTMLDivElement;
  let open = $state(false);
  let query = $state("");
  let active = $state(0);

  const selected = $derived(presets.find((preset) => preset.id === selectedId));
  const matches = $derived(filterPresets(presets, query));
  const options = $derived(query.trim() ? matches : [null, ...matches]);
  const activeIndex = $derived(Math.min(active, options.length - 1));

  function label(preset: Preset | null | undefined): string {
    return preset ? preset.title + (isEmitter(preset) ? " · emitter" : "") : none;
  }

  function optionId(preset: Preset | null | undefined): string {
    return preset ? `${listId}-preset-${preset.id}` : `${listId}-none`;
  }

  $effect(() => {
    if (open && activeIndex >= 0) {
      const option = document.getElementById(optionId(options[activeIndex]));
      if (typeof option?.scrollIntoView === "function") option.scrollIntoView({ block: "nearest" });
    }
  });

  function show(): void {
    if (open) return;
    open = true;
    active = selected ? presets.indexOf(selected) + 1 : 0;
  }

  function hide(): void {
    open = false;
    query = "";
  }

  function choose(preset: Preset | null): void {
    hide();
    onselect(preset?.id ?? "");
  }

  function keydown(event: KeyboardEvent): void {
    if (event.isComposing) return;

    if (event.key === "Escape" && open) {
      event.preventDefault();
      event.stopPropagation();
      hide();
    } else if (event.key === "Enter") {
      event.preventDefault();
      const option = options[activeIndex];
      if (open && option !== undefined) choose(option);
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      const step = event.key === "ArrowDown" ? 1 : -1;
      if (!open) {
        show();
        active = step === 1 ? 0 : options.length - 1;
      } else if (options.length) {
        active = (activeIndex + step + options.length) % options.length;
      }
    }
  }
</script>

<svelte:document
  onclick={(event: MouseEvent) => {
    if (open && event.target instanceof Node && !root.contains(event.target)) hide();
  }}
/>

<div
  bind:this={root}
  class="min-w-0 flex-1"
  onfocusout={(event) => {
    if (!(event.relatedTarget instanceof Node) || !root.contains(event.relatedTarget)) hide();
  }}
>
  <div
    class="relative after:pointer-events-none after:absolute after:top-1/2 after:right-2.5 after:-translate-y-1/2 after:text-[10px] after:text-cream-faint after:content-['▾']"
  >
    <input
      id="aPreset"
      class="w-full pr-6 text-ellipsis placeholder:text-cream-faint"
      role="combobox"
      aria-expanded={open}
      aria-controls={listId}
      aria-autocomplete="list"
      aria-activedescendant={open && activeIndex >= 0 ? optionId(options[activeIndex]) : undefined}
      autocomplete="off"
      value={open ? query : selected ? label(selected) : ""}
      placeholder={open ? "filter presets…" : none}
      onfocus={show}
      onclick={show}
      oninput={(event) => {
        show();
        query = event.currentTarget.value;
        active = 0;
      }}
      onkeydown={keydown}
    />
  </div>
  <div hidden={!open} class="mt-1 rounded border border-line bg-ink-2 p-1 shadow-lg">
    <ul id={listId} role="listbox" aria-label="presets" class="max-h-44 overflow-y-auto overscroll-contain">
      {#if open}
        {#each options as preset, index (optionId(preset))}
          <li
            id={optionId(preset)}
            role="option"
            tabindex="-1"
            aria-selected={preset ? preset.id === selectedId : !selected}
            class={[
              "cursor-pointer rounded px-2 py-1.5 text-xs break-words text-cream hover:bg-ink-3",
              index === activeIndex && "bg-ink-3",
            ]}
            onmousedown={(event) => {
              event.preventDefault();
            }}
            onclick={() => {
              choose(preset);
            }}
            onkeydown={keydown}
          >
            {label(preset)}
            {#if preset && preset.name !== preset.title}
              <span class="block text-[10px] text-cream-faint">@{preset.name}</span>
            {/if}
          </li>
        {/each}
      {/if}
    </ul>
    <div role="status" hidden={options.length > 0} class="p-2 text-xs text-cream-faint">
      {open && options.length === 0 ? "no matching presets" : ""}
    </div>
  </div>
</div>
