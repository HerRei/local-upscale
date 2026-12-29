<script lang="ts">
  import Progress from './Progress.svelte';
  import * as api from './lib/api';
  import InlineMessage from './InlineMessage.svelte';
  import { SingleDownloadLine } from './lib/downloadProgress';
  import { engineErrorActions, plainEngineError } from './lib/engines';
  import { formatNumber, t } from './lib/i18n';
  import {
    consumeDeferredUpdateInstall,
    deferredUpdateInstall,
    dismissVersion,
    dismissedVersion,
    invalidateUpdateAttempt,
    updateDialogOpen,
    normalizeUpdateError,
    updateError,
    updateNow,
    updateState,
  } from './lib/updates';

  /** Installing replaces the running engine, so it waits for the queue. */
  export let processing = false;
  export let visible = false;
  /** A portable copy's data folder name, from the snapshot; the line names it. */
  export let portableFolder = '';
  let dismissed = dismissedVersion();
  let updatePending = false;
  let skipPending = false;
  const downloadLine = new SingleDownloadLine();

  $: status = $updateState;
  $: error = $updateError;
  $: actionPending = updatePending || skipPending;
  $: percent = status.size ? Math.min(100, Math.round((status.downloaded / status.size) * 100)) : 0;
  $: availableSizeText = status.size
    ? `${formatNumber(Number((status.size / 1024 ** 2).toFixed(0)), { useGrouping: false })} MB`
    : '';
  $: downloadDetailText = downloadLine.update(
    status.stage === 'downloading',
    status.version,
    status.downloaded,
    status.size,
    performance.now() / 1000,
    { tr: $t },
  );
  $: visible =
    status.configured &&
    !$updateDialogOpen &&
    !status.managed_by_store &&
    ((status.stage === 'available' &&
      status.version !== dismissed &&
      status.version !== status.skipped_version) ||
      status.stage === 'downloading' ||
      status.stage === 'downloaded' ||
      status.stage === 'installing');
  // Update Now continues on its own once processing finishes, only for its own completed download.
  $: if (
    $deferredUpdateInstall &&
    status.stage === 'downloaded' &&
    !processing &&
    !status.settings_recovery &&
    !actionPending
  ) {
    void installDeferred($deferredUpdateInstall.id);
  }

  function later(): void {
    dismissVersion(status.version);
    dismissed = status.version;
  }

  async function skip(): Promise<void> {
    if (actionPending) return;
    skipPending = true;
    invalidateUpdateAttempt();
    try {
      updateState.set(await api.skipUpdate());
    } catch (error) {
      updateError.set(normalizeUpdateError(error));
    } finally {
      skipPending = false;
    }
  }

  async function start(): Promise<void> {
    if (actionPending) return;
    updatePending = true;
    try {
      await updateNow(() => processing);
    } finally {
      updatePending = false;
    }
  }

  async function installDeferred(attemptId: number): Promise<void> {
    if (actionPending) return;
    updatePending = true;
    try {
      await consumeDeferredUpdateInstall(attemptId, () => processing);
    } finally {
      updatePending = false;
    }
  }
</script>

