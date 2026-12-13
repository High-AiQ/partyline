<script lang="ts">
  import { onMount, untrack } from "svelte";
  import { api, ApiError } from "../../lib/api";
  import { orchestratorApi } from "../../lib/orchestrator-api";
  import type { CaptainStyle } from "../../lib/orchestrator-api";
  import type { Conversation } from "../../lib/contracts";
  import type { Preset } from "../../lib/preset-contracts";

  interface Props {
    conversation: Conversation;
    review?: string;
    showSave: boolean;
    onupdate: (updated: Conversation) => Promise<void>;
    onpolicychange?: (style: CaptainStyle) => void;
  }
  const scopes = ["visual_manual", "affected_checks", "full_integration"] as const;
  type Scope = (typeof scopes)[number];
  const scopeTitle: Record<Scope, string> = {
    visual_manual: "Visual / manual evidence",
    affected_checks: "Affected checks",
    full_integration: "Full integration suite",
  };
  let { conversation, review = $bindable("captain"), showSave, onupdate, onpolicychange }: Props = $props();
  const initial = untrack(() => conversation);
  let presets = $state<Preset[]>([]);
  let canImplement = $state(initial.captain_can_implement ?? false);
  let defaultScope = $state<Scope>(initial.default_verification_scope ?? "full_integration");
  let minScope = $state<Scope>(initial.min_verification_scope ?? "affected_checks");
  let minReview = $state(initial.min_review_policy ?? "none");
  let requireNewTests = $state(initial.require_new_tests ?? false);
  let saving = $state(false);
  let error = $state("");
  let saved = $state(false);
  onMount(() => {
    void api
      .presets()
      .then((rows) => {
        presets = rows;
      })
      .catch(() => {
        error = "could not load reviewer presets";
      });
  });
  function reviewFloorChanged(value: string): void {
    minReview = value;
    if (value !== "none" && review === "none") review = value;
  }
  function scopeFloorChanged(value: Scope): void {
    minScope = value;
    if (scopes.indexOf(defaultScope) < scopes.indexOf(value)) defaultScope = value;
  }
  function publishDraft(): void {
    onpolicychange?.({
      captain_mode: "orchestrator",
      default_review_policy: review,
      captain_can_implement: canImplement,
      default_verification_scope: defaultScope,
      min_verification_scope: minScope,
      min_review_policy: minReview,
      require_new_tests: requireNewTests,
    });
  }
  async function save(): Promise<void> {
    saving = true;
    error = "";
    saved = false;
    try {
      const updated = await orchestratorApi.setStyle(conversation.id, {
        captain_mode: "orchestrator",
        default_review_policy: review,
        captain_can_implement: canImplement,
        default_verification_scope: defaultScope,
        min_verification_scope: minScope,
        min_review_policy: minReview,
        require_new_tests: requireNewTests,
      });
      await onupdate(updated);
      saved = true;
    } catch (failure: unknown) {
      error = failure instanceof ApiError ? failure.message : "could not save captain policy";
    } finally {
      saving = false;
    }
  }
</script>

<section class="mb-4 border-b border-line pb-4 line-form" aria-label="Captain policy">
  <p class="dialog-note">Set how the captain works and the minimum evidence each task must provide.</p>
  <label for="captainMode">Captain mode</label>
  <select
    id="captainMode"
    value={String(canImplement)}
    onchange={(event) => {
      canImplement = event.currentTarget.value === "true";
      publishDraft();
    }}
    disabled={saving}
  >
    <option value={false}>Coordination only</option>
    <option value={true}>Can edit &amp; delegate</option>
  </select>
  <label for="defaultReviewPolicy">Default review policy</label>
  <select
    id="defaultReviewPolicy"
    value={review}
    onchange={(event) => {
      review = event.currentTarget.value;
      publishDraft();
    }}
    disabled={saving}
  >
    <option value="none">none</option><option value="captain">captain</option>
    {#if !["none", "captain"].includes(review) && !presets.some((preset) => preset.name === review)}
      <option value={review}>{review} · reviewer preset</option>
    {/if}
    {#each presets.filter((preset) => !["none", "captain"].includes(preset.name)) as preset (preset.id)}
      <option value={preset.name}>{preset.title} · reviewer preset</option>
    {/each}
  </select>
  <label for="minimumReviewPolicy">Minimum review floor</label>
  <select
    id="minimumReviewPolicy"
    bind:value={minReview}
    onchange={(event) => {
      reviewFloorChanged(event.currentTarget.value);
      publishDraft();
    }}
    disabled={saving}
  >
    <option value="none">none</option><option value="captain">captain review</option>
    {#each presets.filter((preset) => !["none", "captain"].includes(preset.name)) as preset (preset.id)}
      <option value={preset.name}>{preset.title} · reviewer preset</option>
    {/each}
  </select>
  <label for="defaultVerification">Default verification scope</label>
  <select
    id="defaultVerification"
    value={defaultScope}
    onchange={(event) => {
      defaultScope = event.currentTarget.value as Scope;
      publishDraft();
    }}
    disabled={saving}
  >
    {#each scopes as scope (scope)}<option value={scope}>{scopeTitle[scope]}</option>{/each}
  </select>
  <label for="minimumVerification">Minimum verification floor</label>
  <select
    id="minimumVerification"
    bind:value={minScope}
    onchange={(event) => {
      scopeFloorChanged(event.currentTarget.value as Scope);
      publishDraft();
    }}
    disabled={saving}
  >
    {#each scopes as scope (scope)}<option value={scope}>{scopeTitle[scope]}</option>{/each}
  </select>
  <label class="!flex !w-fit items-center gap-2" for="requireNewTests">
    <input
      id="requireNewTests"
      class="!w-auto"
      type="checkbox"
      checked={requireNewTests}
      onchange={(event) => {
        requireNewTests = event.currentTarget.checked;
        publishDraft();
      }}
      disabled={saving}
    />
    Require new tests by default
  </label>
  {#if showSave}
    <div class="line-status" class:error={Boolean(error)} aria-live="polite">
      {error || (saved ? "captain policy saved" : "")}
    </div>
    <div class="line-actions">
      <button class="primary" type="button" disabled={saving} onclick={save}>
        {saving ? "saving…" : "save captain policy"}
      </button>
    </div>
  {/if}
</section>
