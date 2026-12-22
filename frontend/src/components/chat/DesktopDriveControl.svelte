<script lang="ts">
  /** Header control for 1-click desktop drive connect, device picking, status pill, and disconnect. */
  import { desktopDrive } from "../../state/desktop-drive.svelte.js";
  import { room } from "../../state/room.svelte.js";
  import { formatStatusLabel, statusDotClass } from "../../lib/desktop-drive-helpers";
  import { tooltip } from "../../lib/tooltip";
  import DesktopDriveLiveBar from "./DesktopDriveLiveBar.svelte";

  interface Props {
    /** Render the live status & utterance bar inline (TopBar renders it below #topbar). */
    bar?: boolean;
  }

  let { bar = true }: Props = $props();
  let pickerOpen = $state(false);
  let wrap = $state<HTMLDivElement | null>(null);

  const devices = $derived(desktopDrive.devices);
  const active = $derived(desktopDrive.active);
  const visible = $derived(devices.length > 0 || active !== null);
  const statusLabel = $derived(active ? formatStatusLabel(active.status) : "");
  const dotClass = $derived(statusDotClass(active?.status));

  function connectDevice(deviceId: string): void {
    pickerOpen = false;
    void desktopDrive.connect(deviceId, room.conversation?.id ?? null);
  }

  function handleWindowClick(event: MouseEvent): void {
    if (!pickerOpen || !wrap) return;
    const target = event.target;
    if (target instanceof Node && !wrap.contains(target)) pickerOpen = false;
  }

  function handleWindowKeydown(event: KeyboardEvent): void {
    if (pickerOpen && event.key === "Escape") {
      event.stopPropagation();
      pickerOpen = false;
    }
  }
</script>

<svelte:window onclick={handleWindowClick} onkeydown={handleWindowKeydown} />

