<script lang="ts">
  /** Collapsible live desktop drive status and quick text/voice utterance bar. */
  import { onDestroy } from "svelte";
  import { desktopDrive } from "../../state/desktop-drive.svelte.js";
  import { pairedDevices } from "../../state/paired-devices.svelte.js";
  import { formatStatusLabel, resolveDeviceName } from "../../lib/desktop-drive-helpers";
  import { VoiceRecorder, browserSources } from "../../lib/voice-recorder";
  import type { RecorderPhase } from "../../lib/voice-recorder";
  import { walkthroughWav } from "../../lib/walkthrough-audio";

  let text = $state("");
  let micPhase = $state<RecorderPhase>("idle");
  let micError = $state<string | null>(null);
  let recorder: VoiceRecorder | null = null;

  const active = $derived(desktopDrive.active);
  const deviceName = $derived(
    active ? resolveDeviceName(desktopDrive.devices, active.device_id, pairedDevices.devices) : "",
  );
  const phaseLabel = $derived(active ? formatStatusLabel(active.status) : "");
  const dotClass = $derived.by(() => {
    switch (active?.status) {
      case "idle":
        return "bg-green";
      case "driving":
      case "thinking":
        return "bg-copper animate-pulse-led";
      case "listening":
        return "bg-sky animate-pulse-led";
      case "paused":
        return "bg-gold";
      default:
        return "bg-cream-faint";
    }
  });
  const displayError = $derived(micError ?? desktopDrive.error);
  const recording = $derived(micPhase === "recording" || micPhase === "starting");

  $effect(() => {
    if (!desktopDrive.active && recorder) {
      recorder.cancel();
      recorder = null;
      micPhase = "idle";
    }
  });

  onDestroy(() => {
    recorder?.cancel();
    recorder = null;
  });

  async function submitText(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    const trimmed = text.trim();
    if (!trimmed || desktopDrive.sendingUtterance || recording) return;
    micError = null;
    const result = await desktopDrive.sendText(trimmed);
    if (result) text = "";
  }

  async function sendRecordedBlob(blob: Blob): Promise<void> {
    try {
      const wav = blob.type === "audio/wav" ? blob : await walkthroughWav(blob);
      await desktopDrive.sendAudio(wav);
    } catch (failure: unknown) {
      micError = failure instanceof Error ? failure.message : "Could not encode voice instruction";
    }
  }

  function toggleMic(): void {
    micError = null;
    if (recording && recorder) {
      recorder.stop();
      return;
    }
    if (typeof MediaRecorder === "undefined" || !("mediaDevices" in navigator)) {
      micError = "Microphone recording is not available in this browser";
      return;
    }
    recorder?.cancel();
    recorder = new VoiceRecorder(browserSources(), {
      onphase: (phase) => {
        micPhase = phase;
      },
      onelapsed: () => undefined,
      ontake: (blob) => {
        void sendRecordedBlob(blob);
      },
      onerror: (reason) => {
        micError = reason;
      },
    });
    void recorder.start();
  }

  function dismissError(): void {
    micError = null;
    desktopDrive.clearError();
  }
</script>

{#if active && desktopDrive.barOpen}
  <section
    id="desktopDriveLiveBar"
    class="flex flex-col gap-2 border-b border-line bg-ink-2/95 px-3 py-2 text-[11.5px] text-cream min-[900px]:px-4"
    aria-label="Live desktop control"
  >
    <div class="flex flex-wrap items-center gap-x-2.5 gap-y-1">
      <span
        class="inline-flex items-center gap-1.5 rounded border border-line bg-ink-3 px-2 py-0.5 text-[10.5px] font-medium"
        data-desktop-live-phase={active.status}
      >
        <span class="size-[7px] rounded-full {dotClass}" aria-hidden="true"></span>
        <span>{phaseLabel}</span>
      </span>

      <span class="text-[11px] text-cream-dim" data-desktop-live-owner>
        {active.owner_label}{#if active.line_name}
          · «{active.line_name}»{/if}{#if deviceName}
          on {deviceName}{/if}
      </span>

      <span
        class="min-w-0 flex-1 truncate text-[11.5px] text-cream"
        data-desktop-hud-text
        title={active.text || "Connected"}
      >
        {active.text || "Connected"}
      </span>

      <button
        type="button"
        class="flex-none px-2 py-0.5 text-[10px]"
        aria-label="Hide desktop control bar"
        onclick={() => {
          desktopDrive.barOpen = false;
        }}
      >
        Hide
      </button>
    </div>

    <form class="flex flex-wrap items-center gap-1.5" data-desktop-utterance-form onsubmit={submitText}>
      <label for="desktopDriveUtterance" class="sr-only">Desktop control instruction</label>
      <input
        id="desktopDriveUtterance"
        type="text"
        class="min-w-[160px] flex-1 bg-ink px-2.5 py-1 text-[12px] text-cream placeholder:text-cream-faint"
        placeholder="Direct the desktop (e.g. click Submit or scroll down)…"
        bind:value={text}
        disabled={desktopDrive.sendingUtterance || recording}
      />
      <button
        type="button"
        data-desktop-mic
        class="flex-none px-2.5 py-1 text-[11px] {recording ? 'border-red/60 bg-red/15 text-red' : ''}"
        aria-pressed={recording}
        disabled={desktopDrive.sendingUtterance}
        onclick={toggleMic}
      >
        {micPhase === "recording" ? "Stop mic" : micPhase === "starting" ? "Opening…" : "Mic"}
      </button>
      <button
        type="submit"
        class="primary flex-none px-3 py-1 text-[11px]"
        disabled={desktopDrive.sendingUtterance || recording || !text.trim()}
      >
        {desktopDrive.sendingUtterance ? "Sending…" : "Send"}
      </button>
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
