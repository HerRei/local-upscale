<script lang="ts">
  import Progress from './Progress.svelte';
  import { formatBytes } from './lib/format';
  import { fileManagerName, systemPlatform } from './lib/platform';
  import type { StatusBarActions, StatusBarView } from './lib/statusBar';
  import { timeText } from './lib/timeText';

  export let view: StatusBarView;
  export let actions: StatusBarActions;
  export let anchor: HTMLElement | undefined;
  export let button: HTMLButtonElement | undefined;
  export let previewMenuOpen: boolean;
</script>

<footer class="status-bar">
  <div class="status-copy">
    <i class:working={Boolean(view.runtime.active_job_id)}></i>
    <div>
      <strong
        >{view.booting
          ? 'Starting'
          : view.cancelling && view.runtime.active_job_id
            ? 'Stopping…'
            : view.saving
              ? 'Saving the result'
              : view.runtime.active_job_id
                ? view.activeStepTitle || view.runtime.status_title
                : view.downloadStatus
                  ? `${view.downloadStatus.title} · ${Math.round(view.downloadStatus.percent)}%`
                  : !view.preparing && view.downloadFailureLine
                    ? view.downloadFailureLine.title
                    : view.effectiveStatusTitle}{view.runtime.active_job_id &&
        view.runtime.progress > 0 &&
        !view.saving &&
        !view.cancelling
          ? ` · ${Math.round(view.runtime.progress)}%`
          : ''}{view.queuedCount ? ` · ${view.queuedCount} queued` : ''}</strong
      ><span
        class="status-detail"
        role={view.activityDetail
          ? 'status'
          : !view.runtime.active_job_id &&
              !view.downloadStatus &&
              !view.preparing &&
              view.downloadFailureLine
            ? 'alert'
            : view.downloadedNote
              ? 'status'
              : undefined}
        title={view.booting
          ? undefined
          : view.runtime.active_job_id
            ? view.activityDetail ||
              view.visibleStoppedNote ||
              view.idleSummary ||
              view.runningStatusDetail ||
              undefined
            : view.downloadStatus || view.preparing
              ? view.downloadStatus?.names || undefined
              : view.downloadFailureLine
                ? view.downloadFailureLine.tooltip || undefined
                : view.downloadedNote ||
                  view.visibleStoppedNote ||
                  view.idleSummary ||
                  view.effectiveStatusDetail ||
                  undefined}
        >{#if view.booting}Starting the engine…{:else if view.runtime.active_job_id}{view.activityDetail ||
            view.visibleStoppedNote ||
            view.idleSummary ||
            view.runningStatusDetail}{:else if view.downloadStatus || view.preparing}{view.downloadDetailText}{:else if view.downloadFailureLine}{view
            .downloadFailureLine.detail}{#if !view.downloadFailureLine.inPlan}{' '}<button
              class="link-button"
              type="button"
              on:click={() => actions.openDownloadLibrary(view.downloadFailureLine!.modelId)}
              >Open library</button
            >{/if}{:else}{view.downloadedNote ||
            view.visibleStoppedNote ||
            view.idleSummary ||
            view.effectiveStatusDetail}{/if}</span
      >
      {#if view.runtime.active_job_id && view.downloadStatus}<span
          class="status-note"
          title={view.downloadStatus.detail || undefined}
          >{view.downloadStatus.count === 1
            ? `Also downloading ${view.downloadStatus.title.slice('Downloading '.length)}`
            : `Also downloading ${view.downloadStatus.count} models`} · {Math.round(
            view.downloadStatus.percent,
          )}%</span
        >{/if}
      {#each view.runtime.output_fallbacks ?? [] as fallback}<span class="status-note" role="status"
          >{fallback.message}</span
        >{/each}
      {#if view.folderScanNote}<span class="status-note" role="status">{view.folderScanNote}</span
        >{/if}
      {#if view.resumedQueueNote}<span class="status-note" role="status"
          >{view.resumedQueueNote}</span
        >{/if}
      {#if view.addNote}<span class="status-note" role="status">{view.addNote}</span>{/if}
      {#if view.skippedUnreadableNote}<span class="status-note">{view.skippedUnreadableNote}</span
        >{/if}
      {#if view.allBlockedNote}<span class="status-note" role="status" title={view.allBlockedNote}
          >{view.allBlockedNote}</span
        >{/if}
      {#if view.savedCopyNote}<span
          class="status-note"
          role="status"
          title={`Saved a copy as ${view.savedCopyNote}`}
          >Saved a copy as {view.savedCopyNote}{' '}<button
            class="link-button"
            type="button"
            title={`Show it in ${fileManagerName(systemPlatform())}`}
            on:click={actions.revealSavedCopy}>Show</button
          ></span
        >{/if}
      {#if view.settings.low_priority}<span class="status-note">Low priority</span>{/if}
      {#if view.hardwareNote}<span class="status-note" title={view.hardwareNote}
          >{view.hardwareNote}</span
        >{/if}
      {#if view.hardwareHint}<span class="status-note" title={view.hardwareHint.text}
          >{view.hardwareHint.text}
          {#if view.hardwareHint.downloads}<button
              class="link-button"
              type="button"
              on:click={actions.openDownloadPage}>Download page</button
            >{/if}</span
        >{/if}
      {#if view.queueEta && !view.saving && !view.cancelling}<span
          class="queue-eta"
          title={view.nextQueueEstimate
            ? timeText(view.nextQueueEstimate, { form: 'line' }).title
            : 'Approximate timings from measured jobs with the same model and settings. Model loading and export can change the estimate.'}
        >
          Current item: {view.shownEta.current === null
            ? 'measuring…'
            : `≈ ${view.shownEta.current}`} · Whole queue: {view.shownEta.queue === null
            ? `measuring ${view.queueEta.unknownItems} item${view.queueEta.unknownItems === 1 ? '' : 's'}…`
            : `≈ ${view.shownEta.queue}`}
        </span><span class="queue-next"
          >Next: {view.queueEta.nextName} · {view.shownEta.next === null
            ? 'time not yet measured'
            : `≈ ${view.shownEta.next}`}</span
        >{/if}
    </div>
  </div>
  {#if view.livePreviewWarning}<span class="inline-warning preview-warning" role="status"
      >Preview warning: {view.livePreviewWarning} Processing continues normally.</span
    >{/if}
  {#if view.runtime.active_job_id}<Progress
      class="progress"
      edge="top"
      sheen
      label="Job progress"
      value={view.runtime.progress / 100}
    />{:else if view.downloadStatus}<Progress
      class="progress"
      edge="top"
      label="Download progress"
      value={view.downloadStatus.percent / 100}
      valueText={[
        `${Math.round(view.downloadStatus.percent)}%`,
        view.downloadStatus.detail.replace(/ · /g, ', '),
      ]
        .filter(Boolean)
        .join(', ')}
    />{/if}
  <div class="status-actions">
    {#if view.runtime.engine_retry}<button
        class="button"
        disabled={view.retryingEngine}
        title="Start the inference engine again"
        on:click={() => void actions.retryEngine()}>Try again</button
      >{/if}
    {#if view.resultActionsVisible}<button
        class="button"
        title={`Show ${view.selectedOutputName} in its folder`}
        on:click={actions.revealResult}>{view.resultActions.reveal}</button
      ><button
        class="button"
        title={`Open ${view.selectedOutputName}`}
        on:click={actions.openResult}>{view.resultActions.open}</button
      >{#if view.canSaveResultAs}<button
          class="button"
          disabled={view.savingResultCopy}
          aria-busy={view.savingResultCopy ? 'true' : undefined}
          title={`Save a copy of ${view.selectedOutputName} under another name or in another folder`}
          on:click={() => void actions.saveResultAs()}
          >{view.savingResultCopy ? 'Saving…' : 'Save as…'}</button
        >{/if}<button
        class="button result-last"
        title="Add this result to Inputs so it can be processed again"
        on:click={() => void actions.useResultAsInput()}>Use as input</button
      >{/if}
    {#if view.runtime.active_job_id || view.queueStuck}
      <!-- The button stays for the whole run, so the bar keeps its width (EQ-2). -->
      {#if view.addLabel.pair}<button
          type="button"
          class="button queue-more"
          disabled={view.addSingleDisabled}
          title={view.addSingleTitle}
          on:click={() => void actions.addToQueue(false)}>Add this one</button
        ><button
          type="button"
          class="button primary queue-more"
          disabled={!view.canAddMore}
          title={view.addMoreTitle}
          on:click={() => void actions.addToQueue(true)}>{view.addLabel.rest}</button
        >{:else}<button
          type="button"
          class="button primary queue-more"
          disabled={view.addSingleDisabled}
          title={view.addSingleTitle}
          on:click={() => void actions.addToQueue(false)}>Add to queue</button
        >{/if}
      {#if view.canCancelSelectedImage}
        <button
          class="button"
          disabled={view.cancelling || view.cancellingImage}
          title={view.selectedIsRunning
            ? "Cancel this file's queued runs and stop its running one. Other files stay queued; finished results stay."
            : 'Cancel the queued runs of the selected file. The running file and the rest of the queue go on.'}
          on:click={() => void actions.cancelSelectedImage()}
          >{!view.selectedIsRunning
            ? 'Take selected out of queue'
            : view.selectedMedia?.kind === 'video'
              ? 'Cancel runs for this file'
              : 'Cancel runs for this photo'}</button
        >
      {/if}
      <button class="button danger" disabled={view.cancelling} on:click={actions.cancelWork}
        >{view.cancelling
          ? 'Stopping…'
          : view.inflightJobCount > 1
            ? 'Cancel queue'
            : 'Cancel'}</button
      >
    {:else if view.preparing}
      <button
        class="button danger start"
        title="Stops the download. What is already downloaded is kept, and the next download continues from there."
        on:click={() => void actions.cancelPreparation()}
        >{view.preparingCancelled
          ? 'Cancelling…'
          : Math.max(view.activeDownloads.length, view.preparingPendingIds.length) > 1
            ? 'Cancel downloads'
            : 'Cancel download'}</button
      >
    {:else}
      {#if view.downloadStatus}<button
          class="button"
          title="Stops the download. What is already downloaded is kept, and the next download continues from there."
          on:click={() => void actions.cancelAllDownloads()}
          >{view.cancellingDownloads
            ? 'Cancelling…'
            : view.activeDownloads.length > 1
              ? 'Cancel downloads'
              : 'Cancel download'}</button
        >{/if}
      {#if view.squareOffered || view.sectionOffer || view.anyPreviewOn}
        <span class="pop-anchor" bind:this={anchor}>
          <button
            bind:this={button}
            type="button"
            class="button foot-preview-btn"
            class:active={view.anyPreviewOn}
            aria-pressed={view.bothPreviewsOffered && !view.anyPreviewOn
              ? undefined
              : view.anyPreviewOn}
            aria-haspopup={view.bothPreviewsOffered && !view.anyPreviewOn ? 'menu' : undefined}
            aria-expanded={view.bothPreviewsOffered && !view.anyPreviewOn
              ? previewMenuOpen
              : undefined}
            disabled={view.footPreviewDisabled}
            title={view.footPreviewTitle}
            on:click={() => void actions.clickFootPreview()}
          >
            <span>{view.anyPreviewOn ? 'Preview on' : 'Preview'}</span>
            {#if view.bothPreviewsOffered && !view.anyPreviewOn}
              <svg
                class="pop-chevron"
                aria-hidden="true"
                xmlns="http://www.w3.org/2000/svg"
                width="12"
                height="12"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                stroke-width="2.25"
                stroke-linecap="round"
                stroke-linejoin="round"><path d="m18 15-6-6-6 6" /></svg
              >
            {/if}
          </button>
          {#if previewMenuOpen && view.bothPreviewsOffered && !view.anyPreviewOn}
            <div class="pop above preview-menu" role="menu" aria-label="Preview options">
              <button
                type="button"
                role="menuitem"
                disabled={view.squareDisabled}
                title={view.squareDisabledReason || undefined}
                on:click={() => {
                  previewMenuOpen = false;
                  void actions.openSquarePreview();
                }}
              >
                <span>Square on this frame</span>
                <kbd>P</kbd>
              </button>
              <button
                type="button"
                role="menuitem"
                disabled={view.sectionDisabled}
                title={view.sectionDisabledReason || undefined}
                on:click={() => {
                  previewMenuOpen = false;
                  void actions.openSectionPreview();
                }}
              >
                <span>A few seconds of video</span>
                <kbd>⇧P</kbd>
              </button>
            </div>
          {/if}
        </span>
      {/if}
      {#if view.scopeChoice}
        <button
          type="button"
          class="button start scope-one"
          disabled={!view.canStartOne && !view.canPrepareOne}
          title={view.oneTitle ||
            (!view.canStartOne && !view.canPrepareOne ? view.startBlockReason : '') ||
            undefined}
          on:click={() => void actions.startScope(false)}
          >Only this one{view.settings.output_location === 'ask' ? '…' : ''}</button
        >
        <button
          type="button"
          class="button start"
          class:primary={!view.offerEditRest}
          disabled={!view.canStartAll && !view.canPrepareAll}
          title={view.allTitle ||
            (!view.canStartAll && !view.canPrepareAll ? view.allBlockReason : '') ||
            undefined}
          on:click={() => void actions.startScope(true)}
          >{view.canPrepareAll
            ? `Download ${formatBytes(view.downloads.bytes)}, then ${view.allPhrase}`
            : view.allPhrase.charAt(0).toUpperCase() + view.allPhrase.slice(1)}{view.settings
            .output_location === 'ask'
            ? '…'
            : ''}</button
        >
        {#if view.offerEditRest}
          <button
            type="button"
            class="button primary start"
            disabled={!view.canStartRest}
            title={view.canStartRest
              ? `Edits the ${view.editBatchLeft.length === 1 ? 'photo' : `${view.editBatchLeft.length} photos`} of the last batch that ${view.editBatchLeft.length === 1 ? 'has' : 'have'} no result yet, with this instruction and seed ${view.settings.edit_seed}.`
              : view.startBlockReason}
            on:click={() => void actions.startEditRest()}
            >Edit the other {view.editBatchLeft.length}{view.settings.output_location === 'ask'
              ? '…'
              : ''}</button
          >
        {/if}
      {:else if view.canPrepare}
        <button
          type="button"
          class="button primary start"
          title={view.singleHint || undefined}
          on:click={() => void actions.prepareAndStart()}
          >{`Download ${formatBytes(view.downloads.bytes)}, then ${view.startVerb}`}{view.settings
            .output_location === 'ask'
            ? '…'
            : ''}</button
        >
      {:else if view.startAfterOffer && (!view.batchLabel || view.queueSelection.length)}
        <button
          type="button"
          class="button primary start"
          aria-pressed={Boolean(view.startAfterDownload)}
          title={view.startAfterDownload
            ? 'Starts by itself when the download is done. Press again to not start.'
            : 'The model is downloading. Press to start by itself when it is done.'}
          on:click={actions.armStartAfterDownload}
          >{view.startAfterDownload
            ? 'Starts when downloaded'
            : `${view.startVerb === 'start video' ? 'Start video' : view.startVerb.charAt(0).toUpperCase() + view.startVerb.slice(1)} when downloaded${view.settings.output_location === 'ask' ? '…' : ''}`}</button
        >
      {:else if !view.batchLabel || view.queueSelection.length}
        <button
          type="button"
          class="button primary start"
          disabled={!view.canStart}
          title={view.singleHint || (!view.canStart ? view.startBlockReason : '') || undefined}
          on:click={() => actions.start()}
          >{view.settings.task === 'video'
            ? 'Start selected video'
            : view.settings.task === 'denoise' || view.startVerb === 'restore'
              ? 'Restore selected'
              : view.settings.task === 'edit'
                ? 'Edit selected'
                : 'Upscale selected'}{view.settings.output_location === 'ask' ? '…' : ''}</button
        >
      {/if}
    {/if}
  </div>
</footer>
