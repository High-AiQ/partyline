<script lang="ts">
  /**
   * The shell: three columns, the auth gate until the server validates a user,
   * and the dialog stack over everything.
   */
  import Gate from "./components/Gate.svelte";
  import WireBanner from "./components/WireBanner.svelte";
  import ApprovalsBanner from "./components/ApprovalsBanner.svelte";
  import DesktopDriveApprovalBanner from "./components/chat/DesktopDriveApprovalBanner.svelte";
  import InstanceBanner from "./components/InstanceBanner.svelte";
  import Rail from "./components/rail/Rail.svelte";
  import TopBar from "./components/chat/TopBar.svelte";
  import Feed from "./components/chat/Feed.svelte";
  import Composer from "./components/chat/Composer.svelte";
  import Board from "./components/board/Board.svelte";
  import ReattachOfferDialog from "./components/dialogs/ReattachOfferDialog.svelte";
  import SettingsRoute from "./components/settings/SettingsRoute.svelte";
  import { isSettingsRoute } from "./lib/settings-route";
  import { room } from "./state/room.svelte.js";
  import { session } from "./state/session.svelte.js";
  import { wire } from "./state/wire.svelte.js";
  import { useAccountWire } from "./state/account-wire.svelte.js";
  import { dialogs } from "./state/dialogs.svelte.js";
  import { draft } from "./state/draft.svelte.js";
  import { layout } from "./state/layout.svelte.js";
  import { theme } from "./state/theme.svelte.js";
  import { desktopDrive } from "./state/desktop-drive.svelte.js";

  $effect(() => layout.watch());
  $effect(() => theme.watch());
  /**
   * Arriving on a narrow screen with no line open: show the lines.
   *
   * The drawers hide the rails behind a handle, which is right once you are
   * reading a conversation and wrong before you have picked one — the first
   * thing a phone showed was an empty feed saying "pick a conversation" with
   * the list of conversations off screen.
   *
   * Only on the transition into narrow, never repeatedly: an effect that
   * reopened the drawer whenever no line was selected would reopen it the
   * instant you closed it, which is a fight rather than a hint.
   */
  let wasNarrow = false;
  $effect(() => {
    const narrow = layout.narrow;
    if (narrow && !wasNarrow && !room.conversation) layout.open("rail");
    wasNarrow = narrow;
  });

  /**
   * Choosing a line means you are done with the list.
   *
   * Watching the conversation rather than taking a callback from the rail:
   * a line can also be chosen by a deep link, by Back, or by the line you were
   * on being deleted underneath you, and all of those should leave the drawer
   * in the same state as a tap would.
   */
  let shownConversationId: string | null = null;
  $effect(() => {
    const id = room.conversation?.id ?? null;
    if (id !== null && id !== shownConversationId && layout.narrow) layout.close();
    shownConversationId = id;
  });

  void session.loadVersion();
  void session.loadCurrentUser();

  /** Signing in is the point at which the app may start talking to the server. */
  function connect(): void {
    void session.loadAdapters();
    void session.loadPresets();
    if (room.conversation) void room.open(room.conversation, { fromRoute: true });
    else void room.loadConversations();
  }

  /** Auth can change in this tab or arrive through localStorage from another
   *  (including signed-in → signed-in switches). Tear down the old login before
   *  initializing the next one. */
  let activeAuthKey: string | null = null;
  $effect(() => {
    const authKey = session.authKey;
    if (authKey === activeAuthKey) return;
    if (activeAuthKey !== null) {
      room.leave();
      desktopDrive.reset();
      dialogs.closeAll();
      layout.close();
    }
    activeAuthKey = authKey;
    if (authKey !== null) connect();
  });

  useAccountWire();
  function mention(name: string): void {
    draft.mention(name);
    // The handle has gone into the composer, which is behind this drawer.
    layout.close();
  }

  function routeChange(): void {
    // A settings tab is not a line: the line underneath stays where it was.
    if (!isSettingsRoute(location.hash)) room.onRouteChange();
  }
</script>

<svelte:window
  on:hashchange={routeChange}
  on:focus={() => {
    if (session.signedIn) wire.verifyOnWake();
  }}
  on:keydown={(event) => {
    if (event.key !== "Escape") return;
    // Escape belongs to whatever is on top, and the reattach offer is not on
    // the dialog stack — the server owns its lifetime — so it has to be named
    // here explicitly or Escape would reach past it to the drawer underneath.
    if (dialogs.stack.length) dialogs.closeTop();
    else if (room.reattachOffer) room.chooseReattach("cancel");
    else if (layout.drawerOpen) layout.close();
  }}
/>

<svelte:document
  on:visibilitychange={() => {
    if (document.visibilityState === "hidden") wire.noteHidden();
    else if (session.signedIn) wire.verifyOnWake();
  }}
/>

