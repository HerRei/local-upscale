<script lang="ts">
  import OpenerFeedback from './OpenerFeedback.svelte';
  import Progress from './Progress.svelte';
  import HelpTip from './HelpTip.svelte';
  import * as api from './lib/api';
  import {
    engineErrorActions,
    engineListRows,
    engineUsable,
    isGpuBackend,
    plainEngineError,
    type EngineErrorActions,
    type EngineListRow,
  } from './lib/engines';
  import { SingleDownloadLine } from './lib/downloadProgress';
  import { formatBytes } from './lib/format';
  import { modal } from './lib/modal';
  import type { EngineManagerSnapshot, FeedUnreachableError } from './lib/types';

  export let engines: EngineManagerSnapshot;
  export let processing = false;
  export let actionBusy = false;
  export let refreshingCatalog = false;
  export let errorMessage = '';
  export let errorBackend = '';
  export let errorAction: 'download' | 'use' | 'remove' | 'verify' | '' = '';
  export let errorUnreachable: FeedUnreachableError | null = null;
  export let verifiedBackend = '';
  export let onClose: () => void;
  export let onRefreshCatalog: () => void;
  export let onDownload: (backend: string) => void;
  export let onCancelDownload: () => void;
  export let onUse: (backend: string) => void;
  export let onVerify: (id: string) => void = () => {};
  export let onRemove: (id: string) => void;
  export let onImport: () => void;
  export let onDismissError: (() => void) | undefined = undefined;
  export let onOpenPortableDownload: (url: string) => Promise<void> | void = (url) =>
    api.openDownloadPage(url);

  let dismissedKeys: Record<string, string> = {};
  let linkError: unknown = null;
  let linkErrorScope = '';

  function unreachableKey(actions: EngineErrorActions): string {
    return `${actions.hosts.join('|')}|${actions.portableUrl}`;
  }

  function isDismissed(
    dismissed: Record<string, string>,
    scope: string,
    actions: EngineErrorActions | null,
  ): boolean {
    return Boolean(actions && dismissed[scope] === unreachableKey(actions));
  }

  function dismissScope(scope: string, actions: EngineErrorActions): void {
    dismissedKeys = { ...dismissedKeys, [scope]: unreachableKey(actions) };
    if (linkErrorScope === scope) {
      linkError = null;
      linkErrorScope = '';
    }
    onDismissError?.();
  }

  function clearScopeDismissal(scope: string): void {
    if (scope in dismissedKeys) {
      const next = { ...dismissedKeys };
      delete next[scope];
      dismissedKeys = next;
    }
    if (linkErrorScope === scope) {
      linkError = null;
      linkErrorScope = '';
    }
  }

  async function openPortable(url: string, scope: string): Promise<void> {
    linkError = null;
    linkErrorScope = scope;
    try {
      await onOpenPortableDownload(url);
    } catch (caught) {
      linkError = caught;
      linkErrorScope = scope;
    }
  }

  $: rows = engineListRows(engines);
  $: download = engines.download;
  $: downloadInProgress =
    download.stage === 'downloading' ||
    download.stage === 'installing' ||
    download.stage === 'handshaking';
  $: busy = actionBusy || downloadInProgress;
  $: lockClose = actionBusy || download.stage === 'installing' || download.stage === 'handshaking';
  $: rawActiveError =
    errorUnreachable ??
    (errorMessage || (download.stage === 'error' && download.error ? download.error : ''));
  $: activeUnreachable = engineErrorActions(rawActiveError);
  $: activeError = errorMessage
    ? activeUnreachable
      ? plainEngineError(rawActiveError)
      : errorMessage
    : download.stage === 'error' && download.error
      ? plainEngineError(download.error)
      : '';
  $: failingBackend = errorMessage
    ? errorBackend
    : errorUnreachable
      ? errorBackend
      : download.stage === 'error' && download.error
        ? download.backend
        : '';
  $: failingAction = errorMessage || errorUnreachable ? errorAction || 'download' : 'download';
  $: rowMatchedError = Boolean(
    activeError && failingBackend && rows.some((row) => row.backend === failingBackend),
  );
  $: catalogUnreachableRaw = engines.catalog_error
    ? engineErrorActions(engines.catalog_error)
    : null;
  $: catalogUnreachable =
    catalogUnreachableRaw && !isDismissed(dismissedKeys, 'catalog', catalogUnreachableRaw)
      ? catalogUnreachableRaw
      : null;
  $: dialogUnreachableRaw = !rowMatchedError ? activeUnreachable : null;
  $: dialogUnreachable =
    dialogUnreachableRaw &&
    !isDismissed(dismissedKeys, 'dialog', dialogUnreachableRaw) &&
    (!catalogUnreachable ||
      unreachableKey(dialogUnreachableRaw) !== unreachableKey(catalogUnreachable))
      ? dialogUnreachableRaw
      : null;
  $: dialogError = activeError && !rowMatchedError && !dialogUnreachableRaw ? activeError : '';
  const downloadLine = new SingleDownloadLine();
  $: downloadDetailText = downloadLine.update(
    download.stage === 'downloading' && Boolean(download.backend),
    download.backend,
    download.downloaded,
    download.total,
    performance.now() / 1000,
  );

  function rowMeta(row: EngineListRow, verified: string): string {
    if (row.unavailable) return 'Unavailable on this computer';
    return [
      row.sizeBytes > 0 ? formatBytes(row.sizeBytes) : '',
      row.installedEntry?.needs_reinstall
        ? 'Needs reinstall'
        : row.installedEntry?.awaiting_file_list
          ? 'Waiting for its file list'
          : row.bundled
            ? 'Built in'
            : row.installed
              ? row.active
                ? ''
                : 'Installed'
              : 'Not installed',
      verified === row.backend && engineUsable(row.installedEntry) ? 'Verified' : '',
    ]
      .filter(Boolean)
      .join(' · ');
  }

  function handleClose(): void {
    if (!lockClose) onClose();
  }

  function handleBackdrop(event: MouseEvent): void {
    if (event.target === event.currentTarget) handleClose();
  }
