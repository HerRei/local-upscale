<script lang="ts">
  import { tick } from 'svelte';
  import { cudaUnavailableText } from './lib/backendText';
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
  import { t, type Translator } from './lib/i18n';
  import Dialog from './Dialog.svelte';
  import InlineMessage from './InlineMessage.svelte';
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
  let confirmingRemoveId = '';
  let cancelRemoveBtn: HTMLButtonElement | undefined;
  let removeTriggerEl: HTMLElement | null = null;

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
  $: recommendedActive = rows.some((row) => row.recommended && row.active);
  $: if (
    confirmingRemoveId &&
    !rows.some((row) => row.removable && row.installedEntry?.id === confirmingRemoveId)
  ) {
    confirmingRemoveId = '';
    removeTriggerEl = null;
  }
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
  $: activeUnreachable = engineErrorActions(rawActiveError, $t);
  $: activeError = errorMessage
    ? activeUnreachable
      ? plainEngineError(rawActiveError, $t)
      : errorMessage
    : download.stage === 'error' && download.error
      ? plainEngineError(download.error, $t)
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
    ? engineErrorActions(engines.catalog_error, $t)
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
    { tr: $t },
  );

  function rowMeta(row: EngineListRow, verified: string, tr: Translator): string {
    if (row.unavailable) return tr('engine.meta.unavailable');
    return [
      row.sizeBytes > 0 ? formatBytes(row.sizeBytes) : '',
      row.installedEntry?.needs_reinstall
        ? tr('engine.meta.needsReinstall')
        : row.installedEntry?.awaiting_file_list
          ? tr('engine.meta.awaitingFileList')
          : row.bundled
            ? tr('engine.meta.builtIn')
            : row.installed
              ? row.active
                ? ''
                : tr('engine.meta.installed')
              : tr('engine.meta.notInstalled'),
      verified === row.backend && engineUsable(row.installedEntry)
        ? tr('engine.meta.verified')
        : '',
    ]
      .filter(Boolean)
      .join(' · ');
  }

  async function askRemove(id: string, event?: MouseEvent): Promise<void> {
    if (busy || processing) return;
    removeTriggerEl = (event?.currentTarget as HTMLElement | null) ?? null;
    confirmingRemoveId = id;
    await tick();
    cancelRemoveBtn?.focus({ focusVisible: true } as FocusOptions);
  }

  function cancelRemove(): void {
    confirmingRemoveId = '';
    const trigger = removeTriggerEl;
    removeTriggerEl = null;
    void tick().then(() => {
      if (trigger?.isConnected) {
        trigger.focus({ focusVisible: true } as FocusOptions);
      }
    });
  }

  function confirmRemove(id: string): void {
    if (busy || processing) return;
    confirmingRemoveId = '';
    removeTriggerEl = null;
    onRemove(id);
  }

  function handleEscape(): void {
    if (confirmingRemoveId) {
      cancelRemove();
      return;
    }
    handleClose();
  }

  function handleClose(): void {
    if (!lockClose) onClose();
  }
</script>

<Dialog
  dialogClass="engine-modal"
  titleId="engine-dialog-title"
  closeOnScrim
  canClose={!lockClose}
  dirty={Boolean(confirmingRemoveId)}
  onClose={handleEscape}
