<script context="module" lang="ts">
  export interface InlineMessageAction {
    label: string;
    title?: string;
    onClick: () => void;
  }
</script>

<script lang="ts">
  import { onDestroy } from 'svelte';
  import { errorContext, errorContextLines } from './lib/errorContext';
  import { t } from './lib/i18n';
  import { backendDetail } from './lib/backendText';
  import { plainError } from './lib/plainError';

  let extraClass = '';
  export { extraClass as class };
  /** The failure as it arrived: a string, an Error or a host message. Shown through `plainError`. */
  export let raw: unknown = '';
  /** Plain text to show instead of the one derived from `raw` (the raw text still goes to Copy details). */
  export let message = '';
  /** `error` is announced at once (alert); `warning` is announced politely (status). */
  export let tone: 'error' | 'warning' = 'error';
  /** Optional accessible name for the alert/status container (e.g. `Last error`). */
  export let ariaLabel = '';
  /** Optional tooltip for the message container. */
  export let title = '';
  /** Overlay mode for messages floating above the viewer well (high-contrast surface, stops pointerdown). */
  export let overlay = false;
  /** What the site knows (model, file type), one line each; goes after the app lines in Copy details. */
  export let context = '';
  /** Shows `Try again` when set. */
  export let onTryAgain: (() => void) | undefined = undefined;
  /** Shows `Try again with Safe memory` when set (single-file override via `retry_job_with`). */
  export let onTryAgainWithSafeMemory: (() => void) | undefined = undefined;
  /** Shows `Upscale at 2×` when set (single-file override via `retry_job_with`). */
  export let onUpscaleAt2x: (() => void) | undefined = undefined;
  /** Shows `Try again on CPU` when set. Only for a failure the CPU engine can still run. */
  export let onTryAgainOnCpu: (() => void) | undefined = undefined;
  /** Optional custom compact action button (e.g. `Show in Finder` for a folder with no Trash). */
  export let actionLabel = '';
  export let onAction: (() => void) | undefined = undefined;
  /** Optional list of compact action buttons (e.g. `Choose folder…`, `Use default folder`). */
  export let actions: readonly InlineMessageAction[] = [];
  /** Optional quiet `Details` link (replaces inline `Copy details` when a level-3 dialog shows them). */
  export let onDetails: (() => void) | undefined = undefined;
  export let busy = false;

  let copied = false;
  let copiedTimer: ReturnType<typeof setTimeout> | undefined;

  $: parsed = plainError(raw, undefined, $t);
  $: text = backendDetail(message.trim(), $t) || parsed.message;
  $: payload = [...($errorContext && errorContextLines()), context.trim(), parsed.details]
    .filter(Boolean)
    .join('\n');
  // The app lines alone say nothing about this failure, so Copy details needs the raw text or a site line.
  $: canCopy = Boolean(parsed.details || context.trim());
  $: hasActions = Boolean(
    onTryAgain ||
    onTryAgainWithSafeMemory ||
    onUpscaleAt2x ||
    onTryAgainOnCpu ||
    (actionLabel && onAction) ||
    actions.length > 0 ||
    onDetails ||
    canCopy,
  );

  async function copyDetails(): Promise<void> {
    try {
      await navigator.clipboard.writeText(payload);
    } catch {
      return;
    }
    copied = true;
    clearTimeout(copiedTimer);
    copiedTimer = setTimeout(() => (copied = false), 2000);
  }

  onDestroy(() => clearTimeout(copiedTimer));
</script>

<div
  class={['inline-message', extraClass].filter(Boolean).join(' ')}
  class:warning={tone === 'warning'}
  class:overlay
  role={tone === 'error' ? 'alert' : 'status'}
  aria-label={ariaLabel || undefined}
  title={backendDetail(title, $t) || undefined}
  on:pointerdown={(event) => {
    if (overlay) event.stopPropagation();
  }}
>
  <svg class="im-icon" viewBox="0 0 16 16" width="12" height="12" aria-hidden="true">
    {#if tone === 'error'}
      <circle cx="8" cy="8" r="6.25" fill="none" stroke="currentColor" stroke-width="1.5" />
      <path d="M8 4.6v4M8 11v.1" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" />
    {:else}
      <path
        d="M8 2 14.5 13.5h-13z"
        fill="none"
        stroke="currentColor"
        stroke-width="1.5"
        stroke-linejoin="round"
      />
      <path
        d="M8 6.6v3M8 11.6v.1"
        stroke="currentColor"
        stroke-width="1.6"
        stroke-linecap="round"
      />
    {/if}
  </svg>
  <span class="im-text"><slot>{text}</slot></span>
  {#if hasActions}
    <span class="im-actions">
      {#each actions as item (item.label)}
        <button
          class="button compact"
          type="button"
          disabled={busy}
          title={item.title}
          on:click={() => item.onClick()}
        >
          {item.label}
        </button>
      {/each}
      {#if actionLabel && onAction}
        <button class="button compact" type="button" disabled={busy} on:click={() => onAction?.()}>
          {actionLabel}
        </button>
      {/if}
      {#if onTryAgainWithSafeMemory}
        <button
          class="button compact"
          type="button"
          disabled={busy}
          on:click={() => onTryAgainWithSafeMemory?.()}
        >
          {$t('inlineMessage.tryAgainSafeMemory')}
        </button>
      {/if}
      {#if onUpscaleAt2x}
        <button
          class="button compact"
          type="button"
          disabled={busy}
          on:click={() => onUpscaleAt2x?.()}
        >
          {$t('inlineMessage.upscaleAt2x')}
        </button>
      {/if}
      {#if onTryAgain}
        <button
          class="button compact"
          type="button"
          disabled={busy}
          on:click={() => onTryAgain?.()}
        >
          {$t('common.tryAgain')}
        </button>
      {/if}
      {#if onTryAgainOnCpu}
        <button
          class="button compact"
          type="button"
          disabled={busy}
          on:click={() => onTryAgainOnCpu?.()}
        >
          {$t('inlineMessage.tryAgainOnCpu')}
        </button>
      {/if}
      {#if onDetails}
        <button class="link-button" type="button" on:click={() => onDetails?.()}>
          {$t('common.details')}
        </button>
      {:else if canCopy}
        <button class="link-button" type="button" on:click={() => void copyDetails()}>
          {copied ? $t('common.copied') : $t('common.copyDetails')}
        </button>
      {/if}
    </span>
  {/if}
</div>

<style>
  .inline-message {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: var(--space-3) var(--space-4);
    padding: var(--space-3) var(--space-4);
    border: 1px solid var(--danger-pill-border);
    border-radius: var(--radius);
    background: var(--danger-pill-bg);
    color: var(--text);
    font-size: var(--text-md);
    line-height: 1.35;
  }
  .inline-message.warning {
    border-color: var(--warning-pill-border);
    background: var(--warning-fill);
  }
  .inline-message.overlay {
    border-color: var(--danger-overlay-border);
    background: var(--danger-overlay-bg);
  }
  .inline-message.overlay.warning {
    border-color: var(--warning-pill-border);
    background: var(--preview-hud-bg);
  }
  .im-icon {
    flex: none;
    color: var(--danger);
  }
  .warning .im-icon {
    color: var(--warning);
  }
  .im-text {
    flex: 1 1 160px;
    min-width: 0;
    overflow-wrap: anywhere;
  }
  .im-actions {
    display: flex;
    flex: 0 1 auto;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-2);
    max-width: 100%;
    min-width: 0;
  }
</style>
