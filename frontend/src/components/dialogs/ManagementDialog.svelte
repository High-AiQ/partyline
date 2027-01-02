<script lang="ts">
  import Modal from "../Modal.svelte";
  import CaptainStyleSection from "./CaptainStyleSection.svelte";
  import BridgeSection from "./BridgeSection.svelte";
  import CronJobsTab from "./CronJobsTab.svelte";
  import LineNotificationsTab from "./LineNotificationsTab.svelte";
  import { ApiError, api } from "../../lib/api";
  import { hierarchyApi } from "../../lib/hierarchy-api";
  import type { Conversation } from "../../lib/contracts";
  import { room } from "../../state/room.svelte";
  import { isEmitter } from "../../lib/preset-traits";
  import { isLive } from "../../lib/attachments";
  import type { CaptainStyle } from "../../lib/orchestrator-api";

  type ManagementTab = "general" | "cron" | "notifications" | "bridge";

  const TABS: readonly { id: ManagementTab; label: string }[] = [
    { id: "general", label: "General" },
    { id: "cron", label: "Cron Jobs" },
    { id: "notifications", label: "Notifications" },
    { id: "bridge", label: "Bridge" },
  ];

  interface Props {
    conversation: Conversation;
    close: () => void;
    initialTab?: ManagementTab;
  }
  let { conversation, close, initialTab = "general" }: Props = $props();
  let activeTab = $derived<ManagementTab>(initialTab);

  let managed = $state<Conversation | null>(null);
  let parentId = $state("");
  let captainId = $state("");
  let appointedId = $state("");
  let review = $state("captain");
  let draftStyle = $state<CaptainStyle | null>(null);
  let appointing = $state(false);
  let loading = $state(true);
  let saving = $state(false);
  let ready = $state(false);
  let error = $state("");
  let saved = $state("");

  const parentName = $derived(
    room.conversations.find((line) => line.id === parentId)?.name ?? "the parent line",
  );

  function storedStyle(line: Conversation): CaptainStyle {
    return {
      captain_mode: "orchestrator",
      default_review_policy: review,
      captain_can_implement: line.captain_can_implement ?? false,
      default_verification_scope: line.default_verification_scope ?? "full_integration",
      min_verification_scope: line.min_verification_scope ?? "affected_checks",
      min_review_policy: line.min_review_policy ?? "none",
      require_new_tests: line.require_new_tests ?? false,
    };
  }

  $effect(() => {
    let cancelled = false;
    loading = true;
    void api
      .conversation(conversation.id)
      .then((detail) => {
        if (cancelled) return;
        managed = detail.conversation;
        parentId = detail.conversation.parent_id ?? "";
        review = detail.conversation.default_review_policy ?? "captain";
        return hierarchyApi.lead(conversation.id);
      })
      .then((lead) => {
        if (cancelled) return;
        captainId = lead?.attachment_id ?? "";
        appointedId = captainId;
        ready = true;
      })
      .catch((failure: unknown) => {
        if (!cancelled) error = failure instanceof ApiError ? failure.message : "could not load management";
      })
      .finally(() => {
        if (!cancelled) loading = false;
      });
    return () => {
      cancelled = true;
    };
  });

  function tabKeydown(event: KeyboardEvent, index: number): void {
    let next = -1;
    if (event.key === "ArrowRight") next = (index + 1) % TABS.length;
    else if (event.key === "ArrowLeft") next = (index - 1 + TABS.length) % TABS.length;
    else if (event.key === "Home") next = 0;
    else if (event.key === "End") next = TABS.length - 1;
    if (next < 0) return;
    event.preventDefault();
    const target = TABS[next];
    if (!target) return;
    activeTab = target.id;
    document.getElementById(`mgmt-tab-${target.id}`)?.focus();
  }

  async function appointCaptain(): Promise<void> {
    appointing = true;
    error = "";
    saved = "";
    try {
      const style = managed && !managed.parent_id ? (draftStyle ?? storedStyle(managed)) : undefined;
      const lead = await hierarchyApi.appoint(conversation.id, captainId || null, style);
      captainId = lead.attachment_id ?? "";
      appointedId = captainId;
      room.setCaptain(conversation.id, lead.attachment_id);
      if (managed && style) managed = { ...managed, ...style };
      saved = captainId ? "captain appointed · it has been rung with the captain pack" : "captain cleared";
    } catch (failure: unknown) {
      error = failure instanceof ApiError ? failure.message : "could not appoint the captain";
    } finally {
      appointing = false;
    }
  }

  async function updateStyle(updated: Conversation): Promise<void> {
    managed = updated;
    review = updated.default_review_policy ?? "captain";
    draftStyle = storedStyle(updated);
    if (room.conversation?.id === updated.id) room.conversation = updated;
    await room.loadConversations();
  }

  async function saveParent(value: string | null): Promise<void> {
    saving = true;
    error = "";
    saved = "";
    try {
      const updated = await hierarchyApi.setParent(conversation.id, value);
      if (room.conversation?.id === updated.id) room.conversation = updated;
      await room.loadConversations();
      saved = value ? "parent line set" : "parent line cleared";
    } catch (failure: unknown) {
      error = failure instanceof ApiError ? failure.message : "could not save management";
    } finally {
      saving = false;
    }
  }
