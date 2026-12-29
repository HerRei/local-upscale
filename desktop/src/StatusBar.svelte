<script lang="ts">
  import { afterUpdate } from 'svelte';
  import Icon from './Icon.svelte';
  import MoreMenu, { type MoreMenuItem } from './MoreMenu.svelte';
  import OpenerFeedback from './OpenerFeedback.svelte';
  import Progress from './Progress.svelte';
  import { formatActionErrorLine, type ActionError } from './lib/actionError';
  import { outputFallbackText } from './lib/backendText';
  import { formatBytes } from './lib/format';
  import { formatNumber, t } from './lib/i18n';
  import { resultActionLabels, trashName } from './lib/outputFormats';
  import { plainError } from './lib/plainError';
  import { fileManagerName, systemPlatform } from './lib/platform';
  import {
    footPreviewButtonFor,
    sectionActionFor,
    squareMenuItemFor,
    type StatusBarActions,
    type StatusBarView,
  } from './lib/statusBar';
  import {
    isBenchmarkCompleteTitle,
    isBenchmarkFailedTitle,
    isBenchmarkOutcomeTitle,
    isBenchmarkRunningTitle,
    isCompleteTitle,
    isCouldNotFinishTitle,
    isReadyTitle,
    isStoppedKeptTitle,
    translateRuntimeTitle,
  } from './lib/statusText';
  import { timeText } from './lib/timeText';
  import { trashErrorMessage, type TrashErrorState } from './lib/trashOutputs';

  export let view: StatusBarView;
  export let actions: StatusBarActions;
  export let anchor: HTMLElement | undefined;
  export let button: HTMLButtonElement | undefined;
  export let previewMenuOpen: boolean;

  $: actionVerb =
    view.settings.task === 'denoise' ||
    view.startVerb === 'restore' ||
    view.startVerb === $t('startReasons.verbRestore')
      ? 'restore'
      : view.settings.task === 'edit'
        ? 'edit'
        : 'upscale';
  $: expanding = Boolean(view.expand || view.expandMode) && view.settings.task === 'edit';
  $: actionVerbTitle = expanding
    ? $t('statusBar.action.expand')
    : actionVerb === 'restore'
      ? $t('statusBar.action.restore')
      : actionVerb === 'edit'
        ? $t('statusBar.action.edit')
        : $t('statusBar.action.upscale');
  $: actionThisOne =
    actionVerb === 'restore'
      ? $t('statusBar.action.restoreThisOne')
      : actionVerb === 'edit'
        ? $t('statusBar.action.editThisOne')
        : $t('statusBar.action.upscaleThisOne');
  $: downloadThenAction = expanding
    ? $t('statusBar.action.downloadThenExpand', { size: formatBytes(view.downloads.bytes) })
    : actionVerb === 'restore'
      ? $t('statusBar.action.downloadThenRestore', { size: formatBytes(view.downloads.bytes) })
      : actionVerb === 'edit'
        ? $t('statusBar.action.downloadThenEdit', { size: formatBytes(view.downloads.bytes) })
        : $t('statusBar.action.downloadThenUpscale', { size: formatBytes(view.downloads.bytes) });
  // With a download pending the one-item button names it like its neighbours: the same
  // "Download {{size}}, then {{phrase}}" with the phrase "upscale this one".
  $: thisOnePhrase = actionThisOne.charAt(0).toLowerCase() + actionThisOne.slice(1);
  $: thisOneLabel = view.canPrepareOne
    ? $t('statusBar.action.downloadThenAll', {
        size: formatBytes(view.downloads.bytes),
        phrase: thisOnePhrase,
      })
    : actionThisOne;
  $: askEllipsis = view.settings.output_location === 'ask' ? '…' : '';

  $: isRunning = Boolean(
    view.runtime.active_job_id || view.queueStuck || view.optimisticRun || view.startingEngine,
  );
  $: isBenchmarkJob = view.runtime.active_job_id.startsWith('benchmark-');
  $: isBenchmarkRunning =
    isBenchmarkJob ||
    (Boolean(view.runtime.active_job_id) && isBenchmarkRunningTitle(view.runtime.status_title, $t));
  $: effectiveInflightCount = Math.max(
    view.inflightJobCount,
    view.optimisticRun ? view.optimisticRunCount : 0,
  );
  $: hasPreview = Boolean(view.squareOffered || view.sectionOffer || view.anyPreviewOn);
  $: sectionAction = sectionActionFor(view.sectionState, $t);
  $: sectionRunning = view.sectionOn && view.sectionState.kind === 'running';
  $: footPreview = footPreviewButtonFor(view, $t);
  $: squareMenuItem = squareMenuItemFor(view, $t);

  let pressedButton: string | null = null;
  function pressStart(id: string): void {
    pressedButton = id;
  }
  function clearPress(): void {
    pressedButton = null;
  }

  $: showingQueueSummary = Boolean(
    view.queueEndSummary &&
    !view.booting &&
    !view.startingEngine &&
    !view.savingShown &&
    !view.runtime.active_job_id &&
    !view.optimisticRun &&
    !view.downloadStatus &&
    !(!view.preparing && view.downloadFailureLine),
  );

  // Line 1: single-line state summary; while running, route note and hardware hint live in its title (D78).
  $: line1Text = view.booting
    ? ''
    : view.startingEngine
      ? $t('statusBar.startingEngine')
      : view.savingShown
        ? $t('common.savingEllipsis')
        : view.cancelling && view.runtime.active_job_id
          ? $t('statusBar.stopping')
          : view.runtime.active_job_id || view.optimisticRun
            ? [
                view.activeStepTitle ||
                  (view.runtime.active_job_id
                    ? translateRuntimeTitle(view.runtime.status_title, $t)
                    : $t('statusBar.processing')),
                // Rounded down: 99.6 % of a job whose last tiles still run is not 100 % (R1-06).
                view.showProgressNumbers && !view.saving && view.runtime.progress > 0
                  ? formatNumber(Math.floor(Math.min(100, view.runtime.progress)) / 100, {
                      style: 'percent',
                      maximumFractionDigits: 0,
                    })
                  : '',
                view.queuedCount ? $t('statusBar.queuedWaiting', { count: view.queuedCount }) : '',
                view.showProgressNumbers && !view.saving && view.queueEta && view.shownEta.queue
                  ? $t('statusBar.eta.aboutLeft', { time: view.shownEta.queue })
                  : '',
              ]
                .filter(Boolean)
                .join(' · ')
            : view.downloadStatus
              ? `${view.downloadStatus.title} · ${view.downloadStatus.resuming ? $t('common.resumingEllipsis') : `${Math.round(view.downloadStatus.percent)}%`}`
              : !view.preparing && view.downloadFailureLine
                ? view.downloadFailureLine.title
                : // While nothing runs, a refused start names itself, not an earlier job's
                  // outcome (Complete); line 2 keeps its sentence (A2-12).
                  view.actionError?.title === $t('app.error.start')
                  ? view.actionError.title
                  : showingQueueSummary
                    ? (view.queueEndSummary ?? '')
                    : view.effectiveStatusTitle;

  $: runningRouteTitle = view.runtime.active_job_id
    ? [
        line1Text,
        view.hardwareNote || (view.runtime.hardware_note ? view.runningStatusDetail : ''),
        view.hardwareHint?.text ?? '',
        view.nextQueueEstimate ? timeText(view.nextQueueEstimate, { form: 'line' }, $t).title : '',
      ]
        .filter(Boolean)
        .join(' · ')
    : line1Text;

  // Line 2: single-line detail with ellipsis; highest-priority note wins so the bar keeps its height (D78).
  type Line2Action = { label: string; title?: string; onClick: () => void };
  type Line2 = {
    text: string;
    title?: string;
    role?: 'status' | 'alert';
    isError?: boolean;
    action?: Line2Action;
    secondaryAction?: Line2Action;
  };

  function actionErrorLine2(err: ActionError): Line2 {
    const text = formatActionErrorLine(err);
    const hasDetails = Boolean(err.details || err.context);
    return {
      text,
      title: text,
      role: 'alert',
      isError: true,
      action:
        hasDetails && actions.showActionErrorDetails
          ? {
              label: $t('common.details'),
              onClick: () => actions.showActionErrorDetails?.(),
            }
          : undefined,
    };
  }

  function trashErrorLine2(err: TrashErrorState): Line2 {
    const platform = systemPlatform();
    const trash = view.trashName ?? trashName(platform, $t);
    const text = trashErrorMessage(err, trash, $t);
    if (err.kind === 'no_trash') {
      return {
        text,
        title: text,
        role: 'alert',
        isError: true,
        action: {
          label: resultActionLabels(err.path, fileManagerName(platform, $t), $t).reveal,
          onClick: () => void actions.revealTrashError?.(),
        },
      };
    }
    if (err.kind === 'in_use') {
      return {
        text,
        title: text,
        role: 'alert',
        isError: true,
        action: {
          label: $t('common.tryAgain'),
          onClick: () => void actions.retryTrashError?.(),
        },
      };
    }
    return {
      text,
      title: text,
      role: 'alert',
      isError: true,
      action: {
        label: $t('common.details'),
        onClick: () => actions.showTrashErrorDetails?.(),
      },
    };
  }

  $: line2 = ((): Line2 => {
    if (view.booting || view.startingEngine) return { text: '' };
    const staleStartError =
      Boolean(view.runtime.active_job_id || view.optimisticRun) &&
      (view.actionError?.title === $t('app.error.start') ||
        view.actionError?.title === $t('app.error.startEdit'));
    if (view.actionError && !staleStartError) {
      return actionErrorLine2(view.actionError);
    }
    if (view.livePreviewWarning) {
      const text = $t('statusBar.previewWarning', { warning: view.livePreviewWarning });
      return { text, title: text, role: 'status' };
    }
    if (view.runtime.active_job_id) {
      if (view.trashError?.source === 'statusbar') {
        return trashErrorLine2(view.trashError);
      }
      if (view.trashNote) {
        return { text: view.trashNote, title: view.trashNote, role: 'status' };
      }
      if (view.savedCopyNote) {
        const text = $t('statusBar.savedCopy', { name: view.savedCopyNote });
        return {
          text,
          title: text,
          role: 'status',
          action: {
            label: $t('outputs.row.showPrefix'),
            title: $t('statusBar.action.showSavedCopyTitle', {
              fileManager: fileManagerName(systemPlatform(), $t),
            }),
            onClick: () => void actions.revealSavedCopy(),
          },
        };
      }
      if (view.skippedStartNote) {
        return { text: view.skippedStartNote, title: view.skippedStartNote, role: 'status' };
      }
      if (view.addNote) return { text: view.addNote, title: view.addNote, role: 'status' };
      if (view.resumedQueueNote) {
        return { text: view.resumedQueueNote, title: view.resumedQueueNote, role: 'status' };
      }
      const dlTemplateKey = view.downloadStatus?.preparingOnly
        ? 'download.summary.preparingOne'
        : 'download.summary.downloadingOne';
      const dlParts = $t(dlTemplateKey, { model: '\u0000' }).split('\u0000');
      const dlPrefix = dlParts[0] ?? '';
      const dlSuffix = dlParts[1] ?? '';
      const dlModelName = (title: string): string => {
        if (
          (dlPrefix || dlSuffix) &&
          title.startsWith(dlPrefix) &&
          title.endsWith(dlSuffix) &&
          title.length >= dlPrefix.length + dlSuffix.length
        ) {
          return title.slice(dlPrefix.length, dlSuffix ? -dlSuffix.length : undefined);
        }
        return title.startsWith('Downloading ') ? title.slice('Downloading '.length) : title;
      };
      const alsoDl = view.downloadStatus
        ? `${
            view.downloadStatus.preparingOnly
              ? view.downloadStatus.count === 1
                ? $t('download.summary.alsoPreparingModel', {
                    model: dlModelName(view.downloadStatus.title),
                  })
                : $t('download.summary.alsoPreparingMany', { count: view.downloadStatus.count })
              : view.downloadStatus.count === 1
                ? $t('download.summary.alsoDownloadingModel', {
                    model: dlModelName(view.downloadStatus.title),
                  })
                : $t('download.summary.alsoDownloadingMany', { count: view.downloadStatus.count })
          } · ${view.downloadStatus.resuming ? $t('common.resumingEllipsis') : `${Math.round(view.downloadStatus.percent)}%`}`
        : '';
      const base =
        view.activityDetail ||
        view.visibleStoppedNote ||
        view.idleSummary ||
        view.runningStatusDetail;
      const currentEta =
        view.showProgressNumbers &&
        view.queueEta &&
        !view.saving &&
        !view.cancelling &&
        view.shownEta.current &&
        !base.includes('ETA')
          ? $t('statusBar.eta.aboutLeft', { time: view.shownEta.current })
          : '';
      const text = [
        base,
        currentEta,
        alsoDl,
        view.settings.low_priority ? $t('statusBar.lowPriority') : '',
      ]
        .filter(Boolean)
        .join(' · ');
      const titleParts = [
        base,
        view.showProgressNumbers && view.queueEta && !view.saving && !view.cancelling
          ? $t('statusBar.eta.tooltip', {
              current:
                view.shownEta.current === null
                  ? $t('statusBar.eta.measuringEllipsis')
                  : `≈ ${view.shownEta.current}`,
              queue:
                view.shownEta.queue === null
                  ? $t('statusBar.measuringUnknown', { count: view.queueEta.unknownItems })
                  : `≈ ${view.shownEta.queue}`,
            })
          : '',
        alsoDl,
        view.downloadStatus?.detail ?? '',
      ]
        .filter(Boolean)
        .join(' · ');
      return {
        text,
        title: titleParts || undefined,
        role: view.activityDetail ? 'status' : undefined,
        action:
          isBenchmarkRunning && actions.openBenchmark
            ? {
                label: $t('statusBar.action.viewBenchmark'),
                onClick: () => actions.openBenchmark?.(),
              }
            : undefined,
      };
    }
    if (view.downloadStatus || view.preparing) {
      return {
        text: view.downloadDetailText,
        title: view.downloadStatus?.names || view.downloadDetailText || undefined,
      };
    }
    if (view.downloadFailureLine) {
      return {
        text: view.downloadFailureLine.detail,
        title: view.downloadFailureLine.tooltip || view.downloadFailureLine.detail || undefined,
        role: 'alert',
        action: !view.downloadFailureLine.inPlan
          ? {
              label: $t('statusBar.action.openLibrary'),
              onClick: () => actions.openDownloadLibrary(view.downloadFailureLine!.modelId),
            }
          : undefined,
      };
    }
    if (view.trashError?.source === 'statusbar') {
      return trashErrorLine2(view.trashError);
    }
    if (view.trashNote) {
      return { text: view.trashNote, title: view.trashNote, role: 'status' };
    }
    if (view.savedCopyNote) {
      const text = $t('statusBar.savedCopy', { name: view.savedCopyNote });
      return {
        text,
        title: text,
        role: 'status',
        action: {
          label: $t('outputs.row.showPrefix'),
          title: $t('statusBar.action.showSavedCopyTitle', {
            fileManager: fileManagerName(systemPlatform(), $t),
          }),
          onClick: () => void actions.revealSavedCopy(),
        },
      };
    }
    if (view.skippedStartNote) {
      return { text: view.skippedStartNote, title: view.skippedStartNote, role: 'status' };
    }
    const isFailureLine = Boolean(
      view.runtime.engine_retry ||
      view.runtime.worker === 'failed' ||
      isCouldNotFinishTitle(view.effectiveStatusTitle, $t) ||
      isBenchmarkFailedTitle(view.effectiveStatusTitle, $t),
    );
    // Under "11 done · 1 failed": which photo failed, and why (A2-14).
    if (showingQueueSummary && view.queueEndFailure)
      return { text: view.queueEndFailure, title: view.queueEndFailure, role: 'status' };
    if (view.addNote) return { text: view.addNote, title: view.addNote, role: 'status' };
    if (view.panelNote) return { text: view.panelNote, title: view.panelNote, role: 'status' };
    if (view.resumedQueueNote)
      return { text: view.resumedQueueNote, title: view.resumedQueueNote, role: 'status' };
    if (view.folderScanNote && !isFailureLine)
      return { text: view.folderScanNote, title: view.folderScanNote, role: 'status' };
    const fallback = view.runtime.output_fallbacks?.[0];
    const fallbackNote = fallback ? outputFallbackText(fallback, $t) : '';
    if (fallbackNote) return { text: fallbackNote, title: fallbackNote, role: 'status' };
    if (showingQueueSummary) return { text: '' };
    if (view.downloadedNote && !isFailureLine)
      return { text: view.downloadedNote, title: view.downloadedNote, role: 'status' };
    if (view.visibleStoppedNote)
      return { text: view.visibleStoppedNote, title: view.visibleStoppedNote };
    const selectedUnreadable = Boolean(
      view.selectedMedia &&
      (view.selectedMedia.probe_status === 'failed' || view.selectedMedia.error),
    );
    if (view.allBlockedNote && isReadyTitle(view.effectiveStatusTitle, $t)) {
      const text = [view.allBlockedNote, !selectedUnreadable ? view.skippedUnreadableNote : '']
        .filter(Boolean)
        .join(' · ');
      const title = [view.allBlockedNote, view.skippedUnreadableNote].filter(Boolean).join(' · ');
      return { text, title, role: 'status' };
    }
    // What a finished job reports (captions or sound it had to leave out) outranks the
    // standing hardware hints, which come back with the next idle line (GUI test R2 B2-04).
    const finishedNote =
      (isCompleteTitle(view.effectiveStatusTitle, $t) ||
        isStoppedKeptTitle(view.effectiveStatusTitle, $t)) &&
      view.effectiveStatusDetail &&
      view.effectiveStatusDetail !== $t('statusBar.status.saved')
        ? view.effectiveStatusDetail
        : '';
    if (finishedNote && !view.runtime.active_job_id) {
      return { text: finishedNote, title: finishedNote, role: 'status' };
    }
    if (!view.runtime.active_job_id && isBenchmarkOutcomeTitle(view.effectiveStatusTitle, $t)) {
      const failed = isBenchmarkFailedTitle(view.effectiveStatusTitle, $t);
      const raw = view.effectiveStatusDetail;
      const text = failed && raw ? plainError(raw, '', $t).message : raw;
      return {
        text,
        title: text || undefined,
        role: failed ? 'alert' : 'status',
        isError: failed,
        action: actions.openBenchmark
          ? {
              label: $t('statusBar.action.viewBenchmark'),
              onClick: () => actions.openBenchmark?.(),
            }
          : undefined,
        secondaryAction: actions.dismissBenchmark
          ? {
              label: $t('statusBar.action.dismiss'),
              onClick: () => actions.dismissBenchmark?.(),
            }
          : undefined,
      };
    }
    if (view.hardwareNote) {
      const text = [
        view.hardwareNote,
        view.settings.low_priority ? $t('statusBar.lowPriority') : '',
      ]
        .filter(Boolean)
        .join(' · ');
      return { text, title: text };
    }
    if (view.hardwareHint) {
      return {
        text: view.hardwareHint.text,
        title: view.hardwareHint.text,
        action: view.hardwareHint.downloads
          ? {
              label: $t('statusBar.action.downloadPage'),
              onClick: () => void actions.openDownloadPage(),
            }
          : undefined,
      };
    }
    // An expansion is set: Ready says what the new size is.
    const expandLine =
      expanding && view.expand && isReadyTitle(view.effectiveStatusTitle, $t)
        ? $t('statusBar.expand.sizeLine', {
            width: formatNumber(view.expand.width),
            height: formatNumber(view.expand.height),
            newWidth: formatNumber(view.expand.newWidth),
            newHeight: formatNumber(view.expand.newHeight),
          })
        : '';
    const rawBase = expandLine || view.idleSummary || view.effectiveStatusDetail;
    const base = isFailureLine && rawBase ? plainError(rawBase, '', $t).message : rawBase;
    const includeSkipped = Boolean(
      view.skippedUnreadableNote &&
      isReadyTitle(view.effectiveStatusTitle, $t) &&
      !selectedUnreadable,
    );
    const text = [
      base,
      includeSkipped ? view.skippedUnreadableNote : '',
      view.settings.low_priority ? $t('statusBar.lowPriority') : '',
    ]
      .filter(Boolean)
      .join(' · ');
    const fullTitle = [
      base,
      view.skippedUnreadableNote,
      view.settings.low_priority ? $t('statusBar.lowPriority') : '',
    ]
      .filter(Boolean)
      .join(' · ');
    return {
      text,
      title: fullTitle || undefined,
      role: isFailureLine && text ? 'alert' : undefined,
    };
  })();

  // Bar action budget (B-6 / D71 / FINAL U25): at most 1 primary + 3 labelled default/danger + 1 More.
  // While a result is shown, Save as…, Use as input, and the preview toggle move into More.
  // If extra controls (running, Edit rest, download cancel, engine retry) would push non-primary
  // buttons over 3, secondary items overflow cleanly into More.
  $: showBenchmarkShare = Boolean(
    !isRunning &&
    !view.preparing &&
    !sectionRunning &&
    view.canShareBenchmark &&
    actions.shareBenchmark &&
    isBenchmarkCompleteTitle(view.effectiveStatusTitle, $t),
  );
  $: nonPrimaryBeforeResult = sectionRunning
    ? 1
    : isRunning && !view.sectionOn
      ? isBenchmarkJob
        ? 1
        : (view.addLabel.pair ? 1 : 0) + (view.canCancelSelectedImage ? 1 : 0) + 1
      : view.preparing
        ? 1 + (view.sectionOn ? 1 : 0)
        : (showBenchmarkShare ? 1 : 0) +
          (view.scopeChoice ? (view.offerEditRest ? 2 : 1) : 0) +
          (view.sectionOn || (hasPreview && !view.resultActionsVisible) ? 1 : 0);

  $: showEngineRetryDirect = Boolean(view.runtime.engine_retry && nonPrimaryBeforeResult < 3);
  $: usedAfterRetry = nonPrimaryBeforeResult + (showEngineRetryDirect ? 1 : 0);

  $: cancellableDownloadCount = view.activeDownloads.filter(
    (item) => item.phase !== 'preparing',
  ).length;
  $: canCancelDownloads =
    !isRunning &&
    !view.preparing &&
    Boolean(view.downloadStatus) &&
    !view.downloadStatus?.preparingOnly &&
    cancellableDownloadCount > 0;

  $: showDownloadCancelDirect = Boolean(canCancelDownloads && usedAfterRetry < 3);
  $: usedAfterDl = usedAfterRetry + (showDownloadCancelDirect ? 1 : 0);

  $: showRevealDirect = Boolean(view.resultActionsVisible && usedAfterDl < 3);
  $: usedAfterReveal = usedAfterDl + (showRevealDirect ? 1 : 0);

  $: showOpenDirect = Boolean(view.resultActionsVisible && usedAfterReveal < 3);

  $: moreItems = ((): MoreMenuItem[] => {
    const items: MoreMenuItem[] = [];
    if (view.runtime.engine_retry && !showEngineRetryDirect) {
      items.push({
        id: 'retry-engine',
        label: $t('common.tryAgain'),
        disabled: view.retryingEngine,
        title: $t('statusBar.retryEngineTitle'),
        onSelect: () => void actions.retryEngine(),
      });
    }
    if (view.resultActionsVisible) {
      if (!showRevealDirect) {
        items.push({
          id: 'reveal',
          label: view.resultActions.reveal,
          title: $t('statusBar.action.showInFolderTitle', { name: view.selectedOutputName }),
          onSelect: () => void actions.revealResult(),
        });
      }
      if (!showOpenDirect) {
        items.push({
          id: 'open',
          label: view.resultActions.open,
          title: $t('statusBar.action.openTitle', { name: view.selectedOutputName }),
          onSelect: () => void actions.openResult(),
        });
      }
      if (view.canSaveResultAs) {
        items.push({
          id: 'save-as',
          label: view.savingResultCopy ? $t('common.savingEllipsis') : $t('statusBar.saveAs'),
          disabled: view.savingResultCopy,
          busy: view.savingResultCopy,
          title: $t('statusBar.action.saveAsTitle', { name: view.selectedOutputName }),
          onSelect: () => void actions.saveResultAs(),
        });
      }
      items.push({
        id: 'use-as-input',
        label: $t('statusBar.useAsInput'),
        title: $t('statusBar.useAsInputTitle'),
        onSelect: () => void actions.useResultAsInput(),
      });
      if (!view.sectionOn && !isRunning && !view.preparing && hasPreview) {
        if (view.bothPreviewsOffered && !view.anyPreviewOn) {
          items.push({
            id: 'preview-square',
            label: squareMenuItem.label,
            shortcut: 'P',
            disabled: squareMenuItem.disabled,
            title: squareMenuItem.title,
            onSelect: () => void actions.openSquarePreview(),
          });
          items.push({
            id: 'preview-section',
            label: $t('statusBar.previewSection'),
            shortcut: '⇧P',
            disabled: view.sectionDisabled,
            title: view.sectionDisabledReason || undefined,
            onSelect: () => void actions.openSectionPreview(),
          });
        } else {
          items.push({
            id: 'preview-toggle',
            label: footPreview.label,
            shortcut: 'P',
            disabled: footPreview.disabled,
            title: footPreview.title || undefined,
            onSelect: () => void actions.clickFootPreview(),
          });
        }
      }
    }
    if (canCancelDownloads && !showDownloadCancelDirect) {
      items.push({
        id: 'cancel-download',
        label: view.cancellingDownloads
          ? $t('statusBar.action.cancelling')
          : $t('statusBar.action.cancelDownload', { count: cancellableDownloadCount }),
        title: $t('statusBar.action.cancelDownloadTitle'),
        onSelect: () => void actions.cancelAllDownloads(),
      });
    }
    if (view.resultActionsVisible && view.canTrashResult) {
      const trash = view.trashName ?? trashName(systemPlatform(), $t);
      items.push({
        id: 'trash-result',
        label: $t('statusBar.action.moveToTrash', { trash }),
        danger: true,
        separatorBefore: true,
        disabled: Boolean(view.trashResultDisabledReason) || Boolean(view.trashingResult),
        title:
          view.trashResultDisabledReason ||
          $t('outputs.row.moveToTrash', { name: view.selectedOutputName, trash }),
        onSelect: () => void actions.trashResult?.(),
      });
    }
    return items;
  })();

  // A start or cancel swaps or disables the button that had the keyboard focus; the focus then
  // moves to the bar's next action instead of falling to the page (GUI campaign A-21).
  let barEl: HTMLElement | undefined;
  let actionsEl: HTMLElement | undefined;
  let focusedAction: HTMLElement | null = null;
  function rememberActionFocus(event: FocusEvent): void {
    const target = event.target;
    // Only the bar's own buttons: a menu item closes its menu on purpose, and the menu's own
    // code decides where the focus goes then.
    focusedAction =
      target instanceof HTMLButtonElement && !target.closest('[role="menu"], [role="dialog"], .pop')
        ? target
        : null;
  }
  function forgetActionFocus(event: FocusEvent): void {
    const target = event.target;
    // The user moved on (Tab, a click elsewhere): the button is still there and enabled.
    if (
      target instanceof HTMLButtonElement &&
      target.isConnected &&
      !target.disabled &&
      !(event.relatedTarget instanceof Node && barEl?.contains(event.relatedTarget))
    ) {
      focusedAction = null;
    }
  }
  afterUpdate(() => {
    const lost = focusedAction;
    if (!lost || !barEl) return;
    if (document.querySelector('[role="dialog"]')) {
      focusedAction = null;
      return;
    }
    const active = document.activeElement;
    if (active && active !== document.body && active !== lost) {
      if (!barEl.contains(active)) focusedAction = null;
      return;
    }
    const gone = !lost.isConnected || (lost as HTMLButtonElement).disabled;
    if (!gone) return;
    const next =
      actionsEl?.querySelector<HTMLElement>('button.danger:not(:disabled)') ??
      actionsEl?.querySelector<HTMLElement>('button.primary:not(:disabled)') ??
      actionsEl?.querySelector<HTMLElement>('button:not(:disabled)') ??
      barEl.querySelector<HTMLElement>('button:not(:disabled)') ??
      document.querySelector<HTMLElement>(
        '.media-actions button:not(:disabled), main button:not(:disabled), header button:not(:disabled)',
      );
    if (next && next !== lost) {
      focusedAction = barEl.contains(next) ? next : null;
      next.focus();
    }
  });