>
  <h2 id="engine-dialog-title">{$t('settings.performance.engine.label')}</h2>
  <p class="engine-intro">
    {#if engines.recommendation.cuda_unavailable_reason}
      {cudaUnavailableText(engines.recommendation.cuda_unavailable_reason, recommendedActive, $t)}
    {:else if engines.recommendation.adapter_name && isGpuBackend(engines.recommendation.backend)}
      {$t('engine.dialog.detectedGpu', { name: engines.recommendation.adapter_name })}
    {:else}
      {$t('engine.dialog.intro')}
    {/if}
    <HelpTip label={$t('settings.performance.engine.label')} text={$t('engine.dialog.helpTip')} />
  </p>

  {#if processing}
    <p class="inline-warning" role="status">{$t('engine.dialog.processingWarning')}</p>
  {/if}

  {#if refreshingCatalog}
    <p class="engine-status-line" role="status">{$t('engine.dialog.checkingCatalog')}</p>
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
          }}
        >
          {$t('common.tryAgain')}
        </button>
        <button
          type="button"
          class="button compact"
          title={catalogUnreachable.portableTitle}
          on:click={() => void openPortable(catalogUnreachable.portableUrl, 'catalog')}
        >
          {$t('common.portableDownload')}
        </button>
        <button
          type="button"
          class="button compact"
          on:click={() => dismissScope('catalog', catalogUnreachable)}
        >
          {$t('common.notNow')}
        </button>
      </div>
    </div>
  {:else if engines.catalog_error && !catalogUnreachableRaw}
    <div class="engine-error">
      <InlineMessage
        raw={engines.catalog_error}
        message={plainEngineError(engines.catalog_error, $t)}
      />
    </div>
  {/if}

  <ul class="engine-list" aria-label={$t('engine.dialog.availableListAria')}>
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
        !rowDownloading && failingBackend === row.backend && !rowUnreachableRaw ? activeError : ''}
      {@const meta = rowMeta(row, rowError || rowUnreachable ? '' : verifiedBackend, $t)}
      {@const rowConfirmingRemove = Boolean(
        !rowDownloading &&
        !rowUnreachable &&
        row.removable &&
        row.installedEntry &&
        confirmingRemoveId === row.installedEntry.id,
      )}
      <li
        class="engine-item"
        class:active={row.active}
        class:unreachable={Boolean(rowUnreachable)}
        class:confirming-remove={rowConfirmingRemove}
      >
        <div class="engine-item-main">
          <div class="engine-item-head">
            <strong>{row.label}</strong>
            {#if row.recommended}
              <span class="engine-badge recommended">{$t('engine.badge.recommended')}</span>
            {/if}
            {#if row.active}
              <span class="engine-badge active">{$t('engine.badge.active')}</span>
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
              label={$t('engine.download.progressAria')}
            />
            <p class="engine-progress-label" role="status">
              {#if download.stage === 'downloading'}
                {downloadDetailText || $t('common.downloadingEllipsis')}
              {:else if download.stage === 'installing'}
                {$t('engine.download.unpacking')}
              {:else}
                {$t('engine.download.checkingStartup')}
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
                ? $t('engine.fileListNote.bundledRuns')
                : $t('engine.fileListNote.generic')}
            </p>
            {#if row.installedEntry.file_list_error}
              <p class="download-error" role="alert">{row.installedEntry.file_list_error}</p>
            {/if}
          {/if}
          {#if rowConfirmingRemove}
            <p class="recipe-question engine-remove-question">
              <b>{$t('modelLibrary.remove.confirmTitle', { name: row.label })}</b>
              <span>
                {row.sizeBytes > 0
                  ? $t('modelLibrary.remove.confirmNote', { size: formatBytes(row.sizeBytes) })
                  : $t('engine.remove.confirmNote')}
              </span>
            </p>
          {/if}
        </div>
        <div class="engine-item-actions">
          {#if rowDownloading}
            {#if download.stage === 'downloading'}
              <button type="button" class="button compact" on:click={onCancelDownload}>
                {$t('statusBar.action.cancel')}
              </button>
            {/if}
          {:else if rowUnreachable}
            <button
              type="button"
              class={row.recommended ? 'button primary compact' : 'button compact'}
              disabled={busy || processing || (!engines.configured && !row.catalogEntry)}
              on:click={() => {
                clearScopeDismissal(rowScope);
                onDownload(row.backend);
              }}
            >
              {$t('common.tryAgain')}
            </button>
            <button
              type="button"
              class="button compact"
              title={rowUnreachable.portableTitle}
              on:click={() => void openPortable(rowUnreachable.portableUrl, rowScope)}
            >
              {$t('common.portableDownload')}
            </button>
            <button
              type="button"
              class="button compact"
              on:click={() => dismissScope(rowScope, rowUnreachable)}
            >
              {$t('common.notNow')}
            </button>
          {:else if rowConfirmingRemove && row.installedEntry}
            {@const removeId = row.installedEntry.id}
            <button
              type="button"
              class="button danger compact"
              disabled={busy || processing}
              on:click={() => confirmRemove(removeId)}
            >
              {$t('settings.general.linuxMenu.remove')}
            </button>
            <button
              bind:this={cancelRemoveBtn}
              type="button"
              class="button compact"
              disabled={busy || processing}
              on:click={cancelRemove}
            >
              {$t('statusBar.action.cancel')}
            </button>
          {:else if !row.installed}
            <button
              type="button"
              class={row.recommended ? 'button primary compact' : 'button compact'}
              disabled={busy || processing || (!engines.configured && !row.catalogEntry)}
              on:click={() => {
                clearScopeDismissal(rowScope);
                onDownload(row.backend);
              }}
            >
              {rowError ? $t('common.tryAgain') : $t('common.download')}
            </button>
          {:else}
            {#if !row.unavailable && row.installedEntry?.awaiting_file_list}
              <button
                type="button"
                class="button compact"
                disabled={busy || processing || refreshingCatalog || !engines.configured}
                on:click={onRefreshCatalog}
              >
                {$t('engine.action.checkAgain')}
              </button>
              <button
                type="button"
                class="button compact"
                disabled={busy || processing || (!engines.configured && !row.catalogEntry)}
                on:click={() => onDownload(row.backend)}
              >
                {rowError && failingAction === 'download'
                  ? $t('common.tryAgain')
                  : $t('common.download')}
              </button>
            {:else if !row.active && !row.unavailable}
              <button
                type="button"
                class="button compact"
                disabled={busy || processing}
                on:click={() =>
                  row.installedEntry?.needs_reinstall
                    ? onDownload(row.backend)
                    : onUse(row.backend)}
              >
                {rowError && failingAction === 'use'
                  ? $t('common.tryAgain')
                  : $t('engine.action.use')}
              </button>
            {/if}
            {#if !row.unavailable && row.installedEntry && !row.bundled && engineUsable(row.installedEntry)}
              {@const verifyId = row.installedEntry.id}
              <button
                type="button"
                class="link-button"
                aria-label={$t('engine.action.verifyAria', { label: row.label })}
                disabled={busy || processing}
                on:click={() => onVerify(verifyId)}
              >
                {rowError && failingAction === 'verify'
                  ? $t('common.tryAgain')
                  : $t('engine.action.verify')}
              </button>
            {/if}
            {#if row.removable && row.installedEntry}
              {@const removeId = row.installedEntry.id}
              <button
                type="button"
                class="link-button danger"
                disabled={busy || processing}
                on:click={(event) =>
                  rowError && failingAction === 'remove'
                    ? onRemove(removeId)
                    : void askRemove(removeId, event)}
              >
                {rowError && failingAction === 'remove'
                  ? $t('common.tryAgain')
                  : $t('settings.general.linuxMenu.remove')}
              </button>
            {/if}
          {/if}
        </div>
      </li>
    {/each}
  </ul>

  {#if !engines.catalog.length && !refreshingCatalog && engines.configured}
    <div class="engine-refresh-row">
      <button type="button" class="link-button" disabled={busy} on:click={onRefreshCatalog}>
        {$t('engine.action.refreshAvailable')}
      </button>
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
          }}
        >
          {$t('common.tryAgain')}
        </button>
        <button
          type="button"
          class="button compact"
          title={dialogUnreachable.portableTitle}
          on:click={() => void openPortable(dialogUnreachable.portableUrl, 'dialog')}
        >
          {$t('common.portableDownload')}
        </button>
        <button
          type="button"
          class="button compact"
          on:click={() => dismissScope('dialog', dialogUnreachable)}
        >
          {$t('common.notNow')}
        </button>
      </div>
    </div>
  {:else if dialogError}
    <div class="engine-error"><InlineMessage raw={dialogError} /></div>
  {/if}

  <div class="engine-dialog-footer">
    <div class="engine-import-group">
      <button type="button" class="button" disabled={busy || processing} on:click={onImport}>
        {$t('engine.action.importFromFile')}
      </button>
      <HelpTip label={$t('engine.import.helpLabel')} text={$t('engine.import.helpTip')} />
    </div>
    <button type="button" class="button" disabled={lockClose} on:click={handleClose}>
      {$t('common.close')}
    </button>
  </div>
</Dialog>
