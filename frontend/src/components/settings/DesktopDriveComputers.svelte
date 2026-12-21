<script lang="ts">
  /** Paired computers and native helper pairing flow inside Desktop control settings. */
  import { helperApi } from "../../lib/helper-api";
  import { pairedDevices } from "../../state/paired-devices.svelte.js";
  import SettingRow from "./SettingRow.svelte";
  import PairingSteps from "../PairingSteps.svelte";
  import AutoUpdateSetting from "../AutoUpdateSetting.svelte";

  const devices = $derived(pairedDevices.devices);
  let code = $state("");
  let error = $state("");

  async function pair(): Promise<void> {
    error = "";
    try {
      code = (await helperApi.pair()).code;
    } catch {
      error = "Could not create pairing code";
    }
  }

  async function revoke(id: string): Promise<void> {
    error = "";
    try {
      await helperApi.revoke(id);
    } catch {
      error = "Could not revoke computer";
    }
  }
</script>

<SettingRow
  id="setting-screen-devices"
  label="Paired computers"
  description="Pair computers with your Partyline account for Desktop Drive and local tools."
  stacked
>
  <div class="flex flex-col gap-2">
    <div>
      <button type="button" onclick={() => void pair()}>Pair this computer with Partyline</button>
    </div>
    {#if code}<p>Code: <strong>{code}</strong> (expires in 5 minutes)</p>{/if}
    {#each devices as device (device.id)}
      <p>
        {device.name} ({device.online ? "online" : "offline"})
        <button type="button" onclick={() => void revoke(device.id)}>Revoke</button>
      </p>
      <AutoUpdateSetting {device} />
    {/each}
    {#if error}<p role="alert">{error}</p>{/if}
    <PairingSteps origin={window.location.origin} code={code || "YOUR-CODE"} />
  </div>
</SettingRow>
