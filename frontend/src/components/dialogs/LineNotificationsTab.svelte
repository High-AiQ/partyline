<script lang="ts">
  /** Per-line push notification configuration and recent delivery log. */
  import {
    notificationsApi,
    type LineNotificationProvider,
    type LineNotificationSettings,
    type NotificationDelivery,
  } from "../../lib/notifications-api";
  import { ApiError } from "../../lib/http";
  import type { Conversation } from "../../lib/contracts";
  import { formatCronTime } from "../../lib/cron-form";

  interface Props {
    conversation: Conversation;
    close: () => void;
  }

  let { conversation, close }: Props = $props();
  let loading = $state(true);
  let saving = $state(false);
  let error = $state("");
  let saved = $state("");
  let enabled = $state(false);
  let providerId = $state("");
  let topic = $state("");
  let defaultTopic = $state("");
  let rateLimit = $state("10");
  let providers = $state<LineNotificationProvider[]>([]);
  let deliveries = $state<NotificationDelivery[]>([]);

  function errText(failure: unknown, fallback: string): string {
    return failure instanceof ApiError
      ? failure.message
      : failure instanceof Error
        ? failure.message
        : fallback;
  }

  function applyResponse(res: LineNotificationSettings): void {
    providers = res.providers;
    enabled = res.config.enabled;
    defaultTopic = res.default_topic;
    topic = res.config.topic ?? "";
    rateLimit = String(res.config.rate_limit_per_hour);
    deliveries = res.deliveries;
    const firstEnabled = res.providers.find((row) => row.enabled);
    providerId = res.config.provider_id ?? firstEnabled?.id ?? res.providers[0]?.id ?? "";
  }

  async function load(): Promise<void> {
    loading = true;
    error = "";
    try {
      applyResponse(await notificationsApi.getLineSettings(conversation.id));
    } catch (failure: unknown) {
      error = errText(failure, "could not load notification settings");
    } finally {
      loading = false;
    }
  }

  $effect(() => {
    void conversation.id;
    void load();
  });

  async function save(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    const parsedRate = Number(rateLimit.trim());
    if (!Number.isInteger(parsedRate) || parsedRate < 0 || parsedRate > 1000) {
      error = "Rate limit per hour must be an integer between 0 and 1000.";
      return;
    }
    saving = true;
    error = "";
    saved = "";
    try {
      const updated = await notificationsApi.updateLineSettings(conversation.id, {
        enabled,
        provider_id: providerId || null,
        topic: topic.trim() || null,
        rate_limit_per_hour: parsedRate,
      });
      applyResponse(updated);
      saved = "notification settings saved";
    } catch (failure: unknown) {
      error = errText(failure, "could not save notification settings");
    } finally {
      saving = false;
    }
  }

  function deliveryOk(row: NotificationDelivery): boolean {
    const status = (row.status ?? "").toLowerCase();
    return status === "ok" || status === "sent" || status === "delivered" || status === "success";
  }
</script>

<div class="flex flex-col gap-3">
  {#if loading}
    <p class="py-5 text-cream-faint">loading notification settings…</p>
  {:else}
    <form class="flex flex-col gap-3" onsubmit={save} aria-label="Line push notifications">
      <p class="dialog-note">Route push notifications from this line to a configured provider.</p>

      <label class="flex w-fit items-center gap-2 text-[12.5px] text-cream">
        <input id="lineNotifEnabled" type="checkbox" bind:checked={enabled} disabled={saving} />
        Enable push notifications for this line
      </label>

      <div class="flex flex-col gap-1">
        <label for="lineNotifProvider" class="text-[11px] text-cream-faint">Provider</label>
        {#if providers.length === 0}
          <p class="text-[11.5px] text-cream-dim">
            No providers configured yet. Add one in
            <a href="#/settings/notifications" onclick={close} class="text-copper-hot underline">
              Settings → Notifications
            </a>.
          </p>
        {:else}
          <select
            id="lineNotifProvider"
            bind:value={providerId}
            disabled={saving}
            class="rounded border border-line bg-ink-3 px-2.5 py-1.5 text-[12.5px] text-cream"
          >
            <option value="">Default enabled provider</option>
            {#each providers as provider (provider.id)}
              <option value={provider.id}>
                {provider.name} ({provider.kind.toUpperCase()}){provider.enabled ? "" : " · disabled"}
              </option>
            {/each}
          </select>
        {/if}
      </div>

      <div class="grid grid-cols-1 gap-3 min-[640px]:grid-cols-[minmax(0,1fr)_160px]">
        <div class="flex flex-col gap-1">
          <label for="lineNotifTopic" class="text-[11px] text-cream-faint">Topic override (optional)</label>
          <input
            id="lineNotifTopic"
            type="text"
            bind:value={topic}
            placeholder={defaultTopic || "partyline/<line>/notify"}
            disabled={saving}
            class="rounded border border-line bg-ink-3 px-2.5 py-1.5 font-mono text-[12px] text-cream"
          />
        </div>
        <div class="flex flex-col gap-1">
          <label for="lineNotifRate" class="text-[11px] text-cream-faint">Rate limit / hour (0 = off)</label>
          <input
            id="lineNotifRate"
            type="number"
            min="0"
            max="1000"
            bind:value={rateLimit}
            disabled={saving}
            class="rounded border border-line bg-ink-3 px-2.5 py-1.5 text-[12.5px] text-cream"
          />
        </div>
      </div>

      <div class="line-status" class:error={Boolean(error)} aria-live="polite">{error || saved}</div>

      <div class="line-actions !justify-start">
        <button type="submit" class="primary" disabled={saving}>
          {saving ? "Saving…" : "Save notifications"}
        </button>
      </div>
    </form>

    <section class="mt-2 border-t border-dashed border-line pt-3" aria-label="Recent deliveries">
      <h3 class="mb-2 text-[11px] font-semibold uppercase tracking-[0.06em] text-cream-faint">
        Recent deliveries
      </h3>
      {#if deliveries.length === 0}
        <p class="text-[11.5px] text-cream-faint">No deliveries recorded yet.</p>
      {:else}
        <div class="overflow-x-auto">
          <table class="w-full border-collapse text-left text-[11px]">
            <thead>
              <tr class="border-b border-line text-cream-faint">
                <th class="py-1 pr-3 font-normal">Time</th>
                <th class="py-1 pr-3 font-normal">Status</th>
                <th class="py-1 pr-3 font-normal">Title</th>
                <th class="py-1 font-normal">Detail</th>
              </tr>
            </thead>
            <tbody>
              {#each deliveries as row, index (String(row.id ?? index))}
                <tr class="border-b border-line/60 text-cream-dim">
                  <td class="py-1.5 pr-3 font-mono whitespace-nowrap">
                    {formatCronTime(row.created_at)}
                  </td>
                  <td class="py-1.5 pr-3 whitespace-nowrap {deliveryOk(row) ? 'text-green' : 'text-red'}">
                    {row.status ?? (deliveryOk(row) ? "delivered" : "failed")}
                  </td>
                  <td class="py-1.5 pr-3">{row.title ?? "—"}</td>
                  <td class="py-1.5">{row.detail ?? row.severity ?? "—"}</td>
                </tr>
              {/each}
            </tbody>
          </table>
        </div>
      {/if}
    </section>
  {/if}
</div>