</script>

<div class="modal-backdrop" role="presentation" on:click={handleBackdrop}>
  <div
    class="modal engine-modal"
    role="dialog"
    aria-modal="true"
    aria-labelledby="engine-dialog-title"
    tabindex="-1"
    use:modal={handleClose}
  >
    <h2 id="engine-dialog-title">Engine</h2>
    <p class="engine-intro">
      {#if engines.recommendation.cuda_unavailable_reason}
        {engines.recommendation.cuda_unavailable_reason}
      {:else if engines.recommendation.adapter_name && isGpuBackend(engines.recommendation.backend)}
        Detected graphics card: {engines.recommendation.adapter_name}.
      {:else}
        Choose the engine LocalSR uses on this computer.
      {/if}
      <HelpTip
        label="Engine"
        text="NVIDIA CUDA is fastest on NVIDIA cards. DirectML runs on AMD, Intel, and NVIDIA cards on Windows, and CPU runs everywhere at the slowest speed."
      />
    </p>

    {#if processing}
      <p class="inline-warning" role="status">
        Finish or cancel active jobs before changing the inference engine.
      </p>
    {/if}

    {#if refreshingCatalog}
      <p class="engine-status-line" role="status">Checking available engines…</p>
    {:else if catalogUnreachable}
      <div class="download-error engine-unreachable-block">
        <div class="engine-unreachable-copy" role="alert">
          <p class="engine-unreachable-head">{catalogUnreachable.headline}</p>
          <p class="engine-unreachable-detail">{catalogUnreachable.detail}</p>
        </div>
        {#if linkError && linkErrorScope === 'catalog'}
          <OpenerFeedback error={linkError} kind="link" />
        {/if}
        <div class="engine-unreachable-actions">
          <button
            type="button"
            class="button primary compact"
            disabled={busy || processing}
            on:click={() => {
              clearScopeDismissal('catalog');
              onRefreshCatalog();
            }}>Try again</button
          >
          <button
            type="button"
            class="button compact"
            title={catalogUnreachable.portableTitle}
            on:click={() => void openPortable(catalogUnreachable.portableUrl, 'catalog')}
            >Portable download</button
          >
          <button
            type="button"
            class="button compact"
            on:click={() => dismissScope('catalog', catalogUnreachable)}>Not now</button
          >
        </div>
      </div>
    {:else if engines.catalog_error && !catalogUnreachableRaw}
      <p class="engine-error" role="alert">{plainEngineError(engines.catalog_error)}</p>
    {/if}

    <ul class="engine-list" aria-label="Available engines">
      {#each rows as row (row.backend)}
        {@const rowScope = `row:${row.backend}`}
        {@const rowDownloading = downloadInProgress && download.backend === row.backend}
        {@const rowUnreachableRaw =
          !rowDownloading && failingBackend === row.backend && failingAction === 'download'
            ? activeUnreachable
            : null}
        {@const rowUnreachableDismissed = isDismissed(dismissedKeys, rowScope, rowUnreachableRaw)}
        {@const rowUnreachable =
          rowUnreachableRaw && !rowUnreachableDismissed ? rowUnreachableRaw : null}
        {@const rowError =
          !rowDownloading && failingBackend === row.backend && !rowUnreachableRaw
            ? activeError
            : ''}
        {@const meta = rowMeta(row, rowError || rowUnreachable ? '' : verifiedBackend)}
        <li
          class="engine-item"
          class:active={row.active}
          class:unreachable={Boolean(rowUnreachable)}
        >
          <div class="engine-item-main">
            <div class="engine-item-head">
              <strong>{row.label}</strong>
              {#if row.recommended}
                <span class="engine-badge recommended">Recommended</span>
              {/if}
              {#if row.active}
                <span class="engine-badge active">Active</span>
              {/if}
            </div>
            {#if !rowDownloading && meta}
              <div class="engine-item-meta">
                <span>{meta}</span>
              </div>
            {/if}
            {#if rowDownloading}
              <Progress
                class="download-progress"
                gap="var(--space-3)"
                value={download.downloaded / (download.total || 1)}
                label="Engine download"
              />
              <p class="engine-progress-label" role="status">
                {#if download.stage === 'downloading'}
                  {downloadDetailText || 'Downloading…'}
                {:else if download.stage === 'installing'}
                  Unpacking and verifying engine…
                {:else}
                  Checking engine startup…
                {/if}
              </p>
            {:else if rowUnreachable}
              <div class="download-error engine-unreachable-copy" role="alert">
                <p class="engine-unreachable-head">{rowUnreachable.headline}</p>
                <p class="engine-unreachable-detail">{rowUnreachable.detail}</p>
              </div>
              {#if linkError && linkErrorScope === rowScope}
                <OpenerFeedback error={linkError} kind="link" />
              {/if}
            {:else if rowError}
              <p class="download-error" role="alert">{rowError}</p>
            {:else if !row.unavailable && row.installedEntry?.awaiting_file_list}
              <p class="engine-item-note">
                {row.bundledRunsMeanwhile
                  ? 'LocalSR checks this engine against its signed file list before it uses it; until then it runs the engine that came with the app.'
                  : 'LocalSR checks this engine against its signed file list before it starts it.'}
                Choose Check again while online, or Download to install it again. Offline, import this
                version's engine package with its .engine-files.json (Import engine from file…).
              </p>
              {#if row.installedEntry.file_list_error}
                <p class="download-error" role="alert">{row.installedEntry.file_list_error}</p>
              {/if}
            {/if}
          </div>
          <div class="engine-item-actions">
            {#if rowDownloading}
              {#if download.stage === 'downloading'}
                <button type="button" class="button compact" on:click={onCancelDownload}
                  >Cancel</button
                >
              {/if}
            {:else if rowUnreachable}
              <button
                type="button"
                class={row.recommended ? 'button primary compact' : 'button compact'}
                disabled={busy || processing || (!engines.configured && !row.catalogEntry)}
                on:click={() => {
                  clearScopeDismissal(rowScope);
                  onDownload(row.backend);
                }}>Try again</button
              >
              <button
                type="button"
                class="button compact"
                title={rowUnreachable.portableTitle}
                on:click={() => void openPortable(rowUnreachable.portableUrl, rowScope)}
                >Portable download</button
              >
              <button
                type="button"
                class="button compact"
                on:click={() => dismissScope(rowScope, rowUnreachable)}>Not now</button
              >
            {:else if !row.installed}
              <button
                type="button"
                class={row.recommended ? 'button primary compact' : 'button compact'}
                disabled={busy || processing || (!engines.configured && !row.catalogEntry)}
                on:click={() => {
                  clearScopeDismissal(rowScope);
                  onDownload(row.backend);
                }}>{rowError ? 'Try again' : 'Download'}</button
              >
            {:else}
              {#if !row.unavailable && row.installedEntry?.awaiting_file_list}
                <button
                  type="button"
                  class="button compact"
                  disabled={busy || processing || refreshingCatalog || !engines.configured}
                  on:click={onRefreshCatalog}>Check again</button
                >
                <button
                  type="button"
                  class="button compact"
                  disabled={busy || processing || (!engines.configured && !row.catalogEntry)}
                  on:click={() => onDownload(row.backend)}
                  >{rowError && failingAction === 'download' ? 'Try again' : 'Download'}</button
                >
              {:else if !row.active && !row.unavailable}
                <button
                  type="button"
                  class="button compact"
                  disabled={busy || processing}
                  on:click={() =>
                    row.installedEntry?.needs_reinstall
                      ? onDownload(row.backend)
                      : onUse(row.backend)}
                  >{rowError && failingAction === 'use' ? 'Try again' : 'Use'}</button
                >
              {/if}
              {#if !row.unavailable && row.installedEntry && !row.bundled && engineUsable(row.installedEntry)}
                {@const verifyId = row.installedEntry.id}
                <button
                  type="button"
                  class="link-button"
                  aria-label={`Verify ${row.label}`}
                  disabled={busy || processing}
                  on:click={() => onVerify(verifyId)}
                  >{rowError && failingAction === 'verify' ? 'Try again' : 'Verify'}</button
                >
              {/if}
              {#if row.removable && row.installedEntry}
                {@const removeId = row.installedEntry.id}
                <button
                  type="button"
                  class="link-button danger"
                  disabled={busy || processing}
                  on:click={() => onRemove(removeId)}
                  >{rowError && failingAction === 'remove' ? 'Try again' : 'Remove'}</button
                >
              {/if}
            {/if}
          </div>
        </li>
      {/each}
    </ul>

    {#if !engines.catalog.length && !refreshingCatalog && engines.configured}
      <div class="engine-refresh-row">
        <button type="button" class="link-button" disabled={busy} on:click={onRefreshCatalog}
          >Refresh available engines</button
        >
      </div>
    {/if}

    {#if dialogUnreachable}
      <div class="download-error engine-unreachable-block">
        <div class="engine-unreachable-copy" role="alert">
          <p class="engine-unreachable-head">{dialogUnreachable.headline}</p>
          <p class="engine-unreachable-detail">{dialogUnreachable.detail}</p>
        </div>
        {#if linkError && linkErrorScope === 'dialog'}
          <OpenerFeedback error={linkError} kind="link" />
        {/if}
        <div class="engine-unreachable-actions">
          <button
            type="button"
            class="button primary compact"
            disabled={busy || processing}
            on:click={() => {
              clearScopeDismissal('dialog');
              onRefreshCatalog();
            }}>Try again</button
          >
          <button
            type="button"
            class="button compact"
            title={dialogUnreachable.portableTitle}
            on:click={() => void openPortable(dialogUnreachable.portableUrl, 'dialog')}
            >Portable download</button
          >
          <button
            type="button"
            class="button compact"
            on:click={() => dismissScope('dialog', dialogUnreachable)}>Not now</button
          >
        </div>
      </div>
    {:else if dialogError}
      <p class="engine-error" role="alert">{dialogError}</p>
    {/if}

    <div class="engine-dialog-footer">
      <div class="engine-import-group">
        <button type="button" class="button" disabled={busy || processing} on:click={onImport}
          >Import engine from file…</button
        >
        <HelpTip
          label="Import engine"
          text="Pick a downloaded .engine-payload.json file with its .part and .sig files kept in the same folder."
        />
      </div>
      <button type="button" class="button" disabled={lockClose} on:click={handleClose}>Close</button
      >
    </div>
  </div>
</div>
