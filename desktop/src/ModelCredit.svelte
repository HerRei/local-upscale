<script lang="ts">
  import { t } from './lib/i18n';
  import type { CatalogModel } from './lib/types';
  export let model: CatalogModel;
  export let openLicense: () => Promise<void>;
  export let openSource: () => Promise<void>;
</script>

<!-- Attribution for a permissive license; the Start button does the download. -->
<p class="model-credit" role="note" aria-label={$t('modelCredit.licenseAria')}>
  {$t('modelCredit.attributionLine', { license: model.license_name, author: model.author })}
  <button type="button" aria-label={$t('modelCredit.sourceAria')} on:click={openSource}>
    {$t('modelCredit.sourceLink')}
  </button>
  <button type="button" aria-label={$t('modelCredit.termsAria')} on:click={openLicense}>
    {$t('modelCredit.termsLink')}
  </button>
</p>

<style>
  .model-credit {
    margin: var(--space-2) 0 0;
    color: var(--secondary);
    font-size: var(--text-md);
    line-height: 1.5;
  }
  button {
    margin-left: var(--space-3);
    padding: 0;
    border: 0;
    background: transparent;
    color: var(--secondary);
    font-size: inherit;
    text-decoration: underline;
    text-decoration-color: var(--border);
    text-underline-offset: 2px;
  }
  button:hover {
    color: var(--text);
    text-decoration-color: currentColor;
  }
</style>
