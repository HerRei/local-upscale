<script lang="ts">
  import OpenerFeedback from './OpenerFeedback.svelte';
  import Progress from './Progress.svelte';
  import * as api from './lib/api';
  import { SingleDownloadLine } from './lib/downloadProgress';
  import { engineErrorActions, plainEngineError, type EngineOffer } from './lib/engines';
  import { formatNumber, t } from './lib/i18n';
  import type { EngineDownloadStatus } from './lib/types';

  export let offer: EngineOffer;
  export let download: EngineDownloadStatus;
  export let processing = false;
  export let error: unknown = '';
  export let onDownload: () => void;
  export let onCancel: () => void;
  export let onDismiss: () => void;
  export let onOpenPortableDownload: (url: string) => Promise<void> | void = (url) =>
    api.openDownloadPage(url);

  const downloadLine = new SingleDownloadLine();
  let hadPartialDownload = false;
  let wasDownloading = false;
  let lastBackend = '';
  let linkError: unknown = null;
  let lastRawError: unknown = null;

  $: {
    if (offer.backend !== lastBackend) {
      lastBackend = offer.backend;
      hadPartialDownload = false;
      wasDownloading = false;
    }
    const isDownloading = download.backend === offer.backend && download.stage === 'downloading';
    if (isDownloading && download.downloaded > 0) hadPartialDownload = true;
    if (
      !isDownloading &&
      wasDownloading &&
      download.stage === 'idle' &&
      download.downloaded === 0
    ) {
      // Keep partial flag across cancel/error so the next attempt reads Resuming… until bytes arrive.
    }
    wasDownloading = isDownloading;
  }

  $: activeDownload =
    download.backend === offer.backend &&
    (download.stage === 'downloading' ||
      download.stage === 'installing' ||
      download.stage === 'handshaking');
  $: percent = download.total
    ? Math.min(100, Math.round((download.downloaded / download.total) * 100))
    : 0;
  $: downloadDetailText = downloadLine.update(
    download.backend === offer.backend && download.stage === 'downloading',
    offer.backend,
    download.downloaded,
    download.total,
    performance.now() / 1000,
    hadPartialDownload ? { resumed: true, received: download.downloaded, tr: $t } : { tr: $t },
  );
  $: downloadResuming = downloadLine.resuming;
  $: rawError =
    error ||
    (download.stage === 'error' && download.backend === offer.backend ? download.error || '' : '');
  $: unreachable = engineErrorActions(rawError, $t);
  $: displayError = unreachable ? '' : rawError ? plainEngineError(rawError, $t) : '';
  $: if (rawError !== lastRawError) {
    lastRawError = rawError;
    linkError = null;
  }

  function handleTryAgain(): void {
    linkError = null;
    onDownload();
  }

  async function openPortable(url: string): Promise<void> {
    linkError = null;
    try {
      await onOpenPortableDownload(url);
    } catch (caught) {
      linkError = caught;
    }
  }
</script>

<div
  class="gpu-download-notice engine-recommendation-card"
  role="status"
  aria-live="polite"
  data-tauri-drag-region
>
  <div class="glyph" aria-hidden="true">
    <svg viewBox="0 0 24 24">
      <path d="M12 4v11m-4.5-4.5L12 15l4.5-4.5" />
      <path d="M5 19h14" />
    </svg>
  </div>
  <div class="text">
    {#if activeDownload}
      {#if download.stage === 'downloading'}
        <span>
          {$t('engine.card.downloading', {
            name: offer.shortName,
            status: downloadResuming
              ? $t('common.resumingEllipsis')
              : `${formatNumber(percent, { useGrouping: false })}%`,
          })}
        </span>
        {#if downloadDetailText}
          <span class="engine-progress-detail">{downloadDetailText}</span>
        {/if}
        <Progress
          class="download-progress"
          gap="var(--space-3)"
          value={download.downloaded / (download.total || 1)}
          label={$t('engine.card.downloadingAria', { name: offer.shortName })}
        />
      {:else if download.stage === 'installing'}
        <span>{$t('engine.card.unpacking', { name: offer.shortName })}</span>
      {:else}
        <span>{$t('engine.card.checking', { name: offer.shortName })}</span>
      {/if}
    {:else if unreachable}
      <div class="engine-unreachable-copy" role="alert">
        <span class="engine-card-error">{unreachable.headline}</span>
        <span class="engine-unreachable-detail">{unreachable.detail}</span>
      </div>
      {#if linkError}
        <OpenerFeedback error={linkError} kind="link" />
      {/if}
    {:else}
      <span class="engine-offer">{offer.message}</span>
      {#if offer.currentEngine && !displayError}
        <span class="engine-current">
          {$t('engine.offer.current', { engine: offer.currentEngine })}
        </span>
      {/if}
      {#if displayError}
        <span class="engine-card-error" role="alert">{displayError}</span>
      {/if}
    {/if}
  </div>
  <div class="buttons">
    {#if activeDownload}
      {#if download.stage === 'downloading'}
        <button class="button compact" type="button" on:click={onCancel}>
          {$t('statusBar.action.cancel')}
        </button>
      {/if}
    {:else if unreachable}
      <button
        class="button primary compact"
        type="button"
        disabled={processing}
        title={processing ? $t('engine.card.busyTitle') : undefined}
        on:click={handleTryAgain}
      >
        {$t('common.tryAgain')}
      </button>
      <button
        class="button compact"
        type="button"
        title={unreachable.portableTitle}
        on:click={() => void openPortable(unreachable.portableUrl)}
      >
        {$t('common.portableDownload')}
      </button>
      <button class="button compact" type="button" on:click={onDismiss}>
        {$t('common.notNow')}
      </button>
    {:else}
      <button
        class="button primary compact"
        type="button"
        disabled={processing}
        title={processing ? $t('engine.card.busyTitle') : undefined}
        on:click={onDownload}
      >
        {$t('common.download')}
      </button>
      <button class="button compact" type="button" on:click={onDismiss}>
        {$t('common.notNow')}
      </button>
    {/if}
  </div>
</div>

<style>
  /* Flex, not a fixed breakpoint: the buttons move under the text only when both cannot share a
     line, so an 880 px window keeps the one-row banner it has room for (GUI campaign E1). */
  .gpu-download-notice {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-5);
    padding: 10px 14px;
    border-bottom: 1px solid var(--border);
    background: var(--panel);
  }
  :global([data-layout='wide'] .app-shell.mac) .gpu-download-notice {
    padding-left: 96px;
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
  .glyph {
    flex: none;
  }
  .text {
    flex: 1 1 280px;
    display: grid;
    gap: var(--space-2);
    min-width: 0;
  }
  .text span {
    color: var(--text);
    font-size: var(--text-md);
  }
  .engine-offer {
    text-wrap: balance;
    overflow-wrap: anywhere;
  }
  .text .engine-current,
  .text .engine-progress-detail {
    color: var(--secondary);
    font-variant-numeric: tabular-nums;
  }
  .text .engine-card-error {
    color: var(--danger-text);
  }
  .engine-unreachable-copy {
    display: grid;
    gap: var(--space-1);
    min-width: 0;
  }
  .text .engine-unreachable-detail {
    color: var(--secondary);
  }
  .buttons {
    display: flex;
    gap: var(--space-3);
    flex-wrap: wrap;
    justify-content: flex-end;
    margin-left: auto;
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
</style>