{#if visible}
  <div bind:this={wrap} class="relative flex flex-none items-center gap-1" data-desktop-drive-control>
    {#if active}
      <button
        type="button"
        data-desktop-status-pill
        class="topbar-action topbar-action-selected flex min-h-[34px] max-w-[200px] items-center gap-1.5 px-2 text-[11px] max-[899px]:min-h-[44px] max-[899px]:min-w-[44px] max-[899px]:justify-center"
        aria-label={`${statusLabel} · ${active.owner_label}. ${desktopDrive.barOpen ? "Hide" : "Show"} live desktop bar`}
        aria-expanded={desktopDrive.barOpen}
        use:tooltip={{
          label: `${statusLabel} · ${active.owner_label}${active.line_name ? ` (${active.line_name})` : ""}\nClick to ${desktopDrive.barOpen ? "hide" : "show"} live desktop bar`,
          placement: "below",
        }}
        onclick={() => {
          desktopDrive.barOpen = !desktopDrive.barOpen;
        }}
      >
        <span class="size-[7px] flex-none rounded-full {dotClass}" aria-hidden="true"></span>
        <span class="font-medium {active.paused_owner_label ? 'hidden' : 'max-[899px]:hidden'}"
          >{statusLabel}</span
        >
        <span class="truncate text-cream-dim {active.paused_owner_label ? 'hidden' : 'max-[899px]:hidden'}">
          {active.owner_label}{#if active.line_name}
            · {active.line_name}{/if}
        </span>
      </button>

      {#if active.paused_owner_label}
        <button
          type="button"
          data-desktop-resume
          class="topbar-action border-copper/60 bg-copper/15 text-cream min-h-[34px] max-w-[180px] truncate px-2 text-[11px] max-[899px]:min-h-[44px] max-[899px]:min-w-[44px]"
          aria-label={desktopDrive.resuming ? "Handing back…" : `Hand back to ${active.paused_owner_label}`}
          disabled={desktopDrive.resuming || desktopDrive.disconnecting}
          use:tooltip={{
            label: `Hand desktop control back to ${active.paused_owner_label}`,
            placement: "below",
          }}
          onclick={() => {
            void desktopDrive.resume();
          }}
        >
          {desktopDrive.resuming ? "Handing back…" : `Hand back to ${active.paused_owner_label}`}
        </button>
      {/if}

      <button
        type="button"
        data-desktop-disconnect
        class="topbar-action topbar-action-danger min-h-[34px] px-2 text-[11px] max-[899px]:min-h-[44px] max-[899px]:min-w-[44px]"
        aria-label={desktopDrive.disconnecting ? "Stopping…" : "Disconnect"}
        disabled={desktopDrive.disconnecting}
        use:tooltip={{ label: "Disconnect desktop control immediately", placement: "below" }}
        onclick={() => {
          void desktopDrive.disconnect();
        }}
      >
        <span class={active.paused_owner_label ? "hidden" : "max-[899px]:hidden"}
          >{desktopDrive.disconnecting ? "Stopping…" : "Disconnect"}</span
        ><span class={active.paused_owner_label ? "inline" : "hidden max-[899px]:inline"} aria-hidden="true"
          >×</span
        >
      </button>
    {:else if devices.length === 1 && devices[0]}
      {@const only = devices[0]}
      <button
        type="button"
        data-desktop-connect
        class="topbar-action flex min-h-[34px] items-center gap-1.5 px-2.5 text-[11px] max-[899px]:min-h-[44px]"
        disabled={desktopDrive.connecting}
        use:tooltip={{ label: `Connect desktop drive (${only.name})`, placement: "below" }}
        onclick={() => {
          connectDevice(only.device_id);
        }}
      >
        <span class="size-[6px] flex-none rounded-full bg-green" aria-hidden="true"></span>
        <span>{desktopDrive.connecting ? "Connecting…" : "Connect"}</span>
      </button>
    {:else if devices.length > 1}
      <button
        type="button"
        data-desktop-connect-picker
        class="topbar-action flex min-h-[34px] items-center gap-1.5 px-2.5 text-[11px] max-[899px]:min-h-[44px]"
        class:topbar-action-selected={pickerOpen}
        disabled={desktopDrive.connecting}
        aria-haspopup="menu"
        aria-expanded={pickerOpen}
        use:tooltip={{ label: "Choose a computer for desktop drive", placement: "below" }}
        onclick={() => {
          pickerOpen = !pickerOpen;
        }}
      >
        <span class="size-[6px] flex-none rounded-full bg-green" aria-hidden="true"></span>
        <span>{desktopDrive.connecting ? "Connecting…" : "Connect ▾"}</span>
      </button>

      {#if pickerOpen}
        <div
          class="absolute top-[calc(100%+6px)] right-0 z-35 flex min-w-[200px] flex-col gap-1 rounded-md border border-panel-line bg-panel p-1.5 shadow-[0_8px_24px_rgb(0_0_0/0.4)]"
          role="menu"
          aria-label="Choose computer to connect"
          data-desktop-device-menu
        >
          <p class="px-2 py-0.5 text-[10px] uppercase tracking-[0.06em] text-cream-faint">
            Drive-capable computers
          </p>
          {#each devices as device (device.device_id)}
            <button
              type="button"
              role="menuitem"
              data-desktop-device-option={device.device_id}
              class="flex items-center justify-between gap-2 rounded border-0 bg-transparent px-2 py-1.5 text-left text-[11.5px] text-cream hover:bg-copper hover:text-ink"
              onclick={() => {
                connectDevice(device.device_id);
              }}
            >
              <span class="truncate">{device.name}</span>
              <span class="flex-none text-[10px] opacity-75">{device.os}</span>
            </button>
          {/each}
        </div>
      {/if}
    {/if}
  </div>
{/if}

{#if bar}
  <DesktopDriveLiveBar />
{/if}

<style>
  :global(#topbar:has([data-desktop-resume])) {
    flex-wrap: wrap;
    row-gap: 2px;
  }
</style>
