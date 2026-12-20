<script lang="ts">
  import Modal from "../Modal.svelte";
  import { pairedDevices } from "../../state/paired-devices.svelte.js";
  import { room } from "../../state/room.svelte.js";
  import { walkthrough } from "../../state/walkthrough.svelte.js";
  import { walkthroughApi } from "../../lib/walkthrough-api";
  import { helperApi, type ScreenMonitor } from "../../lib/helper-api";

  let deviceId = $state("");
  let monitor = $state<ScreenMonitor | null>(null);
  let left = $state(0);
  let top = $state(0);
  let width = $state(0);
  let height = $state(0);
  let error = $state("");
  let pending = $state(false);
  const device = $derived(pairedDevices.devices.find((item) => item.id === deviceId && item.online));

  function close(): void {
    walkthrough.selecting = false;
    deviceId = "";
    monitor = null;
    error = "";
  }

  async function record(): Promise<void> {
    const line = room.conversation?.id;
    if (!line || !monitor || !device || pending) return;
    const selection = walkthrough.choose;
    const selected = device.id;
    const region = { x: monitor.x + left, y: monitor.y + top, width, height };
    pending = true;
    try {
      const result = await helperApi.start(line, selected, region);
      if (!walkthrough.selecting || selection !== walkthrough.choose || walkthrough.line !== line) {
        await walkthroughApi.cancel(line, result.share_id);
        return;
      }
      walkthrough.last = { line, device: selected, region };
      walkthrough.shareId = result.share_id;
      close();
    } catch (e) {
      error = e instanceof Error ? e.message : "Could not start the walkthrough";
    } finally {
      pending = false;
    }
  }
</script>

{#if walkthrough.selecting}
  <Modal title="Record a walkthrough" {close}>
    <p>Choose a computer and monitor to record with your voice.</p>
    {#each pairedDevices.devices as item (item.id)}
      <button
        type="button"
        disabled={!item.online || pending}
        aria-pressed={item.id === deviceId}
        onclick={() => {
          deviceId = item.id;
          monitor = null;
        }}
      >
        {item.name} ({item.online ? "online" : "offline"})
      </button>
    {/each}
    {#if device}
      <h3>Choose a monitor</h3>
      {#each device.monitors as item (item.id)}
        <button
          type="button"
          disabled={pending}
          aria-pressed={monitor?.id === item.id}
          onclick={() => {
            monitor = item;
            left = top = 0;
            width = item.width;
            height = item.height;
          }}>{item.id} ({item.width} × {item.height})</button
        >
      {/each}
      {#if monitor}
        <form
          class="space-y-3"
          onsubmit={(event) => {
            event.preventDefault();
            void record();
          }}
        >
          <fieldset disabled={pending} class="grid grid-cols-2 gap-2">
            <legend>Recording area in pixels from the top left of the monitor</legend>
            <label
              >Left<input
                class="w-full"
                type="number"
                required
                min="0"
                max={monitor.width - 1}
                bind:value={left}
              /></label
            >
            <label
              >Top<input
                class="w-full"
                type="number"
                required
                min="0"
                max={monitor.height - 1}
                bind:value={top}
              /></label
            >
            <label
              >Width<input
                class="w-full"
                type="number"
                required
                min="1"
                max={monitor.width - left}
                bind:value={width}
              /></label
            >
            <label
              >Height<input
                class="w-full"
                type="number"
                required
                min="1"
                max={monitor.height - top}
                bind:value={height}
              /></label
            >
          </fieldset>
          <button type="submit" class="primary" disabled={pending}>Record area</button>
        </form>
      {/if}
    {/if}
    {#if error}<p role="alert">{error}</p>{/if}
  </Modal>
{/if}
