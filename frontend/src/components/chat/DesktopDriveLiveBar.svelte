<script lang="ts">
  /** Collapsible live desktop drive status and quick text/voice utterance bar. */
  import { untrack } from "svelte";
  import { desktopDrive } from "../../state/desktop-drive.svelte.js";
  import { pairedDevices } from "../../state/paired-devices.svelte.js";
  import { session } from "../../state/session.svelte.js";
  import { formatStatusLabel, resolveDeviceName, statusDotClass } from "../../lib/desktop-drive-helpers";
  import { usageLabel } from "../../lib/desktop-drive-usage";
  import { tooltip } from "../../lib/tooltip";
  import { browserListenerSources, VoiceListener, type ListeningPhase } from "../../lib/voice-listener";
  import { MIC_CHANGED } from "../../lib/mic-device";
  import { handsFree } from "../../state/hands-free.svelte.js";
  import { wire } from "../../state/wire.svelte.js";
  import { room } from "../../state/room.svelte.js";
  import DesktopDriveSttBadge from "./DesktopDriveSttBadge.svelte";
  import DesktopDriveTranscript from "./DesktopDriveTranscript.svelte";

  let text = $state("");
  let micPhase = $state<ListeningPhase>("off");
  let micError = $state<string | null>(null);
  let target = $state.raw<{ id: string; login: string } | null>(null);
  let micRevision = $state(0);
  const active = $derived(desktopDrive.active);
  const recording = $derived(target !== null);
  const availableId = $derived(
    wire.ready && desktopDrive.barOpen && !desktopDrive.disconnecting && active?.status !== "disconnected"
      ? active?.session_id
      : undefined,
  );
  const badge = $derived(
    micPhase === "speaking"
      ? "speech"
      : desktopDrive.sendingUtterance
        ? "sending…"
        : micPhase === "listening"
          ? "listening"
          : "opening mic…",
  );

  const deviceName = $derived(
    active ? resolveDeviceName(desktopDrive.devices, active.device_id, pairedDevices.devices) : "",
  );
  const phaseLabel = $derived(active ? formatStatusLabel(active.status) : "");
  const dotClass = $derived(statusDotClass(active?.status));
  const messages = $derived(active?.messages ?? []);
  const liveCaption = $derived((active?.caption ?? "").trim());
  const needsInput = $derived(active?.status === "needs_input");
  const displayError = $derived(micError ?? desktopDrive.error);
  function toggleMic(): void {
    micError = null;
    if (target) {
      target = null;
    } else if (availableId && !document.hidden) {
      // The composer's effect stops its listener and disposes its pending queue.
      if (handsFree.value.enabled) handsFree.update({ enabled: false });
      target = { id: availableId, login: session.loginIdentity() };
    }
  }

  $effect(() => {
    const expected = target;
    if (!expected) return;
    const { id, login } = expected;
    const valid = (): boolean =>
      target === expected &&
      availableId === id &&
      !document.hidden &&
      !handsFree.value.enabled &&
      session.loginIdentity() === login;
    if (!valid()) {
      target = null;
      return;
    }

    void micRevision;
    const pause = handsFree.value.pauseMs;
    const controller = new AbortController();
    const { signal } = controller;
    // A directive may run longer than the next pause. Serialize completed takes.
    const queue: Blob[] = [];
    async function drain(): Promise<void> {
      while (queue[0] && !signal.aborted && valid()) {
        await desktopDrive.sendAudio(queue[0], id, login, signal, true);
        queue.shift();
      }
    }

    const listener = new VoiceListener(browserListenerSources(), {
      onphase: (phase) => {
        micPhase = phase;
      },
      ontake: (blob) => {
        if (signal.aborted || !valid()) return;
        if (queue.length >= 8) {
          micError = "Desktop voice queue full. Please repeat the last instruction.";
          return;
        }
        if (queue.push(blob) === 1) void drain();
      },
      onnotice: (message) => {
        room.showNotice(message);
      },
      onerror: (message) => {
        if (signal.aborted) return;
        micError = message;
        target = null;
      },
    });
    untrack(() => void listener.start(pause));
    return () => {
      controller.abort();
      queue.length = 0;
      listener.stop();
    };
  });

  $effect(() => {
    const changed = (): void => {
      micRevision++;
    };
    window.addEventListener(MIC_CHANGED, changed);
    return () => {
      window.removeEventListener(MIC_CHANGED, changed);
    };
  });

  async function submitText(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    const trimmed = text.trim();
    const sessionId = desktopDrive.active?.session_id;
    const startedLogin = session.loginIdentity();
    if (!trimmed || !sessionId || desktopDrive.sendingUtterance || recording) return;
    micError = null;
    const result = await desktopDrive.sendText(trimmed, sessionId, startedLogin);
    if (result) text = "";
  }

  function hideBar(): void {
    target = null;
    desktopDrive.barOpen = false;
  }

  function dismissError(): void {
    micError = null;
    desktopDrive.clearError();
  }
</script>

<svelte:document
  onvisibilitychange={() => {
    if (document.hidden) target = null;
  }}
/>

