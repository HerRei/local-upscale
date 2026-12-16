<script lang="ts">
  import { t } from './lib/i18n';
  import { modal } from './lib/modal';

  export let onClose: () => void;
  export let onDiscard: () => Promise<void> | void;
  export let onReview: () => void;
</script>

<div class="modal-backdrop" role="presentation">
  <div
    class="modal"
    role="dialog"
    aria-modal="true"
    aria-labelledby="crash-title"
    tabindex="-1"
    use:modal={onClose}
  >
    <h2 id="crash-title">{$t('crashNotice.title')}</h2>
    <p>{$t('crashNotice.body')}</p>
    <div class="modal-actions">
      <button class="button" on:click={onDiscard}>{$t('crashNotice.dontSend')}</button>
      <button class="button primary" on:click={onReview}>{$t('crashNotice.reviewReport')}</button>
    </div>
  </div>
</div>
