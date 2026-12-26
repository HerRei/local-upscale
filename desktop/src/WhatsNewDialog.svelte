<script lang="ts">
  import Dialog from './Dialog.svelte';
  import OpenerFeedback from './OpenerFeedback.svelte';
  import { t, type MessageKey } from './lib/i18n';

  export let interfaceScale = 100;
  export let labsAvailable = true;
  export let onOpenNotes: () => Promise<void> | void;
  export let onClose: () => void;

  let opening = false;
  let linkError: unknown = null;

  $: rows = [
    { label: 'whatsNew.speed.label', body: 'whatsNew.speed.body' },
    {
      label: 'whatsNew.models.label',
      body: labsAvailable ? 'whatsNew.models.body' : 'whatsNew.models.noLabsBody',
    },
    { label: 'whatsNew.preview.label', body: 'whatsNew.preview.body' },
    { label: 'whatsNew.queue.label', body: 'whatsNew.queue.body' },
    { label: 'whatsNew.videoAudio.label', body: 'whatsNew.videoAudio.body' },
    { label: 'whatsNew.benchmark.label', body: 'whatsNew.benchmark.body' },
    { label: 'whatsNew.interface.label', body: 'whatsNew.interface.body' },
  ] satisfies ReadonlyArray<{ label: MessageKey; body: MessageKey }>;

  async function openNotes(): Promise<void> {
    if (opening) return;

    opening = true;
    linkError = null;

    try {
      await onOpenNotes();
    } catch (error) {
      linkError = error;
    } finally {
      opening = false;
    }
  }
</script>

<Dialog
  variant="modal"
  dialogClass="whats-new-modal"
  titleId="whats-new-title"
  closeOnScrim={true}
  {onClose}
>
  <h2 id="whats-new-title">{$t('whatsNew.title')}</h2>

  <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
  <div class="whats-new-body" role="region" aria-labelledby="whats-new-title" tabindex="0">
    <dl class="whats-new-list" class:largeText={interfaceScale >= 150}>
      {#each rows as row (row.label)}
        <div class="whats-new-row">
          <dt>{$t(row.label)}</dt>
          <dd>{$t(row.body)}</dd>
        </div>
      {/each}
    </dl>
  </div>

  <footer class="whats-new-footer">
    {#if linkError}
      <OpenerFeedback error={linkError} kind="link" />
    {/if}

    <div class="modal-actions">
      <button type="button" class="link-button" aria-busy={opening} on:click={openNotes}>
        {$t('whatsNew.fullNotes')}
      </button>

      <button type="button" class="button" data-autofocus on:click={onClose}>
        {$t('common.close')}
      </button>
    </div>
  </footer>
</Dialog>

<style>
  .whats-new-body {
    min-width: 0;
    min-height: 0;
    overflow: auto;
    overscroll-behavior: contain;
    padding: var(--space-1);
    overflow-wrap: anywhere;
  }

  .whats-new-body:focus-visible {
    outline-offset: -2px;
  }

  .whats-new-list {
    display: grid;
    gap: var(--space-5);
    margin: 0;
  }

  .whats-new-row {
    display: grid;
    grid-template-columns: 9.5em minmax(0, 1fr);
    column-gap: var(--space-6);
    row-gap: var(--space-1);
    align-items: baseline;
    font-size: var(--text-md);
    line-height: var(--leading-text);
  }

  .whats-new-list.largeText .whats-new-row {
    grid-template-columns: minmax(0, 1fr);
  }

  .whats-new-row dt {
    min-width: 0;
    color: var(--text);
    font-weight: var(--weight-semibold);
  }

  .whats-new-row dd {
    min-width: 0;
    margin: 0;
    color: var(--secondary);
  }

  .whats-new-footer {
    display: grid;
    min-width: 0;
    gap: var(--space-4);
    padding-top: var(--space-5);
    border-top: 1px solid var(--hairline);
  }

  .whats-new-footer .modal-actions {
    flex-wrap: wrap;
    margin-top: 0;
  }

  .whats-new-footer .modal-actions > .link-button {
    margin-inline-end: auto;
    min-width: 0;
    white-space: normal;
    overflow-wrap: anywhere;
    text-align: start;
  }

  .whats-new-footer .button {
    max-width: 100%;
    white-space: normal;
    overflow-wrap: anywhere;
  }

  @container (max-width: 430px) {
    .whats-new-row {
      grid-template-columns: minmax(0, 1fr);
    }
  }
</style>
