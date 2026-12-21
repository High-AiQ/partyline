<script lang="ts">
  import { untrack } from "svelte";
  import { desktopDriveApi } from "../../lib/desktop-drive-api";
  import type {
    DesktopDriveUsageSummary,
    DesktopDriveUsageWindow,
    DesktopDriveRate,
  } from "../../lib/desktop-drive-contracts";
  import { dollars, tokens } from "../../lib/desktop-drive-usage";
  import { desktopDrive } from "../../state/desktop-drive.svelte.js";
  import DesktopDriveRateEditor from "./DesktopDriveRateEditor.svelte";
  import SettingRow from "./SettingRow.svelte";
  import { sectionShown } from "./section-shown";

  const windows = ["today", "7d", "30d"] as const;
  const roles = [
    ["planner", "Planner"],
    ["decision", "Decisions"],
    ["stt", "Voice STT"],
  ] as const;
  const visible = sectionShown("desktop-drive");
  let data = $state.raw<DesktopDriveUsageSummary>();
  let period = $state<DesktopDriveUsageWindow>("7d");
  let busy = $state(false);
  let confirm = $state(false);
  let error = $state("");
  let generation = 0;
  let requested: DesktopDriveUsageWindow = "7d";
  const revision = $derived(desktopDrive.active?.usage?.calls);
  $effect(() => {
    if (!visible()) return;
    void revision;
    untrack(() => {
      if (!busy) void load(requested);
    });
  });

  async function load(next: DesktopDriveUsageWindow): Promise<void> {
    requested = next;
    const id = ++generation;
    try {
      const summary = await desktopDriveApi.getUsage(next);
      if (id === generation) {
        data = summary;
        period = next;
        error = "";
      }
    } catch {
      if (id === generation) error = "Could not load desktop usage.";
    }
  }
  async function save(rates: Record<string, DesktopDriveRate>): Promise<boolean> {
    ++generation;
    requested = period;
    busy = true;
    error = "";
    try {
      data = await desktopDriveApi.saveUsageRates(rates, period);
      return true;
    } catch {
      error = "Could not save rates. Check the model and amounts.";
      return false;
    } finally {
      busy = false;
    }
  }
  async function reset(): Promise<void> {
    ++generation;
    requested = period;
    busy = true;
    try {
      await desktopDriveApi.clearUsage();
      confirm = false;
      data = undefined;
      await load(period);
    } catch {
      error = "Could not reset desktop history.";
    } finally {
      busy = false;
    }
  }
</script>

<SettingRow id="setting-desktop-drive-usage" label="Usage and cost" stacked>
  <div class="flex flex-col gap-3 text-[11px] text-cream tabular-nums">
    <div class="flex items-center flex-wrap justify-between gap-2">
      <div role="group" aria-label="Usage period" class="flex gap-1">
        {#each windows as option (option)}
          <button
            type="button"
            class={{ primary: option === period }}
            aria-pressed={period === option}
            disabled={busy}
            onclick={() => void load(option)}>{option === "today" ? "Today" : option}</button
          >
        {/each}
      </div>
      {#if confirm}
        <div class="flex flex-wrap items-center gap-2">
          <span>Clear all history? Rates stay saved.</span>
          <button type="button" class="text-red" disabled={busy} onclick={() => void reset()}
            >Clear all</button
          >
          <button type="button" disabled={busy} onclick={() => (confirm = false)}>Cancel</button>
        </div>
      {:else}
        <button type="button" disabled={busy} onclick={() => (confirm = true)}>Reset history</button>
      {/if}
    </div>
    {#if period === "today"}<p class="text-cream-dim">Since midnight on the server</p>{/if}
    {#if data}
      {@const totals = data.totals}
      <dl class="grid grid-cols-2 gap-2 min-[900px]:grid-cols-4">
        {#each [["Est. cost", totals.calls && !totals.priced_calls ? "—" : dollars(totals.cost_usd)], ["Total calls", totals.calls.toLocaleString()], ["Total tokens", totals.total_tokens.toLocaleString()], ["Voice minutes", (totals.audio_seconds / 60).toFixed(2)]] as [label, value] (label)}
          <div class="rounded border border-line bg-ink/70 px-2.5 py-2">
            <dt class="text-cream-dim">{label}</dt>
            <dd class="text-[15px] font-medium wrap-anywhere">{value}</dd>
          </div>
        {/each}
      </dl>
      <div class="flex flex-wrap gap-x-3 text-cream-dim">
        <span
          >{totals.input_tokens.toLocaleString()} in ({totals.cached_tokens.toLocaleString()} cached) · {totals.output_tokens.toLocaleString()}
          out</span
        >
        {#if totals.unpriced_calls}
          <span class="text-copper"
            >{totals.unpriced_calls} unpriced {totals.unpriced_calls === 1 ? "call" : "calls"} excluded from cost</span
          >
        {/if}
      </div>
      <table
        aria-label="Usage by role and model"
        class="w-full table-fixed text-right text-cream-dim wrap-anywhere [&_td]:py-1.5 [&_th]:py-1.5 [&_th]:font-normal"
      >
        <thead class="border-b border-line">
          <tr
            ><th class="w-[36%] text-left">Role / model</th><th class="w-[15%]">Calls</th><th>Usage</th><th
              >Est. cost</th
            ></tr
          >
        </thead>
        {#each roles as [role, label] (role)}
          {@const entries = [
            { ...data.by_role[role], vendor: "", model: label },
            ...data.by_model.filter((row) => row.role === role),
          ]}
          <tbody class="border-b border-line">
            {#each entries as row (row.vendor + ":" + row.model)}
              <tr class={{ "text-cream": !row.vendor }}>
                <th scope="row" class={["text-left wrap-anywhere", row.vendor && "pl-2"]}>
                  {#if row.vendor}<span class="block text-[10px]">{row.vendor}</span>{/if}{row.model}
                </th>
                <td>{row.calls.toLocaleString()}</td>
                <td>
                  {#if row.total_tokens || !row.audio_seconds}
                    <span class="block">{tokens.format(row.total_tokens)} tok</span>
                  {/if}
                  {#if row.audio_seconds}<span class="block">{(row.audio_seconds / 60).toFixed(2)} min</span
                    >{/if}
                </td>
                <td>
                  {#if row.priced_calls || !row.calls}{dollars(row.cost_usd)}{/if}
                  {#if row.is_local}<span class="block sm:inline text-sky whitespace-nowrap"
                      ><span class="hidden sm:inline"> · </span>local</span
                    >{/if}
                  {#if row.unpriced_calls}<span class="block text-copper"
                      >{row.priced_calls ? "+" + String(row.unpriced_calls) + " " : ""}unpriced</span
                    >{/if}
                </td>
              </tr>
            {/each}
          </tbody>
        {/each}
      </table>
      <DesktopDriveRateEditor {data} {busy} {save} />
    {:else if !error}
      <p role="status">Loading usage…</p>
    {/if}
    {#if error}
      <p role="alert" class="text-red">
        {error} <button type="button" onclick={() => void load(period)}>Refresh</button>
      </p>
    {/if}
  </div>
</SettingRow>
