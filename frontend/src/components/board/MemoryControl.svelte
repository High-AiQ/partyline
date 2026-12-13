<script lang="ts">
  import type { Attachment } from "../../lib/contracts";
  import { tooltip } from "../../lib/tooltip";
  import { dialogs } from "../../state/dialogs.svelte.js";
  import MemoryLimitDialog from "../dialogs/MemoryLimitDialog.svelte";
  interface Props {
    attachment: Attachment;
  }
  let { attachment }: Props = $props();
</script>

<button
  class="resume px-[5px] py-0 text-[10px]"
  type="button"
  use:tooltip={{
    label: attachment.memory_limit
      ? `memory allowance override: ${attachment.memory_limit} — click to change`
      : "adjust memory allowance",
  }}
  aria-label="adjust memory allowance for {attachment.name}"
  onclick={() => dialogs.open(MemoryLimitDialog, { attachment })}
  >mem{attachment.memory_limit ? ` · ${attachment.memory_limit}` : ""}</button
>
