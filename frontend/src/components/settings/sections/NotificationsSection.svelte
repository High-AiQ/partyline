<script lang="ts">
  /** Settings section for push notification providers (MQTT and webhook) and server-only secrets. */
  import { onMount } from "svelte";
  import SettingsSection from "../SettingsSection.svelte";
  import SettingRow from "../SettingRow.svelte";
  import NotificationProviderForm from "./NotificationProviderForm.svelte";
  import {
    notificationsApi,
    type NotificationProviderPayload,
    type NotificationProviderView,
    type NotificationTestResult,
  } from "../../../lib/notifications-api";
  import { draftFromProvider } from "../../../lib/notification-form";
  import { ApiError } from "../../../lib/http";

  let providers = $state<NotificationProviderView[]>([]);
  let availableSecretEnvs = $state<string[]>([]);
  let loading = $state(true);
  let busy = $state(false);
  let error = $state("");
  let formError = $state("");
  /** "new", a provider id being edited, or null. */
  let editing = $state<string | null>(null);
  let confirmingDelete = $state<string | null>(null);
  let testingId = $state<string | null>(null);
  let testResults = $state<Record<string, { ok: boolean; text: string }>>({});

  function errorMessage(failure: unknown, fallback: string): string {
    if (failure instanceof ApiError) return failure.message;
    return failure instanceof Error ? failure.message : fallback;
  }

  async function load(): Promise<void> {
    loading = true;
    error = "";
    try {
      const response = await notificationsApi.listProviders();
      providers = response.providers;
      availableSecretEnvs = response.available_secret_envs;
    } catch (failure: unknown) {
      error = errorMessage(failure, "could not load notification providers");
    } finally {
      loading = false;
    }
  }

  onMount(() => {
    void load();
  });

  async function saveProvider(
    payload: NotificationProviderPayload,
    existingId: string | null,
  ): Promise<void> {
    busy = true;
    formError = "";
    error = "";
    try {
      if (existingId) {
        const updated = await notificationsApi.updateProvider(existingId, payload);
        providers = providers.map((row) => (row.id === updated.id ? updated : row));
      } else {
        const created = await notificationsApi.createProvider(payload);
        providers = [...providers, created];
      }
      editing = null;
    } catch (failure: unknown) {
      formError = errorMessage(failure, "could not save notification provider");
    } finally {
      busy = false;
    }
  }

  async function removeProvider(id: string): Promise<void> {
    busy = true;
    error = "";
    try {
      await notificationsApi.deleteProvider(id);
      providers = providers.filter((row) => row.id !== id);
      confirmingDelete = null;
      if (editing === id) editing = null;
    } catch (failure: unknown) {
      error = errorMessage(failure, "could not delete notification provider");
    } finally {
      busy = false;
    }
  }

  async function sendTest(provider: NotificationProviderView): Promise<void> {
    testingId = provider.id;
    try {
      const result: NotificationTestResult = await notificationsApi.testProvider(provider.id);
      const summary = result.target ? `${result.target} — ${result.detail}` : result.detail;
      testResults = { ...testResults, [provider.id]: { ok: result.ok, text: summary } };
    } catch (failure: unknown) {
      testResults = {
        ...testResults,
        [provider.id]: { ok: false, text: errorMessage(failure, "test notification failed") },
      };
    } finally {
      testingId = null;
    }
  }

  function secretEnvFor(provider: NotificationProviderView): string {
    const raw = provider.kind === "mqtt" ? provider.config.password_env : provider.config.secret_env;
    return typeof raw === "string" ? raw : "";
  }

  function targetLabel(provider: NotificationProviderView): string {
    if (provider.kind === "mqtt") {
      const host = typeof provider.config.host === "string" ? provider.config.host : "";
      const port =
        typeof provider.config.port === "number" || typeof provider.config.port === "string"
          ? String(provider.config.port)
          : "1883";
      return host ? `${host}:${port}` : "no host configured";
    }
    return typeof provider.config.url === "string" && provider.config.url
      ? provider.config.url
      : "no URL configured";
  }
</script>