{#if !session.signedIn}
  <Gate />
{:else}
  <SettingsRoute />
{/if}

{#if session.signedIn}
  <div
    id="app"
    class="drawer-{layout.drawer ??
      'none'} grid h-full grid-cols-[250px_1fr_288px] grid-rows-[minmax(0,100%)]"
    class:rail-collapsed={layout.railCollapsed}
    class:board-collapsed={layout.boardCollapsed}
  >
    <Rail />
    <main
      id="main"
      class="flex min-w-0 flex-col overflow-hidden bg-[radial-gradient(1200px_500px_at_50%_-200px,var(--color-ink-3)_0%,var(--color-ink)_60%)]"
    >
      {#if session.instanceName}
        <InstanceBanner name={session.instanceName} />
      {/if}
      <TopBar />
      <Feed />
      <DesktopDriveApprovalBanner />
      {#if room.conversation}
        <!-- Pending decisions take flow space above the composer at every width. -->
        <ApprovalsBanner />
        <Composer />
      {/if}
    </main>
    <Board onmention={mention} />

    {#if layout.drawerOpen}
      <!-- Tapping away is how a drawer is dismissed on a touch screen, where
           there is no Escape key to reach for. -->
      <div
        class="drawer-backdrop hidden"
        role="presentation"
        onclick={() => {
          layout.close();
        }}
      ></div>
    {/if}
  </div>
{/if}

<WireBanner />

<!-- Rendered from the store rather than pushed onto the dialog stack: the
     server owns this offer's lifetime. It arrives unprompted after a restart
     and is cleared by the decision broadcast, in every tab at once — including
     tabs where nobody touched anything. A stack entry would have to be pushed
     and popped in reaction to that, and could drift out of step with it. -->
{#if room.reattachOffer}
  <ReattachOfferDialog offer={room.reattachOffer} />
{/if}

{#each dialogs.stack as entry (entry.key)}
  <entry.component
    {...entry.props}
    close={() => {
      dialogs.close(entry.key);
    }}
  />
{/each}

<style>
  #app > :global(*) {
    min-height: 0;
  }

  /* ── desktop: independently collapsible side columns ──────────────────
     The rails keep their full width while translating out of the viewport;
     their grid tracks close alongside them so the line takes the freed room. */
  @media (min-width: 900px) {
    #app {
      transition: grid-template-columns 0.22s ease;
    }
    #app > :global(#rail) {
      width: 250px;
      transition:
        transform 0.22s ease,
        opacity 0.15s ease;
    }
    #app > :global(#board) {
      width: 288px;
      transition:
        transform 0.22s ease,
        opacity 0.15s ease;
    }
    #app.rail-collapsed {
      grid-template-columns: 0 1fr 288px;
    }
    #app.board-collapsed {
      grid-template-columns: 250px 1fr 0;
    }
    #app.rail-collapsed.board-collapsed {
      grid-template-columns: 0 1fr 0;
    }
    #app.rail-collapsed > :global(#rail) {
      opacity: 0;
      pointer-events: none;
      transform: translateX(-100%);
    }
    #app.board-collapsed > :global(#board) {
      opacity: 0;
      pointer-events: none;
      transform: translateX(100%);
    }
  }

  /* ── narrow: one region at a time ──────────────────────────────────────
     Three fixed-ish columns do not fit below roughly 900px, and the one that
     gave way was the middle one: at 390px the centre column computed to 0px,
     so the conversation — the entire point of the app — was invisible on a
     phone, with the lines list and the attach form taking the whole screen.

     So below the breakpoint the line gets the screen and the two rails become
     drawers over it. Nothing above the breakpoint changes; the desktop layout
     is the app's identity and every rule here is inside the media query. */
  @media (max-width: 899px) {
    #app {
      /* The rails leave the flow entirely, so there is one column left. */
      grid-template-columns: 1fr;
      /* `dvh`, not `vh` or `%`: mobile browsers count the URL bar in `vh`, and
         the element it crops off the bottom is the composer. */
      height: 100dvh;
    }

    #app > :global(#rail),
    #app > :global(#board) {
      position: fixed;
      top: 0;
      bottom: 0;
      z-index: 40;
      width: min(320px, 86vw);
      box-shadow: 0 0 40px rgb(0 0 0 / 0.5);
      transition: transform 0.22s ease;
    }
    #app > :global(#rail) {
      left: 0;
      transform: translateX(-100%);
    }
    #app > :global(#board) {
      right: 0;
      transform: translateX(100%);
    }
    #app.drawer-rail > :global(#rail),
    #app.drawer-board > :global(#board) {
      transform: none;
    }

    .drawer-backdrop {
      display: block;
      position: fixed;
      inset: 0;
      z-index: 35;
      background: rgb(8 10 9 / 0.6);
    }
  }

  /* A drawer that slides is a nice touch; a drawer that slides for someone who
     asked the system not to animate is not. It still opens and closes. */
  @media (prefers-reduced-motion: reduce) {
    #app,
    #app > :global(#rail),
    #app > :global(#board) {
      transition: none;
    }
  }
</style>