</script>

<Modal title="management · {conversation.name}" wide {close}>
  <div
    role="tablist"
    aria-label="Line management sections"
    class="flex flex-wrap gap-1 border-b border-line pb-2"
  >
    {#each TABS as tab, index (tab.id)}
      {@const selected = activeTab === tab.id}
      <button
        id="mgmt-tab-{tab.id}"
        type="button"
        role="tab"
        aria-selected={selected}
        aria-controls="mgmt-panel-{tab.id}"
        tabindex={selected ? 0 : -1}
        class="rounded border px-3 py-1.5 text-[12px] transition-colors {selected
          ? 'border-copper bg-copper/15 text-copper-hot'
          : 'border-transparent bg-transparent text-cream-dim hover:bg-ink-3 hover:text-cream'}"
        onclick={() => {
          activeTab = tab.id;
        }}
        onkeydown={(event) => {
          tabKeydown(event, index);
        }}
      >
        {tab.label}
      </button>
    {/each}
  </div>

  {#if activeTab === "general"}
    <div
      id="mgmt-panel-general"
      role="tabpanel"
      aria-labelledby="mgmt-tab-general"
      class="flex flex-col gap-2"
    >
      <p class="dialog-note">Appoint this line's captain and link it to a parent project.</p>
      <div class="line-status" class:error={Boolean(error)} aria-live="polite">{error || saved}</div>
      {#if loading}
        <p class="py-5 text-cream-faint">loading management…</p>
      {:else if ready}
        {#if managed && !managed.parent_id}
          <CaptainStyleSection
            conversation={managed}
            bind:review
            showSave={true}
            onupdate={updateStyle}
            onpolicychange={(style: CaptainStyle) => {
              draftStyle = style;
            }}
          />
        {/if}
        {#if managed?.task_status}
          <p class="dialog-note">Task staffing and review are managed by its orchestrator.</p>
        {:else}
          <div class="line-form">
            <label for="captain">captain</label>
            <select id="captain" bind:value={captainId} disabled={appointing}>
              <option value="">none · no captain on this line</option>
              {#each room.attachments.filter((process) => isLive(process) && (!isEmitter(process) || process.id === appointedId)) as process (process.id)}
                <option value={process.id}>{process.name} · {process.adapter}</option>
              {/each}
            </select>
            <div class="line-actions">
              <button
                id="appointCaptain"
                class="primary"
                type="button"
                disabled={appointing}
                onclick={appointCaptain}>appoint captain</button
              >
            </div>
            {#if parentId}
              <p class="dialog-note">parent line</p>
              <p class="dialog-note">linked to {parentName} · unlink to make it independent</p>
              <div class="line-actions">
                <button type="button" onclick={close}>close</button>
                <button type="button" disabled={saving} onclick={() => saveParent(null)}>unlink parent</button
                >
              </div>
            {:else}
              <label for="parentLine">parent line</label>
              <select id="parentLine" bind:value={parentId} disabled={saving}>
                <option value="">none · independent line</option>
                {#each room.conversations.filter((line) => line.id !== conversation.id) as line (line.id)}
                  <option value={line.id}>{line.name}</option>
                {/each}
              </select>
              <div class="line-actions">
                <button type="button" onclick={close}>close</button>
                <button
                  class="primary"
                  type="button"
                  disabled={saving}
                  onclick={() => saveParent(parentId || null)}>save parent</button
                >
              </div>
            {/if}
          </div>
        {/if}
      {:else}
        <button type="button" onclick={close}>close</button>
      {/if}
    </div>
  {:else if activeTab === "cron"}
    <div id="mgmt-panel-cron" role="tabpanel" aria-labelledby="mgmt-tab-cron">
      <CronJobsTab conversation={managed ?? conversation} {close} />
    </div>
  {:else if activeTab === "notifications"}
    <div id="mgmt-panel-notifications" role="tabpanel" aria-labelledby="mgmt-tab-notifications">
      <LineNotificationsTab conversation={managed ?? conversation} {close} />
    </div>
  {:else if activeTab === "bridge"}
    <div id="mgmt-panel-bridge" role="tabpanel" aria-labelledby="mgmt-tab-bridge">
      <BridgeSection conversation={managed ?? conversation} />
    </div>
  {/if}
</Modal>
