<script lang="ts">
  import { formatNumber, t } from './lib/i18n';
  import {
    startButtonFor,
    startExtras,
    type StartActions,
    type StartScope,
    type StartView,
  } from './lib/startButtons';

  interface Props {
    scope: StartScope;
    view: StartView;
    actions: StartActions;
    /** In the bottom bar: the download beside the button is its size alone. */
    inBar?: boolean;
  }
  let { scope, view, actions, inBar = false }: Props = $props();

  const main = $derived(startButtonFor(view, scope, $t));
  const extras = $derived(startExtras(view));
  const offerRest = $derived(scope === 'all' && extras.rest);
  const offerAnother = $derived(scope === 'one' && extras.another);
  // The note is part of what the button does, so it is read out with it. A description replaces
  // the title there, so it carries both.
  const description = $derived(
    !main.note || main.title.includes(main.note)
      ? main.title
      : [main.title, main.note].filter(Boolean).join(' '),
  );
  const descriptionId = $derived(`start-${scope}-description`);

  function press(): void {
    release();
    if (main.press === 'add') void actions.addToQueue(scope === 'all');
    else if (main.press === 'scope') void actions.startScope(scope === 'all');
    else if (main.press === 'prepare') void actions.prepareAndStart();
    else if (main.press === 'arm') void actions.armStartAfterDownload();
    else void actions.start();
  }

  // Held down: drawn pressed until the release, or until the pointer leaves, which starts nothing.
  let held = $state(false);
  const release = () => (held = false);

  // A start disables or removes the button that had the keyboard focus. The focus then goes to
  // Cancel, or back here when the start was refused, instead of falling to the page (GUI
  // campaign A-21).
  type Role = 'main' | 'rest' | 'another';
  const buttons: Partial<Record<Role, HTMLButtonElement | null>> = $state({});
  let focused: Role | null = null;
  function forgetFocus(event: FocusEvent): void {
    release();
    const left = event.currentTarget as HTMLButtonElement;
    if (left.isConnected && !left.disabled) focused = null;
  }
  $effect(() => {
    void view;
    const lost = focused ? buttons[focused] : null;
    if (!focused) return;
    const active = document.activeElement;
    if (active && active !== document.body && active !== lost) {
      focused = null;
      return;
    }
    if (document.querySelector('[role="dialog"]')) return;
    if (lost && !lost.disabled) {
      if (active !== lost) lost.focus();
      return;
    }
    const cancel = document.querySelector<HTMLElement>(
      '.status-actions button.danger:not(:disabled)',
    );
    if (cancel) {
      focused = null;
      cancel.focus();
    }
  });
</script>

<div class="start-buttons" class:for-all={scope === 'all'}>
  <button
    bind:this={buttons.main}
    id={scope === 'one' ? 'action-start' : undefined}
    type="button"
    class="button primary start scope-{scope}"
    class:pressed={held}
    aria-pressed={main.pressed}
    disabled={main.disabled}
    title={main.title || undefined}
    aria-describedby={main.note ? descriptionId : undefined}
    onpointerdown={() => (held = true)}
    onpointerup={release}
    onpointerleave={release}
    onpointercancel={release}
    onfocus={() => (focused = 'main')}
    onblur={forgetFocus}
    onclick={press}
  >
    {main.label}{#if scope === 'all' && view.allCount > 0}{' '}<span class="start-count">
        {formatNumber(view.allCount)}
      </span>{/if}
  </button>
  {#if offerRest}
    <button
      type="button"
      bind:this={buttons.rest}
      class="button start-rest"
      onfocus={() => (focused = 'rest')}
      onblur={forgetFocus}
      disabled={!view.canStartRest}
      title={view.canStartRest
        ? $t('statusBar.action.editOtherTitle', {
            count: view.editRestCount,
            seed: view.editSeed,
          })
        : view.startBlockReason || undefined}
      onclick={() => void actions.startEditRest()}
    >
      {$t('statusBar.action.editOther', { count: view.editRestCount })}{view.asksFolder ? '…' : ''}
    </button>
  {/if}
  {#if offerAnother}
    <button
      type="button"
      bind:this={buttons.another}
      class="button try-another"
      onfocus={() => (focused = 'another')}
      onblur={forgetFocus}
      disabled={!view.canStart}
      title={$t('statusBar.action.tryAnotherTitle', { seed: view.tryAnotherSeed ?? 0 })}
      onclick={() => void actions.tryAnother()}
    >
      {$t('statusBar.action.tryAnother')}
    </button>
  {/if}
  {#if main.note}
    {#if inBar && main.noteShort}<span
        class="start-note short"
        title={main.note}
        aria-hidden="true"
      >
        {main.noteShort}
      </span>{:else}<span class="start-note" title={main.note}>{main.note}</span>{/if}
    <span id={descriptionId} hidden>{description}</span>
  {/if}
</div>

<style>
  .start-buttons {
    display: flex;
    align-items: center;
    gap: var(--space-3);
    min-width: 0;
  }
  .start-buttons .button {
    flex: none;
    white-space: nowrap;
  }
  .start-count {
    margin-left: var(--space-1);
    font-variant-numeric: tabular-nums;
    font-weight: 400;
  }
  .start-note {
    min-width: 0;
    overflow: hidden;
    color: var(--secondary);
    font-size: var(--text-sm);
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .start-note.short {
    flex: none;
  }
</style>
