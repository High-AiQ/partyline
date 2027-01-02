<script lang="ts">
  /** Sidebar rail clock marker for scheduled cron sublines. */
  import type { Conversation } from "../../lib/contracts";
  import { tooltip } from "../../lib/tooltip";

  interface Props {
    line: Pick<Conversation, "cron_job_id" | "cron_enabled" | "cron_last_status">;
  }

  let { line }: Props = $props();

  const paused = $derived(line.cron_enabled === false);

  const tone = $derived.by(() => {
    if (paused) return "text-cream-faint";
    switch (line.cron_last_status) {
      case "fail":
      case "timed_out":
      case "interrupted":
        return "text-red";
      case "warning":
        return "text-gold";
      case "running":
      case "queued":
        return "text-copper-hot";
      case "success":
        return "text-green";
      default:
        return "text-copper";
    }
  });

  const label = $derived.by(() => {
    const head = paused ? "Scheduled cron subline (paused)" : "Scheduled cron subline";
    return line.cron_last_status ? `${head} · last run: ${line.cron_last_status}` : head;
  });
</script>

{#if line.cron_job_id}
  <span
    class="cron-line-icon inline-flex flex-none items-center {tone}"
    role="img"
    aria-label={label}
    use:tooltip={{ label }}
  >
    <svg
      viewBox="0 0 16 16"
      width="12"
      height="12"
      fill="none"
      stroke="currentColor"
      stroke-width="1.5"
      stroke-linecap="round"
      stroke-linejoin="round"
      aria-hidden="true"
    >
      <circle cx="8" cy="8" r="6" />
      <path d="M8 4.75V8l2.25 1.5" />
    </svg>
  </span>
{/if}