<SettingsSection id="notifications">
  <SettingRow
    id="setting-notification-providers"
    label="Notification providers"
    description="Add MQTT brokers or webhooks to deliver push notifications when lines or cron jobs emit events."
    stacked
  >
    <p class="line-status" class:error={Boolean(error)} aria-live="polite">
      {error || (loading ? "loading…" : "")}
    </p>

    <div class="flex flex-col gap-2.5">
      {#if !loading && providers.length === 0 && editing !== "new"}
        <p class="text-[11.5px] text-cream-faint">No notification providers configured yet.</p>
      {/if}

      {#each providers as provider (provider.id)}
        {#if editing === provider.id}
          <NotificationProviderForm
            initial={draftFromProvider(provider)}
            editing={true}
            {availableSecretEnvs}
            {busy}
            error={formError}
            onsave={(payload: NotificationProviderPayload) => void saveProvider(payload, provider.id)}
            oncancel={() => {
              editing = null;
              formError = "";
            }}
          />
        {:else}
          {@const envName = secretEnvFor(provider)}
          {@const testFeedback = testResults[provider.id]}
          <article
            class="flex min-w-0 flex-col gap-2 rounded-md border bg-ink-2/70 px-4 py-3 {provider.enabled
              ? 'border-line'
              : 'border-line opacity-80'}"
            data-provider-card={provider.id}
          >
            <header class="flex flex-wrap items-center gap-2">
              <span class="led {provider.enabled ? 'running' : 'exited'}" aria-hidden="true"></span>
              <h4 class="text-[13px] font-normal text-cream">{provider.name}</h4>
              <span class="rounded border border-line px-1.5 text-[10px] uppercase text-cream-dim">
                {provider.kind === "mqtt" ? "MQTT" : "Webhook"}
              </span>
              <span
                class="rounded px-1.5 text-[10px] {provider.enabled
                  ? 'bg-green/15 text-green'
                  : 'bg-ink-3 text-cream-faint'}"
              >
                {provider.enabled ? "enabled" : "disabled"}
              </span>
              <span
                class="rounded px-1.5 text-[10px] {provider.secret_set
                  ? 'bg-green/15 text-green'
                  : 'bg-ink-3 text-cream-faint'}"
              >
                {provider.secret_set ? "secret set" : "secret unset"}
              </span>
            </header>

            <p class="font-mono text-[11px] break-all text-cream-dim">{targetLabel(provider)}</p>

            {#if envName}
              <p class="text-[11px] text-cream-faint">
                Secret env: <code class="text-cream-dim">{envName}</code>
              </p>
            {/if}

            {#if testFeedback}
              <p
                class="text-[11px] {testFeedback.ok ? 'text-green' : 'text-red'}"
                aria-live="polite"
                data-test-feedback={provider.id}
              >
                {testFeedback.ok ? "Test succeeded: " : "Test failed: "}{testFeedback.text}
              </p>
            {/if}

            <div class="line-actions !justify-start flex-wrap !gap-1.5">
              <button
                type="button"
                disabled={busy || testingId === provider.id}
                onclick={() => void sendTest(provider)}
              >
                {testingId === provider.id ? "Sending…" : "Send test"}
              </button>
              <button
                type="button"
                disabled={busy}
                onclick={() => {
                  formError = "";
                  confirmingDelete = null;
                  editing = provider.id;
                }}
              >
                Edit
              </button>
              {#if confirmingDelete === provider.id}
                <span class="text-[11px] text-cream-dim">Delete this provider?</span>
                <button
                  type="button"
                  class="danger"
                  disabled={busy}
                  onclick={() => void removeProvider(provider.id)}
                >
                  Confirm delete
                </button>
                <button type="button" disabled={busy} onclick={() => (confirmingDelete = null)}>
                  Cancel
                </button>
              {:else}
                <button type="button" disabled={busy} onclick={() => (confirmingDelete = provider.id)}>
                  Delete
                </button>
              {/if}
            </div>
          </article>
        {/if}
      {/each}

      {#if editing === "new"}
        <NotificationProviderForm
          {availableSecretEnvs}
          {busy}
          error={formError}
          onsave={(payload: NotificationProviderPayload) => void saveProvider(payload, null)}
          oncancel={() => {
            editing = null;
            formError = "";
          }}
        />
      {:else}
        <div>
          <button
            type="button"
            class="primary"
            disabled={loading || busy}
            onclick={() => {
              formError = "";
              editing = "new";
            }}
          >
            Add provider
          </button>
        </div>
      {/if}
    </div>
  </SettingRow>

  <SettingRow
    id="setting-notification-secrets"
    label="Notification secrets"
    description="Credentials stay in the server environment and never leave the backend."
    stacked
  >
    <p class="text-[11px] leading-[1.6] text-cream-dim">
      Reference server-only <code class="text-cream">PARTYLINE_SECRET_*</code> environment variables defined
      in the server's <code class="text-cream">.env</code> file (for example
      <code class="text-cream">PARTYLINE_SECRET_MQTT_PASSWORD</code> or
      <code class="text-cream">PARTYLINE_SECRET_WEBHOOK_TOKEN</code>). These variables are kept out of agent
      processes and this page only displays whether each secret is set or unset.
    </p>
  </SettingRow>
</SettingsSection>
