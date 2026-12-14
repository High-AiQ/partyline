<script lang="ts">
  import { onMount, untrack } from "svelte";
  import { api, ApiError } from "../../lib/api";
  import { orchestratorApi } from "../../lib/orchestrator-api";
  import type { CaptainStyle } from "../../lib/orchestrator-api";
  import type { Conversation } from "../../lib/contracts";
  import {
    ReviewFloorSchema,
    reviewFloorForPolicy,
    type ReviewFloor,
  } from "../../lib/conversation-contracts";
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
  const reviewFloorTitle: Record<ReviewFloor, string> = {
    none: "No review required",
    captain: "Review required (captain or separate reviewer)",
    preset: "Separate reviewer required",
  };
  let { conversation, review = $bindable("captain"), showSave, onupdate, onpolicychange }: Props = $props();
  const initial = untrack(() => conversation);
  let presets = $state.raw<Preset[] | null>(null);
  let canImplement = $state(initial.captain_can_implement ?? false);
  let defaultScope = $state<Scope>(initial.default_verification_scope ?? "full_integration");
  let minScope = $state<Scope>(initial.min_verification_scope ?? "affected_checks");
  let minReview = $state(initial.min_review_policy ?? "none");
  let requireNewTests = $state(initial.require_new_tests ?? false);
  let saving = $state(false);
  let error = $state("");
  let saved = $state(false);
  const reviewers = $derived(
    (presets ?? []).filter((preset) => preset.can_manage && reviewFloorForPolicy(preset.name) === "preset"),
  );
  const savedReview = $derived(conversation.default_review_policy ?? "captain");
  const reviewBelowFloor = $derived(
    ReviewFloorSchema.options.indexOf(reviewFloorForPolicy(review)) <
      ReviewFloorSchema.options.indexOf(minReview),
  );
  const draft: CaptainStyle = $derived({
    captain_mode: "orchestrator",
    default_review_policy: review,
    captain_can_implement: canImplement,
    default_verification_scope: defaultScope,
    min_verification_scope: minScope,
    min_review_policy: minReview,
    require_new_tests: requireNewTests,
  });
  onMount(() => {
    void api
      .presets()
      .then((rows) => {
        presets = rows;
      })
      .catch(() => {
        presets = [];
        error = "could not load reviewer presets";
      });
  });
  function reviewFloorChanged(value: ReviewFloor): void {
    minReview = value;
    if (reviewBelowFloor) {
      review = value === "captain" ? "captain" : (reviewers[0]?.name ?? review);
    }
  }
  function scopeFloorChanged(value: Scope): void {
    minScope = value;
    if (scopes.indexOf(defaultScope) < scopes.indexOf(value)) defaultScope = value;
  }
  function publishDraft(): void {
    onpolicychange?.(draft);
  }
  async function save(): Promise<void> {
    saving = true;
    error = "";
    saved = false;
    try {
      const updated = await orchestratorApi.setStyle(conversation.id, draft);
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
    <option value="false">Coordination only</option>
    <option value="true">Can edit &amp; delegate</option>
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
    <option value="none" disabled={minReview !== "none"}>none</option>
    <option value="captain" disabled={minReview === "preset"}>captain</option>
    {#if reviewFloorForPolicy(savedReview) === "preset" && !reviewers.some((preset) => preset.name === savedReview)}
      <option value={savedReview}>{savedReview} · saved preset</option>
    {/if}
    {#each reviewers as preset (preset.id)}
      <option value={preset.name}>{preset.title} · reviewer preset</option>
    {/each}
  </select>
  <label for="minimumReviewPolicy">Minimum review floor</label>
  <select
    id="minimumReviewPolicy"
    value={minReview}
    aria-describedby={minReview === "preset" && reviewBelowFloor
      ? "minimumReviewPolicyHelp reviewerPresetHint"
      : "minimumReviewPolicyHelp"}
    onchange={(event) => {
      reviewFloorChanged(ReviewFloorSchema.parse(event.currentTarget.value));
      publishDraft();
    }}
    disabled={saving || presets === null}
  >
    {#each ReviewFloorSchema.options as floor (floor)}
      <option value={floor}>{reviewFloorTitle[floor]}</option>
    {/each}
  </select>
  <p id="minimumReviewPolicyHelp" class="-mt-1 text-[10.5px] text-cream-faint">
    Sets the least review a full task may use.
  </p>
  {#if minReview === "preset" && reviewBelowFloor}
    <p id="reviewerPresetHint" class="-mt-1 text-[10.5px] text-cream-faint" aria-live="polite">
      {reviewers.length
        ? "Choose a reviewer preset as the default."
        : "Add a preset that can manage a line to use this floor."}
    </p>
  {/if}
  <label for="defaultVerification">Default verification scope</label>
  <select
    id="defaultVerification"
    aria-describedby="defaultVerificationHelp"
    value={defaultScope}
    onchange={(event) => {
      defaultScope = event.currentTarget.value as Scope;
      publishDraft();
    }}
    disabled={saving}
  >
    {#each scopes as scope (scope)}<option value={scope}>{scopeTitle[scope]}</option>{/each}
  </select>
  <p id="defaultVerificationHelp" class="-mt-1 text-[10.5px] text-cream-faint">
    Sets which checks are expected by default.
  </p>
  <label for="minimumVerification">Minimum verification floor</label>
  <select
    id="minimumVerification"
    aria-describedby="minimumVerificationHelp"
    bind:value={minScope}
    onchange={(event) => {
      scopeFloorChanged(event.currentTarget.value as Scope);
      publishDraft();
    }}
    disabled={saving}
  >
    {#each scopes as scope (scope)}<option value={scope}>{scopeTitle[scope]}</option>{/each}
  </select>
  <p id="minimumVerificationHelp" class="-mt-1 text-[10.5px] text-cream-faint">
    Sets the least verification a full task may use.
  </p>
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
    <div class={["line-status", { error: Boolean(error) }]} aria-live="polite">
      {error || (saved ? "captain policy saved" : "")}
    </div>
    <div class="line-actions">
      <button class="primary" type="button" disabled={saving || reviewBelowFloor} onclick={save}>
        {saving ? "saving…" : "save captain policy"}
      </button>
    </div>
  {/if}
</section>
