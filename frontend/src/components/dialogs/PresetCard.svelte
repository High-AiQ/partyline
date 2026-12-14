<script lang="ts">
  /** One saved attach configuration, editable in place. */
  import { untrack } from "svelte";
  import { adapterLabel } from "../../lib/attachments";
  import { ApiError, api } from "../../lib/api";
  import type { PresetDraft } from "../../lib/api";
  import type { Preset } from "../../lib/contracts";
  import { PRESET_TRAITS, traitsFrom, type PresetTraitValues } from "../../lib/preset-traits";
  import { session } from "../../state/session.svelte.js";
  import ProcessTraits from "../ProcessTraits.svelte";

  interface Props {
    preset: PresetDraft;
    onconflict?: () => void;
    onsaved?: (_preset: Preset) => void;
    onremoved?: (_preset: PresetDraft) => void;
  }

  let { preset, onsaved, onremoved, onconflict }: Props = $props();

  interface EditablePreset
    extends Pick<PresetDraft, "title" | "name" | "adapter" | "command">, PresetTraitValues {
    max_compactions: number | null;
  }

  const editableKeys = [
    "title",
    "name",
    "adapter",
    "command",
    "max_compactions",
    ...PRESET_TRAITS.map(({ key }) => key),
  ] as const;
  let previous = untrack(() => editablePreset(preset));
  const draft = $state({ ...previous });
  const traits = $derived(traitsFrom(draft));
  let error = $state("");
  let busy = $state(false);

  function editablePreset(source: PresetDraft): EditablePreset {
    return {
      title: source.title,
      name: source.name,
      adapter: source.adapter,
      command: source.command,
      max_compactions: source.max_compactions ?? null,
      ...traitsFrom(source.adapter === "raw" ? undefined : source),
    };
  }

  function updatePristineField<K extends keyof EditablePreset>(key: K, value: EditablePreset[K]): void {
    if (draft[key] === previous[key]) draft[key] = value;
  }

  // A live refresh updates saved values while keeping fields the editor has changed.
  $effect.pre(() => {
    const incoming = editablePreset(preset);
    untrack(() => {
      for (const key of editableKeys) updatePristineField(key, incoming[key]);
      previous = incoming;
    });
  });

  async function save(): Promise<void> {
    busy = true;
    error = "";
    try {
      const payload: PresetDraft = {
        title: draft.title.trim(),
        name: draft.name.trim(),
        adapter: draft.adapter,
        command: draft.command.trim(),
        ...traitsFrom(traits, draft.adapter),
        max_compactions: draft.max_compactions,
      };
      if (preset.id) payload.id = preset.id;
      const saved = await api.savePreset(payload);
      await session.loadPresets();
      onsaved?.(saved);
    } catch (failure: unknown) {
      if (onconflict && failure instanceof ApiError && failure.status === 409) onconflict();
      else error = failure instanceof ApiError ? failure.message : "save failed";
    } finally {
      busy = false;
    }
  }

  async function remove(): Promise<void> {
    if (!preset.id) return;
    busy = true;
    try {
      await api.deletePreset(preset.id);
      await session.loadPresets();
      onremoved?.(preset);
    } catch (failure: unknown) {
      if (onconflict && failure instanceof ApiError && failure.status === 409) onconflict();
      else error = failure instanceof ApiError ? failure.message : "could not delete preset";
      busy = false;
    }
  }
</script>

<div class="border border-line rounded-md bg-ink-3 p-3 flex flex-col gap-[7px]">
  <div class="grid grid-cols-[78px_1fr] gap-x-2.5 gap-y-1.5 items-center">
    <label class="text-cream-faint text-[10px] tracking-[0.05em] text-right" for="pTitle-{preset.id ?? 'new'}"
      >title</label
    >
    <input id="pTitle-{preset.id ?? 'new'}" bind:value={draft.title} maxlength="48" />

    <label class="text-cream-faint text-[10px] tracking-[0.05em] text-right" for="pName-{preset.id ?? 'new'}"
      >@handle</label
    >
    <input id="pName-{preset.id ?? 'new'}" bind:value={draft.name} maxlength="32" />

    <label
      class="text-cream-faint text-[10px] tracking-[0.05em] text-right"
      for="pAdapter-{preset.id ?? 'new'}">adapter</label
    >
    <select id="pAdapter-{preset.id ?? 'new'}" bind:value={draft.adapter}>
      {#each session.adapters as option (option.id)}
        <option value={option.id}>{adapterLabel(option.id)}</option>
      {/each}
    </select>

    <label class="text-cream-faint text-[10px] tracking-[0.05em] text-right" for="pCmd-{preset.id ?? 'new'}"
      >command</label
    >
    <input id="pCmd-{preset.id ?? 'new'}" bind:value={draft.command} placeholder="blank = adapter default" />
  </div>

  <div class="grid grid-cols-[78px_1fr] gap-x-2.5 items-center">
    <label
      class="text-cream-faint text-[10px] tracking-[0.05em] text-right"
      for="pMaxCompactions-{preset.id ?? 'new'}">max compactions</label
    >
    <input
      id="pMaxCompactions-{preset.id ?? 'new'}"
      type="number"
      min="0"
      max="20"
      step="1"
      bind:value={draft.max_compactions}
      placeholder="blank = instance setting, 0 = never rotate"
    />
  </div>

  <ProcessTraits
    bind:traits={
      () => traits,
      (value: PresetTraitValues) => {
        Object.assign(draft, value);
      }
    }
    adapter={draft.adapter}
    idPrefix={"pTrait-" + (preset.id ?? "new")}
  />

  {#if error}<div class="line-status error">{error}</div>{/if}

  <div class="flex gap-2 justify-end">
    {#if preset.id}
      <button
        type="button"
        class="text-red border-red/40 hover:bg-red hover:border-red hover:text-ink"
        disabled={busy}
        onclick={remove}>delete</button
      >
    {/if}
    <button type="button" class="primary save" disabled={busy} onclick={save}>
      {preset.id ? "save changes" : "create preset"}
    </button>
  </div>
</div>
