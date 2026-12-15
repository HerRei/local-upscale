<script lang="ts">
  import BrandMark from './BrandMark.svelte';
  import OpenerFeedback from './OpenerFeedback.svelte';
  import { openUserGuide } from './lib/api';
  import { updateState } from './lib/updates';

  /** Whether the anonymous update-check count is on, so the notice describes it truthfully. */
  export let anonymousUpdateCount = true;
  export let checkAtLaunch = true;
  export let setupPending = false;
  export let setupFinishedInSession = false;

  const SEEN_KEY = 'localsr.welcome.seen';
  // Check for Updates lives in the app menu on macOS and under Help elsewhere.
  const updatesMenu =
    typeof navigator !== 'undefined' && /Mac/.test(navigator.platform) ? 'LocalSR' : 'Help';

  function seen(): boolean {
    try {
      return window.localStorage.getItem(SEEN_KEY) === '1';
    } catch {
      return false;
    }
  }

  let dismissed = seen();
  let suppressedBySetup = setupPending || setupFinishedInSession;
  let guideError: unknown = null;

  $: if (setupPending || setupFinishedInSession) {
    suppressedBySetup = true;
  }
  export let visible = false;
  $: visible = !dismissed && !suppressedBySetup && !setupPending && !setupFinishedInSession;

  // Store editions update through the Store and never send the count.
  $: counts = $updateState.configured && !$updateState.managed_by_store;

  async function openGuide(): Promise<void> {
    guideError = null;
    try {
      await openUserGuide();
    } catch (caught) {
      guideError = caught;
    }
  }

  function close(): void {
    dismissed = true;
    try {
      window.localStorage.setItem(SEEN_KEY, '1');
    } catch {
      // Restricted storage: the notice simply returns next launch.
    }
  }
</script>

{#if visible}
  <section class="welcome-notice" aria-labelledby="welcome-title">
    <div class="text">
      <b id="welcome-title"><BrandMark size={16} />Welcome to LocalSR</b>
      <span
        >Photos and videos stay on this computer. Models download once, when a task first needs
        them.</span
      >
      {#if counts}
        <span class="count"
          >{!checkAtLaunch
            ? `LocalSR does not check for updates at launch; Check for Updates in the ${updatesMenu} menu still does.`
            : anonymousUpdateCount
              ? `At launch LocalSR checks for updates and sends an anonymous count: app version, platform and channel, at most once a day, with no files, names or identifiers. You can turn either off in the ${updatesMenu} menu.`
              : 'At launch LocalSR checks for updates; the anonymous update-check count is off.'}</span
        >
      {/if}
      {#if guideError}
        <OpenerFeedback error={guideError} kind="link" />
      {/if}
    </div>
    <div class="buttons">
      <button class="button compact" type="button" on:click={() => void openGuide()}
        >User guide</button
      >
      <button class="button compact" type="button" on:click={close}>Got it</button>
    </div>
  </section>
{/if}

<style>
  .welcome-notice {
    position: fixed;
    z-index: 79;
    /* Above the update notice while that shows at the bottom of the stage (--notice-room). */
    bottom: max(104px, calc(92px + var(--notice-room, 0px)));
    left: 50%;
    display: grid;
    gap: 10px;
    width: min(520px, calc(100vw - 28px));
    padding: 14px;
    transform: translateX(-50%);
    border: 1px solid var(--surface-border);
    border-radius: var(--radius-surface);
    background: var(--dialog-bg);
    box-shadow:
      inset 0 1px var(--hairline),
      0 18px 46px var(--shadow-medium);
  }
  .text {
    display: grid;
    gap: 5px;
  }
  .text b {
    display: flex;
    align-items: center;
    gap: var(--space-4);
    font-size: var(--text-lg);
    font-weight: 600;
  }
  .text span {
    color: var(--secondary);
    font-size: var(--text-md);
    line-height: 1.45;
    /* The short notice would otherwise leave "them." alone on its second line. */
    text-wrap: pretty;
  }
  .text .count {
    font-size: var(--text-md);
  }
  .buttons {
    display: flex;
    flex-wrap: wrap;
    justify-content: flex-end;
    gap: var(--space-3);
  }
  .buttons :global(.button) {
    min-height: 0;
    padding: var(--space-3) 11px;
    border-color: var(--notice-outline);
    background: var(--tint-subtle);
    font-weight: 500;
    white-space: nowrap;
  }
  .buttons :global(.button:hover:not(:disabled)) {
    background: var(--control-hover);
  }
</style>
