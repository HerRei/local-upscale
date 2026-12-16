<script lang="ts">
  import OpenerFeedback from './OpenerFeedback.svelte';
  import Progress from './Progress.svelte';
  import { onMount } from 'svelte';
  import * as api from './lib/api';
  import InlineMessage from './InlineMessage.svelte';
  import { SingleDownloadLine } from './lib/downloadProgress';
  import { engineErrorActions } from './lib/engines';
  import { modal } from './lib/modal';
  import { normalizeUpdateError, updateDialogOpen, updateError, updateState } from './lib/updates';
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
    engineErrorActions(error) ??
    (status.stage === 'error' ? engineErrorActions(status.message) : null);
  $: unreachableKey = unreachable
    ? `${unreachable.hosts.join('|')}|${unreachable.portableUrl}`
    : '';
  $: showUnreachable = Boolean(unreachable && unreachableKey !== dismissedUnreachableKey);
  $: statusMessage =
    status.stage === 'error' && engineErrorActions(status.message) ? '' : status.message;
  $: inProgress = working || ['checking', 'downloading', 'installing'].includes(status.stage);
  $: recoveryPending =
    Boolean(status.recovery_restart_required) ||
    (status.stage === 'error' && status.message.includes('restart LocalSR'));
  $: sizeText = status.size ? `${(status.size / 1024 ** 2).toFixed(1)} MB` : '';
  $: downloadDetailText = downloadLine.update(
    status.stage === 'downloading',
    status.version,
    status.downloaded,
    status.size,
    performance.now() / 1000,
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
  <div class="update-backdrop">
    <div
      class="update-dialog"
      role="dialog"
      aria-modal="true"
      aria-labelledby="update-title"
      tabindex="-1"
      use:modal={closePanel}
    >
      <h2 id="update-title">Software update</h2>
      {#if status.managed_by_store}
        <p>
          Settings, recipes and downloaded models are kept. LocalSR backs up your profile on the
          first launch of a new version.
        </p>
      {:else}
        {#if status.portable}
          <p>
            This is a portable copy, so LocalSR does not replace it by itself. To update: download
            the new zip, unpack it, quit LocalSR, and move the folder {portableFolder} from this folder
            into the new one. Your settings, recipes, queue, models and engines are in {portableFolder}.
            LocalSR backs up your profile on the first launch of the new version.
          </p>
        {:else}
          <p>
            Settings, recipes and downloaded models are kept. LocalSR backs up your profile before
            installation.
          </p>
        {/if}
        <label for="update-channel">Release channel</label>
        <select
          id="update-channel"
          bind:value={channel}
          on:change={() => run(api.discardUpdate)}
          disabled={inProgress || status.stage === 'downloaded' || recoveryPending}
          ><option value="stable">Stable</option><option value="beta">Beta</option></select
        >
      {/if}
      {#if status.target}<p class="detail">
          Installed build: {status.target}{status.portable ? ' · portable copy' : ''}
        </p>{/if}
      <p class="detail">
        This software uses libraries from the FFmpeg project under the LGPLv2.1. LocalSR does not
        own FFmpeg. LocalSR is free software under the GNU AGPL v3 with the additional terms in
        LICENSE-EXCEPTIONS, and comes with no warranty. Corresponding source, build instructions and
        third-party notices are published with each download.
      </p>
      <p role="status">{statusMessage}</p>
      {#if status.version}<h3>{sizeText ? `${status.version} · ${sizeText}` : status.version}</h3>
        <p class="notes">{status.notes}</p>{/if}
      {#if status.stage === 'downloading'}<Progress
          value={status.downloaded / (status.size || 1)}
          label="Update download"
        />
        <p>{downloadDetailText || 'Downloading…'}</p>{/if}
      {#if processing}<p class="notice">
          {status.managed_by_store
            ? 'Finish or cancel your queue before opening Microsoft Store updates.'
            : 'Finish or cancel your queue before installation. You can check for and download an update meanwhile.'}
        </p>{/if}
      {#if status.settings_recovery}
        <div class="notice">
          <strong>Recover unreadable settings</strong>
          <p>
            Keep the original file as a recovery copy and start with defaults. Existing model files
            and media are kept. Your original recipes remain in the recovery file for manual
            recovery.
          </p>
          <label
            ><input type="checkbox" bind:checked={recoveryConfirmed} /> Preserve the original and use
            default settings</label
          ><button
            class="button"
            disabled={processing || working || !recoveryConfirmed}
            on:click={() => run(api.recoverUpdateSettings)}>Recover settings</button
          >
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
              on:click={retryUnreachable}>Try again</button
            >
            <button
              type="button"
              class="button compact"
              title={unreachable.portableTitle}
              on:click={() => void openPortable(unreachable.portableUrl)}>Portable download</button
            >
            <button type="button" class="button compact" on:click={dismissUnreachable}
              >Not now</button
            >
          </div>
        </div>
      {:else if error && !unreachable}<InlineMessage raw={error} />{/if}
      <div class="update-actions">
        {#if status.managed_by_store}<button
            class="button primary"
            disabled={processing || working}
            on:click={() => run(api.openStoreUpdates)}>Open Microsoft Store updates</button
          >
        {:else if showUnreachable}
          <!-- Try again, Portable download, and Not now sit in the unreachable block above. -->
        {:else if status.stage === 'downloading'}<button
            class="button"
            on:click={() => api.cancelUpdate().catch((e) => updateError.set(String(e)))}
            >Cancel download</button
          >
        {:else if status.stage === 'downloaded'}<button
            class="button"
            disabled={inProgress}
            on:click={() => run(api.discardUpdate)}>Discard download</button
          ><button
            class="button primary"
            disabled={processing || inProgress || status.settings_recovery}
            on:click={() => run(api.installUpdate)}>Install and restart</button
          >
        {:else if status.stage === 'available' && (status.managed_by_package_manager || status.portable)}<button
            class="button primary"
            on:click={() => run(api.openDownloadPage)}>Open download page</button
          >
        {:else if status.stage === 'available'}<button
            class="button primary"
            disabled={inProgress}
            on:click={() => run(api.downloadUpdate, 'download')}
            >Download update · {sizeText}</button
          >
        {:else}<button
            class="button primary"
            disabled={!status.configured || inProgress || recoveryPending}
            on:click={() => run(() => api.checkUpdate(channel), 'check')}
            >{working ? 'Checking…' : 'Check for updates'}</button
          >{/if}
        <button
          class="button"
          disabled={status.stage === 'installing'}
          on:click={() => updateDialogOpen.set(false)}>Close</button
        >
      </div>
    </div>
  </div>
{/if}

<style>
  .update-backdrop {
    position: fixed;
    inset: 0;
    z-index: 110;
    background: var(--backdrop-strong);
    display: grid;
    place-items: center;
    padding: var(--space-7);
  }
  /* Matches the app's other dialogs (.modal in styles.css). */
  .update-dialog {
    width: min(560px, 100%);
    max-height: 85vh;
    overflow: auto;
    background: var(--dialog-bg);
    padding: 20px;
    border: 1px solid var(--surface-border);
    border-radius: var(--radius-surface);
    box-shadow: 0 24px 80px var(--shadow-modal);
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
  p {
    margin: 0 0 10px;
    color: var(--secondary);
    line-height: 1.5;
  }
  label {
    display: block;
    margin-top: var(--space-5);
  }
  .detail {
    font-size: var(--text-md);
    color: var(--dialog-muted-text);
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
  .update-unreachable-head,
  .update-unreachable-detail {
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
