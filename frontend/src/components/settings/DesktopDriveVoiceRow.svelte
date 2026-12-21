<script lang="ts">
  /** Read-only active Voice preset status row with direct link to Settings → Voice. */
  import SettingRow from "./SettingRow.svelte";
  import type { DesktopVoicePreset } from "../../lib/desktop-drive-contracts";
  import { settingsNav } from "../../state/settings-nav.svelte.js";
  import { voicePresets } from "../../state/voice-presets.svelte.js";

  interface Props {
    preset: DesktopVoicePreset | null;
    loadedRevision: number;
  }

  let { preset, loadedRevision }: Props = $props();

  const active = $derived.by<DesktopVoicePreset | null>(() => {
    if (voicePresets.revision > loadedRevision && voicePresets.listing) {
      const def = voicePresets.listing.presets.find((item) => item.name === voicePresets.listing?.default);
      if (def) {
        return {
          name: def.name,
          kind: def.kind,
          model: def.model ?? null,
          available: def.available,
          reason: def.reason ?? null,
        };
      }
    }
    return preset;
  });
</script>

<SettingRow
  id="setting-desktop-drive-voice"
  label="Voice transcription"
  description="Desktop voice directives use your default speech recognizer from Settings → Voice."
  stacked
>
  {#if active}
    <div
      class="flex flex-wrap items-center justify-between gap-2 rounded border border-line bg-ink-3 px-3 py-2"
    >
      <div class="flex flex-wrap items-center gap-2 text-[11.5px]" data-voice-preset-status>
        <strong class="text-cream">{active.name}</strong>
        {#if active.model}
          <code class="text-[11px] text-cream-dim">{active.model}</code>
        {/if}
        <span class="text-[10.5px] {active.available ? 'text-green' : 'text-red'}">
          {active.available ? "available" : (active.reason ?? "unavailable")}
        </span>
      </div>
      <button
        type="button"
        onclick={() => {
          settingsNav.show("voice");
        }}>Open Settings → Voice</button
      >
    </div>
  {:else}
    <p class="text-[11.5px] text-cream-faint">Loading active voice preset…</p>
  {/if}
</SettingRow>