</script>

<div
  class="status-bar"
  bind:this={barEl}
  data-section-open={view.sectionOn ? 'true' : undefined}
  role="region"
  aria-label={$t('shell.actions.paneAria')}
  on:focusin={rememberActionFocus}
  on:focusout={forgetActionFocus}
>
  <div class="status-copy">
    {#if showingQueueSummary}
      <b class="status-check" aria-hidden="true"><Icon name="check" size={12} /></b>
    {:else}
      <i
        class:working={Boolean(view.runtime.active_job_id && view.showJobProgress) ||
          view.startingEngine}
      ></i>
    {/if}
    <div>
      <strong title={runningRouteTitle || undefined}>{line1Text}</strong>
      <div
        class="status-line-2"
        role={line2.action || line2.secondaryAction ? line2.role : undefined}
      >
        {#if line2.isError}<span class="status-alert-icon" aria-hidden="true">
            <Icon name="alert" size={12} />
          </span>{/if}<span
          class="status-detail"
          class:is-error={line2.isError}
          role={line2.action || line2.secondaryAction ? undefined : line2.role}
          title={line2.title}
        >
          {line2.text}
        </span>{#if line2.action}<button
            class="link-button status-detail-action"
            type="button"
            title={line2.action.title}
            on:click={line2.action.onClick}
          >
            {line2.action.label}
          </button>{/if}{#if line2.secondaryAction}<button
            class="link-button status-detail-action"
            type="button"
            title={line2.secondaryAction.title}
            on:click={line2.secondaryAction.onClick}
          >
            {line2.secondaryAction.label}
          </button>{/if}
      </div>
    </div>
  </div>
  {#if view.runtime.active_job_id && view.showJobProgress}<Progress
      class="progress"
      edge="top"
      sheen
      label={$t('statusBar.jobProgressAria')}
      value={view.runtime.progress / 100}
    />{:else if view.downloadStatus}<Progress
      class="progress"
      edge="top"
      label={$t('statusBar.downloadProgressAria')}
      value={view.downloadStatus.percent / 100}
      valueText={[
        view.downloadStatus.resuming
          ? $t('common.resumingEllipsis')
          : `${Math.round(view.downloadStatus.percent)}%`,
        view.downloadStatus.detail.replace(/ · /g, ', '),
      ]
        .filter(Boolean)
        .join(', ')}
    />{/if}
  <div class="status-actions" bind:this={actionsEl}>
    {#if showEngineRetryDirect}<button
        type="button"
        class="button"
        disabled={view.retryingEngine}
        title={$t('statusBar.retryEngineTitle')}
        on:click={() => void actions.retryEngine()}
      >
        {$t('common.tryAgain')}
      </button>{/if}
    {#if view.resultOpenerError}
      <OpenerFeedback error={view.resultOpenerError} kind="file" />
    {:else}
      {#if showRevealDirect}<button
          type="button"
          class="button"
          title={$t('statusBar.action.showInFolderTitle', { name: view.selectedOutputName })}
          on:click={actions.revealResult}
        >
          {view.resultActions.reveal}
        </button>{/if}
      {#if showOpenDirect}<button
          type="button"
          class="button"
          title={$t('statusBar.action.openTitle', { name: view.selectedOutputName })}
          on:click={actions.openResult}
        >
          {view.resultActions.open}
        </button>{/if}
    {/if}
    {#if moreItems.length > 0}
      <MoreMenu
        label={$t('statusBar.moreActionsAria')}
        items={moreItems}
        triggerClass={view.resultActionsVisible ? 'result-last' : ''}
      />
    {/if}
    {#if showDownloadCancelDirect}<button
        type="button"
        class="button"
        title={$t('statusBar.action.cancelDownloadTitle')}
        on:click={() => void actions.cancelAllDownloads()}
      >
        {view.cancellingDownloads
          ? $t('statusBar.action.cancelling')
          : $t('statusBar.action.cancelDownload', { count: cancellableDownloadCount })}
      </button>{/if}
    {#if showBenchmarkShare}<button
        type="button"
        class="button"
        on:click={() => actions.shareBenchmark?.()}
      >
        {$t('statusBar.action.shareScore')}
      </button>{/if}
    {#if view.sectionOn || (!isRunning && !view.preparing && hasPreview && !view.resultActionsVisible)}
      <span class="pop-anchor" bind:this={anchor}>
        <button
          bind:this={button}
          type="button"
          class="button foot-preview-btn"
          class:active={footPreview.active}
          aria-pressed={footPreview.ariaPressed}
          aria-haspopup={footPreview.isMenu ? 'menu' : undefined}
          aria-expanded={footPreview.isMenu ? previewMenuOpen : undefined}
          disabled={footPreview.disabled}
          title={footPreview.title}
          on:click={() => {
            if (footPreview.action === 'startSection') void actions.startSection();
            else if (footPreview.action === 'stopSection') void actions.stopSection();
            else void actions.clickFootPreview();
          }}
        >
          <span>{footPreview.label}</span>{#if footPreview.isMenu}<Icon
              name="chevron-up"
              size={12}
              class="pop-chevron"
            />{/if}
        </button>
        {#if previewMenuOpen && footPreview.isMenu}
          <div
            class="pop above preview-menu"
            role="menu"
            aria-label={$t('statusBar.previewOptionsAria')}
          >
            <button
              type="button"
              role="menuitem"
              disabled={squareMenuItem.disabled}
              title={squareMenuItem.title}
              on:click={() => {
                previewMenuOpen = false;
                void actions.openSquarePreview();
              }}
            >
              <span>{squareMenuItem.label}</span>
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
              <span>{$t('statusBar.previewSection')}</span>
              <kbd>⇧P</kbd>
            </button>
          </div>
        {/if}
      </span>
    {/if}
    {#if isRunning && !view.sectionOn}
      {#if !isBenchmarkJob}
        <!-- The button stays for the whole run, so the bar keeps its width (EQ-2). -->
        {#if view.addLabel.pair}<button
            type="button"
            class="button queue-more"
            disabled={view.addSingleDisabled}
            title={view.addSingleTitle}
            on:click={() => void actions.addToQueue(false)}
          >
            {$t('statusBar.action.addThisOne')}
          </button><button
            type="button"
            class="button primary queue-more"
            disabled={!view.canAddMore}
            title={view.addMoreTitle}
            on:click={() => void actions.addToQueue(true)}
          >
            {view.addLabel.rest}
          </button>{:else}<button
            type="button"
            class="button primary queue-more"
            disabled={view.addSingleDisabled}
            title={view.addSingleTitle}
            on:click={() => void actions.addToQueue(false)}
          >
            {$t('statusBar.action.addToQueue')}
          </button>{/if}
        {#if view.canCancelSelectedImage}
          <button
            type="button"
            class="button"
            disabled={view.cancelling || view.cancellingImage || view.selectedIsSaving}
            title={view.selectedIsSaving
              ? $t('statusBar.action.cancelSelectedSavingTitle')
              : view.selectedIsRunning
                ? $t('statusBar.action.cancelSelectedRunningTitle')
                : $t('statusBar.action.cancelSelectedWaitingTitle')}
            on:click={() => void actions.cancelSelectedImage()}
          >
            {$t('statusBar.action.removeFromQueue')}
          </button>
        {/if}
      {/if}
      {#key 'cancel-action'}
        <button
          type="button"
          class="button danger"
          disabled={view.cancelling || (view.savingShown && effectiveInflightCount <= 1)}
          title={view.savingShown
            ? effectiveInflightCount > 1
              ? $t('statusBar.action.cancelAllSavingTitle')
              : $t('statusBar.action.cancelSelectedSavingTitle')
            : view.cancelling && view.stoppingOne
              ? $t('app.stop.oneOthersWait')
              : undefined}
          on:click={actions.cancelWork}
        >
          {view.cancelling && !view.savingShown && !view.stoppingOne
            ? $t('statusBar.stopping')
            : effectiveInflightCount > 1 || view.stoppingOne
              ? $t('statusBar.action.cancelAll')
              : $t('statusBar.action.cancel')}
        </button>
      {/key}
    {:else if view.preparing}
      <button
        type="button"
        class="button danger start"
        title={$t('statusBar.action.cancelDownloadTitle')}
        on:click={() => void actions.cancelPreparation()}
      >
        {view.preparingCancelled
          ? $t('statusBar.action.cancelling')
          : $t('statusBar.action.cancelDownload', {
              count: Math.max(view.activeDownloads.length, view.preparingPendingIds.length),
            })}
      </button>
    {:else if !sectionRunning}
      {#if view.scopeChoice}
        <button
          type="button"
          class="button start scope-one"
          class:pressed={pressedButton === 'scope-one'}
          disabled={!view.canStartOne && !view.canPrepareOne}
          title={view.oneTitle ||
            (!view.canStartOne && !view.canPrepareOne ? view.startBlockReason : '') ||
            undefined}
          on:pointerdown={() => pressStart('scope-one')}
          on:pointerup={clearPress}
          on:pointerleave={clearPress}
          on:pointercancel={clearPress}
          on:blur={clearPress}
          on:click={() => {
            clearPress();
            void actions.startScope(false);
          }}
        >
          {thisOneLabel}{askEllipsis}
        </button>
        <button
          id={view.offerEditRest ? undefined : 'action-start'}
          type="button"
          class="button start"
          class:primary={!view.offerEditRest}
          class:pressed={pressedButton === 'scope-all'}
          disabled={!view.canStartAll && !view.canPrepareAll}
          title={view.allTitle ||
            (!view.canStartAll && !view.canPrepareAll ? view.allBlockReason : '') ||
            undefined}
          on:pointerdown={() => pressStart('scope-all')}
          on:pointerup={clearPress}
          on:pointerleave={clearPress}
          on:pointercancel={clearPress}
          on:blur={clearPress}
          on:click={() => {
            clearPress();
            void actions.startScope(true);
          }}
        >
          {view.canPrepareAll
            ? $t('statusBar.action.downloadThenAll', {
                size: formatBytes((view.allDownloads ?? view.downloads).bytes),
                phrase: view.allPhrase,
              })
            : view.allPhrase.charAt(0).toUpperCase() + view.allPhrase.slice(1)}{askEllipsis}
        </button>
        {#if view.offerEditRest}
          <button
            id="action-start"
            type="button"
            class="button primary start start-rest"
            class:pressed={pressedButton === 'edit-rest'}
            disabled={!view.canStartRest}
            title={view.canStartRest
              ? $t('statusBar.action.editOtherTitle', {
                  count: view.editBatchLeft.length,
                  seed: view.settings.edit_seed,
                })
              : view.startBlockReason}
            on:pointerdown={() => pressStart('edit-rest')}
            on:pointerup={clearPress}
            on:pointerleave={clearPress}
            on:pointercancel={clearPress}
            on:blur={clearPress}
            on:click={() => {
              clearPress();
              void actions.startEditRest();
            }}
          >
            {$t('statusBar.action.editOther', {
              count: view.editBatchLeft.length,
            })}{askEllipsis}
          </button>
        {/if}
      {:else if view.canPrepare}
        <button
          id="action-start"
          type="button"
          class="button primary start"
          class:pressed={pressedButton === 'prepare'}
          title={view.singleHint || undefined}
          on:pointerdown={() => pressStart('prepare')}
          on:pointerup={clearPress}
          on:pointerleave={clearPress}
          on:pointercancel={clearPress}
          on:blur={clearPress}
          on:click={() => {
            clearPress();
            void actions.prepareAndStart();
          }}
        >
          {downloadThenAction}{askEllipsis}
        </button>
      {:else if view.startAfterOffer && (!view.batchLabel || view.queueSelection.length)}
        <button
          id="action-start"
          type="button"
          class="button primary start"
          aria-pressed={Boolean(view.startAfterDownload)}
          title={view.startAfterDownload
            ? $t('statusBar.action.startAfterArmedTitle')
            : $t('statusBar.action.startAfterTitle')}
          on:click={actions.armStartAfterDownload}
        >
          {view.startAfterDownload
            ? $t('statusBar.action.startsWhenDownloaded')
            : `${$t('statusBar.action.whenDownloaded', { action: actionVerbTitle })}${askEllipsis}`}
        </button>
      {:else if expanding && view.expand?.tryAnotherSeed != null && actions.tryAnother}
        <button
          id="action-start"
          type="button"
          class="button primary start"
          class:pressed={pressedButton === 'start'}
          disabled={!view.canStart}
          title={$t('statusBar.action.tryAnotherTitle', { seed: view.expand.tryAnotherSeed })}
          on:pointerdown={() => pressStart('start')}
          on:pointerup={clearPress}
          on:pointerleave={clearPress}
          on:pointercancel={clearPress}
          on:blur={clearPress}
          on:click={() => {
            clearPress();
            void actions.tryAnother?.();
          }}
        >
          {$t('statusBar.action.tryAnother')}
        </button>
      {:else if !view.batchLabel || view.queueSelection.length}
        <button
          id="action-start"
          type="button"
          class="button primary start"
          class:pressed={pressedButton === 'start'}
          disabled={!view.canStart}
          title={view.singleHint || (!view.canStart ? view.startBlockReason : '') || undefined}
          on:pointerdown={() => pressStart('start')}
          on:pointerup={clearPress}
          on:pointerleave={clearPress}
          on:pointercancel={clearPress}
          on:blur={clearPress}
          on:click={() => {
            clearPress();
            void actions.start();
          }}
        >
          {actionVerbTitle}{askEllipsis}
        </button>
      {/if}
    {/if}
  </div>
</div>
