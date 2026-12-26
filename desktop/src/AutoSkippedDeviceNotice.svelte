<script lang="ts">
  import { autoSkippedCrashedNote, skippedCrashedDevice } from './lib/hardwareRoutes';
  import { t } from './lib/i18n';
  import type { CapabilityInfo } from './lib/types';

  const SEEN_KEY = 'localsr.auto-skipped-device.seen';

  export let capabilities: CapabilityInfo;
  export let automaticDevice: boolean;
  export let family: string | undefined = undefined;
  export let onRetry: (deviceId: string, family?: string) => Promise<void> | void;

  function readSeen(): string {
    try {
      return window.localStorage.getItem(SEEN_KEY) ?? '';
    } catch {
      return '';
    }
  }

  function writeSeen(signature: string): void {
    try {
      window.localStorage.setItem(SEEN_KEY, signature);
    } catch {
      // Restricted storage: the notice can reappear next launch.
    }
  }

  let dismissedSignature = readSeen();
  let retrying = false;

  $: skipped = skippedCrashedDevice(capabilities, automaticDevice, family);
  $: signature = skipped ? `${skipped.deviceId}|${skipped.recorded}|${skipped.family ?? ''}` : '';
  $: message = autoSkippedCrashedNote(capabilities, automaticDevice, $t, family);
  $: visible = Boolean(skipped && message && dismissedSignature !== signature);

  function dismiss(): void {
    if (!signature) return;
    dismissedSignature = signature;
    writeSeen(signature);
  }

  async function retry(): Promise<void> {
    if (!skipped || retrying) return;
    retrying = true;
    try {
      await (skipped.family
        ? onRetry(skipped.deviceId, skipped.family)
        : onRetry(skipped.deviceId));
    } finally {
      retrying = false;
    }
  }
</script>

{#if visible}
  <div class="auto-skipped-notice" role="status" aria-live="polite" data-tauri-drag-region>
    <div class="glyph" aria-hidden="true">
      <svg viewBox="0 0 24 24">
        <circle cx="12" cy="12" r="9" />
        <path d="M12 8v5" />
        <circle cx="12" cy="16.5" r="0.75" fill="currentColor" stroke="none" />
      </svg>
    </div>
    <div class="text">
      <span>{message}</span>
    </div>
    <div class="buttons">
      <button
        class="button primary compact"
        type="button"
        disabled={retrying}
        on:click={() => void retry()}
      >
        {$t('common.tryAgain')}
      </button>
      <button class="button compact" type="button" disabled={retrying} on:click={dismiss}>
        {$t('common.ok')}
      </button>
    </div>
  </div>
{/if}

<style>
  .auto-skipped-notice {
    display: grid;
    grid-template-columns: auto minmax(0, 1fr) auto;
    align-items: center;
    gap: var(--space-5);
    padding: 10px 14px;
    border-bottom: 1px solid var(--border);
    background: var(--panel);
  }
  :global([data-layout='wide'] .app-shell.mac) .auto-skipped-notice {
    padding-left: 84px;
  }
  .glyph {
    display: grid;
    place-items: center;
    width: 34px;
    height: 34px;
    border-radius: var(--radius);
    background: var(--accent);
    color: var(--on-accent);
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
  @media (max-width: 899px) {
    .auto-skipped-notice {
      grid-template-columns: auto minmax(0, 1fr);
    }
    .buttons {
      grid-column: 1 / -1;
      justify-content: flex-end;
    }
  }
</style>
