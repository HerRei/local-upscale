<script lang="ts">
  import { t } from './lib/i18n';
  import Dialog from './Dialog.svelte';

  export let onClose: () => void;
  export let onDiscard: () => Promise<void> | void;
  export let onReview: () => void;
</script>

<Dialog titleId="crash-title" {onClose}>
  <h2 id="crash-title">{$t('crashNotice.title')}</h2>
  <p>{$t('crashNotice.body')}</p>
  <div class="modal-actions">
    <button class="button" on:click={onDiscard}>{$t('crashNotice.dontSend')}</button>
    <button class="button primary" on:click={onReview}>{$t('crashNotice.reviewReport')}</button>
  </div>
</Dialog>