{#if active && desktopDrive.barOpen}
  <section
    id="desktopDriveLiveBar"
    class="flex flex-col gap-2 border-b border-line bg-ink-2/95 px-3 py-2 text-[11.5px] text-cream min-[900px]:px-4"
    aria-label="Live desktop control"
  >
    <div class="flex flex-wrap items-center gap-x-2.5 gap-y-1">
      <span
        class="inline-flex items-center gap-1.5 rounded border px-2 py-0.5 text-[10.5px] font-medium {needsInput
          ? 'border-gold/55 bg-gold/15 text-gold'
          : 'border-line bg-ink-3'}"
        data-desktop-live-phase={active.status}
      >
        <span class="size-[7px] rounded-full {dotClass}" aria-hidden="true"></span>
        <span>{phaseLabel}</span>
      </span>

      <DesktopDriveSttBadge {active} />
      {#if active.usage && active.status !== "disconnected"}
        <span
          data-desktop-usage
          class="order-last rounded-full border border-line bg-ink-3 px-2 py-0.5 text-[11px] tabular-nums text-cream max-sm:mr-auto sm:order-none"
        >
          {usageLabel(active.usage)}
        </span>
      {/if}

      <span class="max-w-[42%] truncate text-[11px] text-cream-dim" data-desktop-live-owner>
        {[active.owner_label, active.line_name && `· «${active.line_name}»`, deviceName && `on ${deviceName}`]
          .filter(Boolean)
          .join(" ")}
      </span>

      <span
        class="min-w-0 flex-1 truncate text-[11.5px] text-cream"
        data-desktop-hud-text
        use:tooltip={{ label: active.text || "Connected", placement: "below" }}
      >
        {active.text || "Connected"}
      </span>

      <button
        type="button"
        class="flex-none px-2 py-0.5 text-[10px]"
        aria-label="Hide desktop control bar"
        onclick={hideBar}
      >
        Hide
      </button>
    </div>

    {#if liveCaption}
      <div
        class="flex items-center gap-2 rounded border border-sky/40 bg-sky/10 px-2.5 py-1 text-[11.5px] text-cream"
        data-desktop-live-caption
        aria-live="polite"
      >
        <span class="size-[6px] flex-none rounded-full bg-sky animate-pulse-led" aria-hidden="true"></span>
        <span class="min-w-0 flex-1 truncate italic text-cream">{liveCaption}</span>
      </div>
    {/if}

    <DesktopDriveTranscript {messages} />

    <form class="flex flex-wrap items-center gap-1.5" data-desktop-utterance-form onsubmit={submitText}>
      <label for="desktopDriveUtterance" class="sr-only">Desktop control instruction</label>
      <input
        id="desktopDriveUtterance"
        type="text"
        class="min-w-[160px] flex-1 bg-ink px-2.5 py-1 text-[12px] text-cream placeholder:text-cream-faint"
        placeholder={recording
          ? "Pause to send"
          : needsInput
            ? "Reply or tell the desktop what to do next…"
            : "Direct the desktop (e.g. click Submit or scroll down)…"}
        bind:value={text}
        disabled={desktopDrive.sendingUtterance || recording}
      />
      <button
        type="button"
        data-desktop-mic
        class="flex-none px-2.5 py-1 text-[11px] {recording ? 'border-red/60 bg-red/15 text-red' : ''}"
        aria-pressed={recording}
        aria-label="Desktop Hands-free"
        use:tooltip={{
          label: recording
            ? "Stop listening"
            : "Listen and send desktop instructions automatically. Turns off chat Hands-free.",
        }}
        disabled={!recording && (!availableId || desktopDrive.sendingUtterance)}
        onclick={toggleMic}
      >
        Hands-free{#if recording}
          <span aria-hidden="true"> · {badge}</span>{/if}
      </button>
      {#if recording}
        <span class="sr-only" role="status">{badge}</span>
      {:else}
        <button
          type="submit"
          class="primary flex-none px-3 py-1 text-[11px]"
          disabled={desktopDrive.sendingUtterance || !text.trim()}
        >
          {desktopDrive.sendingUtterance ? "Sending…" : "Send"}
        </button>
      {/if}
    </form>

    {#if displayError}
      <div
        class="flex items-center justify-between gap-2 rounded border border-red/45 bg-red/10 px-2.5 py-1 text-[11px] text-red"
        role="alert"
        data-desktop-live-error
      >
        <span>{displayError}</span>
        <button
          type="button"
          class="border-0 bg-transparent px-1 py-0 text-red hover:bg-transparent hover:text-cream"
          aria-label="Dismiss desktop control error"
          onclick={dismissError}>✕</button
        >
      </div>
    {/if}
  </section>
{:else if !active && desktopDrive.error}
  <div
    class="flex items-center justify-between gap-2 border-b border-red/45 bg-red/10 px-3 py-1.5 text-[11px] text-red min-[900px]:px-4"
    role="alert"
    data-desktop-connect-error
  >
    <span>{desktopDrive.error}</span>
    <button
      type="button"
      class="border-0 bg-transparent px-1 py-0 text-red hover:bg-transparent hover:text-cream"
      aria-label="Dismiss desktop control error"
      onclick={dismissError}>✕</button
    >
  </div>
{/if}
