<script lang="ts">
  /** Per-line push notification configuration and recent delivery log. */
  import {
    notificationsApi,
    type NotificationDelivery,
    type NotificationProviderView,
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
  let rateLimit = $state("12");
  let providers = $state<NotificationProviderView[]>([]);
  let deliveries = $state<NotificationDelivery[]>([]);

  function errText(failure: unknown, fallback: string): string {
    return failure instanceof ApiError
      ? failure.message
      : failure instanceof Error
        ? failure.message
        : fallback;
  }

  async function load(): Promise<void> {
    loading = true;
    error = "";
    try {
      const [lineRes, provRes] = await Promise.all([
        notificationsApi.getLineSettings(conversation.id),
        notificationsApi.listProviders().catch(() => ({ providers: [], available_secret_envs: [] })),
      ]);
      const list = lineRes.providers ?? provRes.providers;
      providers = list;
      enabled = lineRes.enabled;
      defaultTopic = lineRes.default_topic ?? "";
      topic = lineRes.topic ?? "";
      rateLimit = lineRes.rate_limit_per_hour != null ? String(lineRes.rate_limit_per_hour) : "12";
      deliveries = lineRes.recent_deliveries;
      const firstEnabled = list.find((row) => row.enabled);
      providerId = lineRes.provider_id ?? firstEnabled?.id ?? list[0]?.id ?? "";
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
    saving = true;
    error = "";
    saved = "";
    const parsedRate = Number(rateLimit);
    try {
      const updated = await notificationsApi.updateLineSettings(conversation.id, {
        enabled,
        provider_id: providerId || null,
        topic: topic.trim() || null,
        rate_limit_per_hour: Number.isFinite(parsedRate) && parsedRate > 0 ? Math.floor(parsedRate) : null,
      });
      enabled = updated.enabled;
      providerId = updated.provider_id ?? providerId;
      topic = updated.topic ?? "";
      defaultTopic = updated.default_topic ?? defaultTopic;
      rateLimit = updated.rate_limit_per_hour != null ? String(updated.rate_limit_per_hour) : rateLimit;
      deliveries = updated.recent_deliveries;
      saved = "notification settings saved";
    } catch (failure: unknown) {
      error = errText(failure, "could not save notification settings");
    } finally {
      saving = false;
    }
  }

  function deliveryOk(row: NotificationDelivery): boolean {
    if (typeof row.ok === "boolean") return row.ok;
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
            <option value="">Select a provider</option>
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
          <label for="lineNotifRate" class="text-[11px] text-cream-faint">Rate limit / hour</label>
          <input
            id="lineNotifRate"
            type="number"
            min="1"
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
                <th class="py-1 pr-3 font-normal">Target</th>
                <th class="py-1 font-normal">Detail</th>
              </tr>
            </thead>
            <tbody>
              {#each deliveries as row, index (String(row.id ?? index))}
                <tr class="border-b border-line/60 text-cream-dim">
                  <td class="py-1.5 pr-3 font-mono whitespace-nowrap">
                    {formatCronTime(row.created_at ?? row.timestamp)}
                  </td>
                  <td class="py-1.5 pr-3 whitespace-nowrap {deliveryOk(row) ? 'text-green' : 'text-red'}">
                    {row.status ?? (deliveryOk(row) ? "sent" : "failed")}
                  </td>
                  <td class="py-1.5 pr-3 font-mono">{row.topic ?? row.target ?? "—"}</td>
                  <td class="py-1.5">{row.error ?? row.detail ?? row.event ?? "—"}</td>
                </tr>
              {/each}
            </tbody>
          </table>
        </div>
      {/if}
    </section>
  {/if}
</div>
