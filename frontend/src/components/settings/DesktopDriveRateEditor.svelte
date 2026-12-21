<script lang="ts">
  import type { DesktopDriveRate, DesktopDriveUsageSummary } from "../../lib/desktop-drive-contracts";
  import {
    DECISION_PRESETS,
    DESKTOP_DRIVE_PROVIDERS,
    REALTIME_STT_PRESETS,
  } from "../../lib/desktop-drive-presets";
  import { desktopDrive } from "../../state/desktop-drive.svelte.js";

  interface Props {
    data: DesktopDriveUsageSummary;
    busy: boolean;
    save: (rates: Record<string, DesktopDriveRate>) => Promise<boolean>;
  }
  let { data, busy, save }: Props = $props();
  const blank = { input_per_1m: 0, cached_per_1m: 0, output_per_1m: 0, audio_per_min: 0 };
  const fields = [
    ["input_per_1m", "$/1M input"],
    ["cached_per_1m", "$/1M cached"],
    ["output_per_1m", "$/1M output"],
    ["audio_per_min", "$/min audio"],
  ] as const;
  let selected = $state("");
  let custom = $state("");
  let draft = $state<DesktopDriveRate>({ ...blank });
  let feedback = $state("");
  const key = $derived(selected || custom.trim());
  const valid = $derived(/^[a-z-]+:[\w.-]+(?:[/:][\w.-]+)*$/.test(key) && key.length <= 160 && !local(key));
  const overridden = $derived(data.custom_rates[key] !== undefined);
  const full = $derived(!overridden && Object.keys(data.custom_rates).length >= 100);
  const models = $derived([
    ...new Set(
      [
        ...Object.keys(data.custom_rates),
        ...data.by_model.map((row) => row.vendor + ":" + row.model),
        desktopDrive.settings?.planner_model ?? "",
        desktopDrive.settings?.decision_model ?? "",
        desktopDrive.settings?.realtime_stt_model ?? "",
        ...Object.keys(data.default_rates),
        ...[...DESKTOP_DRIVE_PROVIDERS, ...DECISION_PRESETS, ...REALTIME_STT_PRESETS].flatMap(
          (group) => group.models,
        ),
      ].filter((id) => id.includes(":") && !local(id) && id.length <= 160),
    ),
  ]);

  const ratesToCompare = $derived(Object.entries({ ...data.default_rates, ...data.custom_rates }));
  let picker: HTMLSelectElement;
  function edit(id: string): void {
    choose(id);
    picker.focus();
  }
  function local(id: string): boolean {
    return /^(local|fake|openai-compatible):/.test(id);
  }
  function choose(name: string): void {
    selected = name;
    custom = "";
    feedback = "";
    draft = { ...(data.custom_rates[name] ?? data.default_rates[name] ?? blank) };
  }
  async function submit(remove: boolean): Promise<void> {
    const rates = Object.fromEntries(Object.entries(data.custom_rates).filter(([id]) => id !== key));
    if (!remove) rates[key] = { ...draft };
    feedback = "";
    if (await save(rates)) {
      choose(key);
      feedback = remove ? "Override removed" : "Rate saved";
    }
  }
</script>

<details class="rounded border border-line bg-ink/60">
  <summary class="cursor-pointer px-3 py-2 text-cream"
    >Edit model rates <span class="text-cream-dim">· {Object.keys(data.custom_rates).length} custom</span
    ></summary
  >
  <form
    class="grid min-w-0 gap-3 px-3 pb-3"
    onsubmit={(event) => {
      event.preventDefault();
      void submit(false);
    }}
    oninput={() => (feedback = "")}
  >
    <p class="text-cream-dim">
      Rates apply to past and future calls, including provider charges. Remove an override to restore original
      costs. Local models are free.
    </p>
    <label class="grid min-w-0 gap-1"
      >Model
      <select
        bind:this={picker}
        class="w-full min-w-0"
        disabled={busy}
        value={selected}
        onchange={(event) => {
          choose(event.currentTarget.value);
        }}
      >
        <option value="">Custom model…</option>
        {#each models as model (model)}
          <option value={model}
            >{model}{data.custom_rates[model]
              ? " · custom"
              : data.default_rates[model]
                ? " · standard"
                : ""}</option
          >
        {/each}
      </select>
    </label>
    {#if !selected}
      <label class="grid min-w-0 gap-1"
        >Provider and model
        <input
          class="w-full min-w-0"
          disabled={busy}
          placeholder="vendor:model"
          maxlength="160"
          required
          bind:value={custom}
        />
      </label>
      {#if key && (!valid || models.includes(key))}
        <p class="text-copper">
          {models.includes(key)
            ? "Select this model from the list above."
            : "Enter a non-local model as vendor:model."}
        </p>
      {/if}
    {/if}
    <div class="grid min-w-0 grid-cols-2 gap-2 min-[820px]:grid-cols-4">
      {#each fields as [name, label] (name)}
        <label class="grid min-w-0 gap-1"
          >{label}
          <input
            class="min-w-0 w-full tabular-nums"
            type="number"
            min="0"
            max="1e100"
            step="any"
            required
            disabled={busy}
            bind:value={draft[name]}
          />
        </label>
      {/each}
    </div>
    {#if full}<p class="text-copper">Remove a custom rate before adding another. The limit is 100.</p>{/if}
    <div class="flex items-center flex-wrap gap-2">
      <button
        type="submit"
        class="primary"
        disabled={busy || !valid || full || (!selected && models.includes(key))}>Save rate</button
      >
      {#if selected && overridden}
        <button type="button" disabled={busy} onclick={() => void submit(true)}>Remove override</button>
      {/if}
      <span role="status" class="text-cream-dim">{feedback}</span>
    </div>
  </form>
  <details class="border-t border-line px-3 py-2">
    <summary class="cursor-pointer">Compare rates</summary>
    <p class="my-2 text-cream-dim">USD per million tokens or per minute of audio. Select a model to edit.</p>
    <table
      aria-label="Model rates"
      class="w-full table-fixed wrap-anywhere text-right text-[10.5px] [&_th]:font-normal [&_td]:py-1"
    >
      <thead class="text-cream-dim">
        <tr
          ><th class="w-[36%] text-left">Model</th><th>Input</th><th>Cached</th><th>Output</th><th>Audio</th
          ></tr
        >
      </thead>
      <tbody>
        {#each ratesToCompare as [id, rate] (id)}
          <tr class="border-t border-line">
            <th scope="row" class="text-left">
              <button
                type="button"
                class="w-full border-0 bg-transparent px-0 text-left text-copper wrap-anywhere"
                disabled={busy}
                onclick={() => {
                  edit(id);
                }}>{id}{data.custom_rates[id] ? " · custom" : ""}</button
              >
            </th>
            {#each fields as [name] (name)}<td>{rate[name]}</td>{/each}
          </tr>
        {/each}
      </tbody>
    </table>
  </details>
</details>
