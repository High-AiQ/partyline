<script lang="ts">
  /** Add/edit form for MQTT and webhook push notification providers. */
  import { untrack } from "svelte";
  import type { NotificationProviderKind, NotificationProviderPayload } from "../../../lib/notifications-api";
  import {
    draftToProviderPayload,
    emptyProviderDraft,
    validateProviderDraft,
    type NotificationProviderDraft,
  } from "../../../lib/notification-form";

  interface Props {
    initial?: NotificationProviderDraft;
    editing?: boolean;
    availableSecretEnvs: string[];
    busy?: boolean;
    error?: string;
    onsave: (payload: NotificationProviderPayload) => void;
    oncancel: () => void;
  }

  let {
    initial,
    editing = false,
    availableSecretEnvs,
    busy = false,
    error = "",
    onsave,
    oncancel,
  }: Props = $props();

  const draft = $state<NotificationProviderDraft>(
    untrack(() => (initial ? { ...initial } : emptyProviderDraft())),
  );
  let localError = $state("");

  const secretListId = "notification-secret-envs";
  const displayError = $derived(localError || error);

  function setKind(nextKind: NotificationProviderKind): void {
    draft.kind = nextKind;
    localError = "";
  }

  function submit(event: SubmitEvent): void {
    event.preventDefault();
    const issue = validateProviderDraft(draft);
    if (issue) {
      localError = issue;
      return;
    }
    localError = "";
    onsave(draftToProviderPayload(draft));
  }
</script>

<form
  class="flex flex-col gap-3 rounded-md border border-copper/50 bg-ink-3/70 p-4"
  aria-label={editing ? "Edit notification provider" : "Add notification provider"}
  onsubmit={submit}
