<script lang="ts">
  import { onDestroy } from 'svelte';
  import Dialog from './Dialog.svelte';
  import { backendDetail } from './lib/backendText';
  import { buildErrorDetailsPayload } from './lib/actionError';
  import { errorContext } from './lib/errorContext';
  import { t } from './lib/i18n';
  import { plainError } from './lib/plainError';

  /** Plain heading naming what happened to what (D75). */
  export let title: string;
  /** Plain summary override; falls back to `plainError(raw).message`. */
  export let message = '';
  /** Raw thrown error or host text; never rendered outside the folded details block. */
  export let raw: unknown = '';
  /** Optional site context lines (model, file type, path) included in `Copy details`. */
  export let context = '';
  /** Optional pre-built technical payload (overrides derived context + raw details). */
  export let payload = '';
  /** Called when the user closes via `Close` or Escape. */
  export let onClose: () => void;

  let copied = false;
  let copiedTimer: ReturnType<typeof setTimeout> | undefined;

  $: parsed = plainError(raw, undefined, $t);
  $: summary = backendDetail(message.trim(), $t) || parsed.message;
  $: detailsPayload =
    payload.trim() ||
    ($errorContext &&
      buildErrorDetailsPayload({
        details: parsed.details,
        context,
      })) ||
    '';

  async function copyDetails(): Promise<void> {
    if (!detailsPayload) return;
    try {
      await navigator.clipboard?.writeText(detailsPayload);
    } catch {
      return;
    }
    copied = true;
    clearTimeout(copiedTimer);
    copiedTimer = setTimeout(() => {
      copied = false;
      copiedTimer = undefined;
    }, 2000);
  }

  onDestroy(() => clearTimeout(copiedTimer));
</script>

<Dialog dialogClass="details-modal" titleId="details-modal-title" {onClose}>
  <h2 id="details-modal-title">{title}</h2>
  <p class="modal-message">{summary}</p>
  {#if detailsPayload}
    <details class="modal-raw-details">
      <summary>{$t('common.details')}</summary>
      <pre>{detailsPayload
          .split('\n')
          .map((line) => backendDetail(line, $t))
          .join('\n')}</pre>
    </details>
  {/if}
  <div class="modal-actions">
    {#if detailsPayload}
      <button
        type="button"
        class="link-button modal-copy-details"
        on:click={() => void copyDetails()}
      >
        {copied ? $t('common.copied') : $t('common.copyDetails')}
      </button>
    {/if}
    <button type="button" class="button" data-autofocus on:click={onClose}>
      {$t('common.close')}
    </button>
  </div>
</Dialog>