{#if visible}
  <div class="update-notice" role="status" aria-live="polite" data-tauri-drag-region>
    <div class="glyph" aria-hidden="true">
      <svg viewBox="0 0 24 24">
        <path d="M12 4v11m-4.5-4.5L12 15l4.5-4.5" /><path d="M5 19h14" />
      </svg>
    </div>
    <div class="text">
      {#if status.stage === 'available' && status.managed_by_package_manager}
        <b>{$t('update.notice.availableTitle', { version: status.version })}</b>
        <span>{$t('update.notice.availableDeb')}</span>
      {:else if status.stage === 'available' && status.portable}
        <b>{$t('update.notice.availableTitle', { version: status.version })}</b>
        <span>{$t('update.notice.availablePortable', { folder: portableFolder })}</span>
      {:else if status.stage === 'available'}
        <b>{$t('update.notice.availableTitle', { version: status.version })}</b>
        <span>
          {availableSizeText
            ? $t('update.notice.availableDetailWithSize', { size: availableSizeText })
            : $t('update.notice.availableDetail')}
        </span>
      {:else if status.stage === 'downloading'}
        <b>{$t('update.notice.downloadingTitle', { version: status.version })}</b>
        {#if downloadDetailText}<span>{downloadDetailText}</span>{/if}
        <Progress
          gap="var(--space-2)"
          value={percent / 100}
          label={$t('update.downloadProgressAria')}
        />
      {:else if status.stage === 'installing'}
        <b>{$t('update.notice.installingTitle', { version: status.version })}</b>
        <span>{$t('update.notice.installingDetail')}</span>
      {:else}
        <b>{$t('update.notice.readyTitle', { version: status.version })}</b>
        <span>
          {status.settings_recovery
            ? $t('update.notice.readyRecovery')
            : processing
              ? $deferredUpdateInstall
                ? $t('update.notice.readyWaiting')
                : $t('update.notice.readyAfterQueue')
              : $t('update.notice.readyRestart')}
        </span>
      {/if}
      {#if error}<InlineMessage
          raw={error}
          message={engineErrorActions(error, $t) ? plainEngineError(error, $t) : ''}
        />{/if}
    </div>
    <div class="buttons">
      {#if status.stage === 'available'}
        {#if status.managed_by_package_manager || status.portable}
          <!-- apt owns the installed files, and a portable copy cannot replace the files it runs
          from: the new .deb or zip comes from the download page. -->
          <button
            class="button primary compact"
            type="button"
            on:click={() =>
              api.openDownloadPage().catch((error) => updateError.set(normalizeUpdateError(error)))}
          >
            {$t('common.download')}
          </button>
        {:else}
          <button
            class="button primary compact"
            type="button"
            disabled={actionPending}
            on:click={start}
          >
            {$t('update.notice.updateAction')}
          </button>
        {/if}
        <button class="button compact" type="button" disabled={actionPending} on:click={skip}>
          {$t('update.notice.skipVersion')}
        </button>
        <button
          class="button compact"
          type="button"
          on:click={() =>
            api.openUpdateDiscover().catch((error) => updateError.set(normalizeUpdateError(error)))}
        >
          {$t('update.notice.whatsNew')}
        </button>
        <button
          class="button compact"
          type="button"
          aria-label={$t('update.notice.closeAria')}
          on:click={later}
        >
          ×
        </button>
      {:else if status.stage === 'downloaded'}
        <button class="button compact" type="button" on:click={() => updateDialogOpen.set(true)}>
          {$t('common.details')}
        </button>
        <button
          class="button primary compact"
          type="button"
          disabled={processing || status.settings_recovery || actionPending}
          on:click={start}
        >
          {$t('update.notice.restartToUpdate')}
        </button>
      {:else if status.stage === 'downloading'}
        <span class="percent">{formatNumber(percent, { useGrouping: false })}%</span>
      {/if}
    </div>
  </div>
{/if}

<style>
  .update-notice {
    display: grid;
    grid-template-columns: auto minmax(0, 1fr) auto;
    align-items: center;
    gap: var(--space-5);
    padding: 10px 14px;
    border-bottom: 1px solid var(--border);
    background: var(--panel);
  }
  /* In wide macOS windows there is no compact toolbar above it, so the traffic lights (x 18-78) sit in top-left. */
  :global([data-layout='wide'] .app-shell.mac) .update-notice {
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
  .text {
    display: grid;
    gap: 3px;
    min-width: 0;
  }
  .text b {
    font-size: var(--text-lg);
    font-weight: 600;
  }
  .text span {
    color: var(--secondary);
    font-size: var(--text-md);
  }
  .buttons {
    display: flex;
    gap: var(--space-3);
    flex-wrap: wrap;
  }
  .percent {
    color: var(--secondary);
    font-size: var(--text-md);
    font-variant-numeric: tabular-nums;
  }
  .buttons :global(.button) {
    min-height: 0;
    padding: var(--space-3) 11px;
    font-weight: 500;
    white-space: nowrap;
  }
  .buttons :global(.button:hover:not(:disabled)) {
    background: var(--panel);
  }
  .buttons :global(.button.primary) {
    border-color: var(--border);
    box-shadow: none;
  }
  .buttons :global(.button.primary:disabled) {
    background: var(--accent);
    color: var(--on-accent);
  }
  @keyframes arrive {
    from {
      opacity: 0;
      transform: translateY(-8px) scale(0.98);
    }
  }
  @media (prefers-reduced-motion: reduce) {
    .update-notice {
      animation: none;
    }
  }
</style>