>
  <datalist id={secretListId}>
    {#each availableSecretEnvs as envName (envName)}
      <option value={envName}></option>
    {/each}
  </datalist>

  <div class="grid grid-cols-1 gap-3 min-[640px]:grid-cols-2">
    <div class="flex flex-col gap-1">
      <label for="notifProvName" class="text-[11px] text-cream-faint">Name</label>
      <input
        id="notifProvName"
        type="text"
        bind:value={draft.name}
        placeholder="Home broker"
        disabled={busy}
        class="rounded border border-line bg-ink-2 px-2.5 py-1.5 text-[12.5px] text-cream"
      />
    </div>
    <div class="flex flex-col gap-1">
      <label for="notifProvKind" class="text-[11px] text-cream-faint">Kind</label>
      <select
        id="notifProvKind"
        value={draft.kind}
        disabled={busy}
        onchange={(event) => {
          setKind(event.currentTarget.value === "webhook" ? "webhook" : "mqtt");
        }}
        class="rounded border border-line bg-ink-2 px-2.5 py-1.5 text-[12.5px] text-cream"
      >
        <option value="mqtt">MQTT</option>
        <option value="webhook">Webhook</option>
      </select>
    </div>
  </div>

  {#if draft.kind === "mqtt"}
    <div class="grid grid-cols-1 gap-3 min-[640px]:grid-cols-[minmax(0,1fr)_120px]">
      <div class="flex flex-col gap-1">
        <label for="notifMqttHost" class="text-[11px] text-cream-faint">Broker host</label>
        <input
          id="notifMqttHost"
          type="text"
          bind:value={draft.host}
          placeholder="broker.example.net"
          disabled={busy}
          class="rounded border border-line bg-ink-2 px-2.5 py-1.5 text-[12.5px] text-cream"
        />
      </div>
      <div class="flex flex-col gap-1">
        <label for="notifMqttPort" class="text-[11px] text-cream-faint">Port</label>
        <input
          id="notifMqttPort"
          type="number"
          min="1"
          max="65535"
          bind:value={draft.port}
          disabled={busy}
          class="rounded border border-line bg-ink-2 px-2.5 py-1.5 text-[12.5px] text-cream"
        />
      </div>
    </div>

    <div class="grid grid-cols-1 gap-3 min-[640px]:grid-cols-2">
      <div class="flex flex-col gap-1">
        <label for="notifMqttUser" class="text-[11px] text-cream-faint">Username</label>
        <input
          id="notifMqttUser"
          type="text"
          bind:value={draft.username}
          placeholder="optional"
          disabled={busy}
          class="rounded border border-line bg-ink-2 px-2.5 py-1.5 text-[12.5px] text-cream"
        />
      </div>
      <div class="flex flex-col gap-1">
        <label for="notifMqttPassEnv" class="text-[11px] text-cream-faint">Password env var</label>
        <input
          id="notifMqttPassEnv"
          type="text"
          list={secretListId}
          bind:value={draft.password_env}
          placeholder="PARTYLINE_SECRET_MQTT_PASSWORD"
          disabled={busy}
          class="rounded border border-line bg-ink-2 px-2.5 py-1.5 font-mono text-[12px] text-cream"
        />
      </div>
    </div>

    <div class="grid grid-cols-1 gap-3 min-[640px]:grid-cols-[minmax(0,1fr)_100px_110px]">
      <div class="flex flex-col gap-1">
        <label for="notifMqttPrefix" class="text-[11px] text-cream-faint">Topic prefix</label>
        <input
          id="notifMqttPrefix"
          type="text"
          bind:value={draft.topic_prefix}
          placeholder="partyline"
          disabled={busy}
          class="rounded border border-line bg-ink-2 px-2.5 py-1.5 font-mono text-[12px] text-cream"
        />
      </div>
      <div class="flex flex-col gap-1">
        <label for="notifMqttQos" class="text-[11px] text-cream-faint">QoS</label>
        <select
          id="notifMqttQos"
          bind:value={draft.qos}
          disabled={busy}
          class="rounded border border-line bg-ink-2 px-2.5 py-1.5 text-[12.5px] text-cream"
        >
          <option value="0">0</option>
          <option value="1">1</option>
        </select>
      </div>
      <div class="flex flex-col gap-1">
        <label for="notifMqttTimeout" class="text-[11px] text-cream-faint">Timeout (s)</label>
        <input
          id="notifMqttTimeout"
          type="number"
          min="1"
          step="any"
          bind:value={draft.timeout_s}
          disabled={busy}
          class="rounded border border-line bg-ink-2 px-2.5 py-1.5 text-[12.5px] text-cream"
        />
      </div>
    </div>

    <div class="flex flex-wrap items-center gap-4 text-[12px] text-cream-dim">
      <label class="flex items-center gap-2">
        <input type="checkbox" bind:checked={draft.retain} disabled={busy} />
        Retain messages
      </label>
      <label class="flex items-center gap-2">
        <input type="checkbox" bind:checked={draft.tls} disabled={busy} />
        Use TLS
      </label>
    </div>
  {:else}
    <div class="flex flex-col gap-1">
      <label for="notifWebhookUrl" class="text-[11px] text-cream-faint">Webhook URL</label>
      <input
        id="notifWebhookUrl"
        type="url"
        bind:value={draft.url}
        placeholder="https://notify.example.net/hook"
        disabled={busy}
        class="rounded border border-line bg-ink-2 px-2.5 py-1.5 font-mono text-[12px] text-cream"
      />
    </div>

    <div class="grid grid-cols-1 gap-3 min-[640px]:grid-cols-2">
      <div class="flex flex-col gap-1">
        <label for="notifWebhookSecretEnv" class="text-[11px] text-cream-faint">Secret env var</label>
        <input
          id="notifWebhookSecretEnv"
          type="text"
          list={secretListId}
          bind:value={draft.secret_env}
          placeholder="PARTYLINE_SECRET_WEBHOOK_TOKEN"
          disabled={busy}
          class="rounded border border-line bg-ink-2 px-2.5 py-1.5 font-mono text-[12px] text-cream"
        />
      </div>
      <div class="flex flex-col gap-1">
        <label for="notifWebhookTimeout" class="text-[11px] text-cream-faint">Timeout (s)</label>
        <input
          id="notifWebhookTimeout"
          type="number"
          min="1"
          step="any"
          bind:value={draft.timeout_s}
          disabled={busy}
          class="rounded border border-line bg-ink-2 px-2.5 py-1.5 text-[12.5px] text-cream"
        />
      </div>
    </div>

    <div class="grid grid-cols-1 gap-3 min-[640px]:grid-cols-2">
      <div class="flex flex-col gap-1">
        <label for="notifWebhookAuthHeader" class="text-[11px] text-cream-faint">Auth header</label>
        <input
          id="notifWebhookAuthHeader"
          type="text"
          bind:value={draft.auth_header}
          placeholder="Authorization"
          disabled={busy}
          class="rounded border border-line bg-ink-2 px-2.5 py-1.5 font-mono text-[12px] text-cream"
        />
      </div>
      <div class="flex flex-col gap-1">
        <label for="notifWebhookAuthPrefix" class="text-[11px] text-cream-faint">Auth prefix</label>
        <input
          id="notifWebhookAuthPrefix"
          type="text"
          bind:value={draft.auth_prefix}
          placeholder="Bearer "
          disabled={busy}
          class="rounded border border-line bg-ink-2 px-2.5 py-1.5 font-mono text-[12px] text-cream"
        />
      </div>
    </div>

    <div class="flex flex-col gap-1">
      <label for="notifWebhookHeaders" class="text-[11px] text-cream-faint">
        Extra headers (one Key: Value per line)
      </label>
      <textarea
        id="notifWebhookHeaders"
        rows={3}
        bind:value={draft.headersText}
        placeholder="X-Channel: alerts"
        disabled={busy}
        class="rounded border border-line bg-ink-2 p-2 font-mono text-[12px] text-cream"></textarea>
    </div>
  {/if}

  <label class="flex w-fit items-center gap-2 text-[12px] text-cream-dim">
    <input type="checkbox" bind:checked={draft.enabled} disabled={busy} />
    Enabled
  </label>

  {#if displayError}
    <p class="line-status error" aria-live="polite">{displayError}</p>
  {/if}

  <div class="line-actions !justify-start">
    <button type="submit" class="primary" disabled={busy}>
      {busy ? "saving…" : editing ? "save provider" : "create provider"}
    </button>
    <button type="button" disabled={busy} onclick={oncancel}>cancel</button>
  </div>
</form>
