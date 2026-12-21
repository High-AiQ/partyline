<script lang="ts">
  /** Compact live status badge for local on-demand realtime speech models. */
  import type { DesktopActiveSession } from "../../lib/desktop-drive-contracts";
  import { isCompatibleRealtimeStt, realtimeStateMeta } from "../../lib/desktop-drive-helpers";
  import { tooltip } from "../../lib/tooltip";
  import { desktopDrive } from "../../state/desktop-drive.svelte.js";

  interface Props {
    active: DesktopActiveSession;
  }

  let { active }: Props = $props();

  const localModel = $derived(
    active.realtime_stt_model && isCompatibleRealtimeStt(active.realtime_stt_model)
      ? active.realtime_stt_model
      : desktopDrive.settings?.realtime_stt_model &&
          isCompatibleRealtimeStt(desktopDrive.settings.realtime_stt_model)
        ? desktopDrive.settings.realtime_stt_model
        : null,
  );
  const sttState = $derived(
    localModel
      ? (desktopDrive.realtimeSttStates[localModel] ??
          active.realtime_stt_state ?? { state: "not_loaded" as const, detail: null })
      : null,
  );
  const badge = $derived(sttState ? realtimeStateMeta(sttState) : null);
</script>

{#if sttState && badge}
  <span
    class="inline-flex items-center gap-1 rounded border px-2 py-0.5 text-[10px] font-medium {badge.badgeClass}"
    data-desktop-live-stt-state={sttState.state}
    use:tooltip={{
      label: sttState.detail?.trim() ? sttState.detail : `Local speech model: ${badge.label}`,
      placement: "below",
    }}
  >
    <span class="size-[6px] rounded-full {badge.dotClass}" aria-hidden="true"></span>
    <span>Speech: {badge.label}</span>
  </span>
{/if}
