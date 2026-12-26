<script lang="ts">
  import OpenerFeedback from './OpenerFeedback.svelte';
  import Progress from './Progress.svelte';
  import { onMount } from 'svelte';
  import * as api from './lib/api';
  import InlineMessage from './InlineMessage.svelte';
  import { SingleDownloadLine } from './lib/downloadProgress';
  import { backendDetail } from './lib/backendText';
  import { engineErrorActions } from './lib/engines';
  import { formatNumber, t } from './lib/i18n';
  import Dialog from './Dialog.svelte';
  import {
    invalidateUpdateAttempt,
    normalizeUpdateError,
    updateDialogOpen,
    updateError,
    updateState,
  } from './lib/updates';
  export let processing = false;
  /** A portable copy's data folder name, from the snapshot; the paragraph names it. */
  export let portableFolder = '';
  export let onOpenPortableDownload: (url: string) => Promise<void> | void = (url) =>
    api.openDownloadPage(url);
  let channel = 'beta';
  let working = false;
  let recoveryConfirmed = false;
  let lastAttempt: 'check' | 'download' = 'check';
  let linkError: unknown = null;
  let dismissedUnreachableKey = '';
  const downloadLine = new SingleDownloadLine();
  $: status = $updateState;
  $: error = $updateError;
  $: unreachable =
    engineErrorActions(error, $t) ??
    (status.stage === 'error' ? engineErrorActions(status.message, $t) : null);
  $: unreachableKey = unreachable
    ? `${unreachable.hosts.join('|')}|${unreachable.portableUrl}`
    : '';
  $: showUnreachable = Boolean(unreachable && unreachableKey !== dismissedUnreachableKey);
  $: statusMessage =
    status.stage === 'error' && engineErrorActions(status.message, $t)
      ? ''
      : backendDetail(status.message ?? '', $t);
  $: inProgress = working || ['checking', 'downloading', 'installing'].includes(status.stage);
  $: recoveryPending =
    Boolean(status.recovery_restart_required) ||
    (status.stage === 'error' && (status.message ?? '').includes('restart LocalSR'));
  $: sizeText = status.size
    ? `${formatNumber(Number((status.size / 1024 ** 2).toFixed(1)), {
        minimumFractionDigits: 1,
        maximumFractionDigits: 1,
        useGrouping: false,
      })} MB`
    : '';
  $: downloadDetailText = downloadLine.update(
    status.stage === 'downloading',
    status.version,
    status.downloaded,
    status.size,
    performance.now() / 1000,
    { tr: $t },
  );
  onMount(() => {
    let unsubscribe: (() => void) | undefined;
    let disposed = false;
    void api
      .updateStatus()
      .then((value) => {
        if (!disposed) {
          updateState.set(value);
          channel = value.channel || channel;
        }
      })
      .catch(() => {});
    void api
      .listenForUpdates((value) => updateState.set(value))
      .then((stop) => {
        if (disposed) stop();
        else unsubscribe = stop;
      })
      .catch(() => {});
    return () => {
      disposed = true;
      unsubscribe?.();
    };
  });
  // Close is off while an update installs, and so is Escape.
  function closePanel(): void {
    if (status.stage !== 'installing') updateDialogOpen.set(false);
  }
  async function run(action: () => Promise<unknown>, attemptKind?: 'check' | 'download') {
    if (working) return;
    invalidateUpdateAttempt();
    if (attemptKind) lastAttempt = attemptKind;
    working = true;
    dismissedUnreachableKey = '';
    linkError = null;
    updateError.set('');
    try {
      await action();
      updateState.set(await api.updateStatus());
    } catch (e) {
      updateError.set(normalizeUpdateError(e));
      updateState.update((current) => ({
        ...current,
        stage:
          current.stage === 'installing'
            ? 'downloaded'
            : current.stage === 'checking'
              ? 'idle'
              : current.stage,
      }));
    } finally {
      working = false;
    }
  }

  // The channel is saved when it is chosen: an update of the other channel is discarded first,
  // and the next launch checks the chosen channel even when no check ran (bug hunt F7).
  async function changeChannel(chosen: string): Promise<void> {
    await api.discardUpdate();
    await api.setUpdateChannel(chosen);
  }

  function cancelDownload(): void {
    invalidateUpdateAttempt();
    void api.cancelUpdate().catch((e) => updateError.set(normalizeUpdateError(e)));
  }

  function retryUnreachable(): void {
    if (lastAttempt === 'download' || status.stage === 'available') {
      void run(api.downloadUpdate, 'download');
    } else {
      void run(() => api.checkUpdate(channel), 'check');
    }
  }

  function dismissUnreachable(): void {
    dismissedUnreachableKey = unreachableKey;
    linkError = null;
    updateError.set('');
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

{#if $updateDialogOpen}
  <Dialog
    backdropClass="update-backdrop"
    dialogClass="update-dialog"
    titleId="update-title"
    onClose={closePanel}
  >
    <h2 id="update-title">{$t('settings.privacy.softwareUpdate.label')}</h2>
    {#if status.managed_by_store}
      <p>{$t('update.panel.storeIntro')}</p>
    {:else}
      {#if status.portable}
        <p>{$t('update.panel.portableIntro', { folder: portableFolder })}</p>
      {:else}
        <p>{$t('update.panel.installedIntro')}</p>
      {/if}
      <label for="update-channel">{$t('update.panel.releaseChannel')}</label>
      <select
        id="update-channel"
        bind:value={channel}
        on:change={() => run(() => changeChannel(channel))}
        disabled={inProgress || status.stage === 'downloaded' || recoveryPending}
      >
        <option value="stable">{$t('update.channel.stable')}</option><option value="beta">
          {$t('update.channel.beta')}
        </option>
      </select>
    {/if}
    {#if status.target}<p class="detail">
        {status.portable
          ? $t('update.panel.installedBuildPortable', { target: status.target })
          : $t('update.panel.installedBuild', { target: status.target })}
      </p>{/if}
    <p class="detail">{$t('update.panel.licenceLine')}</p>
    <p role="status">{statusMessage}</p>
    {#if status.version}<h3>{sizeText ? `${status.version} · ${sizeText}` : status.version}</h3>
      <p class="notes">{status.notes}</p>{/if}
    {#if status.stage === 'downloading'}<Progress
        value={status.downloaded / (status.size || 1)}
        label={$t('update.downloadProgressAria')}
      />
      <p>{downloadDetailText || $t('common.downloadingEllipsis')}</p>{/if}
    {#if processing}<p class="notice">
        {status.managed_by_store
          ? $t('update.panel.processingStoreNotice')
          : $t('update.panel.processingNotice')}
      </p>{/if}
    {#if status.settings_recovery}
      <div class="notice">
        <strong>{$t('update.panel.recoveryHeading')}</strong>
        <p>{$t('update.panel.recoveryBody')}</p>
        <label>
          <input type="checkbox" bind:checked={recoveryConfirmed} />
          {$t('update.panel.recoveryConfirm')}
        </label><button
          class="button"
          disabled={processing || working || !recoveryConfirmed}
          on:click={() => run(api.recoverUpdateSettings)}
        >
          {$t('update.panel.recoveryButton')}
        </button>
      </div>
    {/if}
    {#if showUnreachable && unreachable}
      <div class="update-unreachable">
        <div class="update-unreachable-copy" role="alert">
          <p class="update-unreachable-head">{unreachable.headline}</p>
          <p class="update-unreachable-detail">{unreachable.detail}</p>
        </div>
        {#if linkError}
          <OpenerFeedback error={linkError} kind="link" />
        {/if}
        <div class="update-unreachable-actions">
          <button
            type="button"
            class="button primary compact"
            disabled={inProgress || recoveryPending}
            on:click={retryUnreachable}
          >
            {$t('common.tryAgain')}
          </button>
          <button
            type="button"
            class="button compact"
            title={unreachable.portableTitle}
            on:click={() => void openPortable(unreachable.portableUrl)}
          >
            {$t('common.portableDownload')}
          </button>
          <button type="button" class="button compact" on:click={dismissUnreachable}>
            {$t('common.notNow')}
          </button>
        </div>
      </div>
    {:else if error && !unreachable}<InlineMessage raw={error} />{/if}
    <div class="update-actions">
      {#if status.managed_by_store}<button
          class="button primary"
          disabled={processing || working}
          on:click={() => run(api.openStoreUpdates)}
        >
          {$t('update.panel.openStoreUpdates')}
        </button>
      {:else if showUnreachable}
        <!-- Try again, Portable download, and Not now sit in the unreachable block above. -->
      {:else if status.stage === 'downloading'}<button class="button" on:click={cancelDownload}>
          {$t('statusBar.action.cancelDownload', { count: 1 })}
        </button>
      {:else if status.stage === 'downloaded'}<button
          class="button"
          disabled={inProgress}
          on:click={() => run(api.discardUpdate)}
        >
          {$t('update.panel.discardDownload')}
        </button><button
          class="button primary"
          disabled={processing || inProgress || status.settings_recovery}
          on:click={() => run(api.installUpdate)}
        >
          {$t('update.panel.installAndRestart')}
        </button>
      {:else if status.stage === 'available' && (status.managed_by_package_manager || status.portable)}<button
          class="button primary"
          on:click={() => run(api.openDownloadPage)}
        >
          {$t('common.openDownloadPage')}
        </button>
      {:else if status.stage === 'available'}<button
          class="button primary"
          disabled={inProgress}
          on:click={() => run(api.downloadUpdate, 'download')}
        >
          {$t('update.panel.downloadUpdateWithSize', { size: sizeText })}
        </button>
      {:else}<button
          class="button primary"
          disabled={!status.configured || inProgress || recoveryPending}
          on:click={() => run(() => api.checkUpdate(channel), 'check')}
        >
          {working ? $t('update.panel.checking') : $t('update.panel.checkForUpdates')}
        </button>{/if}
      <button
        class="button"
        disabled={status.stage === 'installing'}
        on:click={() => updateDialogOpen.set(false)}
      >
        {$t('common.close')}
      </button>
    </div>
  </Dialog>
{/if}

<style>
  :global(.modal-backdrop.update-backdrop) {
    z-index: 110;
    padding: var(--space-7);
  }
  /* Matches the app's other dialogs (.modal in styles.css). */
  :global(.modal.update-dialog) {
    width: min(560px, 100%);
    max-height: 85vh;
    font-size: var(--text-lg);
  }
  h2 {
    margin: 0 0 9px;
    font-size: calc(16px * var(--ui-scale));
  }
  h3 {
    margin: 14px 0 var(--space-3);
    font-size: var(--text-lg);
  }
  :global(.update-dialog) p {
    margin: 0 0 10px;
    min-width: 0;
    font-size: var(--text-lg);
    color: var(--secondary);
    line-height: 1.5;
    overflow-wrap: anywhere;
  }
  label {
    display: block;
    margin-top: var(--space-5);
  }
  p.detail {
    min-width: 0;
    font-size: var(--text-md);
    color: var(--dialog-muted-text);
    overflow-wrap: anywhere;
  }
  .notes {
    white-space: pre-wrap;
  }
  .update-actions {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-4);
    justify-content: flex-end;
    margin-top: 18px;
  }
  .update-actions .button {
    min-width: 70px;
  }
  .notice {
    background: var(--button-surface);
    border: 1px solid var(--button-border);
    padding: var(--space-5);
    border-radius: var(--radius);
  }
  select {
    margin: var(--space-3) 0 0;
  }
  .notice label {
    display: flex;
    gap: 10px;
    line-height: 1.4;
    margin: var(--space-5) 0;
  }
  .update-unreachable {
    display: grid;
    gap: var(--space-3);
    padding: var(--space-4) var(--space-5);
    border: 1px solid var(--danger-pill-border);
    border-radius: var(--radius);
    background: var(--danger-pill-bg);
    margin: var(--space-4) 0 0;
  }
  .update-unreachable-copy {
    display: grid;
    gap: var(--space-1);
  }
  p.update-unreachable-head,
  p.update-unreachable-detail {
    margin: 0;
    font-size: var(--text-md);
    line-height: 1.4;
  }
  .update-unreachable-head {
    color: var(--danger-text);
  }
  .update-unreachable-detail {
    color: var(--secondary);
  }
  .update-unreachable-actions {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-3);
  }
</style>
