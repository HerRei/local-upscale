<script lang="ts">
  import { t } from './lib/i18n';

  export let busy = false;
  export let onAdd: () => void;
  export let onDismiss: () => void;
</script>

<div
  class="gpu-download-notice linux-menu-notice"
  role="status"
  aria-live="polite"
  data-tauri-drag-region
>
  <div class="glyph" aria-hidden="true">
    <svg viewBox="0 0 24 24">
      <rect x="4" y="4" width="6" height="6" rx="1.5" />
      <rect x="14" y="4" width="6" height="6" rx="1.5" />
      <rect x="4" y="14" width="6" height="6" rx="1.5" />
      <rect x="14" y="14" width="6" height="6" rx="1.5" />
    </svg>
  </div>
  <div class="text">
    <span>{$t('linuxMenuNotice.prompt')}</span>
  </div>
  <div class="buttons">
    <button class="button primary compact" type="button" disabled={busy} on:click={onAdd}>
      {$t('linuxMenuNotice.add')}
    </button>
    <button class="button compact" type="button" disabled={busy} on:click={onDismiss}>
      {$t('common.notNow')}
    </button>
  </div>
</div>

<style>
  .gpu-download-notice {
    display: grid;
    grid-template-columns: auto minmax(0, 1fr) auto;
    align-items: center;
    gap: var(--space-5);
    padding: 10px 14px;
    border-bottom: 1px solid var(--border);
    background: var(--panel);
  }
  .glyph {
    display: grid;
    place-items: center;
    width: 34px;
    height: 34px;
    border-radius: var(--radius);
    background: var(--accent);
  }
  .glyph svg {
    width: 18px;
    height: 18px;
    fill: none;
    stroke: var(--on-accent);
    stroke-width: 2;
    stroke-linecap: round;
    stroke-linejoin: round;
  }
  .text {
    display: grid;
    gap: 3px;
    min-width: 0;
  }
  .text span {
    color: var(--text);
    font-size: var(--text-md);
  }
  .buttons {
    display: flex;
    gap: var(--space-3);
    flex-wrap: wrap;
  }
  .buttons :global(.button) {
    min-height: 0;
    padding: var(--space-3) 11px;
    font-weight: 400;
  }
  .buttons :global(.button.primary) {
    border-color: var(--accent);
    box-shadow: none;
    font-weight: 600;
  }
  .buttons :global(.button.primary:disabled) {
    background: var(--accent);
    color: var(--on-accent);
  }
  :global(:root:not([data-layout='wide'])) .gpu-download-notice {
    grid-template-columns: auto minmax(0, 1fr);
  }
  :global(:root:not([data-layout='wide'])) .buttons {
    grid-column: 1 / -1;
    justify-content: flex-end;
  }
</style>
