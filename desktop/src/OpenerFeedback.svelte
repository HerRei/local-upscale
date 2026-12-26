<script lang="ts">
  import { onDestroy } from 'svelte';
  import { t } from './lib/i18n';
  import { COPIED_FEEDBACK_MS, parseOpenerError, type OpenerKind } from './lib/openers';

  export let error: unknown;
  export let kind: OpenerKind = 'link';
  /** Optional parent callback to keep an auto-dismissing banner open while `Copied` shows. */
  export let onCopied: (() => void) | undefined = undefined;

  let copied = false;
  let copiedTimer: ReturnType<typeof setTimeout> | undefined;
  let lastError: unknown = error;

  $: parsed = parseOpenerError(error, kind, $t);
  $: if (error !== lastError) {
    lastError = error;
    copied = false;
    if (copiedTimer) clearTimeout(copiedTimer);
    copiedTimer = undefined;
  }

  async function copyTarget(): Promise<void> {
    if (!parsed.copyTarget) return;
    try {
      await navigator.clipboard?.writeText(parsed.copyTarget);
      copied = true;
      onCopied?.();
      if (copiedTimer) clearTimeout(copiedTimer);
      copiedTimer = setTimeout(() => {
        copied = false;
        copiedTimer = undefined;
      }, COPIED_FEEDBACK_MS);
    } catch {
      // Clipboard unavailable in this environment; keep the button label unchanged.
    }
  }

  onDestroy(() => {
    if (copiedTimer) clearTimeout(copiedTimer);
  });
</script>

<span class="opener-feedback" role="status">
  <span>{parsed.message}</span>
  {#if parsed.copyTarget && parsed.copyLabel}
    <button type="button" class="link-button" on:click={() => void copyTarget()}>
      {copied ? $t('common.copied') : parsed.copyLabel}
    </button>
  {/if}
</span>

<style>
  .opener-feedback {
    display: inline-flex;
    flex-wrap: wrap;
    align-items: baseline;
    gap: var(--space-3);
    min-width: 0;
    max-width: 100%;
    color: var(--secondary);
    font-size: var(--text-sm);
    line-height: var(--leading-ui);
  }
  .opener-feedback > span {
    min-width: 0;
    overflow-wrap: anywhere;
  }
</style>
