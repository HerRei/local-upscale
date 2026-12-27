<script lang="ts">
  import DetailsDialog from './DetailsDialog.svelte';
  import StatusBar from './StatusBar.svelte';
  import InlineMessage from './InlineMessage.svelte';
  import {
    formatActionErrorLine,
    makeActionError,
    type ActionError,
    type MakeActionErrorOptions,
  } from './lib/actionError';
  import { detectPlatform, fileManagerName, systemPlatform } from './lib/platform';
  import { trackScrollbarWidth } from './lib/scrollbarWidth';
  import {
    evenSizeBlockReason,
    highDepthBlockReason,
    highDepthLock,
    isRawName,
    isSequenceName,
    resultActionLabels,
    trashName,
  } from './lib/outputFormats';
  import { downloadFailureText, type DownloadFailure } from './lib/downloadProgress';
  import { createModelDownloads, visibleDownloadFailures } from './lib/modelDownloads';
  import { findDownloadModel, modelDisplayName, modelDownloadSize } from './lib/modelNames';
  import { backendDetail } from './lib/backendText';
  import { isIntelMacEdition, isWindowsArmLabsEdition } from './lib/buildEdition';
  import { createAccentController } from './lib/accent';
  import { layoutFor } from './lib/layoutMode';
  import {
    activeLocale,
    formatNumber,
    getLocale,
    setLocalePreference,
    t,
    type MessageKey,
  } from './lib/i18n';
  import { benchmarkRuntimeDetail } from './lib/benchmarkStatus';
  import { buildNativeStrings } from './lib/i18n/nativeStrings';
  import { createThemeController } from './lib/theme';

  import {
    hasOpenModalDialog,
    isShortcutBlockedTarget,
    isStraySelectAll,
    isTextFieldTarget,
    nextWorkspacePane,
    PANE_ORDER,
    paneCycleDirectionFromKey,
    radioGroupKeydown,
    tabFromKey,
    undoRedoFromKey,
    type PaneCycleDirection,
    type WorkspacePane,
  } from './lib/keyboard';
  import {
    effectiveSettings,
    enhancePart,
    hasEnhanceKeys,
    incompatibleOwnSettingsError,
    incompatibleOwnSettingsReason,
    isMixedMedia,
    scopeLabel,
    sharedAgainStatus,
    splitEnhancePatch,
    type OwnSettingsIncompatibleReason,
  } from './lib/ownSettings';
  import { createMediaSettingsWriter } from './lib/mediaSettingsWrites';
  import {
    createHistory,
    pruneMedia,
    push as pushSettingsHistory,
    redo as redoSettingsHistory,
    undo as undoSettingsHistory,
    type HistoryTaskMeta,
    type SettingsHistory,
  } from './lib/settingsHistory';
  import {
    buildRecipe,
    picksOfRecipe,
    qualitySlot,
    recipeMatches,
    recipeSettingsPatch,
  } from './lib/recipes';
  import { normalizedSettingsPatch, scrubbedOwnSettings } from './lib/settingsMigration';
  import { createLaunchIntentsController } from './lib/launchIntents';
  import { insertPrompt, keepForUndo } from './lib/promptExamples';
  import { WORKFLOWS, workflowRecipe, workflowSettings, type Workflow } from './lib/workflows';
  import { duplicateName, nextRecipeName, recordUse, togglePin } from './lib/recipeList';
  import {
    without,
    mediaNamesFor as mediaNamesForPaths,
    sameFields,
    withSelected,
  } from './lib/collections';
  import {
    presetDownload,
    resolveAudioModel,
    supportsHdrPreservation as catalogSupportsHdrPreservation,
  } from './lib/plan';
  import { onMount, tick } from 'svelte';
  import { get, writable } from 'svelte/store';
  import { toRequest, tooSmall as expandPhotoIsTooSmall } from './lib/expand';
  import {
    expandAvailable,
    expandMode,
    expandPrompt,
    expandSides,
    setExpandRun,
  } from './lib/expandStore';
  import {
    expandAddonOf,
    expandCannotLine,
    expandPreviewFlag,
    expandRunKey,
    expandSizeLine,
    modelCanExpand,
    tryAnotherOffered,
    withExpandStage,
  } from './lib/expandUi';
  import { available } from './lib/comingSoon';
  import PreviewPane from './PreviewPane.svelte';
  import ComparePane from './ComparePane.svelte';
  import {
    disambiguateCompareLabels,
    outputGroups,
    resultDetails,
    resultQualityName,
    pickKey,
    toggleSlotOutcome,
    swapSlots,
    type CompareItem,
    type CompareViewState,
  } from './lib/compareOutputs';
  import { keptTilesText, unfinishedMark } from './lib/unfinished';
  import {
    ORIGINAL,
    alignedFraming,
    chooseTarget,
    defaultChoice,
    describeSide,
    effectiveChoice,
    framingRounding,
    paneMark,
    slotFor,
    stepShowing,
  } from './lib/results';
  import { EtaDisplay, etaView, withEta } from './lib/eta-display';
  import MediaQueue from './MediaQueue.svelte';
  import {
    addLabels,
    editJobLabel,
    jobCountText,
    mediaInRun,
    photoJobLabel,
    queueFailureNote,
    queueMatch,
    queueRunSince,
    queueSummary,
    skippedNote,
    type QueueTask,
    type WantedJob,
  } from './lib/queueRun';
  import { beingWorkedOn, isSaving, mediaRuns, plainFailureReason } from './lib/rowRun';
  import {
    PROGRESS_INDICATOR_DELAY_MS,
    PROGRESS_NUMBERS_DELAY_MS,
    SAVING_TITLE_DELAY_MS,
    afterPaint,
    isEngineBootingWorker,
    stripEtaDetail,
  } from './lib/fastJob';
  import EnhancePanel from './EnhancePanel.svelte';
  import {
    savedPhotoFormat,
    inputFolder,
    type EnhancePanelActions,
    type EnhancePanelView,
    type PatchStepId,
  } from './lib/enhancePanel';
  import AboutDialog from './AboutDialog.svelte';
  import WhatsNewDialog from './WhatsNewDialog.svelte';
  import { labsVisibility } from './lib/labsAvailability';
  import FFmpegNotice from './FFmpegNotice.svelte';
  import AppToolbar from './AppToolbar.svelte';
  import CrashNotice from './CrashNotice.svelte';
  import ReportDialog from './ReportDialog.svelte';
  import StopPrompt from './StopPrompt.svelte';
  import FileName from './FileName.svelte';
  import HelpTip from './HelpTip.svelte';
  import TopNotices from './TopNotices.svelte';
  import { isNoHandlerError, OPENER_FEEDBACK_MS } from './lib/openers';
  import { exportNeedsExternalFFmpeg, probeNeedsExternalFFmpeg, systemCodecs } from './lib/ffmpeg';
  import EngineManagerDialog from './EngineManagerDialog.svelte';
  import SetupScreen from './SetupScreen.svelte';
  import { startUpdateWatcher, updateDialogOpen, updateState } from './lib/updates';
  import { createCrashReports, noticeCrashes } from './lib/crashReports';
  import { trackBenchmarkRun } from './lib/leaderboardShare';
  import { customModels, defaultCustomModelName } from './lib/customModels';
  import CustomEditModelModal from './CustomEditModelModal.svelte';
  import * as api from './lib/api';
  import {
    editBlockMemoryMessage as editBlockMemoryText,
    editDevice,
    editDimensions,
    editExpert,
    editFitFor,
    editGpuDevice,
    editPreviewChoice,
    editPreviewFit,
    editOnCpuRoute,
    editRunsOnCpu,
    EDIT_PREVIEW_FEATURE,
    type EditMemoryPreview,
    type EditPreviewCandidate,
    editModelFits,
    editModelOverMinimum,
    editRunsQuick,
    editRecommendedSize,
    editSizeFor,
    editSpeed,
    editFamilyLabel,
    editSpeedAddon,
    editStepsFor,
    editSystemMemoryState,
    editUserLoraBytes,
    isEditModelId,
    recommendAnyEditModel,
    FREE_MEMORY_UNKNOWN,
  } from './lib/editing';
  import { referenceBlockReason, referenceLimit } from './lib/editReferences';
  import {
    formatLoraErrors,
    missingLoraBlockReason,
    modelSupportsUserLoras,
  } from './lib/editLoras';
  import {
    activeStepStages,
    choosePresetModel,
    effectiveVideoTask,
    fixesOf,
    isRestoreTask,
    modelsForTask,
    pendingDownloads,
    resolvePlan,
    isSlowMotionResult,
    stageTargets,
    stepStagesReady,
    presetSlot,
    photoModel,
    photoModelRunsAt1x,
    type PlanStage,
    type StageTarget,
  } from './lib/plan';
  import {
    allReady,
    flushTargetSizeDraft,
    formatLimitFact,
    formatLimitSentence,
    isFormatLimitProblem,
    scaleFormatProblem,
    targetDimensions,
    targetProblem,
    targetResult,
    targetSizeDraftProblem,
    targetSizeProblemFor,
  } from './lib/targetSize';
  import { enhancesAtSameSize, listedPhotoModels, photoModelUnavailable } from './lib/photoBundles';
  import {
    removeFillModel,
    repairModel,
    SCAN_STEP,
    scanChoice,
    SEQUENCE_INPUT_FEATURE,
    startRepairStage,
    withStepStage,
  } from './lib/stepRows';
  import { marksCount, searchOf } from './lib/foundMarks';
  import { TEXT_DETECT_FEATURE, TEXT_MASK_FEATURE, TEXT_STEP } from './lib/finishRows';
  import { stampSearchState, textSearchState, textSensitivityOf } from './lib/textLines';
  import {
    generativeTooLargeTitle,
    paintedSteps,
    REMOVE_STEP,
    removeMethodOf,
    REPAIR_STEP,
    type MediaFacts,
  } from './lib/fixRows';
  import {
    EDIT_MASK_STEP,
    isAreaInverted,
    paintBounds,
    paintKey,
    paintMarks,
    stepMarks,
    takesArea,
    targetStep,
    type AreaFacts,
  } from './lib/maskPaint';
  import { createPaintSession } from './lib/paintSession';
  import { createPlanClient, fetchPlan, planStagesForMedia } from './lib/jobPlanClient';
  import { planLine } from './lib/planLine';
  import {
    splitSections,
    sequenceFps,
    type FrameRange,
    type SectionRange,
  } from './lib/videoSection';
  import {
    beginAttemptSubmission,
    cancelStartAttempt,
    captureStartIntent,
    claimAttemptCancelForward,
    completeAttemptSubmission,
    createStartAttempt,
    failAttemptSubmission,
    isAttemptSettling,
    markAttemptCancelHandled,
    validateStartIntent,
    type CapturedStartIntent,
    type StartAttempt,
    type StartIntentMismatch,
  } from './lib/startAttempt';
  import { createSectionPreview, type SectionClip, type SectionRun } from './lib/sectionPreview';
  import {
    NO_PICKS,
    changedPicks,
    clearedOn,
    pinsFor,
    withPick,
    withoutPick,
    type SessionPicks,
  } from './lib/picks';
  import {
    chooseFixModel,
    fitsFix,
    fixQuality,
    fixShortName,
    fixSlot,
    moveFixStage,
    toggleFixStage,
  } from './lib/fixStages';
  import { MULTI_FIX_FEATURE, stepFeature } from './lib/steps';
  import {
    applyWorkerEnvelope,
    resultPreviewForSelectedMedia,
    withFinishedTiles,
    withoutProbeJob,
  } from './lib/workerEvents';
  import {
    parseStepTarget,
    resultStepChips,
    stepLabel,
    stepName,
    stepShowingLabel,
    validStepTarget,
    type StepNameSettings,
  } from './lib/jobSteps';
  import { formatBytes, formatDuration, formatVideoClock } from './lib/format';
  import { engineDisplayName, recommendedEngineOffer } from './lib/engines';
  import { createEngineManager } from './lib/engineManager';
  import { errorContextLines, setErrorContext } from './lib/errorContext';
  import { choosePhotoBundleForPreset, chooseVideoBundleForPreset } from './lib/hardwarePreset';
  import {
    contentFromAutopilot,
    contentIsManual,
    guessContentFromMetadata,
    guessContentFromPreviewUrl,
    hasAvailableAstroModel,
    loadManualContent,
    saveManualContent,
    SHARED_MANUAL_CONTENT_KEY,
  } from './lib/contentGuess';
  import {
    hidesVideoSteps,
    keepsSteps,
    videoAvailability,
    videoModelsForJob,
  } from './lib/videoEngines';
  import {
    buildChainedUpscaleInput,
    buildEditStartInput,
    buildStartInput,
    chainedUpscaleSettings,
    editMaskedPhotoIds,
    thenScaleFor,
  } from './lib/startInput';
  import { createEditEstimate, createStartEstimate } from './lib/startEstimate';
  import { combineEstimates } from './lib/timeText';
  import type { StatusBarActions, StatusBarView } from './lib/statusBar';
  import { measurementAnnouncement } from './lib/improveEstimate';
  import { normalizePatchSize, patchAnswer, patchPlanEntries } from './lib/previewPatch';
  import {
    PreviewSquare,
    TAEF1_MODEL_ID,
    bundleUsesTaef1,
    draftSettingsFor,
    followAutopilotSuggestionPick,
    footPreviewTitleFor,
    isFootPreviewDisabled,
    isPatchActive,
    isSectionDisabled,
    isSectionOffer,
    isSectionSequence,
    isSquareDisabled,
    isSquareOffered,
    memoryLimitedPatchSizeFor,
    patchActiveAnswerFor,
    patchBBundleFor,
    patchBModelFor,
    patchBNameFor,
    patchCompareFor,
    patchDragReadyFor,
    patchEstimateSecondsFor,
    patchInputFor,
    patchPendingDownloads,
    patchRowLabel,
    patchSlotStageFor,
    patchStageLimitFor,
    patchSyncPlanFor,
    isPlayableSequence,
    isSequenceProxyReady,
    previewMediaReasonFor,
    sectionDisabledReasonFor,
    squareDisabledReasonFor,
    suggestionModelNameFor,
    type PatchSlot,
    type PatchWanted,
    type StepDraft,
    type SuggestionPick,
  } from './lib/previewSquare';
  import {
    carriesOn,
    strongestPlace,
    suggestionEnhancePatch,
    suggestionHolds,
  } from './lib/autopilot';
  import { demoSnapshot } from './lib/demo';
  import Dialog from './Dialog.svelte';
  import { hardwareChoices, withListedDevice } from './lib/neuralEngine';
  import { groupedHardware } from './lib/hardwareRoutes';
  import type {
    AddFolderQuestion,
    AppSnapshot,
    AutopilotChange,
    AutopilotPlan,
    ComparePick,
    BenchmarkDeviceResult,
    BenchmarkRender,
    CatalogModel,
    CatalogVideoModel,
    DeviceInfo,
    EditModel,
    EnhanceSettings,
    FixKind,
    IntegrationStatus,
    JobRecord,
    JobStep,
    MediaItem,
    MediaResults,
    ModelDownloadStatus,
    PatchRegion,
    PatchReplace,
    PreviewPatchSize,
    ModelMoveProgress,
    PairChoice,
    Quality,
    Recipe,
    ResultSummary,
    SettingsSection,
    StartBatchInput,
    StartEditInput,
    TaskKind,
    UiSettings,
    WorkerEnvelope,
  } from './lib/types';
  import { errorMessageText, plainError } from './lib/plainError';
  import {
    outputDisplayName,
    resultTrashBlockReason,
    TRASH_STATUS_MS,
    trashErrorMessage,
    trashMoveAllDialogBody,
    trashMoveAllDialogTitle,
    trashDeleteOneStatus,
    trashMoveAllStatus,
    trashMoveOneDialogTitle,
    trashMoveOneStatus,
    type TrashErrorState,
  } from './lib/trashOutputs';
  import * as statusText from './lib/statusText';
  import * as startReasons from './lib/startReasons';
  import {
    readBenchmarkAdded,
    readBenchmarkGpuOnly,
    readBenchmarkRunPrefs,
    writeBenchmarkAdded,
  } from './lib/benchmarkPrefs';
  import { createHostNotices } from './lib/hostNotices';
  import { integrationSummary } from './lib/integrations';

  const emptyBatchJobIds: string[] = [];
  let snapshot: AppSnapshot = demoSnapshot();
  let booting = true;
  let editPrompt = '';
  let editRuntimeOverride = '';
  let customEditOpen = false;
  let benchmarkRenders: BenchmarkRender[] = [];
  let benchmarkSetup: 'idle' | 'downloading' | 'starting' | 'removing' = 'idle';
  let benchmarkAddedIds: string[] = readBenchmarkAdded();
  let benchmarkDownloadId = '';
  let benchmarkCancelled = false;
  let benchmarkRemovalMessage = '';
  let benchmarkRemovalTimer: ReturnType<typeof setTimeout> | undefined;

  function setBenchmarkAdded(ids: string[]): void {
    benchmarkAddedIds = ids;
    writeBenchmarkAdded(ids);
  }
  function keepBenchmarkModelsUsed(ids: (string | undefined)[]): void {
    if (ids.some((id) => id && benchmarkAddedIds.includes(id))) setBenchmarkAdded([]);
  }

  let benchmarkError = '';
  let benchmarkTile: WorkerEnvelope | undefined;
  const modelDownloads = createModelDownloads({
    getSnapshot: () => snapshot,
    getSelectedMediaId: () => selectedMedia?.id ?? '',
    getNeededModelIds: () => neededDownloadModelIds,
    getDownloadMap: () => runningDownloadMap,
    getActiveDownloads: () => runningDownloads,
    getActiveDownload: () => runningDownload,
    hasAcceptedTerms: (modelId) => Boolean(termsAccepted[modelId]),
    getPreparation: () => ({ preparing, preparingCancelled, preparingPendingIds }),
    setPreparation: (next) => {
      if (next.preparing !== undefined) preparing = next.preparing;
      if (next.preparingCancelled !== undefined) preparingCancelled = next.preparingCancelled;
      if (next.preparingThen !== undefined) preparingThen = next.preparingThen;
      if (next.preparingTotalBytes !== undefined) preparingTotalBytes = next.preparingTotalBytes;
      if (next.preparingPendingIds !== undefined) preparingPendingIds = next.preparingPendingIds;
    },
    clearStartAfterDownload: (modelId) => {
      if (modelId === undefined || (startAfterDownload && startAfterIds.includes(modelId))) {
        startAfterDownload = '';
        startAfterIds = [];
      }
    },
    refresh,
    reportError,
    attempt,
  });
  const {
    downloadErrors,
    downloadFailures,
    rememberedFailureIds,
    rememberedFailureScopes,
    cancellingDownloads,
    keptDownloadBytes,
    downloadRun,
    downloadWaiters,
    settleDownloadWaiters,
    cancelPreparation,
    cancelDownloadById,
    cancelAllDownloads,
    retryDownload,
    dismissDownloadError,
  } = modelDownloads;
  $: benchmarkScores = snapshot.latest_benchmark?.device_history?.length
    ? snapshot.latest_benchmark.device_history
    : (snapshot.latest_benchmark?.device_results ?? []);

  let page: 'media' | 'preview' | 'enhance' = 'preview';
  let mainTab: 'preview' | 'compare' = 'preview';
  let lastMainTab: 'preview' | 'compare' = 'preview';
  let windowWidth = typeof window !== 'undefined' ? window.innerWidth : 1440;
  let windowHeight = typeof window !== 'undefined' ? window.innerHeight : 900;
  let compareDetailsFolded: boolean | null = null;
  let compareMediaHidden = false;
  let photoFocus = false;
  let photoFocusReturn: HTMLElement | null = null;
  $: effectiveCompareDetailsFolded =
    compareDetailsFolded ?? (windowHeight > 0 && windowHeight < 720);
  $: if (mainTab !== lastMainTab) {
    if (mainTab === 'compare') {
      compareMediaHidden = windowWidth > 0 && windowWidth < 1100 && comparePicks.length >= 3;
      compareLeftNote = '';
      compareEnteredWithPair = comparePicks.length >= 2;
    } else {
      compareMediaHidden = false;
      compareEnteredWithPair = false;
    }
    if (api.isTauri()) void api.setCompareMenuMode?.(mainTab === 'compare').catch(() => {});
    lastMainTab = mainTab;
  }
  $: if (mainTab === 'compare' && comparePicks.length >= 2 && !compareEnteredWithPair) {
    compareEnteredWithPair = true;
  }
  $: if (compactLayout && page !== 'preview' && photoFocus) photoFocus = false;
  let mediaQueue: MediaQueue | undefined;
  let comparePane: ComparePane | undefined;
  let compareViewState: CompareViewState | null = null;
  let compareEnteredWithPair = false;
  let compareLeftNote = '';
  let compareLeftNoteTimer: ReturnType<typeof setTimeout> | undefined;
  let compareLayout: 'slider' | 'boxes' = 'slider';
  let comparePicks: ComparePick[] = [];
  let bulkHistories: MediaResults[] = [];
  /** The clips of the section previews of each video, kept apart from its results. */
  let sectionClips: Record<string, ResultSummary[]> = {};
  let bulkHistoryError = '';
  let bulkKey = '';
  let bulkLoadedKey = '';
  let bulkRequest = 0;
  let compareRequestError: unknown = '';
  let comparePickNote = '';
  let comparePending = false;
  let compareRevision = 0;
  let compareAckRevision = 0;
  let compareReturnedGeneration = 0;
  let lastCompareWorkerState = '';
  $: desiredBulkKey = JSON.stringify([
    snapshot.media.map((m) => m.id),
    snapshot.jobs.map((j) => [j.id, j.status]),
  ]);
  $: if (desiredBulkKey !== bulkKey) void loadBulkHistories(desiredBulkKey);
  $: savingJobIdSet = new Set((snapshot.runtime.saving ?? []).map((entry) => entry.job_id));
  $: filteredBulkHistories =
    savingJobIdSet.size === 0
      ? bulkHistories
      : bulkHistories.map((entry) => ({
          ...entry,
          results: entry.results.filter((row) => !savingJobIdSet.has(row.job_id)),
        }));
  $: compareGroups = outputGroups(snapshot.media, filteredBulkHistories);
  $: compareHardware = groupedHardware(hardwareChoices(snapshot.capabilities));
  $: compareItems = disambiguateCompareLabels(
    comparePicks.map((pick): CompareItem => {
      const group = compareGroups.find((entry) => entry.media.id === pick.media_id);
      const media = snapshot.media.find((entry) => entry.id === pick.media_id);
      const key = pickKey(pick);
      const result =
        pick.kind === 'output'
          ? (group?.outputs.find((entry) => pickKey(entry.pick) === key)?.result ??
            bulkHistories
              .find((history) => history.media_id === pick.media_id)
              ?.results.find((row) => row.job_id === pick.job_id))
          : undefined;
      const slot = snapshot.runtime.compare?.slots.find(
        (candidate) => pickKey(candidate.pick) === key,
      );
      return {
        key,
        media_kind: media?.kind,
        fps: result?.output_fps || media?.fps || 30,
        has_audio: media?.has_audio,
        framing_rounding: framingRounding(result),
        pick,
        media_name: media?.name ?? $t('app.compare.imageFallback'),
        label:
          pick.kind === 'original'
            ? $t('modelExample.original')
            : result?.model_label || $t('app.compare.earlierResult'),
        meta: result
          ? [
              result.partial ? $t('unfinished.label') : '',
              // `Best`, as the Outputs rows say, not the stored `best` (A2-17).
              resultQualityName(result.ui?.quality, $t),
              result.scale ? `${result.scale}×` : '',
              result.elapsed_seconds ? formatDuration(result.elapsed_seconds) : '',
            ]
              .filter(Boolean)
              .join(' · ')
          : `${media?.width ?? 0} × ${media?.height ?? 0}`,
        details: result
          ? resultDetails(result, slot?.width, slot?.height, compareHardware)
          : media?.width && media?.height
            ? [$t('app.compare.sizeDetail', { width: media.width, height: media.height })]
            : [],
        unfinished: unfinishedMark(result, {
          duration: media?.duration_seconds,
          fps: media?.fps,
          decoded: slot,
          source: media,
        }),
        width: slot?.width || media?.width || 1,
        height: slot?.height || media?.height || 1,
        preview_data_url: slot?.preview_data_url ?? '',
        preview_width: slot?.preview_width ?? 0,
        preview_height: slot?.preview_height ?? 0,
        region: slot?.region,
        status: slot?.status ?? 'loading',
        error: slot?.error ?? '',
      };
    }),
  );
  // The update notice docks over the bottom of the stage; what sits there moves up by this.

  function showCompareLeftNote(text: string): void {
    compareLeftNote = text;
    if (compareLeftNoteTimer) clearTimeout(compareLeftNoteTimer);
    compareLeftNoteTimer = setTimeout(() => {
      compareLeftNote = '';
      compareLeftNoteTimer = undefined;
    }, 5000);
  }

  function enterCompare(selectFirstPick = true): void {
    compareLeftNote = '';
    compareEnteredWithPair = comparePicks.length >= 2;
    mainTab = 'compare';
    page = 'preview';
    if (selectFirstPick && comparePicks.length > 0) {
      const first = comparePicks[0].media_id;
      if (selectedMedia?.id !== first) void selectQueueMedia(first, false);
    }
  }

  async function leaveCompare(restoreFocus = false, note = ''): Promise<void> {
    if (mainTab !== 'compare') return;
    const active = typeof document !== 'undefined' ? document.activeElement : null;
    const hadCompareFocus = Boolean(active?.closest?.('.compare-pane'));
    mainTab = 'preview';
    if (note) showCompareLeftNote(note);
    if (restoreFocus || hadCompareFocus) {
      await tick();
      const current = document.activeElement;
      if (!current || current === document.body) {
        const activeButton = Array.from(
          document.querySelectorAll<HTMLElement>('.preview-pane button:not(:disabled)'),
        ).find((el) => !el.closest('[inert]'));
        (
          activeButton ??
          document.querySelector<HTMLElement>('.preview-pane [tabindex="0"]') ??
          document.querySelector<HTMLElement>('.preview-pane .canvas-well')
        )?.focus();
      }
    }
  }

  function exitPhotoFocus(): void {
    if (!photoFocus) return;
    const active = typeof document !== 'undefined' ? document.activeElement : null;
    const restore = photoFocusReturn;
    photoFocusReturn = null;
    photoFocus = false;
    if (
      restore &&
      restore.isConnected &&
      (!active || active === document.body || active.classList.contains('photo-focus-restore'))
    ) {
      void tick().then(() => {
        if (restore.isConnected) restore.focus();
      });
    }
  }

  function togglePhotoFocus(): void {
    if (photoFocus) {
      exitPhotoFocus();
      return;
    }
    const active =
      typeof document !== 'undefined' && document.activeElement instanceof HTMLElement
        ? document.activeElement
        : null;
    photoFocusReturn = active;
    photoFocus = true;
    if (compactLayout) page = 'preview';
    if (active?.closest('.media-pane, .enhance-pane')) {
      void tick().then(() => {
        document.querySelector<HTMLButtonElement>('.photo-focus-restore')?.focus();
      });
    }
  }

  function focusPrimaryStart(): void {
    const start =
      document.querySelector<HTMLButtonElement>(
        '.status-bar button.primary.start:not(:disabled)',
      ) ?? document.querySelector<HTMLButtonElement>('.status-bar button.start:not(:disabled)');
    start?.focus();
  }

  function activeWorkspacePane(): WorkspacePane | null {
    const active = typeof document !== 'undefined' ? document.activeElement : null;
    if (!(active instanceof Element)) return null;
    if (active.closest('.media-pane')) return 'media';
    if (active.closest('.main-area')) return 'viewer';
    if (active.closest('.enhance-pane')) return 'enhance';
    if (active.closest('.status-bar')) return 'actions';
    return null;
  }

  async function focusWorkspacePane(pane: WorkspacePane): Promise<boolean> {
    if (pane === 'media') {
      if (photoFocus) return false;
      if (
        mainTab === 'compare' &&
        layout.compareMediaToggle &&
        compareMediaHidden &&
        (!compactLayout || page !== 'media')
      ) {
        return false;
      }
      if (layout.mode === 'single' && page !== 'media') {
        page = 'media';
        await tick();
      } else if (layout.mode === 'drawer' && page === 'enhance') {
        page = 'preview';
        await tick();
      }
      return (await mediaQueue?.focusSelectedRow()) ?? false;
    }

    const isFocusable = (el: HTMLElement): boolean =>
      !el.closest('[inert]') &&
      el.getClientRects().length > 0 &&
      getComputedStyle(el).visibility !== 'hidden';

    const firstActive = (selector: string): HTMLElement | null =>
      Array.from(document.querySelectorAll<HTMLElement>(selector)).find(isFocusable) ?? null;

    if (pane === 'viewer') {
      if (
        (layout.mode === 'single' && page !== 'preview') ||
        (layout.mode === 'drawer' && page === 'enhance')
      ) {
        page = 'preview';
        await tick();
      }
      const target =
        mainTab === 'compare'
          ? (firstActive('.compare-pane button.done:not(:disabled)') ??
            firstActive('.compare-pane button:not(:disabled)') ??
            firstActive('.compare-pane .compare-well'))
          : (firstActive('.preview-pane button:not(:disabled)') ??
            firstActive('.preview-pane [tabindex="0"]') ??
            firstActive('.preview-pane .canvas-well') ??
            firstActive('.main-area button:not(:disabled)'));
      if (target) {
        target.focus();
        return true;
      }
      return false;
    }

    if (pane === 'enhance') {
      if (photoFocus) return false;
      if (layout.mode !== 'wide' && page !== 'enhance') {
        page = 'enhance';
        await tick();
      }
      const enhancePane = document.querySelector('.enhance-pane');
      const target =
        enhancePane?.querySelector<HTMLElement>(
          '.task-switch button[role="radio"][aria-checked="true"]:not(:disabled)',
        ) ??
        enhancePane?.querySelector<HTMLElement>(
          '.task-switch button[role="radio"]:not(:disabled)',
        ) ??
        enhancePane?.querySelector<HTMLElement>('.inspector-scroll') ??
        enhancePane?.querySelector<HTMLElement>('button:not(:disabled)');
      if (target) {
        target.focus();
        return true;
      }
      return false;
    }

    const actionsPane = document.querySelector('.status-bar');
    const target =
      actionsPane?.querySelector<HTMLElement>('button.primary.start:not(:disabled)') ??
      actionsPane?.querySelector<HTMLElement>('button.start:not(:disabled)') ??
      actionsPane?.querySelector<HTMLElement>('button.primary:not(:disabled)') ??
      actionsPane?.querySelector<HTMLElement>('button.danger:not(:disabled)') ??
      actionsPane?.querySelector<HTMLElement>('button:not(:disabled)');
    if (target) {
      target.focus();
      return true;
    }
    return false;
  }

  async function cycleWorkspacePane(direction: PaneCycleDirection): Promise<void> {
    let candidate = nextWorkspacePane(activeWorkspacePane(), direction);
    for (let attempt = 0; attempt < PANE_ORDER.length; attempt += 1) {
      if (await focusWorkspacePane(candidate)) return;
      candidate = nextWorkspacePane(candidate, direction);
    }
  }

  function appShortcutKeyDown(event: KeyboardEvent): void {
    const paneDirection = paneCycleDirectionFromKey(event);
    if (paneDirection) {
      if (event.defaultPrevented || event.repeat || hasOpenModalDialog()) return;
      event.preventDefault();
      void cycleWorkspacePane(paneDirection);
      return;
    }
    const undoRedo = undoRedoFromKey(event, systemPlatform());
    if (undoRedo) {
      if (
        event.defaultPrevented ||
        event.repeat ||
        settingsLocked ||
        paintingRepair ||
        !settings.task ||
        settings.task === 'edit' ||
        isTextFieldTarget(event.target) ||
        hasOpenModalDialog()
      ) {
        return;
      }
      const applied = undoRedo === 'undo' ? undoPanel() : redoPanel();
      if (applied) event.preventDefault();
      return;
    }
    if (event.defaultPrevented || event.metaKey || event.ctrlKey || event.altKey || event.repeat) {
      return;
    }
    if (event.key.toLowerCase() === 'f' && !isShortcutBlockedTarget(event.target)) {
      event.preventDefault();
      togglePhotoFocus();
    }
  }
  async function loadBulkHistories(key: string): Promise<void> {
    bulkKey = key;
    const request = ++bulkRequest;
    if (!api.isTauri()) return;
    try {
      const histories = await api.listAllMediaResults();
      if (request === bulkRequest) {
        // The clips of section previews are cache files: no list of results shows them.
        const split = splitSections(histories);
        bulkHistories = split.normal;
        sectionClips = split.clips;
        bulkLoadedKey = key;
        bulkHistoryError = '';
      }
    } catch (error) {
      if (request === bulkRequest) bulkHistoryError = String(error);
    }
  }
  // A pick whose image left the list (Remove, Clear) has nothing to show and no way to be unticked.
  $: if (comparePicks.some((pick) => !snapshot.media.some((media) => media.id === pick.media_id)))
    setComparePicks(
      comparePicks.filter((pick) => snapshot.media.some((media) => media.id === pick.media_id)),
    );
  // A pick whose result has left the list has nothing to show either; keep a result while it is saving.
  $: if (
    bulkHistories.length &&
    comparePicks.some(
      (pick) =>
        pick.kind === 'output' &&
        !savingJobIdSet.has(pick.job_id) &&
        bulkHistories.some((history) => history.media_id === pick.media_id) &&
        !compareGroups.some((group) =>
          group.outputs.some((output) => pickKey(output.pick) === pickKey(pick)),
        ),
    )
  )
    setComparePicks(
      comparePicks.filter(
        (pick) =>
          pick.kind === 'original' ||
          savingJobIdSet.has(pick.job_id) ||
          compareGroups.some((group) =>
            group.outputs.some((output) => pickKey(output.pick) === pickKey(pick)),
          ),
      ),
    );
  // When an active Compare session drops below two picks, leave Compare with a short note.
  $: if (mainTab === 'compare' && compareEnteredWithPair && comparePicks.length < 2) {
    void leaveCompare(false, $t('compare.leftFewerThanTwo'));
  }
  function toggleComparePick(pick: ComparePick): void {
    const outcome = toggleSlotOutcome(comparePicks, pick, snapshot.media, $t);
    if (outcome.reason) {
      comparePickNote = outcome.reason;
      return;
    }
    comparePickNote = '';
    setComparePicks(outcome.picks);
  }
  function setComparePicks(picks: ComparePick[]): void {
    comparePickNote = '';
    if (picks.length >= 3 && comparePicks.length < 3) compareLayout = 'boxes';
    comparePicks = picks;
    compareRevision++;
    void sendComparePicks();
  }
  function retryComparePicks(): void {
    compareRequestError = '';
    compareRevision++;
    void sendComparePicks();
  }
  $: {
    const workerNow = snapshot.runtime.worker;
    if (
      workerNow === 'ready' &&
      lastCompareWorkerState !== '' &&
      lastCompareWorkerState !== 'ready' &&
      comparePicks.length > 0 &&
      (Boolean(compareRequestError) ||
        (snapshot.runtime.compare?.slots ?? []).some((slot) => slot.status === 'error'))
    ) {
      retryComparePicks();
    }
    lastCompareWorkerState = workerNow;
  }
  $: compareGenerationPending = compareRevision !== compareAckRevision;
  $: effectiveCompareGeneration = Math.max(
    snapshot.runtime.compare?.generation ?? 0,
    compareReturnedGeneration,
  );
  async function sendComparePicks(): Promise<void> {
    if (comparePending || !api.isTauri()) return;
    comparePending = true;
    let sent: number;
    do {
      sent = compareRevision;
      try {
        const nextGeneration = await api.requestCompare(comparePicks);
        if (typeof nextGeneration === 'number' && nextGeneration > compareReturnedGeneration) {
          compareReturnedGeneration = nextGeneration;
        }
        if (sent === compareRevision) {
          compareRequestError = '';
          compareAckRevision = sent;
        }
      } catch (error) {
        if (sent === compareRevision) {
          compareRequestError = error || $t('errors.plain.unknownFailure');
          compareAckRevision = sent;
        }
      }
    } while (sent !== compareRevision);
    comparePending = false;
    await refresh();
  }

  let recipeEditorOpen = false;
  let recipesLibraryOpen = false;
  let recipeName = '';
  // Model terms are accepted per model: several fixes can each need their own.
  let termsAccepted: Record<string, boolean> = {};
  let previewPane: PreviewPane | undefined;
  let lastLivePreviewSequence = 0;
  $: activeStepPreview =
    snapshot.runtime.job_steps?.reduceRight((found, step) => found || step.preview_url, '') ?? '';
  let skippedStepLabel = '';
  let skippedStepTimer: ReturnType<typeof setTimeout> | undefined;
  let trackedStepJobId = '';
  let trackedStepStates: JobStep['state'][] = [];

  function clearSkippedStepLabel(): void {
    if (skippedStepTimer) clearTimeout(skippedStepTimer);
    skippedStepTimer = undefined;
    skippedStepLabel = '';
  }

  function observeJobSteps(
    jobId: string,
    steps: readonly JobStep[],
    currentSettings: StepNameSettings,
    isVideo: boolean,
  ): void {
    const active = steps.filter((step) => !step.skipped_before_start);
    if (!jobId || active.length < 2) {
      trackedStepJobId = '';
      trackedStepStates = [];
      clearSkippedStepLabel();
      return;
    }
    const nextStates = active.map((step) => step.state);
    if (trackedStepJobId !== jobId || trackedStepStates.length !== active.length) {
      trackedStepJobId = jobId;
      trackedStepStates = nextStates;
      clearSkippedStepLabel();
      return;
    }
    // Keep a newly skipped step in the viewer corner for 4 s before the next step's label.
    for (let index = 0; index < active.length; index += 1) {
      if (active[index].state === 'skipped' && trackedStepStates[index] !== 'skipped') {
        const name = stepName(active[index], currentSettings, isVideo, $t);
        skippedStepLabel = $t('app.status.stepSkipped', {
          step: index + 1,
          total: active.length,
          name,
        });
        if (skippedStepTimer) clearTimeout(skippedStepTimer);
        skippedStepTimer = setTimeout(() => {
          skippedStepTimer = undefined;
          skippedStepLabel = '';
        }, 4000);
      }
    }
    trackedStepStates = nextStates;
  }
  let diagnostics = '';
  const {
    crashReports,
    crashNotice,
    reportOpen,
    reportLoading,
    reportMessage,
    reportDiagnostics,
    reportIncludeDiagnostics,
    reportHappened,
    reviewedCrash,
    showReport,
    refreshCrashReports,
    closeReport,
    reviewCrash,
    discardCrash,
    removeAllCrashes,
    openReport,
  } = createCrashReports({
    api,
    reportError,
    closeModal: () => {
      if (modalTitle) closeModal();
    },
  });
  let aboutOpen = false;
  let whatsNewOpen = false;
  let whatsNewOpener: HTMLElement | null = null;
  let whatsNewReturnPane: WorkspacePane = 'viewer';
  let setupFinishedInSession = false;

  $: whatsNewLabsAvailable = labsVisibility(
    snapshot.engine?.features,
    defaultSettings,
  ).labsAvailable;

  function hasBlockingOverlayForWhatsNew(): boolean {
    return Boolean(
      booting ||
      settings.privacy_choice_made === false ||
      modalTitle ||
      detailsDialog ||
      aboutOpen ||
      stopPrompt ||
      folderQuestion ||
      $reportOpen ||
      libraryOpen ||
      recipesLibraryOpen ||
      settingsOpen ||
      customEditOpen ||
      ffmpegNotice ||
      patchDownloadAsk ||
      $engineDialogOpen ||
      $updateDialogOpen ||
      ($crashNotice && settings.crash_reports && !$reportOpen),
    );
  }

  // Dismiss What's new before any higher-priority dialog appears so two backdrops never stack.
  $: if (
    whatsNewOpen &&
    (modalTitle ||
      detailsDialog ||
      aboutOpen ||
      stopPrompt ||
      folderQuestion ||
      $reportOpen ||
      libraryOpen ||
      recipesLibraryOpen ||
      settingsOpen ||
      customEditOpen ||
      ffmpegNotice ||
      patchDownloadAsk ||
      $engineDialogOpen ||
      $updateDialogOpen ||
      settings.privacy_choice_made === false ||
      ($crashNotice && settings.crash_reports && !$reportOpen && !booting))
  ) {
    whatsNewOpen = false;
    whatsNewOpener = null;
    whatsNewReturnPane = 'viewer';
  }

  function canRestoreElementFocus(el: HTMLElement): boolean {
    if (!el.isConnected || el.closest('[inert]') || el.matches(':disabled')) return false;
    let cursor: HTMLElement | null = el;
    while (cursor) {
      if (cursor.hasAttribute('hidden')) return false;
      const style = getComputedStyle(cursor);
      if (style.display === 'none') return false;
      if (cursor === el && (style.visibility === 'hidden' || style.visibility === 'collapse')) {
        return false;
      }
      cursor = cursor.parentElement;
    }
    return true;
  }

  function currentWorkspacePane(): WorkspacePane {
    if (compactLayout) {
      if (page === 'media') return 'media';
      if (page === 'enhance') return 'enhance';
    }
    return activeWorkspacePane() ?? 'viewer';
  }

  function openWhatsNew(opener?: HTMLElement | null): void {
    if (whatsNewOpen || hasBlockingOverlayForWhatsNew()) return;
    const active =
      typeof document !== 'undefined' && document.activeElement instanceof HTMLElement
        ? document.activeElement
        : null;
    whatsNewOpener = opener ?? (active && active !== document.body ? active : null);
    whatsNewReturnPane = currentWorkspacePane();
    whatsNewOpen = true;
  }

  async function closeWhatsNew(): Promise<void> {
    if (!whatsNewOpen) return;
    const target = whatsNewOpener;
    const fallbackPane = whatsNewReturnPane;
    whatsNewOpener = null;
    whatsNewReturnPane = 'viewer';
    whatsNewOpen = false;
    await tick();
    if (target && canRestoreElementFocus(target)) {
      target.focus();
      if (document.activeElement === target) return;
    }
    if (await focusWorkspacePane(fallbackPane)) return;
    if (fallbackPane === 'media') {
      const fallback =
        document.querySelector<HTMLElement>('.media-pane button:not(:disabled)') ??
        document.querySelector<HTMLElement>('.compact-nav button.active');
      fallback?.focus();
    }
  }
  let resultOpenerError: { jobId?: string; path?: string; error: unknown } | null = null;
  let resultOpenerTimer: ReturnType<typeof setTimeout> | undefined;

  function clearResultOpenerError(): void {
    if (resultOpenerTimer) clearTimeout(resultOpenerTimer);
    resultOpenerTimer = undefined;
    resultOpenerError = null;
  }

  async function runResultOpener(
    title: string,
    path: string,
    run: () => Promise<unknown>,
  ): Promise<void> {
    clearActionError();
    clearResultOpenerError();
    try {
      await run();
    } catch (error) {
      if (isNoHandlerError(error)) {
        resultOpenerError = {
          jobId: shownPick?.kind === 'output' ? shownPick.job_id : undefined,
          path,
          error,
        };
        resultOpenerTimer = setTimeout(clearResultOpenerError, OPENER_FEEDBACK_MS);
        return;
      }
      reportError(title, error, { context: path ? `File: ${path}` : undefined });
    }
  }

  let setupAppearance: UiSettings['appearance'] = 'dark';
  let setupColourBlind = false;
  let setupContrast: NonNullable<UiSettings['contrast']> = 'system';
  let setupSound = false;
  let setupCheckAtLaunch = true;
  let setupMenuBar = true;
  let setupAnonymousCount = true;
  let setupCrashReports = true;
  let privacySaving = false;
  let privacyError = '';

  function previewSetupTheme(
    appearance: UiSettings['appearance'],
    colourBlindPalette: boolean,
    contrast: NonNullable<UiSettings['contrast']>,
  ): void {
    setupAppearance = appearance;
    setupColourBlind = colourBlindPalette;
    setupContrast = contrast;
    themeForRefresh({
      ...snapshot.settings,
      appearance,
      colour_blind_palette: colourBlindPalette,
      contrast,
    });
  }

  // The setup screen closes with focus on its Done button, which is gone: move focus to the main
  // window's first control instead of the page (GUI round 2, D2-17).
  function focusMainAfterSetup(): void {
    const active = document.activeElement;
    if (active && active !== document.body && active.isConnected) return;
    const candidates = document.querySelectorAll<HTMLElement>(
      '.app-shell :is(a[href], button, input, select, textarea, [tabindex]):not(:disabled):not([tabindex="-1"])',
    );
    for (const candidate of candidates) {
      candidate.focus();
      if (document.activeElement === candidate) return;
    }
  }

  async function finishSetup(choices: {
    appearance: UiSettings['appearance'];
    colourBlind: boolean;
    checkAtLaunch: boolean;
    anonymousCount: boolean;
    crashReports: boolean;
    menuBar: boolean | null;
    contrast: NonNullable<UiSettings['contrast']>;
    sound: boolean;
  }): Promise<void> {
    privacySaving = true;
    privacyError = '';
    try {
      await api.setPrivacyChoice({
        appearance: choices.appearance,
        colourBlindPalette: choices.colourBlind,
        contrast: choices.contrast,
        showInMenuBar: choices.menuBar,
        completionSound: choices.sound,
        checkAtLaunch: choices.checkAtLaunch,
        anonymousCount: choices.anonymousCount,
        crashReports: choices.crashReports,
      });
      snapshot = {
        ...snapshot,
        settings: {
          ...snapshot.settings,
          appearance: choices.appearance,
          colour_blind_palette: choices.colourBlind,
          contrast: choices.contrast,
          show_in_menu_bar: choices.menuBar ?? snapshot.settings.show_in_menu_bar,
          completion_sound: choices.sound,
          notify_on_finish: choices.sound ? true : snapshot.settings.notify_on_finish,
          privacy_choice_made: true,
          check_updates_at_launch: choices.checkAtLaunch,
          anonymous_update_count: choices.anonymousCount,
          crash_reports: choices.crashReports,
        },
      };
      setupFinishedInSession = true;
      themeForRefresh(snapshot.settings);
      void tick().then(focusMainAfterSetup);
      if (choices.checkAtLaunch) {
        void (async () => {
          try {
            const status = await api.updateStatus();
            if (status.configured && !status.managed_by_store && status.stage === 'idle') {
              const next = await api.checkUpdateAtLaunch(status.channel);
              updateState.set(next);
              if (
                snapshot.engines?.supported &&
                !snapshot.engines.managed_by_store &&
                !snapshot.engines.catalog.length
              ) {
                await refresh();
              }
            }
          } catch {
            // Offline or feed unavailable; never block setup or surface an error on Done.
          }
        })();
      }
    } catch (error) {
      privacyError = String(error);
    } finally {
      privacySaving = false;
    }
  }
  let integration: IntegrationStatus | null = null;
  let modalKind: 'message' | 'performance' | 'integrations' = 'message';
  let modalTitle = '';
  let modalMessage = '';
  let modalDetails: string[] = [];
  let actionError: ActionError | null = null;
  let detailsDialog: ActionError | null = null;
  let diagnosticsCopied = false;
  let diagnosticsCopiedTimer: ReturnType<typeof setTimeout> | undefined;
  let modalElement: HTMLElement | undefined;
  /** Set for a yes/no question: the modal then offers Cancel and the confirm action. */
  let modalConfirm: {
    label: string;
    run: (dontAskAgain?: boolean) => Promise<void>;
    cancel?: () => void;
    primary?: boolean;
    /** Puts the destructive button first and keeps Cancel last as the default (ADD:273, #248). */
    cancelLast?: boolean;
    /** Gives initial focus to the confirm button instead of Cancel (for recoverable actions). */
    confirmDefault?: boolean;
    /** Optional "Don't ask again" checkbox + hint; checked state is passed to `run` on confirm. */
    dontAskAgain?: {
      label: string;
      hint?: string;
    };
    /** Words the question for the list as it is now. */
    titleFor?: (count: number) => string;
    /** What the question counts; the Inputs by default. */
    countOf?: () => number;
  } | null = null;
  let modalDontAskAgain = false;
  let stopPrompt: {
    scope: 'queue' | 'media';
    mediaId: string;
    jobId: string;
    fileName: string;
  } | null = null;
  let folderQuestion: AddFolderQuestion | null = null;
  let folderQuestionQueue: AddFolderQuestion[] = [];
  let folderQuestionRemember = false;
  let folderQuestionDuringRun = false;
  let queueMutationVersion = 0;
  let stopDontAskAgain = false;
  $: if (stopPrompt) {
    const status = snapshot.jobs.find((job) => job.id === stopPrompt?.jobId)?.status;
    if (status === 'completed' || status === 'failed' || status === 'cancelled') {
      closeEndedStopModal();
    } else if (snapshot.runtime.active_job_id !== stopPrompt.jobId) {
      closeStopModal();
    }
  }
  $: stopPromptBody = (() => {
    if (!stopPrompt) return '';
    const activeJob = snapshot.jobs.find((job) => job.id === stopPrompt?.jobId);
    const media = activeJob
      ? snapshot.media.find((item) => item.id === activeJob.media_id)
      : undefined;
    if (activeJob?.media_kind === 'image') {
      if (snapshot.runtime.main_model === 'done') return $t('stopPrompt.photoMainModelDone');
      const finished = snapshot.runtime.tiles_completed ?? 0;
      const tiles = keptTilesText(finished, snapshot.runtime.tiles_total ?? 0, $t);
      return tiles
        ? $t('stopPrompt.photoTilesFinished', { count: finished, tiles })
        : $t('stopPrompt.photoPartFinished');
    }
    const done = snapshot.runtime.frames_processed ?? 0;
    const totalFrames = snapshot.runtime.total_frames || media?.frame_count || 0;
    const totalDuration = media?.duration_seconds ?? 0;
    if (done > 0 && totalFrames > 0 && totalDuration > 0) {
      const finished = Math.min(totalDuration, Math.max(0, (done / totalFrames) * totalDuration));
      // Under a second a clock would read 0:00, so the frames are counted.
      return finished < 1
        ? $t('stopPrompt.videoFramesFinished', {
            count: done,
            done: formatNumber(done, { useGrouping: false }),
            total: formatNumber(totalFrames, { useGrouping: false }),
          })
        : $t('stopPrompt.videoClockFinished', {
            done: formatVideoClock(finished),
            total: formatVideoClock(totalDuration),
          });
    }
    return $t('stopPrompt.videoPartFinished');
  })();
  // The Clear question counts the list as it is when answered, not as it was when asked.
  $: if (modalConfirm?.titleFor) {
    const left = modalConfirm.countOf ? modalConfirm.countOf() : snapshot.media.length;
    if (left) modalTitle = modalConfirm.titleFor(left);
    else closeModal();
  }
  // The FFmpeg notice: once per batch of videos LocalSR cannot decode, and
  // before an H.264/HEVC export starts without a selected FFmpeg.
  let ffmpegNotice: { context: 'open' | 'export'; paths: string[] } | null = null;
  let stateRefresh: ReturnType<typeof setTimeout> | undefined;
  let runtimePulseTimer: ReturnType<typeof setTimeout> | undefined;
  let pendingRuntimePulses: WorkerEnvelope[] = [];
  let startingRequest = false;
  let handlingLaunchIntents = false;
  let lastImageTask: Exclude<TaskKind, 'video'> = 'upscale';
  let upscalerBeforeSameSize = '';
  let livePreviewWarning = '';
  let preparing = false;
  let preparingCancelled = false;
  let preparingThen = '';
  let preparingTotalBytes = 0;
  let preparingPendingIds: string[] = [];
  /** Set when a "Download …, then …" finished but the task or the pictures it was pressed for
   *  changed meanwhile, so nothing started: the status line asks for Start instead. */
  let downloadedNote = '';
  const isMac = typeof navigator !== 'undefined' && systemPlatform() === 'macos';
  $: trashWord =
    typeof navigator !== 'undefined'
      ? trashName(systemPlatform(), $t)
      : $t('outputs.trash.nameMacLinux');
  let libraryOpen = false;
  let libraryContext: {
    slot: 'primary' | 'fix' | 'face' | 'browse' | 'edit' | 'try';
    fix?: Exclude<FixKind, 'faces'>;
    select?: string;
  } = { slot: 'browse' };
  let settingsOpen = false;
  let settingsSection: SettingsSection = 'general';
  let settingsFocusTarget: 'hardware' | 'ffmpeg' | null = null;
  let modelLibraryComponent: typeof import('./ModelLibrary.svelte').default | null = null;
  let recipesLibraryComponent: typeof import('./RecipesLibrary.svelte').default | null = null;
  let settingsSheetComponent: typeof import('./SettingsSheet.svelte').default | null = null;
  let performanceDialogComponent: typeof import('./PerformanceDialog.svelte').default | null = null;

  function createLazyDialog<T>(
    name: () => string,
    load: () => Promise<{ default: T }>,
    assign: (component: T) => void,
    onFail: () => void,
  ): () => Promise<boolean> {
    let loaded = false;
    let pending: Promise<boolean> | null = null;
    return () => {
      if (loaded) return Promise.resolve(true);
      pending ??= load()
        .then((mod) => {
          loaded = true;
          assign(mod.default);
          return true;
        })
        .catch((error) => {
          pending = null;
          onFail();
          showDetailsDialog($t('app.error.openNamed', { name: name() }), error);
          return false;
        });
      return pending;
    };
  }

  const ensureModelLibrary = createLazyDialog(
    () => $t('modelLibrary.title'),
    () => import('./ModelLibrary.svelte'),
    (component) => (modelLibraryComponent = component),
    () => (libraryOpen = false),
  );
  const ensureRecipesLibrary = createLazyDialog(
    () => $t('recipes.title'),
    () => import('./RecipesLibrary.svelte'),
    (component) => (recipesLibraryComponent = component),
    () => (recipesLibraryOpen = false),
  );
  const ensureSettingsSheet = createLazyDialog(
    () => $t('settings.title'),
    () => import('./SettingsSheet.svelte'),
    (component) => (settingsSheetComponent = component),
    () => (settingsOpen = false),
  );
  const ensurePerformanceDialog = createLazyDialog(
    () => $t('app.diagnostics.modalTitle'),
    () => import('./PerformanceDialog.svelte'),
    (component) => (performanceDialogComponent = component),
    () => {},
  );

  function openSettings(
    section: SettingsSection = 'general',
    focusTarget: 'hardware' | 'ffmpeg' | null = null,
  ): void {
    settingsSection = section;
    settingsFocusTarget = focusTarget;
    settingsOpen = true;
    ensureSettingsSheet();
  }
  let startingJob = false;
  let requestingCancel = false;
  let movingModels = false;
  let cacheSize: number | null = null;
  let clearingCache = false;

  async function loadCacheSize(): Promise<void> {
    try {
      cacheSize = await api.getCacheSize();
    } catch (error) {
      cacheSize = null;
      reportError($t('app.cache.readFailed'), error);
    }
  }

  /** Clearing is safe but slows the next start of each model, so it asks first. */
  async function askClearCache(): Promise<void> {
    if (clearingCache) return;
    const size = cacheSize ? ` (${formatBytes(cacheSize)})` : '';
    showModal($t('app.cache.clearConfirmTitle'), $t('app.cache.clearConfirmBody', { size }));
    modalConfirm = { label: $t('settings.storage.cache.clear'), run: clearCache };
  }

  const requestedThumbnails = new Set<string>();

  function requestThumbnail(media: MediaItem): void {
    if (!media.path || media.probe_status !== 'ready' || requestedThumbnails.has(media.path))
      return;
    requestedThumbnails.add(media.path);
    void api.probePath(media.path).catch(() => {
      requestedThumbnails.delete(media.path);
    });
  }

  async function clearCache(): Promise<void> {
    if (clearingCache) return;
    clearActionError();
    clearingCache = true;
    try {
      cacheSize = await api.clearCache();
      requestedThumbnails.clear();
      previewPane?.allowPreviewRetry();
      pairKey = '';
      pairRequest += 1;
      imageComparisonKey = '';
      compareRevision += 1;
      await refresh();
    } catch (error) {
      reportError($t('app.cache.clearFailed'), error);
    } finally {
      clearingCache = false;
    }
  }
  let modelMoveProgress: ModelMoveProgress | null = null;
  // Between two jobs of a queue the host already runs the next one while the window still
  // shows none: its row is queued or starting until the next refresh brings it up.
  // A run no longer locks the panel (EQ-1): a job keeps what it was queued with, and a change
  // reaches only the jobs queued after it. Only the short locks of a start being sent or a model
  // move do. `workLocked` is what still waits for the run: the engine, the model folder.
  $: runBusy =
    Boolean(snapshot.runtime.active_job_id) ||
    snapshot.jobs.some((job) => job.status === 'queued' || job.status === 'starting');
  // A queue being cancelled locks the panel until the engine has stopped and cleaned up.
  $: settingsLocked = startingJob || startingRequest || movingModels || cancelling;
  $: workLocked = settingsLocked || runBusy;
  $: activeJobRow = snapshot.runtime.active_job_id
    ? snapshot.jobs.find((job) => job.id === snapshot.runtime.active_job_id)
    : undefined;
  $: cancelling =
    requestingCancel ||
    snapshot.runtime.status_title === 'Cancelling' ||
    snapshot.runtime.status_title === $t('native.tray.action.cancelling') ||
    (activeJobRow
      ? activeJobRow.status === 'cancelling'
      : snapshot.jobs.some((job) => job.status === 'cancelling'));
  // A cancel asked for, the engine not yet idle: what the window says until it is.
  $: stoppingJobs = snapshot.jobs.filter((job) => job.status === 'cancelling').length;
  // One file is stopping while others wait: the queue itself is not being cancelled.
  $: stoppingOne =
    cancelling && stoppingJobs <= 1 && snapshot.jobs.some((job) => job.status === 'queued');
  let keepingStoppedPart = false;
  let stopCannotKeep: { jobId: string; text: string } | null = null;
  $: stoppingDetail =
    (stopCannotKeep && snapshot.runtime.active_job_id === stopCannotKeep.jobId
      ? stopCannotKeep.text
      : '') ||
    (keepingStoppedPart
      ? $t('app.stop.savingFinishedPart')
      : stoppingOne
        ? $t('app.stop.oneOthersWait')
        : stoppingJobs > 1
          ? $t('app.stop.stoppingPhotos', { count: stoppingJobs })
          : $t('app.stop.waitingEngine'));
  let stopWasOn = false;
  /** Jobs that ended as a kept, unfinished result in this session. */
  const keptJobIds = new Set<string>();
  let stopRunSince: number | null = null;
  let stoppedNote = '';
  let stoppedJobIds = new Set<string>();
  $: trackStop(cancelling, runSince);
  /** The count of finished pictures of the run, shown once when the engine is idle again. */
  function trackStop(now: boolean, since: number | null): void {
    if (now && !stopWasOn) {
      stopRunSince = since;
      stoppedNote = '';
      stoppedJobIds = new Set();
      if (
        stopCannotKeep &&
        snapshot.runtime.active_job_id !== stopCannotKeep.jobId &&
        !snapshot.jobs.some(
          (job) =>
            job.id === stopCannotKeep!.jobId &&
            ['starting', 'running', 'cancelling'].includes(job.status),
        )
      ) {
        stopCannotKeep = null;
      }
    } else if (!now && stopWasOn && !snapshot.runtime.active_job_id) {
      const own = snapshot.jobs.filter(
        (job) =>
          stopRunSince !== null && job.created_at >= stopRunSince && job.status !== 'interrupted',
      );
      stoppedJobIds = new Set(
        own
          .filter((job) => job.status === 'cancelled' || keptJobIds.has(job.id))
          .map((job) => job.id),
      );
      if (stopCannotKeep && !stoppedJobIds.has(stopCannotKeep.jobId)) {
        stopCannotKeep = null;
      }
      // A kept part is saved as a completed job; it is not a finished one.
      const kept = own.filter((job) => keptJobIds.has(job.id)).length;
      const finished = own.filter(
        (job) => job.status === 'completed' && !keptJobIds.has(job.id),
      ).length;
      stoppedNote =
        stoppedJobIds.size > 0
          ? kept
            ? $t('app.status.stoppedSummaryKept', { finished, total: own.length, kept })
            : $t('app.status.stoppedSummary', { finished, total: own.length })
          : '';
    }
    stopWasOn = now;
  }
  $: if ((snapshot.runtime.active_job_id && !cancelling) || startingJob) {
    stoppedNote = '';
    stopCannotKeep = null;
    stoppedJobIds = new Set();
  }
  $: visibleStoppedNote =
    !snapshot.runtime.active_job_id &&
    selectedLatestJob &&
    stoppedJobIds.has(selectedLatestJob.id) &&
    !selectedPinned &&
    !outcomeFromOtherTask
      ? stopCannotKeep && stopCannotKeep.jobId === selectedLatestJob.id
        ? stopCannotKeep.text
        : stoppedNote
      : '';
  $: if (snapshot.runtime.active_job_id || preparing) downloadedNote = '';

  /** Hardware and low priority chosen in Advanced for this session; Settings saves the
   * defaults. A new default in Settings ends the session choice for that setting. */
  let sessionChoice: Partial<
    Pick<UiSettings, 'device_id' | 'automatic_device' | 'neural_engine' | 'low_priority'>
  > = {};
  const sessionKeys = ['device_id', 'automatic_device', 'neural_engine', 'low_priority'] as const;
  $: selectedMedia = snapshot.media.find((media) => media.selected) ?? snapshot.media[0];
  $: defaultSettings = withListedDevice(snapshot.settings, snapshot.capabilities);
  $: sharedSettings = withListedDevice(
    { ...snapshot.settings, ...sessionChoice },
    snapshot.capabilities,
  );
  $: settings = effectiveSettings(sharedSettings, selectedMedia);
  // The worker owns live edit admission. Keep a blocked preference available for review.
  let editPreviews: EditMemoryPreview[] = [];
  let editCheckState: 'checking' | 'ready' | 'unknown' = 'checking';
  let editCheckedKey = '';
  let editCheckGeneration = 0;
  const emptyEditPreviews: EditMemoryPreview[] = [];
  $: editModels = available(snapshot.edit.models);
  $: editFeatures = snapshot.engine?.features ?? [];
  $: hasEditPreview = editFeatures.includes(EDIT_PREVIEW_FEATURE);
  $: editPreferredModel =
    settings.edit_model_id === '__custom__'
      ? (snapshot.edit.custom_model ?? undefined)
      : editModels.find((model) => model.model_id === settings.edit_model_id);
  $: selectedEditAdapter = snapshot.capabilities.devices.find(
    (device) => device.id === settings.device_id,
  );
  $: editProbeDevice =
    selectedEditAdapter?.is_integrated && selectedEditAdapter.id.startsWith('cuda:')
      ? snapshot.capabilities.devices.find((device) => device.id === 'cpu')
      : (selectedEditAdapter ??
        editDevice(snapshot.capabilities, settings) ??
        snapshot.capabilities.devices.find((device) => device.id === 'cpu'));
  $: editCandidates = makeEditCandidates(
    editModels,
    snapshot.edit.custom_model,
    editRuntime,
    settings,
    editProbeDevice && !editGpuDevice(editProbeDevice) && editProbeDevice.id !== 'cpu'
      ? undefined
      : editProbeDevice,
    snapshot.edit.addons,
    editFeatures,
    expandModeNow ? 0 : (snapshot.edit.references?.length ?? 0),
    Boolean(editExpandNow),
    expandModeNow ? [] : (snapshot.edit.user_loras ?? []).map((lora) => lora.id),
  );
  $: editRequestKey = editProbeDevice
    ? JSON.stringify([
        editProbeDevice.id,
        editCandidates,
        settings.edit_model_id,
        settings.edit_steps,
        editRuntime,
      ])
    : '';
  $: editMemoryBusy = Boolean(
    snapshot.runtime.active_job_id ||
    snapshot.runtime.active_batch_job_ids?.length ||
    snapshot.jobs.some((job) => job.status === 'starting'),
  );
  // The worker emits a state change after each preview reply. A new snapshot with the
  // same task and request key must not launch the same memory check again.
  $: editTaskSelected = settings.task === 'edit';
  $: if (hasEditPreview && !editMemoryBusy && (editTaskSelected || libraryOpen) && editRequestKey) {
    void refreshEditMemory(editRequestKey);
  }
  $: visibleEditPreviews = hasEditPreview
    ? editCheckedKey === editRequestKey
      ? editPreviews
      : emptyEditPreviews
    : undefined;
  $: activeEditPreview = editPreviewChoice(visibleEditPreviews ?? [], settings.edit_model_id ?? '');
  $: preferredEditPreview = visibleEditPreviews?.find(
    (result) => result.model_id === settings.edit_model_id,
  );
  $: nextEditPreview = editPreviewChoice(visibleEditPreviews ?? [], '');
  $: checkedEditModel = !hasEditPreview
    ? editPreferredModel
    : activeEditPreview?.model_id === '__custom__'
      ? editPreferredModel
      : editModels.find((model) => model.model_id === activeEditPreview?.model_id);
  // While the memory check answers new settings, the Edit row keeps a model: the one chosen,
  // else the one the last answer admitted. Without it the row and its menu went away for as
  // long as the check ran, right after a model was chosen (GUI check 18 Dec, item 4). Start
  // stays blocked by `Checking memory…` until the answer comes.
  let lastCheckedEditModel: EditModel | undefined;
  $: if (checkedEditModel) lastCheckedEditModel = checkedEditModel;
  $: editAnswerPending =
    settings.task === 'edit' &&
    hasEditPreview &&
    !editMemoryBusy &&
    editCheckState === 'checking' &&
    editCheckedKey !== editRequestKey;
  $: editModel =
    checkedEditModel ??
    (editAnswerPending ? (editPreferredModel ?? lastCheckedEditModel) : undefined);
  $: editingDevice = hasEditPreview
    ? (snapshot.capabilities.devices.find((device) => device.id === activeEditPreview?.device) ??
      editProbeDevice)
    : editDevice(snapshot.capabilities, settings);

  function makeEditCandidates(
    models: EditModel[],
    custom: EditModel | null | undefined,
    runtime: string,
    current: UiSettings,
    device: DeviceInfo | undefined,
    addons: EditModel[] | undefined,
    features: string[],
    references: number,
    expanding: boolean,
    userLoraIds: string[] = [],
  ): EditPreviewCandidate[] {
    const canSendUserLoras =
      !expanding && features.includes('edit_user_loras') && userLoraIds.length > 0;
    return [...models, ...(custom?.installed ? [custom] : [])]
      .filter(
        (model) =>
          (runtime || model.runtime === 'kandinsky5_i2i') &&
          (model.max_references ?? 0) >= references,
      )
      .map((model) => {
        const expert = editExpert(current, model, device, features);
        return {
          model_id: model.model_id,
          max_dimension: current.edit_max_dimension,
          speed: editRunsQuick(current, model, addons, features) ? 'lightning' : 'full',
          edit_text_encoder: expert.textEncoder,
          edit_vae: expert.vae,
          edit_vram_limit_mb: expert.vramLimitMb,
          edit_allow_any_size: expert.allowAnySize && current.edit_max_dimension > 0,
          edit_allow_over_minimum:
            expert.allowOverMinimum && model.model_id === current.edit_model_id,
          ...expandPreviewFlag(expanding, model),
          ...(canSendUserLoras && model.runtime !== 'kandinsky5_i2i'
            ? { user_lora_ids: userLoraIds }
            : {}),
        };
      });
  }

  async function refreshEditMemory(key = editRequestKey): Promise<EditMemoryPreview[] | undefined> {
    if (!key || !hasEditPreview) return undefined;
    if (snapshot.runtime.active_job_id || snapshot.runtime.active_batch_job_ids?.length) {
      return editCheckedKey === key ? editPreviews : undefined;
    }
    const generation = ++editCheckGeneration;
    const [device, candidates] = JSON.parse(key) as [string, EditPreviewCandidate[]];
    editCheckState = 'checking';
    try {
      const reply = await api.previewEditMemory(device, candidates, editRuntime);
      if (generation !== editCheckGeneration || key !== editRequestKey || reply.device !== device)
        return undefined;
      if (reply.busy) {
        if (editCheckedKey === key) {
          editCheckState = editPreviews.length || !candidates.length ? 'ready' : 'unknown';
          return editPreviews;
        }
        editPreviews = [];
        editCheckedKey = key;
        editCheckState = 'unknown';
        return undefined;
      }
      editPreviews = reply.results;
      editCheckedKey = key;
      editCheckState = reply.results.length || !candidates.length ? 'ready' : 'unknown';
      return editPreviews;
    } catch {
      if (generation !== editCheckGeneration || key !== editRequestKey) return undefined;
      editPreviews = [];
      editCheckedKey = key;
      editCheckState = 'unknown';
      return undefined;
    }
  }

  $: editSizeAlternative =
    preferredEditPreview?.smaller_size ??
    (!editPreferredModel && settings.edit_max_dimension
      ? visibleEditPreviews?.find((entry) => entry.automatic && entry.smaller_size)?.smaller_size
      : undefined);
  $: editAlternativeModel =
    editPreferredModel && !preferredEditPreview?.plan && !editSizeAlternative
      ? editModels.find((model) => model.model_id === nextEditPreview?.model_id)
      : undefined;
  $: editAlternativeText = editSizeAlternative
    ? $t('app.edit.altSize', { px: editSizeAlternative })
    : editAlternativeModel && nextEditPreview?.plan
      ? $t('app.edit.altModelAtSize', {
          model: editAlternativeModel.name,
          px: nextEditPreview.plan.max_dimension,
        })
      : '';
  function useEditAlternative(): void {
    if (editSizeAlternative) {
      updateSettings({ edit_max_dimension: editSizeAlternative });
    } else if (editAlternativeModel) {
      useEditModel(editAlternativeModel);
    }
  }
  function useRecommendedEdit(): void {
    updateSettings({ edit_model_id: '', edit_max_dimension: 0, edit_steps: 0 });
  }
  // Quick: the model's speed add-on, while the engine lists `edit_lightning`.
  $: editQualityModel = editModel ?? editPreferredModel;
  $: editAddon = editSpeedAddon(
    editQualityModel,
    snapshot.edit.addons,
    snapshot.engine?.features ?? [],
  );
  $: editSpeedNow = editSpeed(settings, editQualityModel, editAddon);
  // Quick holds the add-on in memory too, so its fit is judged with the add-on's peak.
  $: editFit = hasEditPreview
    ? editPreviewFit(activeEditPreview ?? preferredEditPreview ?? null)
    : editModel
      ? editFitFor(
          editModel,
          snapshot.capabilities,
          editingDevice,
          editSpeedNow === 'lightning',
          editExpertState,
          editSpeedNow === 'lightning' ? editAddon : undefined,
          editUserLoraBytesNow,
        )
      : 'unknown';
  $: editExpertState = editExpert(
    settings,
    editModel,
    editingDevice,
    snapshot.engine?.features ?? [],
  );
  $: editOverMinimum = editModelOverMinimum(
    editModel,
    snapshot.capabilities,
    editingDevice,
    editExpertState,
  );
  $: editSizeAllowed = editRecommendedSize(
    editModel,
    snapshot.capabilities,
    editingDevice,
    editExpertState,
    editSpeedNow === 'lightning' ? editAddon : undefined,
    editUserLoraBytesNow,
  );
  $: editSizeShown =
    activeEditPreview?.plan?.max_dimension ??
    (hasEditPreview && settings.edit_max_dimension
      ? settings.edit_max_dimension
      : editSizeFor(settings.edit_max_dimension, editSizeAllowed, editExpertState));
  $: editSysState =
    editModel && !hasEditPreview
      ? editSystemMemoryState(
          editModel,
          snapshot.capabilities,
          editingDevice,
          editSizeShown,
          editExpertState,
          editSpeedNow === 'lightning' ? editAddon : undefined,
          runBusy ? FREE_MEMORY_UNKNOWN : snapshot.runtime.live_system_ram_available,
          editUserLoraBytesNow,
        )
      : undefined;
  $: editRuntime = editRuntimeOverride || snapshot.edit.runtime_path;
  $: editSupported = snapshot.engine?.features.includes(stepFeature('edit')) === true;
  $: editBlockReason =
    settings.task !== 'edit'
      ? ''
      : hasEditPreview
        ? liveEditBlockReason(
            editSupported,
            editRuntime,
            editCheckState,
            editRequestKey,
            editMemoryBusy,
            activeEditPreview,
            preferredEditPreview,
            visibleEditPreviews,
            editPreferredModel,
            editAlternativeText,
            snapshot.capabilities.system_ram_total,
          )
        : !editingDevice
          ? $t('app.edit.blockNoGpu')
          : !editSupported
            ? $t('app.edit.blockEngineCannotEdit')
            : !editRuntime && editModel?.runtime !== 'kandinsky5_i2i'
              ? $t('app.edit.blockMissingRuntime')
              : !editModel
                ? $t('app.edit.blockChooseModel')
                : settings.edit_model_id === '__custom__' && !editModel.installed
                  ? $t('app.edit.blockChooseCustomAgain')
                  : (editFit === 'too_heavy' && !editOverMinimum) ||
                      (editOverMinimum && Boolean(editSysState?.minimumExceedsTotal))
                    ? editBlockMemoryMessage(editModel, editingDevice, editSysState)
                    : '';
  function liveEditBlockReason(
    supported: boolean,
    runtime: string,
    status: typeof editCheckState,
    requestKey: string,
    busy: boolean,
    active: EditMemoryPreview | undefined,
    preferred: EditMemoryPreview | undefined,
    previews: EditMemoryPreview[] | undefined,
    model: EditModel | undefined,
    alternative: string,
    totalRam: number,
  ): string {
    if (!supported || (!runtime && model?.runtime !== 'kandinsky5_i2i'))
      return $t('app.edit.blockNotAvailableBuild');
    if (model?.model_id === '__custom__' && !model.installed)
      return $t('app.edit.blockChooseCustomAgain');
    if (busy) return active ? '' : $t('app.edit.blockChecksAtStart');
    if (!requestKey) return $t('app.edit.blockCannotCheckMemory');
    if (status === 'checking' || editCheckedKey !== requestKey)
      return $t('app.edit.blockCheckingMemory');
    if (active) return '';
    if (
      status === 'unknown' ||
      (previews?.length && previews.every((entry) => entry.reason === 'unknown_memory'))
    )
      return $t('app.edit.blockCannotCheckMemory');
    if (
      !previews?.length &&
      model &&
      (model.max_references ?? 0) < (snapshot.edit.references?.length ?? 0)
    )
      return $t('app.edit.blockRefsUnsupported');
    const first =
      preferred ??
      previews?.find((entry) => entry.automatic && entry.smaller_size) ??
      previews?.find((entry) => entry.reason === 'host_memory') ??
      previews?.find((entry) => entry.reason === 'mac_minimum') ??
      previews?.[0];
    if (alternative && first?.smaller_size) return backendDetail(first.message, $t);
    // The device, not the memory, rules this model out: no "won't fit right now" before it.
    if (first?.reason === 'unsupported_device' && first.model_id === model?.model_id)
      return backendDetail(first.message, $t);
    if (alternative && model)
      return $t('app.edit.blockWontFit', {
        model: model.name,
        message: backendDetail(first?.message ?? '', $t),
      });
    if (
      previews?.length &&
      previews.length === editCandidates.length &&
      previews.every(
        (entry) =>
          !entry.plan &&
          !entry.sizes.length &&
          [
            'unsupported_device',
            'host_memory',
            'gpu_memory',
            'gpu_minimum',
            'mac_minimum',
          ].includes(entry.reason),
      )
    )
      return $t('modelSizes.emptyWithAlternative', {
        alternative: $t('enhance.panel.task.upscaleAndRestore'),
      });
    // Nothing chosen, and no model the engine picks by itself can run on this hardware (a PC
    // without a supported GPU, or a card below every minimum). Labs and licence-gated models
    // run only when chosen in the library, so none is named here. Once a default model runs on
    // the CPU, the engine admits it (`automatic` with a plan) and this line no longer shows.
    if (
      !model &&
      previews?.length &&
      !previews.some(
        (entry) => entry.automatic && !['unsupported_device', 'gpu_minimum'].includes(entry.reason),
      )
    )
      return $t('app.edit.blockNoDefaultModel');
    if (first?.reason === 'runtime') return backendDetail(first.message, $t);
    if (first?.reason === 'mac_minimum') {
      const minimum = previews
        ?.filter((entry) => entry.reason === 'mac_minimum')
        .reduce((floor, entry) => Math.min(floor, entry.required_bytes), Infinity);
      if (minimum && Number.isFinite(minimum))
        return $t('app.edit.blockMacMinimum', { gb: minimum / 1024 ** 3 });
    }
    if (
      first?.reason === 'host_memory' &&
      !first.available_gpu &&
      first.device === 'cpu' &&
      first.required_bytes > totalRam
    )
      return (
        backendDetail(first.message.replace(/ About [^.]+(?:\.\d+)? GB is free now\.$/, ''), $t) +
        ` ${$t('app.edit.useFix')}`
      );
    // A message that already says what to do ("… check again, or use …") stands alone.
    const detail = backendDetail(first?.message ?? '', $t);
    if (/check again/i.test(first?.message ?? '')) return detail;
    return [detail, $t('app.edit.blockCloseOtherApps')].filter(Boolean).join(' ');
  }

  $: editPlanNote =
    hasEditPreview && activeEditPreview?.plan
      ? runBusy
        ? $t('app.edit.blockChecksAtStart')
        : editOnCpuRoute(editModel)
          ? $t('app.edit.planCpuFallback', { model: editFamilyLabel(editModel?.family ?? '') })
          : !settings.edit_max_dimension && editSizeShown < activeEditPreview.ceiling
            ? $t('app.edit.planUsingSize', { px: editSizeShown })
            : editRunsOnCpu(editModel)
              ? $t('app.edit.planCpuSlow')
              : activeEditPreview.device.startsWith('cuda') &&
                  activeEditPreview.plan.offload &&
                  editModel?.quantization === 'Q2_K'
                ? $t('app.edit.planOffloadSlower')
                : ''
      : '';
  function editBlockMemoryMessage(
    model: EditModel,
    device: DeviceInfo,
    sysState?: ReturnType<typeof editSystemMemoryState>,
  ): string {
    return editBlockMemoryText(
      {
        model,
        device,
        capabilities: snapshot.capabilities,
        editModels,
        expert: editExpertState,
        sysState,
      },
      $t,
    );
  }
  // The instruction Start sends: 1 to 4000 characters once trimmed.
  $: editReferences = snapshot.edit.references ?? [];
  $: editRefLimit = referenceLimit(editModel);
  $: editUserLoras = snapshot.edit.user_loras ?? [];
  $: editSupportsUserLoras =
    settings.task === 'edit' &&
    !expandModeNow &&
    modelSupportsUserLoras(editModel, snapshot.engine?.features ?? []);
  $: effectiveEditUserLoras = editSupportsUserLoras ? editUserLoras : [];
  $: editUserLoraBytesNow = editUserLoraBytes(effectiveEditUserLoras);
  $: editMissingLoraReason = editSupportsUserLoras ? missingLoraBlockReason(editUserLoras, $t) : '';
  $: editReferenceReasonBase =
    (settings.task === 'edit' && snapshot.engine?.features.includes('edit_references')
      ? referenceBlockReason(editReferences, editRefLimit)
      : '') || editMissingLoraReason;
  // Expand (Labs): Edit › Mode = Expand (Labs on, the engine lists it), the add-on, the
  // expansion set on the open photo, and what it needs. Mode = Change never sends a size, even
  // one remembered for the photo.
  $: expandModeNow =
    settings.task === 'edit' &&
    expandAvailable(snapshot.engine?.features, Boolean(settings.expand)) &&
    $expandMode;
  $: expandAddon = expandAddonOf(snapshot.edit.addons, snapshot.engine?.features);
  $: expandPhotoTooSmall = Boolean(
    expandModeNow &&
    selectedMedia?.kind === 'image' &&
    selectedMedia.width > 0 &&
    selectedMedia.height > 0 &&
    expandPhotoIsTooSmall(selectedMedia),
  );
  $: editExpandNow =
    expandModeNow && selectedMedia?.kind === 'image' && !expandPhotoTooSmall
      ? toRequest($expandSides[selectedMedia.id])
      : undefined;
  // The prompt Start sends: Expand has its own (optional), Change the one of What to change.
  $: editPromptNow = expandModeNow ? $expandPrompt : editPrompt;
  // A painted mask stays for Change; the engine refuses it with an expand, so Start waits.
  $: expandMaskBlock = Boolean(expandModeNow && editMasked);
  $: expandModelBlocked = Boolean(
    expandModeNow && expandCannotLine(editModel ?? editPreferredModel),
  );
  // The model that can expand and the label of its Use it: its size while it is not downloaded.
  $: expandModelChoice = (() => {
    const kleins = editModels.filter((model) => modelCanExpand(model));
    return (
      kleins.find((model) => model.installed) ??
      recommendAnyEditModel(kleins, snapshot.capabilities, editingDevice) ??
      kleins[0]
    );
  })();
  // FLUX.2 klein runs on an Apple, NVIDIA or AMD GPU only (`image_edit.edit_device_supports`):
  // on a computer without one, Expand says so once instead of offering a model that can't run.
  $: expandDeviceBlocked = Boolean(
    expandModeNow &&
    expandModelChoice &&
    (!expandModelChoice.cpu_only || Boolean(expandModelChoice.cpu_fallback)) &&
    !(editProbeDevice && editGpuDevice(editProbeDevice)),
  );
  $: expandNeedsModel = expandDeviceBlocked
    ? { text: $t('startReasons.expandNeedsGpu'), action: '', use: () => {} }
    : expandModelBlocked && expandModelChoice
      ? {
          text: $t('startReasons.expandNeedsModel', {
            family: editFamilyLabel(expandModelChoice.family),
          }),
          action: expandModelChoice.installed
            ? $t('edit.kind.actionUse')
            : $t('edit.kind.actionUseDownload', {
                size: formatBytes(expandModelChoice.total_size_bytes),
              }),
          use: () => useEditModel(expandModelChoice!),
        }
      : null;
  // Without a GPU for Expand its one line stands alone: no model's memory note or alternative.
  $: editBlockShown = expandDeviceBlocked ? '' : editBlockReason;
  // References stay for Change and are not sent with an expand: they block nothing there.
  $: editReferenceReason = expandModeNow
    ? (expandModelBlocked || expandDeviceBlocked ? (expandNeedsModel?.text ?? '') : '') ||
      (expandPhotoTooSmall ? $t('expand.panel.tooSmall') : '') ||
      (expandMaskBlock ? $t('expand.panel.maskBlocks') : '')
    : editReferenceReasonBase;
  $: editInstructionReady = expandModeNow
    ? editExpandNow !== undefined && $expandPrompt.length <= 4000
    : editPrompt.trim().length > 0 && editPrompt.length <= 4000;
  // Try another: after a finished expand, while the expansion, prompt and model are the same,
  // the primary button runs the next seed. The run of each photo is remembered with its job.
  let expandRuns: Record<string, { key: string; jobId: string }> = {};
  $: expandKeyNow =
    editExpandNow && editModel
      ? expandRunKey({
          sides: editExpandNow,
          prompt: $expandPrompt,
          modelId: editModel.model_id,
          seed: settings.edit_seed,
        })
      : '';
  $: expandLast = selectedMedia ? expandRuns[selectedMedia.id] : undefined;
  $: expandTryAnother =
    expandKeyNow !== '' &&
    !snapshot.runtime.active_job_id &&
    tryAnotherOffered(
      expandLast && {
        key: expandLast.key,
        finished: snapshot.jobs.some(
          (job) => job.id === expandLast.jobId && job.status === 'completed',
        ),
      },
      expandKeyNow,
    );
  $: expandNextSeed = (settings.edit_seed + 1) % 2_147_483_648;
  let tryAnotherInFlight = false;
  let prepareInFlight = false;
  let editRestInFlight = false;
  let trialsInFlight = false;
  let inFlightScopeToken: { attempt: StartAttempt | null } | null = null;
  let inFlightStartToken: { attempt: StartAttempt | null } | null = null;

  function hasLiveStartInFlight(): boolean {
    return (
      Boolean(inFlightStartToken && !inFlightStartToken.attempt?.cancelled) ||
      Boolean(inFlightScopeToken && !inFlightScopeToken.attempt?.cancelled) ||
      editRestInFlight
    );
  }

  async function expandTryAnotherRun(): Promise<boolean> {
    if (tryAnotherInFlight || hasLiveStartInFlight() || prepareInFlight || startingJob) {
      return false;
    }
    tryAnotherInFlight = true;
    try {
      updateSettings({ edit_seed: expandNextSeed });
      await tick();
      return await start();
    } finally {
      tryAnotherInFlight = false;
    }
  }
  $: editReady =
    settings.task !== 'edit' ||
    (!editBlockReason &&
      !editReferenceReason &&
      Boolean(editModel?.installed) &&
      (editSpeedNow !== 'lightning' || Boolean(editAddon?.installed)) &&
      editInstructionReady &&
      (!editModel?.terms_acceptance_required || termsAccepted[editModel.model_id]));
  $: videoTask = effectiveVideoTask(settings);
  $: restoring = isRestoreTask(settings);
  // Kandinsky ImageSR / VOSR (Labs): worker-backed weight-free photo memory plan preview.
  let photoPlans: Record<string, import('./lib/types').PhotoPlanEntry> = {};
  let photoPlanRequest = 0;
  let lastPhotoPlanKey = '';
  let lastPhotoPlanActiveJob = '';

  async function refreshPhotoPlans(deviceId: string): Promise<void> {
    if (!deviceId || !snapshot.engine?.features.includes('photo_plan_preview')) {
      photoPlans = {};
      return;
    }
    const seq = ++photoPlanRequest;
    const scale = Math.max(1, settings.output_scale || 1);
    const width =
      selectedMedia?.kind === 'image' && selectedMedia.width > 0
        ? selectedMedia.width * scale
        : undefined;
    const height =
      selectedMedia?.kind === 'image' && selectedMedia.height > 0
        ? selectedMedia.height * scale
        : undefined;
    const preview =
      typeof api.photoPlanPreview === 'function'
        ? await api.photoPlanPreview(deviceId, width, height)
        : null;
    if (seq !== photoPlanRequest || settings.device_id !== deviceId) return;
    if (!preview || preview.device !== deviceId) {
      photoPlans = {};
      return;
    }
    photoPlans = Object.fromEntries(preview.models.map((entry) => [entry.model_id, entry]));
  }

  $: {
    const hasPreview = Boolean(snapshot.engine?.features.includes('photo_plan_preview'));
    const photoWidth =
      selectedMedia?.kind === 'image' && selectedMedia.width > 0 ? selectedMedia.width : 0;
    const photoHeight =
      selectedMedia?.kind === 'image' && selectedMedia.height > 0 ? selectedMedia.height : 0;
    const nextKey = hasPreview
      ? `${settings.device_id}|${settings.precision}|${libraryOpen ? 1 : 0}|${settings.output_scale}|${photoWidth}x${photoHeight}`
      : '';
    const activeId = snapshot.runtime.active_job_id;
    const jobEnded = Boolean(lastPhotoPlanActiveJob && !activeId);
    lastPhotoPlanActiveJob = activeId;
    if (nextKey !== lastPhotoPlanKey || (jobEnded && hasPreview)) {
      lastPhotoPlanKey = nextKey;
      if (hasPreview) {
        void refreshPhotoPlans(settings.device_id);
      } else {
        photoPlans = {};
      }
    }
  }

  // Kandinsky ImageSR (Labs), a photo bundle chosen in Upscale: its stage, and why it cannot
  // run here ('' when it can).
  $: chosenPhotoModel =
    settings.task === 'upscale' ? photoModel(snapshot, settings.selected_model_id) : undefined;
  $: intelMacEdition = isIntelMacEdition(snapshot.build);
  $: windowsArmEdition = isWindowsArmLabsEdition(snapshot.build);
  $: photoModelReason = chosenPhotoModel
    ? (photoModelUnavailable(
        chosenPhotoModel,
        snapshot.engine,
        snapshot.capabilities,
        settings.device_id,
        {
          plan: photoPlans[chosenPhotoModel.model_id],
          liveAvailableRam: runBusy ? 0 : snapshot.runtime.live_system_ram_available,
          intelMac: intelMacEdition,
        },
      )?.reason ?? '')
    : '';
  // The step names read this: the upscale of a photo bundle at the same size is `Enhance`.
  $: panelNameSettings = {
    ...settings,
    enhance: enhancesAtSameSize(snapshot.catalog, settings),
  };
  // Whatever names the running job is read from the job, not from the panel (EQ-6): the panel
  // describes the next job. The job's own words where the host sends them (C33); else the
  // panel as it was when the job came up, so a change of size or task does not rename a step.
  let jobNameSettings: typeof panelNameSettings | null = null;
  let jobNameFor = '';
  $: if (snapshot.runtime.active_job_id !== jobNameFor) {
    jobNameFor = snapshot.runtime.active_job_id;
    jobNameSettings = jobNameFor ? panelNameSettings : null;
  }
  $: stepNameSettings = (
    jobNameSettings && snapshot.runtime.active_job_id
      ? {
          ...jobNameSettings,
          ...(activeJob?.enhance !== undefined ? { enhance: activeJob.enhance } : {}),
          ...(activeJob?.kind && activeJob.kind !== 'trial' && activeJob.kind !== 'edit'
            ? {
                task: (activeJob.kind === 'restore'
                  ? 'denoise'
                  : activeJob.kind) as typeof settings.task,
              }
            : {}),
        }
      : panelNameSettings
  ) as typeof panelNameSettings;
  $: compatibleModels = modelsForTask(snapshot, settings.task, videoTask);
  $: selectedModel = compatibleModels.find(
    (model) => model.model_id === settings.selected_model_id,
  );
  $: availableVideoModels = available(snapshot.catalog.video_models);
  $: selectedVideoModel = availableVideoModels.find(
    (model) => model.model_id === settings.selected_video_model_id,
  );
  // The fixes this job runs, in order. In Restore the last one is the model itself.
  $: usingTemporalVideo =
    settings.task === 'video' &&
    !restoring &&
    settings.selected_video_model_id !== 'frame_by_frame';
  $: temporalHidesSteps = hidesVideoSteps(usingTemporalVideo, selectedVideoModel);
  $: imageFixes =
    !temporalHidesSteps && settings.task !== 'edit' && Boolean(settings.task)
      ? settings.fix_stages
      : [];
  // Engines without image_multi_fix run one fix at a time.
  $: fixPlanSupported =
    imageFixes.length <= 1 || snapshot.engine?.features.includes(MULTI_FIX_FEATURE) === true;
  $: noRestoreModel =
    restoring && imageFixes.length === 0 && settings.selected_model_id !== '__custom__';
  $: sizeUpscaler = restoring
    ? upscalerBeforeSameSize === '__custom__'
      ? undefined
      : upscalerBeforeSameSize
        ? available(snapshot.catalog.models).find(
            (model) => model.model_id === upscalerBeforeSameSize,
          )
        : choosePresetModel(
            snapshot,
            settings.task === 'video' ? 'video' : 'upscale',
            fixQuality(activeQuality),
            settings.content,
            settings.preset_pins,
            'upscale',
            presetDevice,
          )
    : selectedModel;
  $: sizeMaxScale = sizeUpscaler?.native_scale ?? 4;
  // The photos a size is worked out for: the batch the job takes, or the open photo.
  $: sizePhotos = (settings.batch_mode ? queueSelection : selectedImage ? [selectedImage] : [])
    .filter((media) => media.kind === 'image' && media.width > 0 && media.height > 0)
    .map((media): [number, number] => [media.width, media.height]);
  $: sizeTarget = settings.task === 'upscale' && !restoring ? settings.target_size : null;
  $: sizeProblem = sizeTarget ? $targetSizeDraftProblem || sizeProblemOne || sizeProblemQueue : '';
  $: sizeResult = sizeTarget
    ? sizeProblem
      ? $t('enhance.targetSize.invalid')
      : targetResult(sizeTarget, sizePhotos, $t)
    : selectedMedia && selectedMedia.width > 0 && selectedMedia.height > 0
      ? restoring
        ? `${selectedMedia.width} × ${selectedMedia.height}`
        : `${selectedMedia.width * settings.output_scale} × ${selectedMedia.height * settings.output_scale}`
      : '';
  // The output of a temporal video job on the open video: its short side is the target size.
  $: temporalTarget = settings.video_target_resolution ?? 0;
  $: temporalOutputSize =
    selectedMedia?.kind === 'video' &&
    temporalTarget > 0 &&
    selectedMedia.width > 0 &&
    selectedMedia.height > 0
      ? {
          width:
            Math.floor(
              (selectedMedia.width * temporalTarget) /
                Math.min(selectedMedia.width, selectedMedia.height) /
                2,
            ) * 2,
          height:
            Math.floor(
              (selectedMedia.height * temporalTarget) /
                Math.min(selectedMedia.width, selectedMedia.height) /
                2,
            ) * 2,
        }
      : undefined;
  // Each video model is judged by its own engine: the worker must list it and the device must suit it.
  // Its memory floors scale with the output size, as the engine's do.
  $: videoAvailable = videoAvailability(
    available(snapshot.catalog.video_models),
    snapshot.engine,
    snapshot.capabilities,
    settings.device_id,
    undefined,
    intelMacEdition,
    temporalOutputSize,
    selectedMedia?.kind === 'video' && selectedMedia.width > 0 && selectedMedia.height > 0
      ? { width: selectedMedia.width, height: selectedMedia.height }
      : undefined,
  );
  $: temporalUnavailableReason =
    (selectedVideoModel && videoAvailable[selectedVideoModel.model_id]?.reason) ?? '';
  $: flashVideo = usingTemporalVideo && selectedVideoModel?.engine_kind === 'flashvsr';
  $: videoMemory = snapshot.runtime.video_memory;
  $: videoMemoryJob = snapshot.jobs.find((job) => job.id === videoMemory?.job_id);
  $: selectedMemory = videoMemoryJob?.media_id === selectedMedia?.id ? videoMemory : undefined;
  // Readings stay in the terms of the engine that produced them, whichever is selected now.
  $: videoMemoryEngine =
    snapshot.catalog.video_models.find((model) => model.model_id === videoMemoryJob?.model_id)
      ?.engine_kind ?? '';
  $: preservingHdr =
    settings.task === 'video' &&
    settings.video_hdr_mode === 'preserve' &&
    !temporalHidesSteps &&
    Boolean(selectedMedia?.hdr_format);
  $: hdrPreservationAvailable = supportsHdrPreservation(settings);
  $: hdrModelCompatible = !preservingHdr || hdrPreservationAvailable;
  $: videoHighDepthConflict =
    settings.task === 'video' &&
    highDepthLock(settings, {
      features: snapshot.engine?.features ?? [],
      usingTemporalVideo: temporalHidesSteps,
      preservingHdr,
      sourceHdr: Boolean(selectedMedia?.hdr_format),
    })
      ? highDepthBlockReason(settings, $t)
      : null;
  $: videoSequenceHdrConflict =
    preservingHdr &&
    (settings.video_container === 'sequence' ||
      settings.video_codec === 'png16' ||
      settings.video_codec === 'tiff16')
      ? $t('app.video.sequenceSdrOnly')
      : null;
  // H.264 and HEVC need an even output size; a target resolution is even by construction.
  $: videoEvenSizeConflict =
    settings.task === 'video' &&
    selectedMedia?.kind === 'video' &&
    !(usingTemporalVideo && settings.video_target_resolution)
      ? evenSizeBlockReason(
          settings.video_codec,
          selectedMedia.width * (restoring ? 1 : settings.output_scale),
          selectedMedia.height * (restoring ? 1 : settings.output_scale),
          $t,
        )
      : null;
  $: videoFormatBlockReason =
    videoSequenceHdrConflict || videoHighDepthConflict || videoEvenSizeConflict || '';
  $: licenseReviewModel =
    !usingTemporalVideo &&
    selectedModel &&
    ['realplksr_hfa2k_anime_x4', 'realplksr_nomoswebphoto_x4'].includes(selectedModel.model_id)
      ? selectedModel
      : undefined;
  $: activeDownloads =
    snapshot.runtime.downloads && snapshot.runtime.downloads.length > 0
      ? snapshot.runtime.downloads
      : snapshot.runtime.download_model_id
        ? [
            {
              model_id: snapshot.runtime.download_model_id,
              status: 'downloading' as const,
              progress: snapshot.runtime.download_progress,
            },
          ]
        : [];
  $: downloadMap = new Map<string, ModelDownloadStatus>(
    activeDownloads.map((item) => [item.model_id, item]),
  );
  // Real transfers/queued downloads (excluding one-time post-download Mac preparation).
  $: runningDownloads = activeDownloads.filter((item) => item.phase !== 'preparing');
  $: runningDownloadMap = new Map<string, ModelDownloadStatus>(
    runningDownloads.map((item) => [item.model_id, item]),
  );
  $: runningDownload = runningDownloads[0]?.model_id ?? '';
  $: preparingModelIds = new Set(
    activeDownloads.filter((item) => item.phase === 'preparing').map((item) => item.model_id),
  );
  $: for (const id of downloadWaiters.keys()) {
    if (!runningDownloadMap.has(id)) settleDownloadWaiters(id);
  }
  const downloadClock = (_downloads: ModelDownloadStatus[], _second: number) =>
    performance.now() / 1000;
  $: activeDownload = activeDownloads[0]?.model_id ?? '';
  $: if (runningDownloads.length === 0) $cancellingDownloads = false;
  $: downloadNow = downloadClock(activeDownloads, etaSecond);
  $: downloadRun.observe(activeDownloads, downloadNow, $keptDownloadBytes);
  // Downloads own the status line while no job runs; when a job runs, an extra line names them.
  $: downloadStatus = downloadRun.line(
    downloadNow,
    (id) => modelDisplayName(snapshot, id, false, $t),
    (id) => modelDownloadSize(snapshot, id),
    $t,
  );
  $: downloadDetailText = downloadStatus
    ? [
        downloadStatus.detail,
        preparing && preparingThen ? $t('startReasons.thenAction', { action: preparingThen }) : '',
      ]
        .filter(Boolean)
        .join(' · ')
    : preparing
      ? [
          preparingTotalBytes > 0 ? formatBytes(preparingTotalBytes) : '',
          preparingThen ? $t('startReasons.thenAction', { action: preparingThen }) : '',
        ]
          .filter(Boolean)
          .join(' · ')
      : '';
  $: downloadDetails =
    downloadStatus || activeDownloads.length
      ? Object.fromEntries(
          activeDownloads.map((item) => [
            item.model_id,
            downloadRun.detail(item.model_id, downloadNow, $t),
          ]),
        )
      : ({} as Record<string, string>);
  $: benchmarkRunning = snapshot.runtime.active_job_id.startsWith('benchmark-');
  // The question about sharing a finished result waits for the Benchmark panel (lib/leaderboardShare.ts).
  $: trackBenchmarkRun(benchmarkRunning, snapshot.latest_benchmark?.completed_at_unix ?? 0);
  $: benchmarkQuickModel = choosePresetModel(snapshot, 'upscale', 'quick', 'photo', {});
  $: benchmarkBestModel = choosePresetModel(snapshot, 'upscale', 'best', 'photo', {});
  // Benchmark v4 scores on generated weights: nothing is downloaded for a run.
  $: benchmarkV4 = snapshot.engine?.features.includes('benchmark_v4') === true;
  $: benchmarkPresetModels = [
    benchmarkV4
      ? null
      : benchmarkQuickModel
        ? { preset: 'quick', label: $t('benchmark.role.quick'), model: benchmarkQuickModel }
        : null,
    !benchmarkV4 &&
    benchmarkBestModel &&
    benchmarkBestModel.model_id !== benchmarkQuickModel?.model_id
      ? {
          preset: 'best',
          label: $t('app.benchmark.presetBestQuality'),
          model: benchmarkBestModel,
        }
      : null,
  ].filter(
    (
      entry,
    ): entry is {
      preset: string;
      label: string;
      model: NonNullable<typeof benchmarkQuickModel>;
    } => entry !== null,
  );
  $: benchmarkInstalledPresets = benchmarkPresetModels.filter((entry) => entry.model.installed);
  $: benchmarkMissingPresets = benchmarkPresetModels.filter((entry) => !entry.model.installed);
  $: benchmarkStartBlockReason =
    snapshot.runtime.worker === 'failed' || snapshot.runtime.worker === 'unavailable'
      ? statusText.translateRuntimeDetail(snapshot.runtime.status_detail?.trim() || '', $t) ||
        $t('startReasons.engineCouldNotStart')
      : snapshot.runtime.worker !== 'ready'
        ? $t('app.benchmark.blockWaitingEngine')
        : (snapshot.runtime.active_job_id && !benchmarkRunning) ||
            startingJob ||
            movingModels ||
            preparing
          ? $t('app.benchmark.blockWork')
          : runningDownload
            ? $t('app.benchmark.blockDownload')
            : !benchmarkV4 && !benchmarkPresetModels.length
              ? $t('app.benchmark.blockModelsUnavailable')
              : '';
  $: benchmarkAddedModels = benchmarkAddedIds.flatMap((id) => {
    const model = snapshot.catalog.models.find((item) => item.model_id === id && item.installed);
    return model ? [model] : [];
  });
  $: if (
    !benchmarkRunning &&
    snapshot.runtime.models_in_queue?.some((id) => benchmarkAddedIds.includes(id))
  ) {
    setBenchmarkAdded([]);
  }
  $: benchmarkDownloadView = {
    missing: benchmarkMissingPresets.map((entry) => entry.model),
    installed: benchmarkInstalledPresets.map((entry) => entry.model),
    added: benchmarkAddedModels,
    downloading: benchmarkDownloadId,
    progress: downloadMap.get(benchmarkDownloadId)?.progress ?? 0,
    removalBusy:
      benchmarkSetup !== 'idle' ||
      Boolean(snapshot.runtime.active_job_id) ||
      Boolean(runningDownload) ||
      startingJob ||
      movingModels ||
      preparing,
    removalMessage: benchmarkRemovalMessage,
    onShortRun: () => void runBenchmark(true),
    onCancelDownload: () => void cancelBenchmarkDownload(),
    onRemove: () => void removeBenchmarkModels(),
    onKeep: () => setBenchmarkAdded([]),
  };
  $: customModelNeedsOptIn =
    settings.selected_model_id === '__custom__' &&
    Boolean(settings.custom_model_path) &&
    !settings.custom_model_path.toLowerCase().endsWith('.safetensors');
  $: audioHasSource =
    settings.task !== 'video'
      ? false
      : settings.batch_mode
        ? taskMedia.length === 0 || taskMedia.some((media) => media.has_audio !== false)
        : selectedMedia?.has_audio !== false;
  $: audioDisabled = settings.task === 'video' && !audioHasSource;
  $: audioModels = available(snapshot.catalog.audio_models ?? []);
  $: selectedAudioModel = resolveAudioModel(audioModels, settings.video_audio_model);
  $: interpolationSupported =
    snapshot.engine?.features.includes(stepFeature('interpolate')) === true;
  $: hasVideoOnlyWork =
    settings.task === 'video' &&
    ((Boolean(settings.deflicker) && !preservingHdr) ||
      ((settings.video_interpolation ?? 'off') !== 'off' && interpolationSupported) ||
      (Boolean(settings.video_clean_audio) && !audioDisabled));
  // Steps a job adds by id are work of their own: Restore with nothing picked runs them alone.
  // A step that needs paint (Dust & scratches) is work only for a photo that has it.
  $: openMaskedSteps = selectedImage ? paintedSteps(selectedImage) : [];
  $: hasStepWork =
    activeStepStages(planSettings, temporalHidesSteps, undefined, openMaskedSteps).length > 0;
  // The ticked steps that need paint are all there is to run: a photo without paint is not started.
  $: paintOnlyWork =
    noRestoreModel &&
    !hasVideoOnlyWork &&
    activeStepStages(settings, temporalHidesSteps, undefined, []).length === 0 &&
    activeStepStages(settings, temporalHidesSteps).length > 0;
  $: hasNothingToRun = noRestoreModel && !hasVideoOnlyWork && !hasStepWork;
  // A painted photo elsewhere in the queue can still run when the open one has nothing.
  $: queueHasNothingToRun = hasNothingToRun && !(paintOnlyWork && runnableMedia.length > 0);
  $: nothingToRunReason =
    settings.task === 'video'
      ? $t('app.nothingToRun.video')
      : paintOnlyWork
        ? // Remove objects alone speaks of what should go, not of marks (GUI R2 C2-15).
          (settings.step_stages ?? []).some((stage) => stage.step === REPAIR_STEP)
          ? $t('app.nothingToRun.paintMarks')
          : $t('app.nothingToRun.paintRemove')
        : $t('app.nothingToRun.photo');
  $: modelReady =
    settings.task === 'edit'
      ? editReady
      : noRestoreModel
        ? hasVideoOnlyWork || hasStepWork || (paintOnlyWork && runnableMedia.length > 0)
        : usingTemporalVideo
          ? !temporalUnavailableReason && Boolean(selectedVideoModel?.installed)
          : chosenPhotoModel
            ? !photoModelReason && chosenPhotoModel.installed
            : settings.selected_model_id === '__custom__'
              ? Boolean(settings.custom_model_path) &&
                (!customModelNeedsOptIn || (!intelMacEdition && settings.allow_unsafe_pickle_model))
              : Boolean(selectedModel?.installed);
  // Why the chosen model, downloaded or not, cannot run here (device, memory, Labs off): the
  // reason to show instead of asking for a download that would change nothing.
  $: modelBlockReason =
    settings.task === 'edit' || noRestoreModel
      ? ''
      : usingTemporalVideo
        ? temporalUnavailableReason
        : chosenPhotoModel
          ? photoModelReason
          : '';
  $: interpolationStage = plan.find((stage) => stage.kind === 'interpolate');
  $: interpolationReady = !interpolationStage || interpolationStage.installed;
  $: audioStage = plan.find((stage) => stage.kind === 'audio_denoise');
  $: audioReady = !audioStage || audioStage.installed;
  // Dust & scratches downloads its model with a start that has a painted photo, also when the
  // open photo (whose plan this is) has no marks.
  $: repairModelEntry = repairModel(snapshot.catalog.models, snapshot.engine?.features ?? []);
  $: startRepairDownload = startRepairStage({
    model: repairModelEntry,
    ticked: repairTicked,
    startMarked: queueSelection.some((media) => media.kind === 'image' && marksCount(media) > 0),
    plan,
  });
  $: stepsReady =
    stepStagesReady(plan) &&
    !startRepairDownload &&
    chainedUpscaleStages.every((stage) => stage.installed);
  $: fixesReady =
    fixPlanSupported &&
    imageFixes.every((selection) => {
      const model = snapshot.catalog.models.find((entry) => entry.model_id === selection.model_id);
      return Boolean(model?.installed && fitsFix(model, selection.fix));
    }) &&
    (!restoring ||
      imageFixes.length === 0 ||
      imageFixes.at(-1)?.model_id === settings.selected_model_id);
  $: mediaMatchesTask = selectedMedia
    ? (settings.task === 'video') === (selectedMedia.kind === 'video')
    : false;
  $: if (!booting && !handlingLaunchIntents && !workLocked && selectedMedia && !mediaMatchesTask) {
    ensureTaskMatchesSelection();
  }
  $: inflightMediaIds = new Set(
    snapshot.jobs
      .filter((job) => ['queued', 'starting', 'running', 'cancelling'].includes(job.status))
      .map((job) => job.media_id),
  );
  $: activeJob = snapshot.jobs.find((job) => job.id === snapshot.runtime.active_job_id);
  $: activeJobMediaId = activeJob?.media_id ?? '';
  $: videoEngineBusy = activeJob?.media_kind === 'video';
  $: activeJobIsVideo = activeJob ? activeJob.media_kind === 'video' : settings.task === 'video';
  $: activeJobSteps = snapshot.runtime.job_steps ?? [];
  $: observeJobSteps(
    snapshot.runtime.active_job_id,
    activeJobSteps,
    stepNameSettings,
    activeJobIsVideo,
  );
  // When the job is not of the task the panel shows, the label starts with the job's kind.
  $: jobKindWord =
    activeJob?.kind === 'edit'
      ? $t('statusBar.action.edit')
      : activeJob?.kind === 'restore'
        ? $t('statusBar.action.restore')
        : activeJob?.kind === 'upscale'
          ? $t('statusBar.action.upscale')
          : '';
  $: jobIsOtherTask = Boolean(activeJob?.kind) && queueTask !== activeJob?.kind;
  $: viewerStepLabel =
    activeJobMediaId && selectedMedia?.id === activeJobMediaId
      ? activeJobSteps.length >= 2
        ? (jobIsOtherTask && jobKindWord ? `${jobKindWord} · ` : '') +
          (skippedStepLabel || stepLabel(activeJobSteps, stepNameSettings, activeJobIsVideo, $t))
        : jobIsOtherTask && activeJob?.kind === 'edit'
          ? $t('statusBar.action.edit')
          : ''
      : '';
  $: activeStepTitleBase =
    snapshot.runtime.active_job_id &&
    activeJobSteps.length >= 2 &&
    !snapshot.runtime.status_title.startsWith('Step ') &&
    !snapshot.runtime.status_title.startsWith(
      $t('worker.detail.stepTitle', { step: '\u0000', total: 0, name: '' }).split('\u0000')[0],
    ) &&
    [
      'Processing',
      'Enhancing',
      '',
      $t('statusBar.processing'),
      $t('native.tray.action.enhancing'),
    ].includes(snapshot.runtime.status_title)
      ? stepLabel(activeJobSteps, stepNameSettings, activeJobIsVideo, $t)
      : '';
  // An Expand job that runs: its new size names the status bar's second line, and its first line
  // reads Expanding. Each expand the window started is remembered with its new size, so an
  // ordinary edit of a photo that has a size remembered (Mode = Change) is never called one.
  let expandJobs: Record<string, { width: number; height: number }> = {};
  $: runningExpand =
    snapshot.runtime.active_job_id && activeJob?.kind === 'edit'
      ? expandJobs[activeJob.id]
      : undefined;
  $: setExpandRun(runningExpand ?? null);
  $: activeStepTitle = runningExpand ? $t('statusBar.status.expanding') : activeStepTitleBase;
  $: taskMedia = settings.task
    ? snapshot.media.filter((media) => (settings.task === 'video') === (media.kind === 'video'))
    : [];
  $: unreadableTaskMedia = taskMedia.filter(
    (media) => !inflightMediaIds.has(media.id) && media.probe_status === 'failed',
  );
  $: rowRuns = (media: MediaItem): boolean =>
    mediaRuns(media, sharedSettings, {
      interpolationSupported,
      videoModels: availableVideoModels,
    });
  $: runnableMedia = taskMedia.filter((media) => media.probe_status !== 'failed' && rowRuns(media));
  $: queueableMedia = runnableMedia.filter((media) => !inflightMediaIds.has(media.id));
  // While a queue runs only new input can be added: a picture with any job in this run
  // (waiting, running, finished, failed or cancelled) is not offered again.
  let runSince: number | null = null;
  $: runSince = queueRunSince(snapshot.jobs, runSince, cancelling);
  // When the last run began: kept after it ends, for the failed photo under its summary (A2-14).
  let lastRunSince: number | null = null;
  $: if (runSince !== null) lastRunSince = runSince;
  $: runMedia = mediaInRun(snapshot.jobs, runSince);
  $: newMedia = runnableMedia.filter((media) => !runMedia.has(media.id));
  // What the status bar adds to the engine's phase text while a picture is processed: the model,
  // the live frame and a note for an HDR source shown as SDR.
  // In a job of several steps the model of the step that runs is named (A2-08).
  $: runningStepName = statusText.runningStepModelName(snapshot, activeJob, $t);
  $: jobWhat = activeJob?.kind
    ? activeJob.kind === 'edit'
      ? activeJob.label
        ? $t('app.edit.jobLabel', { label: activeJob.label })
        : $t('statusBar.action.edit')
      : runningStepName || (activeJob.model_name ?? activeJob.model_label ?? '')
    : '';
  $: activityModel = jobWhat
    ? jobWhat
    : settings.task === 'edit'
      ? (editModel?.name ?? $t('app.edit.modelFallback'))
      : noRestoreModel
        ? (plan.find((s) => s.interpolationModel)?.interpolationModel?.name ??
          plan.find((s) => s.audioModel)?.audioModel?.name ??
          (settings.task !== 'video'
            ? (plan.find((s) => s.role === 'step')?.label ?? $t('benchmark.task.defaultModel'))
            : settings.deflicker
              ? $t('modelCatalog.step.deflicker')
              : $t('recipes.media.video')))
        : usingTemporalVideo
          ? (selectedVideoModel?.name ?? $t('app.video.modelFallback'))
          : (selectedModel?.name ?? $t('benchmark.task.defaultModel'));
  // `runningExpand` is read by the detail's wording (Expand to W × H · …): it is named here so
  // the line follows when the expand is recognised after the start.
  $: activityDetail =
    (void runningExpand, cancelling) && snapshot.runtime.active_job_id
      ? stoppingDetail
      : activeJobMediaId
        ? [
            activityModel,
            statusText.translateRuntimeDetail(runningStatusDetail, $t),
            selectedMedia?.hdr_format && selectedMedia.id === activeJobMediaId
              ? $t('app.output.sdrDisplayPreview')
              : '',
          ]
            .filter(Boolean)
            .join(' · ')
        : '';
  // Expand takes the open photo only: the batch scope does not apply (the setting is kept).
  $: batchScope = Boolean(settings.batch_mode) && !expandModeNow;
  $: queueSelection = cancelling
    ? []
    : batchScope
      ? snapshot.runtime.active_job_id
        ? newMedia
        : queueableMedia
      : selectedMedia &&
          mediaMatchesTask &&
          rowRuns(selectedMedia) &&
          !(snapshot.runtime.active_job_id ? runMedia : inflightMediaIds).has(selectedMedia.id)
        ? [selectedMedia]
        : [];
  // Everything a start needs except which items it takes.
  $: queueReady =
    !startingJob &&
    !movingModels &&
    !cancelling &&
    $planState.status !== 'error' &&
    !($planState.status === 'loading' && $planState.first) &&
    (snapshot.runtime.worker === 'ready' || isEngineBootingWorker(snapshot.runtime.worker)) &&
    Boolean(settings.task) &&
    modelReady &&
    hdrModelCompatible &&
    !videoFormatBlockReason &&
    fixesReady &&
    interpolationReady &&
    audioReady &&
    stepsReady &&
    snapshot.runtime.status_title !== 'Cancelling' &&
    snapshot.runtime.status_title !== $t('native.tray.action.cancelling');
  $: savedFormatForSize = savedPhotoFormat(settings);
  function photoSizeRefusal(
    media: MediaItem,
    itemSettings: UiSettings,
    draftProblem: string,
  ): { full: string; short: string; format: string } | null {
    if (media.kind !== 'image' || !(media.width > 0 && media.height > 0)) return null;
    if (itemSettings.task !== 'upscale' && itemSettings.task !== 'denoise') return null;
    const itemFormat = savedPhotoFormat(itemSettings);
    const itemTarget = itemSettings.task === 'upscale' ? itemSettings.target_size : null;
    if (!itemTarget) {
      const itemRestoring = isRestoreTask(itemSettings);
      const effScale = itemRestoring ? 1 : Math.max(1, itemSettings.output_scale);
      const full = scaleFormatProblem(
        effScale,
        itemFormat,
        [media.width, media.height],
        undefined,
        $t,
      );
      if (!full) return null;
      return {
        full,
        short: isFormatLimitProblem(full, itemFormat, $t) ? formatLimitFact(itemFormat, $t) : full,
        format: itemFormat,
      };
    }
    if (draftProblem) return { full: draftProblem, short: draftProblem, format: itemFormat };
    const full = targetProblem(itemTarget, itemFormat, [media.width, media.height], $t);
    if (!full) return null;
    return {
      full,
      short: isFormatLimitProblem(full, itemFormat, $t) ? formatLimitFact(itemFormat, $t) : full,
      format: itemFormat,
    };
  }
  $: batchSizeCheck = ((): {
    problemAll: string;
    skippedIds: Set<string>;
    skippedReasons: string[];
    /** Each skipped photo's full reason, for its row's Skipped badge. */
    skippedById?: Map<string, string>;
  } => {
    if (settings.task !== 'upscale' && settings.task !== 'denoise') {
      return { problemAll: '', skippedIds: new Set(), skippedReasons: [] };
    }
    if (sizeTarget && $targetSizeDraftProblem) {
      return { problemAll: $targetSizeDraftProblem, skippedIds: new Set(), skippedReasons: [] };
    }
    const readyImages = queueableMedia.filter(
      (media) => media.kind === 'image' && media.width > 0 && media.height > 0,
    );
    if (!readyImages.length) {
      return { problemAll: '', skippedIds: new Set(), skippedReasons: [] };
    }
    const refused: { media: MediaItem; full: string; short: string; format: string }[] = [];
    for (const media of readyImages) {
      const itemSettings = effectiveSettings(sharedSettings, media);
      const hit = photoSizeRefusal(media, itemSettings, '');
      if (hit) refused.push({ media, ...hit });
    }
    if (!refused.length) {
      return { problemAll: '', skippedIds: new Set(), skippedReasons: [] };
    }
    // W-26 L73: when every photo is affected, disable Upscale all with the limit sentence;
    // when at least one photo fits, keep Upscale all enabled and leave the oversize ones out.
    if (refused.length >= readyImages.length) {
      const first = refused[0];
      const problemAll = isFormatLimitProblem(first.full, first.format, $t)
        ? formatLimitSentence(first.format, $t)
        : first.full;
      return { problemAll, skippedIds: new Set(), skippedReasons: [] };
    }
    return {
      problemAll: '',
      skippedIds: new Set(refused.map((entry) => entry.media.id)),
      skippedReasons: refused.map((entry) => entry.short),
      skippedById: new Map(refused.map((entry) => [entry.media.id, entry.full])),
    };
  })();
  $: sizeProblemOne = targetSizeProblemFor(
    sizeTarget,
    $targetSizeDraftProblem,
    savedFormatForSize,
    selectedOnly,
    settings.task,
    restoring,
    settings.output_scale,
    $t,
  );
  $: sizeProblemAll = batchSizeCheck.problemAll;
  $: sizeProblemQueue =
    settings.batch_mode || queueSelection.length > 1
      ? sizeProblemAll
      : targetSizeProblemFor(
          sizeTarget,
          $targetSizeDraftProblem,
          savedFormatForSize,
          queueSelection,
          settings.task,
          restoring,
          settings.output_scale,
          $t,
        );
  $: removeGenerativeActive =
    (settings.task === 'upscale' || settings.task === 'denoise') &&
    Boolean(removeEntry) &&
    removeMethod === 'generative';
  function firstRemoveGenerative(
    active: boolean,
    items: readonly MediaItem[],
  ): MediaItem | undefined {
    if (!active) return undefined;
    return items.find((media) => media.kind === 'image' && Boolean(media.remove_generative));
  }
  $: removeGenBlockQueue = firstRemoveGenerative(removeGenerativeActive, queueSelection);
  $: removeGenBlockOne = firstRemoveGenerative(removeGenerativeActive, selectedOnly);
  $: removeGenBlockAll = firstRemoveGenerative(removeGenerativeActive, queueableMedia);
  // Paint over every pixel leaves no fill anything to take from: refused before the start, in
  // the engine's words (GUI R2 C2-05). The host's share of the largest painted object is 1 then.
  $: removeWholeActive =
    (settings.task === 'upscale' || settings.task === 'denoise') && Boolean(removeEntry);
  function firstRemoveWhole(active: boolean, items: readonly MediaItem[]): MediaItem | undefined {
    if (!active) return undefined;
    return items.find(
      (media) => media.kind === 'image' && (media.remove_generative?.share ?? 0) >= 1,
    );
  }
  $: removeWholeText = $t('backend.detail.removeWholePhoto');
  $: removeWholeQueue = firstRemoveWhole(removeWholeActive, queueSelection);
  $: removeWholeOne = firstRemoveWhole(removeWholeActive, selectedOnly);
  $: removeWholeAll = firstRemoveWhole(removeWholeActive, queueableMedia);
  $: removeProblemQueue = removeWholeQueue
    ? removeWholeText
    : removeGenBlockQueue?.remove_generative
      ? generativeTooLargeTitle(removeGenBlockQueue.remove_generative, $t)
      : '';
  $: removeProblemOne = removeWholeOne
    ? removeWholeText
    : removeGenBlockOne?.remove_generative
      ? generativeTooLargeTitle(removeGenBlockOne.remove_generative, $t)
      : '';
  $: removeProblemAll = removeWholeAll
    ? removeWholeText
    : removeGenBlockAll?.remove_generative
      ? generativeTooLargeTitle(removeGenBlockAll.remove_generative, $t)
      : '';
  $: removeGenFootMedia = scopeChoice
    ? (removeGenBlockAll ?? removeGenBlockOne)
    : removeGenBlockQueue;
  $: removeWholeFootMedia = scopeChoice ? (removeWholeAll ?? removeWholeOne) : removeWholeQueue;
  $: removeWholeNote = removeWholeFootMedia
    ? scopeChoice || queueSelection.length > 1
      ? $t('backend.format.namedDetail', {
          name: removeWholeFootMedia.name,
          detail: removeWholeText,
        })
      : removeWholeText
    : '';
  $: removeGenerativeNote = removeWholeNote
    ? ''
    : removeGenFootMedia
      ? scopeChoice || queueSelection.length > 1
        ? $t('app.queue.removeGenTooLargeNamed', { name: removeGenFootMedia.name })
        : $t('app.queue.removeGenTooLarge')
      : '';
  $: canQueue = queueReady && !sizeProblemQueue && !removeProblemQueue && allReady(queueSelection);
  $: canStart = !snapshot.runtime.active_job_id && canQueue;
  // The one picture the selection names, and the batch the task could take: the two scopes
  // the status bar offers side by side when there is a choice.
  $: selectedOnly =
    selectedMedia &&
    mediaMatchesTask &&
    rowRuns(selectedMedia) &&
    !inflightMediaIds.has(selectedMedia.id)
      ? [selectedMedia]
      : [];
  // The choice stays for a queue of photos without paint, so the all-button can say how few run.
  $: scopeChoice =
    !cancelling &&
    !expandModeNow &&
    inflightJobCount === 0 &&
    snapshot.media.length > 1 &&
    taskMedia.filter((media) => !inflightMediaIds.has(media.id)).length > 1 &&
    !snapshot.runtime.active_job_id;
  $: canStartOne =
    !snapshot.runtime.active_job_id &&
    queueReady &&
    !sizeProblemOne &&
    !removeProblemOne &&
    allReady(selectedOnly);
  $: canStartAll =
    !snapshot.runtime.active_job_id &&
    (allHasOwnSettings ? allOwnStartReady : queueReady) &&
    !sizeProblemAll &&
    !removeProblemAll &&
    allReady(queueableMedia);
  // The last Edit batch of this session: after a stop or failures, `Edit the other 3` edits the
  // photos of it that have no result yet, with the same instruction and settings. It goes with
  // any other start, and is not offered once the settings or the list differ from the batch's.
  let editBatch: {
    key: string;
    list: string;
    modelId: string;
    mediaIds: string[];
    thenUpscale?: boolean;
    /** The jobs there were before the batch started; every later edit job of its photos is its. */
    before: Set<string>;
  } | null = null;
  $: editBatchKey = editModel
    ? JSON.stringify([
        editPromptNow.trim(),
        editModel.model_id,
        editSpeedNow ?? 'full',
        editStepsFor(settings, editModel, editSpeedNow, editAddon),
        editSizeShown,
        settings.edit_seed,
        Boolean(settings.then_upscale),
        settings.then_upscale ? thenScaleFor(settings.then_scale) : 0,
        expandModeNow ? [] : editReferences.map((ref) => ref.id),
      ])
    : '';
  $: mediaListKey = snapshot.media.map((media) => media.id).join('\n');
  $: editBatchDone = editBatch
    ? new Set(
        editBatch.mediaIds.filter((mediaId) => {
          const mine = snapshot.jobs.filter(
            (job) => job.media_id === mediaId && !editBatch!.before.has(job.id),
          );
          if (editBatch!.thenUpscale) {
            const chained = mine.filter((job) => Boolean(job.chained_from));
            if (chained.length > 0) return chained.some((job) => job.status === 'completed');
          }
          return mine.some(
            (job) =>
              job.status === 'completed' &&
              !job.chained_from &&
              (!job.model_id || job.model_id === editBatch!.modelId),
          );
        }),
      )
    : new Set<string>();
  $: editBatchLeft =
    editBatch &&
    settings.task === 'edit' &&
    editBatch.key === editBatchKey &&
    editBatch.list === mediaListKey &&
    !snapshot.runtime.active_job_id &&
    !cancelling &&
    inflightMediaIds.size === 0
      ? snapshot.media.filter(
          (media) => editBatch!.mediaIds.includes(media.id) && !editBatchDone.has(media.id),
        )
      : [];
  $: offerEditRest =
    scopeChoice &&
    editBatch !== null &&
    editBatchLeft.length > 0 &&
    editBatchLeft.length < editBatch.mediaIds.length;
  $: canStartRest = !snapshot.runtime.active_job_id && queueReady && allReady(editBatchLeft);
  // One item is no batch to count.
  $: batchLabel = batchScope && snapshot.media.length > 1;
  $: primaryStartEnabled =
    !snapshot.runtime.active_job_id &&
    !optimisticRun &&
    !preparing &&
    (scopeChoice
      ? offerEditRest
        ? canStartRest
        : canStartAll || canPrepareAll
      : canPrepare ||
        (startAfterOffer && (!batchLabel || queueSelection.length > 0)) ||
        ((!batchLabel || queueSelection.length > 0) && canStart));
  // Adding while jobs run (EQ-2). A press queues what the panel says now behind the running
  // job; the jobs already in the queue keep what they were queued with.
  $: queueTask = (
    settings.task === 'edit'
      ? 'edit'
      : settings.task === 'video'
        ? 'video'
        : settings.task === 'denoise'
          ? 'restore'
          : 'upscale'
  ) as QueueTask;
  /** The recipe keys of the jobs this window queued, keyed by job id, so removing one queued job
   *  for a file with several queued jobs never leaves a phantom duplicate key behind. */
  const queuedJobKeys = new Map<string, string>();
  const fallbackMediaQueuedKeys = new Map<string, Set<string>>();
  let queuedKeysVersion = 0;
  function recipeKey(): string {
    try {
      if (settings.task === 'edit') {
        if (!editModel || !editingDevice) return '';
        const {
          media_id: _media,
          output_directory: _folder,
          ...rest
        } = makeEditInput('', editModel, editingDevice.id);
        return JSON.stringify([rest, editMaskStrokes.length]);
      }
      if (!settings.task) return '';
      const {
        media_ids: _ids,
        output_directory: _folder,
        ...rest
      } = makeStartInput([], settings.task, true);
      return JSON.stringify(rest);
    } catch {
      return '';
    }
  }
  function rememberQueued(ids: string[], before: ReadonlySet<string>, key: string): void {
    if (!key) return;
    const idSet = new Set(ids);
    const matchedMedia = new Set<string>();
    for (const job of snapshot.jobs) {
      if (
        !before.has(job.id) &&
        idSet.has(job.media_id) &&
        ['queued', 'starting', 'running'].includes(job.status)
      ) {
        queuedJobKeys.set(job.id, key);
        matchedMedia.add(job.media_id);
        fallbackMediaQueuedKeys.delete(job.media_id);
      }
    }
    for (const id of ids) {
      if (!matchedMedia.has(id)) {
        fallbackMediaQueuedKeys.set(id, new Set([...(fallbackMediaQueuedKeys.get(id) ?? []), key]));
      }
    }
    queuedKeysVersion += 1;
  }
  $: recordedQueuedKeys = (() => {
    void queuedKeysVersion;
    const openJobIds = new Set<string>();
    const openMediaIds = new Set<string>();
    const byMedia = new Map<string, Set<string>>();
    for (const job of snapshot.jobs) {
      if (!['queued', 'starting', 'running'].includes(job.status)) continue;
      openJobIds.add(job.id);
      openMediaIds.add(job.media_id);
      const jobKey = queuedJobKeys.get(job.id);
      if (jobKey) {
        const set = byMedia.get(job.media_id) ?? new Set<string>();
        set.add(jobKey);
        byMedia.set(job.media_id, set);
      }
    }
    for (const jobId of [...queuedJobKeys.keys()]) {
      if (!openJobIds.has(jobId)) queuedJobKeys.delete(jobId);
    }
    for (const [mediaId, keys] of [...fallbackMediaQueuedKeys.entries()]) {
      if (!openMediaIds.has(mediaId)) {
        fallbackMediaQueuedKeys.delete(mediaId);
      } else if (!byMedia.has(mediaId)) {
        byMedia.set(mediaId, new Set(keys));
      }
    }
    return byMedia;
  })();
  $: currentKey =
    (void [
      settings,
      editPromptNow,
      editExpandNow,
      editModel,
      editingDevice,
      editReferences,
      editSpeedNow,
      editExpertState,
      editMaskStrokes,
      plan,
    ],
    recipeKey());
  // What the panel would queue now, in the words a job record carries.
  $: wantedJob = {
    label:
      queueTask === 'edit'
        ? editJobLabel(editPromptNow)
        : photoJobLabel(queueTask, settings.output_scale),
    exact: queueTask !== 'edit' || editPromptNow.replace(/\s+/g, ' ').trim().length <= 40,
    model:
      queueTask === 'edit'
        ? ''
        : modelDisplayName(
            snapshot,
            queueTask === 'video' ? settings.selected_video_model_id : settings.selected_model_id,
          ),
  } satisfies WantedJob;
  $: queueMatches = new Map(
    snapshot.media.map((media) => [
      media.id,
      queueMatch(media.id, snapshot.jobs, recordedQueuedKeys, currentKey, queueTask, wantedJob),
    ]),
  );
  // Another job of the file is no obstacle; a job that equals the one the panel would queue is.
  $: addCandidates = cancelling
    ? []
    : runnableMedia.filter(
        (media) =>
          !queueMatches.get(media.id) && (!expandModeNow || media.id === selectedMedia?.id),
      );
  $: addOpen =
    selectedMedia &&
    mediaMatchesTask &&
    !cancelling &&
    addCandidates.some((media) => media.id === selectedMedia?.id)
      ? selectedMedia
      : null;
  $: addLabel = addLabels(taskMedia.length, addCandidates.length, Boolean(addOpen), $t);
  $: addNeeds =
    queueReady || cancelling
      ? ''
      : editBlockShown ||
        editReferenceReason ||
        videoFormatBlockReason ||
        (!modelReady && modelBlockReason
          ? modelBlockReason
          : !modelReady || !fixesReady || !interpolationReady || !stepsReady
            ? $t('app.queue.needsDownload')
            : '');
  $: addOpenSizeProblem = (() => {
    if (!addOpen) return '';
    const itemSettings = effectiveSettings(sharedSettings, addOpen);
    return targetSizeProblemFor(
      itemSettings.task === 'upscale' ? itemSettings.target_size : null,
      $targetSizeDraftProblem,
      savedPhotoFormat(itemSettings),
      [addOpen],
      itemSettings.task,
      isRestoreTask(itemSettings),
      itemSettings.output_scale,
      $t,
    );
  })();
  $: addMoreSizeProblem = (() => {
    if (!addCandidates.length) return '';
    if (sizeTarget && $targetSizeDraftProblem) return $targetSizeDraftProblem;
    for (const media of addCandidates) {
      const itemSettings = effectiveSettings(sharedSettings, media);
      const hit = photoSizeRefusal(
        media,
        itemSettings,
        media.id === selectedMedia?.id ? $targetSizeDraftProblem : '',
      );
      if (hit) return hit.full;
    }
    return '';
  })();
  $: addOpenReady = queueReady && !addOpenSizeProblem && addOpen !== null && allReady([addOpen]);
  $: addMoreReady = queueReady && !addMoreSizeProblem && allReady(addCandidates);
  $: addEnabledTitle = $t('app.queue.addEnabledTitle');
  /** Why a press would add nothing; `forOpen` for the open file's button. First match wins. */
  function addReason(forOpen: boolean): string {
    if (cancelling)
      return stoppingOne ? $t('app.queue.addQueueStoppingOne') : $t('app.queue.addQueueCancelling');
    if (settings.task === 'edit' && !editInstructionReady)
      return expandModeNow
        ? $t('startReasons.expandSetSizeFirst')
        : $t('app.queue.addTypePromptFirst');
    const open = selectedMedia && mediaMatchesTask ? queueMatches.get(selectedMedia.id) : null;
    if (forOpen && open)
      return settings.task === 'edit'
        ? $t('app.queue.addEditAlreadyInQueue')
        : $t('app.queue.addAlreadyInQueue');
    if (!forOpen && addCandidates.length === 0) return $t('app.queue.addEverythingQueued');
    if (addNeeds === $t('app.queue.needsDownload')) return addNeeds;
    if (!addOpen && !forOpen && addCandidates.length)
      return startBlockReason || $t('startReasons.notReady');
    const sizeIssue = forOpen ? addOpenSizeProblem : addMoreSizeProblem;
    return sizeIssue || addNeeds || startBlockReason || $t('startReasons.notReady');
  }
  $: canAddOpen = Boolean(addOpen) && addOpenReady && !startingJob;
  $: canAddMore = addCandidates.length > 0 && addMoreReady && !startingJob;
  // The single button adds the open file, or the one new file when the open file is that one.
  $: addReasonDeps = [
    queueMatches,
    addCandidates,
    addNeeds,
    addOpenSizeProblem,
    addMoreSizeProblem,
    editInstructionReady,
    cancelling,
    stoppingOne,
    startBlockReason,
    addOpen,
    mediaMatchesTask,
  ];
  $: askAddNote =
    settings.output_location === 'ask'
      ? ` ${$t('app.queue.addSavesTo', { folder: snapshot.runtime.active_ask_output_directory || settings.output_directory })}`
      : '';
  $: addSingleTitle =
    (void addReasonDeps, canAddOpen ? addEnabledTitle + askAddNote : addReason(true));
  $: addMoreTitle =
    (void addReasonDeps, canAddMore ? addEnabledTitle + askAddNote : addReason(false));
  $: addSingleDisabled = !canAddOpen;
  async function addToQueue(all: boolean): Promise<void> {
    const ids = all ? addCandidates.map((media) => media.id) : addOpen ? [addOpen.id] : [];
    if (!ids.length || !flushTargetSizeDraft()) return;
    await start(ids, [], undefined, undefined, true);
  }
  let addNote = '';
  let addNoteTimer: ReturnType<typeof setTimeout> | undefined;
  let panelNote = '';
  let panelNoteDuringRun = false;
  let panelNoteTimer: ReturnType<typeof setTimeout> | undefined;
  function notePanelStatus(text: string, duringRun = false, milliseconds = 3000): void {
    panelNote = text;
    panelNoteDuringRun = duringRun;
    clearTimeout(panelNoteTimer);
    panelNoteTimer = setTimeout(() => (panelNote = ''), milliseconds);
  }
  let settingsHistory: SettingsHistory = createHistory();
  let wasJobActive = false;
  $: {
    const jobActive = Boolean(snapshot.runtime.active_job_id);
    if (
      jobActive &&
      !wasJobActive &&
      (settingsHistory.past.length > 0 || settingsHistory.future.length > 0)
    ) {
      settingsHistory = createHistory();
    }
    wasJobActive = jobActive;
  }
  /** Ctrl+R / ⌘R during a run: add the open file, or name why not for four seconds. */
  async function addFromKeyboard(): Promise<void> {
    if (canAddOpen) {
      await addToQueue(false);
      return;
    }
    noteAdd(addReason(true));
  }
  /** A line in the status bar for four seconds: why an add did nothing, or the host's refusal. */
  function noteAdd(text: string): void {
    addNote = text;
    clearTimeout(addNoteTimer);
    addNoteTimer = setTimeout(() => (addNote = ''), 4000);
  }
  $: queuedCount = snapshot.jobs.filter((job) => job.status === 'queued').length;
  // The times shown count down by themselves: the view is worked out again every second
  // while a job runs, not only when the engine reports.
  const etaDisplay = new EtaDisplay();
  let etaSecond = 0;
  let etaTimer: ReturnType<typeof setInterval> | undefined;
  const secondsNow = (_second: number) => performance.now() / 1000;
  $: shownEta = etaView(snapshot, etaDisplay, secondsNow(etaSecond));
  $: queueEta = shownEta.timing;
  $: nextQueueEstimate = [...snapshot.jobs]
    .reverse()
    .find((job) => job.status === 'queued')?.estimate;
  // Fast-job perceived-speed thresholds (FINAL U1, U2, U3):
  // - 500 ms before showing a progress bar / working indicator
  // - 1 s before showing % or ETA
  // - 300 ms from save-start before showing `Saving…` and disabling lone Cancel
  let showJobProgress = false;
  let showProgressNumbers = false;
  let progressShowTimer: ReturnType<typeof setTimeout> | undefined;
  let numbersShowTimer: ReturnType<typeof setTimeout> | undefined;
  let runThresholdsArmed = false;
  let savingShownIds = new Set<string>();
  const savingTimers = new Map<string, ReturnType<typeof setTimeout>>();
  let bootSavingFallbackJobId = '';

  let optimisticRun: { count: number } | null = null;
  let activeStartAttempt: StartAttempt | null = null;
  let ignoreCancelUntilMicrotask = false;
  let unmounted = false;

  interface StartAdmissionContext {
    attempt: StartAttempt | null;
    intent: CapturedStartIntent | null;
  }

  type PendingEngineStart =
    | {
        kind: 'start';
        mediaIds?: string[];
        launchIds: string[];
        editPromptOverride?: string;
        chosenFolder?: string;
        pressedAt?: number;
        intent: CapturedStartIntent;
        attempt: StartAttempt;
      }
    | {
        kind: 'scope';
        batch: boolean;
        pressedAt?: number;
        intent: CapturedStartIntent;
        attempt: StartAttempt;
      };
  let pendingEngineStart: PendingEngineStart | null = null;
  let engineRestartRequested = false;

  function targetIdsForScope(batch: boolean): string[] {
    if (cancelling) return [];
    if (batch) {
      return (snapshot.runtime.active_job_id ? newMedia : queueableMedia).map((media) => media.id);
    }
    return selectedMedia &&
      mediaMatchesTask &&
      rowRuns(selectedMedia) &&
      !(snapshot.runtime.active_job_id ? runMedia : inflightMediaIds).has(selectedMedia.id)
      ? [selectedMedia.id]
      : [];
  }

  function captureCurrentStartIntent(
    batch: boolean,
    targetIds: readonly string[],
    editPromptOverride?: string,
  ): CapturedStartIntent {
    // Derive from `snapshot` directly so a synchronous `flushTargetSizeDraft()` or selection
    // update before `tick()` is already reflected in the captured identity.
    const currentSelected = snapshot.media.find((media) => media.selected) ?? snapshot.media[0];
    // Capture the hardware preference before applying the current device list's fallback.
    const currentShared = { ...snapshot.settings, ...sessionChoice };
    const currentSettings = effectiveSettings(currentShared, currentSelected);
    const editIdentity =
      currentShared.task === 'edit'
        ? {
            modelId: editModel?.model_id ?? currentSettings.edit_model_id ?? '',
            prompt: editPromptOverride !== undefined ? editPromptOverride : editPromptNow,
            maxDimension: editSizeShown,
            speed: editSpeedNow ?? 'full',
            steps: editModel
              ? editStepsFor(currentSettings, editModel, editSpeedNow, editAddon)
              : currentSettings.edit_steps,
            seed: currentSettings.edit_seed,
            thenUpscale: Boolean(currentSettings.then_upscale),
            thenScale: currentSettings.then_upscale
              ? thenScaleFor(currentSettings.then_scale)
              : null,
            referenceIds: expandModeNow ? [] : editReferences.map((ref) => ref.id),
            expand: editExpandNow ?? null,
            userLoras: effectiveEditUserLoras.map((lora) => ({
              id: lora.id,
              weight: lora.weight,
            })),
            textEncoder: editExpertState.textEncoder,
            vae: editExpertState.vae,
            vramLimitMb: editExpertState.vramLimitMb,
            allowAnySize: editExpertState.allowAnySize,
            allowOverMinimum: editExpertState.allowOverMinimum,
          }
        : null;
    return captureStartIntent({
      batch,
      targetIds,
      sharedSettings: currentShared,
      selectedMedia: currentSelected,
      media: snapshot.media,
      edit: editIdentity,
    });
  }

  function validateCurrentStartIntent(
    captured: CapturedStartIntent,
    editPromptOverride?: string,
  ): StartIntentMismatch {
    const currentIds = targetIdsForScope(captured.batch);
    const current = captureCurrentStartIntent(captured.batch, currentIds, editPromptOverride);
    return validateStartIntent(captured, current);
  }

  function noteStartIntentChanged(mismatch: Exclude<StartIntentMismatch, null>): void {
    dismissQueueEndSummary();
    downloadedNote =
      mismatch === 'targets'
        ? $t('app.status.startCancelledSelectionChanged')
        : $t('app.status.startCancelledSettingsChanged');
  }

  function beginOptimisticAttempt(
    count: number,
    intent: CapturedStartIntent | null,
    armThresholds: boolean,
  ): StartAttempt {
    const attempt = createStartAttempt(count, intent);
    activeStartAttempt = attempt;
    optimisticRun = { count };
    ignoreCancelUntilMicrotask = true;
    if (armThresholds) armRunThresholds();
    queueMicrotask(() => {
      ignoreCancelUntilMicrotask = false;
    });
    return attempt;
  }

  function finishStartAttempt(attempt: StartAttempt | null): void {
    if (!attempt) return;
    attempt.finished = true;
    if (activeStartAttempt === attempt) {
      activeStartAttempt = null;
      optimisticRun = null;
    }
  }

  async function forwardAttemptCancellation(attempt: StartAttempt | null): Promise<void> {
    if (!attempt || !claimAttemptCancelForward(attempt)) return;
    await performCancelWork(false);
  }

  function clearRunThresholdTimers(): void {
    if (progressShowTimer) clearTimeout(progressShowTimer);
    if (numbersShowTimer) clearTimeout(numbersShowTimer);
    progressShowTimer = undefined;
    numbersShowTimer = undefined;
    runThresholdsArmed = false;
    showJobProgress = false;
    showProgressNumbers = false;
  }

  function armRunThresholds(): void {
    if (runThresholdsArmed) return;
    runThresholdsArmed = true;
    showJobProgress = false;
    showProgressNumbers = false;
    if (progressShowTimer) clearTimeout(progressShowTimer);
    if (numbersShowTimer) clearTimeout(numbersShowTimer);
    progressShowTimer = setTimeout(() => {
      progressShowTimer = undefined;
      showJobProgress = true;
    }, PROGRESS_INDICATOR_DELAY_MS);
    numbersShowTimer = setTimeout(() => {
      numbersShowTimer = undefined;
      showProgressNumbers = true;
    }, PROGRESS_NUMBERS_DELAY_MS);
  }

  function syncSavingTimers(
    savingEntries: readonly import('./lib/types').SavingResult[] | undefined,
  ): void {
    const currentIds = new Set((savingEntries ?? []).map((entry) => entry.job_id));
    if (bootSavingFallbackJobId) {
      if (
        snapshot.runtime.active_job_id === bootSavingFallbackJobId &&
        isSaving(snapshot.runtime.progress) &&
        currentIds.size === 0
      ) {
        currentIds.add(bootSavingFallbackJobId);
      } else {
        bootSavingFallbackJobId = '';
      }
    }
    for (const [id, timer] of savingTimers) {
      if (!currentIds.has(id)) {
        clearTimeout(timer);
        savingTimers.delete(id);
      }
    }
    let changed = false;
    for (const id of savingShownIds) {
      if (!currentIds.has(id)) {
        changed = true;
        break;
      }
    }
    if (changed) {
      savingShownIds = new Set([...savingShownIds].filter((id) => currentIds.has(id)));
    }
    for (const id of currentIds) {
      if (savingShownIds.has(id) || savingTimers.has(id)) continue;
      savingTimers.set(
        id,
        setTimeout(() => {
          savingTimers.delete(id);
          savingShownIds = new Set([...savingShownIds, id]);
        }, SAVING_TITLE_DELAY_MS),
      );
    }
  }

  $: if (!booting) {
    if (snapshot.runtime.active_job_id || optimisticRun) {
      armRunThresholds();
    } else if (!pendingEngineStart) {
      clearRunThresholdTimers();
    }
    syncSavingTimers(snapshot.runtime.saving);
  }

  $: engineBooting = isEngineBootingWorker(snapshot.runtime.worker, snapshot.capabilities);
  $: startingEngine = engineBooting && (Boolean(pendingEngineStart) || engineRestartRequested);
  $: if (snapshot.runtime.worker === 'ready' && engineRestartRequested) {
    engineRestartRequested = false;
  }
  $: if (pendingEngineStart && snapshot.runtime.worker === 'ready' && !engineBooting) {
    const pending = pendingEngineStart;
    pendingEngineStart = null;
    if (pending.attempt.cancelled) {
      finishStartAttempt(pending.attempt);
    } else {
      const mismatch = validateCurrentStartIntent(
        pending.intent,
        pending.kind === 'start' ? pending.editPromptOverride : undefined,
      );
      if (mismatch) {
        cancelStartAttempt(pending.attempt);
        finishStartAttempt(pending.attempt);
        noteStartIntentChanged(mismatch);
      } else if (pending.kind === 'scope') {
        void startScope(pending.batch, pending.pressedAt, {
          attempt: pending.attempt,
          intent: pending.intent,
        });
      } else {
        void start(
          pending.mediaIds,
          pending.launchIds,
          pending.editPromptOverride,
          undefined,
          false,
          pending.chosenFolder,
          pending.pressedAt,
          { attempt: pending.attempt, intent: pending.intent },
        );
      }
    }
  } else if (
    pendingEngineStart &&
    (snapshot.runtime.worker === 'failed' || snapshot.runtime.worker === 'unavailable')
  ) {
    const pending = pendingEngineStart;
    pendingEngineStart = null;
    cancelStartAttempt(pending.attempt);
    finishStartAttempt(pending.attempt);
  }

  // Past the save-start status only the file is left to write: nothing remains to estimate.
  $: activeSavingEntry = snapshot.runtime.active_job_id
    ? (snapshot.runtime.saving?.find((entry) => entry.job_id === snapshot.runtime.active_job_id) ??
      null)
    : null;
  $: bootLegacySaving = Boolean(
    bootSavingFallbackJobId &&
    snapshot.runtime.active_job_id === bootSavingFallbackJobId &&
    isSaving(snapshot.runtime.progress),
  );
  $: saving = Boolean(activeSavingEntry) || bootLegacySaving;
  $: savingShown =
    (Boolean(activeSavingEntry) && savingShownIds.has(snapshot.runtime.active_job_id)) ||
    bootLegacySaving;
  let dismissedBenchmarkKey = '';
  $: rawBenchmarkOutcomeKey =
    !snapshot.runtime.active_job_id &&
    statusText.isBenchmarkOutcomeTitle(snapshot.runtime.status_title, $t)
      ? `${snapshot.latest_benchmark?.completed_at_unix ?? 0}|${snapshot.runtime.status_title}|${snapshot.runtime.status_detail}`
      : '';
  $: if (benchmarkRunning) {
    dismissedBenchmarkKey = '';
  } else if (
    rawBenchmarkOutcomeKey &&
    ((settingsOpen && settingsSection === 'benchmark') ||
      startingJob ||
      Boolean(optimisticRun) ||
      Boolean(snapshot.runtime.active_job_id))
  ) {
    dismissedBenchmarkKey = rawBenchmarkOutcomeKey;
  }
  $: benchmarkOutcomeDismissed = Boolean(
    rawBenchmarkOutcomeKey && dismissedBenchmarkKey === rawBenchmarkOutcomeKey,
  );
  $: statusSnapshot = benchmarkOutcomeDismissed
    ? {
        ...snapshot,
        runtime: {
          ...snapshot.runtime,
          status_title: 'Ready',
          status_detail:
            snapshot.runtime.worker === 'ready' ? 'The isolated inference engine is ready.' : '',
        },
      }
    : snapshot;
  $: localizedRuntimeDetail = benchmarkRuntimeDetail(statusSnapshot.runtime, $t);
  $: runningStatusDetail =
    saving || !showProgressNumbers
      ? stripEtaDetail(localizedRuntimeDetail)
      : withEta(localizedRuntimeDetail, shownEta.job);
  $: if ((snapshot.runtime.active_job_id || activeDownloads.length > 0) && !etaTimer) {
    etaTimer = setInterval(() => (etaSecond += 1), 1000);
  } else if (!snapshot.runtime.active_job_id && activeDownloads.length === 0 && etaTimer) {
    clearInterval(etaTimer);
    etaTimer = undefined;
  }
  // Saved results of the selected image and the pair the preview compares. The
  // host lists the history and checks every target before it decodes one; a
  // manual choice is pinned per image for this session (a restart resets it).
  let histories: Record<string, MediaResults> = {};
  let historyFailures: Record<string, string> = {};
  let pairChoices: Record<string, PairChoice> = {};
  let rememberedResults: Record<string, ResultSummary> = {};
  let historyKey = '';
  let historyRequest = 0;
  let pairKey = '';
  let pairRequest = 0;
  let pairError: unknown = '';
  $: selectedImage = selectedMedia?.kind === 'image' ? selectedMedia : undefined;
  // Any new, finished or cancelled job of this image can change its history.
  $: desiredHistoryKey = selectedImage
    ? `${selectedImage.id}|${snapshot.jobs
        .filter((job) => job.media_id === selectedImage?.id)
        .map((job) => `${job.id}:${job.status}`)
        .join(',')}`
    : '';
  $: if (desiredHistoryKey !== historyKey) void loadResultHistory(desiredHistoryKey);
  // A host with pair slots compares by job id once the history is known. If the
  // history cannot be read, the newest result is compared alone, as before.
  $: pairMode = Boolean(
    selectedImage && snapshot.runtime.comparison_pair && !historyFailures[selectedImage.id],
  );
  $: history = selectedImage ? histories[selectedImage.id] : undefined;
  $: activeLastSteps = snapshot.runtime.last_steps ?? null;
  $: rawChoice = effectiveChoice(
    history,
    selectedImage ? pairChoices[selectedImage.id] : undefined,
  );
  $: choice =
    selectedImage &&
    rawChoice.showing.includes('#') &&
    !validStepTarget(rawChoice.showing, activeLastSteps, selectedImage.id)
      ? defaultChoice(history)
      : rawChoice;
  // While this image runs and nothing was chosen, its live tiles stay in view.
  $: liveRun = Boolean(selectedImage && activeJobMediaId === selectedImage.id && !choice.pinned);
  $: pairShown = Boolean(pairMode && history && !liveRun);
  $: resultRows = history
    ? [
        ...history.results,
        ...[choice.showing, choice.against]
          .filter((id) => id !== ORIGINAL && !history?.results.some((row) => row.job_id === id))
          .map((id) => rememberedResults[id])
          .filter((row): row is ResultSummary => Boolean(row)),
      ]
    : [];
  $: showingStepLabel = selectedImage
    ? stepShowingLabel(choice.showing, activeLastSteps, stepNameSettings)
    : '';
  $: showingSideRaw = selectedImage
    ? describeSide(
        choice.showing,
        resultRows.find((row) => row.job_id === choice.showing),
        slotFor(snapshot.runtime.comparison_pair, selectedImage.id, 'showing', choice.showing),
        selectedImage,
        // The completion preview of the job that just finished bridges the
        // decode; while a job runs that field holds live frames, never a result.
        !snapshot.runtime.active_job_id &&
          resultRows.find((row) => row.job_id === choice.showing)?.output_path ===
            snapshot.runtime.last_output_path
          ? snapshot.runtime.result_preview_data_url
          : '',
      )
    : undefined;
  // This photo's newest run failed after the result in view was made: the view says that it
  // is an earlier result, not what the failed run made (A2-04).
  $: showingEarlier = Boolean(
    selectedImage &&
    choice.showing !== ORIGINAL &&
    !showingStepLabel &&
    selectedLatestJob?.media_id === selectedImage.id &&
    selectedLatestJob.status === 'failed' &&
    (resultRows.find((row) => row.job_id === choice.showing)?.completed_at ?? 0) <
      selectedLatestJob.created_at,
  );
  $: showingSide =
    showingSideRaw && showingStepLabel
      ? { ...showingSideRaw, label: showingStepLabel }
      : showingSideRaw && showingEarlier
        ? {
            ...showingSideRaw,
            label: $t('viewer.results.earlier', { label: showingSideRaw.label }),
          }
        : showingSideRaw;
  $: againstSide =
    selectedImage && choice.against !== ORIGINAL
      ? describeSide(
          choice.against,
          resultRows.find((row) => row.job_id === choice.against),
          slotFor(snapshot.runtime.comparison_pair, selectedImage.id, 'against', choice.against),
          selectedImage,
        )
      : undefined;
  // A result whose framing differs from the source (a crop, another shape) is
  // shown on its own; stretching it over the source would fake an alignment.
  // An Edit is sized in steps of 32, so it may differ by that rounding alone.
  $: showingFramed = Boolean(
    pairShown &&
    showingSide &&
    selectedImage &&
    !alignedFraming(
      showingSide,
      selectedImage,
      framingRounding(resultRows.find((row) => row.job_id === choice.showing)),
    ),
  );
  $: againstFramed = Boolean(
    pairShown &&
    againstSide &&
    selectedImage &&
    !alignedFraming(
      againstSide,
      selectedImage,
      framingRounding(resultRows.find((row) => row.job_id === choice.against)),
    ),
  );
  $: singleFrame =
    pairShown && showingSide && (showingFramed || againstFramed) && showingSide.width
      ? { width: showingSide.width, height: showingSide.height }
      : null;
  $: comparisonNote = showingFramed
    ? $t('app.compare.differentFramingOriginal', { showing: showingSide?.label ?? '' })
    : againstFramed
      ? $t('app.compare.differentFramingAgainst', {
          against: againstSide?.label ?? '',
          showing: showingSide?.label ?? '',
        })
      : '';
  $: referenceIsResult = Boolean(pairShown && againstSide && !singleFrame);
  $: savingEntryForSelected =
    selectedImage &&
    !choice.pinned &&
    snapshot.runtime.active_job_id &&
    activeJobMediaId === selectedImage.id
      ? (snapshot.runtime.saving?.find(
          (entry) => entry.job_id === snapshot.runtime.active_job_id && Boolean(entry.preview_url),
        ) ?? null)
      : null;
  $: savingShowingLabel = (() => {
    if (!savingEntryForSelected) return '';
    const job = snapshot.jobs.find((entry) => entry.id === savingEntryForSelected?.job_id);
    if (job?.model_name) return job.model_name;
    if (job?.model_id) return modelDisplayName(snapshot, job.model_id, false, $t);
    return $t('modelExample.resultFallback');
  })();
  $: resultPreview = savingEntryForSelected
    ? savingEntryForSelected.preview_url
    : !pairMode || !history
      ? resultPreviewForSelectedMedia(snapshot)
      : liveRun || !showingSide || showingSide.state !== 'ready'
        ? ''
        : choice.showing === ORIGINAL && !referenceIsResult
          ? ''
          : showingSide.src;
  // A pair waits for both of its sides: until then the pane keeps the view it had (the held
  // one, when it belongs to this picture) and says what is loading, instead of a half-empty split.
  $: loadingTarget =
    pairShown && !singleFrame && !pairError
      ? showingSide?.state === 'loading'
        ? choice.showing
        : referenceIsResult && againstSide?.state === 'loading'
          ? choice.against
          : ''
      : '';
  $: pairLoadingLabel = loadingTarget
    ? stepShowingLabel(loadingTarget, activeLastSteps, stepNameSettings, $t) ||
      (resultRows.find((row) => row.job_id === loadingTarget)?.model_label ??
        $t('viewer.showingAltFallback'))
    : '';
  $: shownLastSteps =
    pairShown &&
    selectedImage &&
    activeLastSteps &&
    activeLastSteps.media_id === selectedImage.id &&
    activeLastSteps.steps.length >= 2 &&
    !(snapshot.runtime.active_batch_job_ids && snapshot.runtime.active_batch_job_ids.length > 1) &&
    !activeLastSteps.steps.some((step) => step.kind === 'edit' || step.kind === 'video') &&
    resultRows.find((row) => row.job_id === activeLastSteps.job_id)?.kind !== 'edit' &&
    (choice.showing === activeLastSteps.job_id ||
      (parseStepTarget(choice.showing)?.jobId === activeLastSteps.job_id &&
        validStepTarget(choice.showing, activeLastSteps, selectedImage.id)))
      ? activeLastSteps
      : null;
  $: lastStepsScale = shownLastSteps
    ? resultRows.find((row) => row.job_id === shownLastSteps.job_id)?.scale ||
      snapshot.catalog.models.find(
        (model) => model.model_id === shownLastSteps.steps.at(-1)?.model_id,
      )?.native_scale ||
      settings.output_scale
    : 0;
  $: viewerStepChips = shownLastSteps
    ? resultStepChips(shownLastSteps, choice.showing, stepNameSettings, lastStepsScale, $t)
    : [];
  // A stopped job's kept result is marked Unfinished wherever it shows. A photo's finished
  // tiles are measured in pixels of its saved file, which the decoded side reports.
  $: showingRow = pairShown
    ? resultRows.find((row) => row.job_id === choice.showing)
    : bulkHistories
        .find((entry) => entry.media_id === completedImageJob?.media_id)
        ?.results.find((row) => row.output_path === completedImageJob?.output_path);
  $: againstRow = referenceIsResult
    ? resultRows.find((row) => row.job_id === choice.against)
    : undefined;
  $: videoMark = completedVideoOutput
    ? paneMark(videoResult, { duration: selectedMedia?.duration_seconds, fps: selectedMedia?.fps })
    : null;
  $: paneView = {
    mediaId: selectedImage?.id ?? '',
    resultPreview,
    referenceIsResult,
    referencePreview: referenceIsResult && againstSide?.state === 'ready' ? againstSide.src : '',
    referenceLabel: referenceIsResult
      ? (againstSide?.label ?? $t('modelExample.original'))
      : $t('modelExample.original'),
    // Without a result list the newest result is shown on its own terms, not as the
    // chosen side, which then still reads Original.
    showingLabel: savingEntryForSelected
      ? savingShowingLabel
      : pairMode && history
        ? (showingSide?.label ?? '')
        : '',
    showingWidth: savingEntryForSelected ? savingEntryForSelected.width : (showingSide?.width ?? 0),
    showingHeight: savingEntryForSelected
      ? savingEntryForSelected.height
      : (showingSide?.height ?? 0),
    showingPreviewWidth: savingEntryForSelected
      ? savingEntryForSelected.preview_width
      : (showingSide?.previewWidth ?? 0),
    showingPreviewHeight: savingEntryForSelected
      ? savingEntryForSelected.preview_height
      : (showingSide?.previewHeight ?? 0),
    showingRegion: showingSide?.region ?? null,
    referenceWidth: referenceIsResult ? (againstSide?.width ?? 0) : 0,
    referenceHeight: referenceIsResult ? (againstSide?.height ?? 0) : 0,
    referencePreviewWidth: referenceIsResult ? (againstSide?.previewWidth ?? 0) : 0,
    referencePreviewHeight: referenceIsResult ? (againstSide?.previewHeight ?? 0) : 0,
    referenceRegion: referenceIsResult ? (againstSide?.region ?? null) : null,
    singleFrame,
    showingUnfinished:
      videoMark ??
      paneMark(showingRow, {
        decoded: pairShown ? showingSide : undefined,
        source: selectedImage,
      }),
    referenceUnfinished: paneMark(againstRow, { decoded: againstSide, source: selectedImage }),
  };
  let heldView = paneView;
  $: if (!loadingTarget) heldView = paneView;
  $: shownView =
    loadingTarget && heldView.mediaId !== paneView.mediaId
      ? {
          ...paneView,
          resultPreview: '',
          referenceIsResult: false,
          referencePreview: '',
          referenceLabel: $t('modelExample.original'),
          showingLabel: '',
          showingWidth: 0,
          showingHeight: 0,
          showingPreviewWidth: 0,
          showingPreviewHeight: 0,
          showingRegion: null,
          referenceWidth: 0,
          referenceHeight: 0,
          referencePreviewWidth: 0,
          referencePreviewHeight: 0,
          referenceRegion: null,
          singleFrame: null,
          showingUnfinished: null,
          referenceUnfinished: null,
        }
      : loadingTarget
        ? heldView
        : paneView;
  $: pairGeneration =
    selectedImage && snapshot.runtime.comparison_pair?.media_id === selectedImage.id
      ? snapshot.runtime.comparison_pair.generation
      : 0;
  $: originalRegion =
    selectedImage && snapshot.runtime.preview_original?.media_id === selectedImage.id
      ? (snapshot.runtime.preview_original.region ?? null)
      : null;
  $: desiredPairKey =
    pairShown &&
    selectedImage &&
    snapshot.runtime.worker === 'ready' &&
    (choice.showing !== ORIGINAL || choice.against !== ORIGINAL)
      ? `${selectedImage.id}|${choice.showing}|${choice.against}|${snapshot.runtime.active_job_id}`
      : '';
  $: if (desiredPairKey !== pairKey) void requestPair(desiredPairKey);
  // Open and Reveal follow Showing. Without a history they follow the selected
  // item's latest result (jobs arrive newest first), not whichever job finished last.
  $: videoHistory =
    selectedMedia?.kind === 'video'
      ? bulkHistories.find((entry) => entry.media_id === selectedMedia?.id)
      : undefined;
  $: videoChoice = effectiveChoice(
    videoHistory,
    selectedMedia ? pairChoices[selectedMedia.id] : undefined,
  );
  $: videoResult = videoHistory?.results.find(
    (row) => row.job_id === videoChoice.showing && row.available,
  );
  // W-20: Opening a playable image sequence starts a background playback copy unless one is ready
  // or the user stopped it; Clear cache drops the ready copy so it is remade when needed.
  let stoppedSequenceProxies = new Set<string>();
  let requestedSequenceProxies = new Set<string>();
  let readySequenceProxies = new Set<string>();
  async function requestSequenceProxy(mediaId: string): Promise<void> {
    if (stoppedSequenceProxies.has(mediaId)) {
      const next = new Set(stoppedSequenceProxies);
      next.delete(mediaId);
      stoppedSequenceProxies = next;
    }
    requestedSequenceProxies.add(mediaId);
    if (!api.isTauri()) return;
    try {
      await api.makeSequenceProxy(mediaId);
    } catch {
      requestedSequenceProxies.delete(mediaId);
    }
  }
  async function cancelSequenceProxy(mediaId: string): Promise<void> {
    stoppedSequenceProxies = new Set([...stoppedSequenceProxies, mediaId]);
    requestedSequenceProxies.delete(mediaId);
    if (!api.isTauri()) return;
    try {
      await api.cancelSequenceProxy(mediaId);
    } catch {
      // Host state refresh will settle if the request had already ended.
    }
  }
  $: if (
    !booting &&
    selectedMedia &&
    isPlayableSequence(selectedMedia) &&
    selectedMedia.probe_status === 'ready'
  ) {
    const proxyState = selectedMedia.proxy?.state ?? 'none';
    if (proxyState === 'ready') {
      readySequenceProxies.add(selectedMedia.id);
      if (stoppedSequenceProxies.has(selectedMedia.id)) {
        const next = new Set(stoppedSequenceProxies);
        next.delete(selectedMedia.id);
        stoppedSequenceProxies = next;
      }
    } else if (proxyState === 'none' && readySequenceProxies.has(selectedMedia.id)) {
      readySequenceProxies.delete(selectedMedia.id);
      requestedSequenceProxies.delete(selectedMedia.id);
    }
    if (
      api.isTauri() &&
      snapshot.engine?.features.includes('sequence_proxy') &&
      proxyState === 'none' &&
      !stoppedSequenceProxies.has(selectedMedia.id) &&
      !requestedSequenceProxies.has(selectedMedia.id)
    ) {
      void requestSequenceProxy(selectedMedia.id);
    }
  }
  $: selectedMediaSaving = Boolean(
    selectedMedia &&
    !pairChoices[selectedMedia.id]?.pinned &&
    snapshot.runtime.saving?.some((entry) => {
      const job = snapshot.jobs.find((item) => item.id === entry.job_id);
      return job
        ? job.media_id === selectedMedia?.id
        : entry.job_id === snapshot.runtime.active_job_id && activeJobMediaId === selectedMedia?.id;
    }),
  );
  $: selectedIsSaving = Boolean(
    selectedMedia &&
    selectedInflight <= 1 &&
    snapshot.runtime.saving?.some((entry) => {
      if (!savingShownIds.has(entry.job_id)) return false;
      const job = snapshot.jobs.find((item) => item.id === entry.job_id);
      return job
        ? job.media_id === selectedMedia?.id
        : entry.job_id === snapshot.runtime.active_job_id && activeJobMediaId === selectedMedia?.id;
    }),
  );
  $: resultActions = resultActionLabels(
    selectedOutputPath,
    fileManagerName(systemPlatform(), $t),
    $t,
  );
  $: resultActionsVisible = Boolean(
    selectedOutputPath &&
    !selectedCancelled &&
    !latestJobFailed &&
    !selectedMediaSaving &&
    !(
      snapshot.runtime.active_job_id &&
      selectedMedia?.id === activeJobMediaId &&
      !pairChoices[selectedMedia.id]?.pinned
    ),
  );
  $: canSaveResultAs = Boolean(resultActionsVisible && !isSequenceName(selectedOutputPath));
  $: selectedOutput = (() => {
    if (selectedMedia?.kind === 'video') {
      return selectedMedia.id === activeJobMediaId && !videoChoice.pinned
        ? null
        : (videoResult ?? null);
    }
    if (pairShown) {
      return resultRows.find((row) => row.job_id === choice.showing && row.available) ?? null;
    }
    if (selectedMedia && selectedMedia.id !== activeJobMediaId) {
      const completed = snapshot.jobs.find(
        (job) =>
          job.media_id === selectedMedia?.id && job.status === 'completed' && job.output_path,
      );
      if (
        completed &&
        !history?.results.some((row) => row.job_id === completed.id && !row.available)
      ) {
        return {
          job_id: completed.id,
          output_path: completed.output_path,
          output_name: completed.output_path.split(/[\\/]/).pop() ?? '',
          model_label: completed.model_label ?? '',
        };
      }
    }
    return null;
  })();
  $: selectedOutputPath = selectedOutput?.output_path ?? '';
  $: selectedOutputJobId = selectedOutput?.job_id ?? '';
  $: selectedOutputName = selectedOutputPath.split(/[\\/]/).pop() ?? '';
  $: trashBlockReasonFor = (result: Pick<ResultSummary, 'job_id' | 'output_path'>) =>
    resultTrashBlockReason(
      result,
      snapshot.media,
      snapshot.jobs,
      snapshot.runtime.active_batch_job_ids ?? emptyBatchJobIds,
    );
  $: canTrashResult = Boolean(
    resultActionsVisible && selectedOutputJobId && !savingJobIdSet.has(selectedOutputJobId),
  );
  $: trashResultDisabledReason = selectedOutput ? trashBlockReasonFor(selectedOutput) : '';
  // Try others…: one image in Upscale or Restore with a catalog model; the
  // runs queue behind other work but not beside this image's own.
  $: canTryOthers = Boolean(
    selectedImage &&
    !batchLabel &&
    (settings.task === 'upscale' || settings.task === 'denoise') &&
    settings.selected_model_id !== '__custom__',
  );
  $: canOpenTrials = Boolean(
    canTryOthers &&
    selectedImage &&
    !startingJob &&
    !cancelling &&
    snapshot.runtime.worker === 'ready' &&
    selectedImage.probe_status === 'ready' &&
    !inflightMediaIds.has(selectedImage.id),
  );
  let imageComparisonKey = '';
  let imageComparisonError = '';
  $: completedImageJob =
    selectedMedia?.kind === 'image' && selectedMedia.id !== activeJobMediaId
      ? snapshot.jobs.find(
          (job) =>
            job.media_id === selectedMedia?.id && job.status === 'completed' && job.output_path,
        )
      : undefined;
  $: desiredImageComparisonKey =
    !pairMode && completedImageJob && snapshot.runtime.worker === 'ready'
      ? `${completedImageJob.media_id}:${completedImageJob.output_path}`
      : '';
  $: if (desiredImageComparisonKey !== imageComparisonKey)
    void loadImageComparison(desiredImageComparisonKey);
  $: selectedComparisonError =
    imageComparisonError ||
    (pairShown
      ? pairError || (!referenceIsResult && showingSide?.state === 'error' ? showingSide.error : '')
      : snapshot.runtime.comparison_media_id === selectedMedia?.id
        ? (snapshot.runtime.comparison_error ?? '')
        : '');
  $: completedVideoOutput =
    selectedMedia?.kind === 'video' && (selectedMedia.id !== activeJobMediaId || videoChoice.pinned)
      ? (videoResult?.output_path ?? '')
      : '';
  $: stabilisedVideoResult = Boolean(
    completedVideoOutput &&
    (videoResult?.stages?.some((stage) => stage.kind === 'stabilise') ||
      videoResult?.ui?.fixes?.includes('stabilise')),
  );
  $: videoPatchMotionNote =
    selectedMedia?.kind === 'video' &&
    patchActive &&
    !usingTemporalVideo &&
    Boolean(settings.step_stages?.some((stage) => stage.step === 'stabilise'))
      ? $t('app.patch.stabilisePreviewNote')
      : stabilisedVideoResult && !patchActive
        ? $t('app.patch.stabiliseCompareNote')
        : '';
  $: videoResultId = completedVideoOutput ? videoChoice.showing : '';
  // An edit's result: the expanded or edited size, times the scale of Upscale the result.
  $: editResultScale = settings.then_upscale ? thenScaleFor(settings.then_scale) : 1;
  $: outputDimensions = selectedMedia
    ? settings.task === 'edit'
      ? editExpandNow
        ? (({ newWidth, newHeight }) =>
            `${formatNumber(newWidth * editResultScale)} × ${formatNumber(newHeight * editResultScale)}`)(
            expandSizeLine(selectedMedia, editExpandNow),
          )
        : $t('app.output.edited', {
            dims: (editMasked
              ? [selectedMedia.width, selectedMedia.height]
              : editDimensions(selectedMedia.width, selectedMedia.height, editSizeShown)
            )
              .map((side) => side * editResultScale)
              .join(' × '),
          })
      : restoring
        ? $t('app.output.originalSize', {
            dims: `${selectedMedia.width} × ${selectedMedia.height}`,
          })
        : sizeTarget &&
            selectedMedia.kind === 'image' &&
            selectedMedia.width > 0 &&
            selectedMedia.height > 0
          ? sizeProblem
            ? $t('enhance.targetSize.invalid')
            : targetDimensions(sizeTarget, selectedMedia.width, selectedMedia.height, $t)
          : usingTemporalVideo &&
              settings.video_target_resolution &&
              selectedMedia.width > 0 &&
              selectedMedia.height > 0
            ? `${Math.floor((selectedMedia.width * settings.video_target_resolution) / Math.min(selectedMedia.width, selectedMedia.height) / 2) * 2} × ${Math.floor((selectedMedia.height * settings.video_target_resolution) / Math.min(selectedMedia.width, selectedMedia.height) / 2) * 2} · SDR`
            : `${selectedMedia.width * settings.output_scale} × ${selectedMedia.height * settings.output_scale} · ${settings.output_scale}×`
    : '—';
  $: currentDownloadTarget =
    settings.task === 'edit'
      ? editModel
      : usingTemporalVideo
        ? selectedVideoModel
        : (chosenPhotoModel ?? selectedModel);
  $: quickModel = settings.task
    ? choosePresetModel(
        snapshot,
        settings.task,
        'quick',
        settings.content,
        settings.preset_pins,
        videoTask,
        presetDevice,
      )
    : undefined;
  $: bestModel = settings.task
    ? choosePresetModel(
        snapshot,
        settings.task,
        'best',
        settings.content,
        settings.preset_pins,
        videoTask,
        presetDevice,
      )
    : undefined;
  $: quickDownload = presetDownload('quick', snapshot, settings, presetDevice, $t);
  $: bestDownload = presetDownload('best', snapshot, settings, presetDevice, $t);
  // Settings saved before the model library exist without a quality; infer it
  // from the selection so Quick/Best light up correctly after an update.
  $: activeQuality = ((): Quality => {
    if (settings.quality) return settings.quality;
    if (usingTemporalVideo) return 'custom';
    if (settings.selected_model_id === '__custom__') return 'custom';
    if (settings.fix_stages.length) return 'custom';
    if (bestModel && settings.selected_model_id === bestModel.model_id) return 'best';
    if (quickModel && settings.selected_model_id === quickModel.model_id) return 'quick';
    return 'custom';
  })();
  // The preset in use before a model was picked by hand: Method back to Faithful (or Per frame)
  // after a Redraw model pick returns to it instead of the `custom` slot's Best.
  let lastPresetQuality: 'quick' | 'best' | '' = '';
  $: if (activeQuality === 'quick' || activeQuality === 'best') lastPresetQuality = activeQuality;
  // Models chosen in a row's list for this job (docs/design/gui-070-round.md, part 2). They live
  // in the window only: nothing here reaches `preset_pins`, and quitting forgets them.
  let sessionPicks: SessionPicks = NO_PICKS;
  // The picks held when Method went from Faithful / Per frame to Redraw, and the quality that
  // Redraw took over. A look at Redraw and back gives the picks back, as long as nothing
  // touched them or the preset in between (B09).
  let picksBeforeRedraw: { picks: SessionPicks; quality: Quality } | null = null;
  const planClient = createPlanClient(fetchPlan);
  const planState = planClient.state;
  let planErrorRecorded = false;
  $: plansRaw = settings.batch_mode
    ? queueSelection.some((media) => media.kind === 'image' && isRawName(media.path))
    : Boolean(selectedMedia?.kind === 'image' && isRawName(selectedMedia.path));
  $: planSettings =
    hasEditPreview && settings.task === 'edit'
      ? {
          ...settings,
          // A refused choice keeps its row, so the block names a model the row shows and the
          // menu can change (GUI R2 C2-04); Start stays held by the block.
          edit_model_id:
            (editModel ?? (editBlockReason ? editPreferredModel : undefined))?.model_id ?? '',
          edit_max_dimension: editSizeShown,
        }
      : !plansRaw && settings.step_stages?.some((stage) => stage.step === 'raw_denoise')
        ? {
            ...settings,
            step_stages: settings.step_stages.filter((stage) => stage.step !== 'raw_denoise'),
          }
        : settings;
  $: if (!booting) {
    planClient.request(
      snapshot,
      planSettings,
      {
        has_audio: audioHasSource,
        masked_steps: openMaskedSteps,
        // Only a target size is worked out from the photos: the plan is not asked again for another photo.
        source_sizes: sizeTarget ? sizePhotos : [],
      },
      { omitRawDenoise: !plansRaw },
    );
  }
  $: plan = withExpandStage($planState.stages, editExpandNow ? expandAddon : undefined);
  function itemPlanStages(media: MediaItem): PlanStage[] {
    if (media.id === selectedMedia?.id) return plan;
    const itemSettings =
      settings.task === 'edit' ? planSettings : effectiveSettings(sharedSettings, media);
    const itemTarget = itemSettings.task === 'upscale' ? itemSettings.target_size : null;
    const sourceSizes: [number, number][] =
      itemTarget && media.width > 0 && media.height > 0 ? [[media.width, media.height]] : [];
    return planStagesForMedia(
      snapshot,
      sharedSettings,
      media,
      {
        has_audio: media.kind === 'video' ? media.has_audio : undefined,
        masked_steps: paintedSteps(media),
        source_sizes: sourceSizes,
      },
      { omitRawDenoise: !(media.kind === 'image' && isRawName(media.path)) },
    );
  }
  function ownPlanLineFor(media: MediaItem): string {
    if (!media.own_settings || settings.task === 'edit') return '';
    const itemSettings = effectiveSettings(sharedSettings, media);
    const stages = itemPlanStages(media);
    return planLine(stages, itemSettings, media, {}, $t).join(' → ');
  }
  $: allHasOwnSettings =
    settings.task !== 'edit' &&
    (Boolean(selectedMedia?.own_settings) ||
      queueableMedia.some((media) => Boolean(media.own_settings)));
  $: allQueuePlanInfo = ((): {
    stages: PlanStage[];
    runnableCount: number;
    blockedReasons: string[];
    blockedById?: Map<string, string>;
  } => {
    if (!allHasOwnSettings) {
      return {
        stages: [
          ...plan,
          ...(startRepairDownload ? [startRepairDownload] : []),
          ...chainedUpscaleStages,
        ],
        runnableCount: queueableMedia.length,
        blockedReasons: [],
      };
    }
    const stages: PlanStage[] = [];
    const blockedReasons: string[] = [];
    const blockedById = new Map<string, string>();
    let runnableCount = 0;
    for (const media of queueableMedia) {
      if (batchSizeCheck.skippedIds.has(media.id)) continue;
      const itemStages = itemPlanStages(media);
      const blockedStage = itemStages.find((stage) => stage.needsFile || stage.missing);
      if (blockedStage) {
        const reason = blockedStage.needsFile
          ? $t('app.plan.stageNeedsFile', { stage: blockedStage.label })
          : $t('app.plan.stageUnavailable', { stage: blockedStage.label });
        blockedReasons.push(reason);
        blockedById.set(media.id, reason);
        continue;
      }
      runnableCount += 1;
      stages.push(...itemStages);
    }
    if (startRepairDownload) stages.push(startRepairDownload);
    return { stages, runnableCount, blockedReasons, blockedById };
  })();
  // Why a row of Upscale all is left out: what the queue note's "Their rows say why" points at.
  $: rowSkipReasons = new Map<string, string>([
    ...(batchSizeCheck.skippedById ?? []),
    ...(allQueuePlanInfo.blockedById ?? []),
  ]);
  $: allDownloads = pendingDownloads(allQueuePlanInfo.stages, $keptDownloadBytes);
  $: allDownloadsTermsOk = allDownloads.stages.every((stage) =>
    stageTargets(stage).every(
      (target) =>
        !('terms_acceptance_required' in target && target.terms_acceptance_required) ||
        termsAccepted[target.model_id],
    ),
  );
  $: allPlanUsesPreparing =
    preparingModelIds.size > 0 &&
    allQueuePlanInfo.stages.some((stage) =>
      stageTargets(stage).some((target) => preparingModelIds.has(target.model_id)),
    );
  $: allOwnStartReady =
    !runningDownload &&
    !allPlanUsesPreparing &&
    !preparing &&
    !startingJob &&
    !movingModels &&
    !cancelling &&
    $planState.status !== 'error' &&
    !($planState.status === 'loading' && $planState.first) &&
    (snapshot.runtime.worker === 'ready' || isEngineBootingWorker(snapshot.runtime.worker)) &&
    Boolean(settings.task) &&
    allQueuePlanInfo.runnableCount > 0 &&
    allDownloads.stages.length === 0 &&
    snapshot.runtime.status_title !== 'Cancelling' &&
    snapshot.runtime.status_title !== $t('native.tray.action.cancelling');
  $: allOwnPrepareReady =
    !snapshot.runtime.active_job_id &&
    !runningDownload &&
    !allPlanUsesPreparing &&
    !preparing &&
    !startingJob &&
    !movingModels &&
    !cancelling &&
    $planState.status !== 'error' &&
    !($planState.status === 'loading' && $planState.first) &&
    snapshot.runtime.worker === 'ready' &&
    Boolean(settings.task) &&
    allQueuePlanInfo.runnableCount > 0 &&
    allDownloads.stages.length > 0 &&
    allDownloadsTermsOk;
  $: batchSkippedNote = ((): string => {
    const reasons = [...batchSizeCheck.skippedReasons, ...allQueuePlanInfo.blockedReasons];
    if (!reasons.length) return '';
    const noun = isMixedMedia(queueableMedia)
      ? 'file'
      : settings.task === 'video'
        ? 'video'
        : 'photo';
    return skippedNote(reasons, noun, $t);
  })();
  $: chainedUpscaleStages =
    settings.task === 'edit' && settings.then_upscale
      ? resolvePlan(snapshot, chainedUpscaleSettings(sharedSettings), {
          usingTemporalVideo: false,
          features: snapshot.engine?.features ?? [],
          stepModels: snapshot.edit.step_models ?? [],
        })
      : [];
  $: pickedChanges = changedPicks(snapshot, settings, plan, sessionPicks, presetDevice);
  // W-26: track queue end summary and clear the foot's time estimate until the next plan/selection/edit.
  let dismissedQueueSummarySig = '';
  let skippedStartNote = '';
  $: hasInflightWork =
    Boolean(snapshot.runtime.active_job_id) ||
    snapshot.jobs.some((job) =>
      ['queued', 'starting', 'running', 'cancelling'].includes(job.status),
    );
  $: queueSummarySig =
    snapshot.runtime.queue_summary && !hasInflightWork
      ? `${JSON.stringify(snapshot.runtime.queue_summary)}|${snapshot.jobs[0]?.id ?? ''}|${snapshot.jobs[0]?.status ?? ''}`
      : '';
  $: queueEndSummary =
    queueSummarySig && queueSummarySig !== dismissedQueueSummarySig
      ? queueSummary(snapshot.runtime.queue_summary, $t)
      : '';
  $: queueEndFailure =
    queueEndSummary && snapshot.runtime.queue_summary?.failed
      ? queueFailureNote(snapshot.jobs, lastRunSince, $t)
      : '';
  $: holdFootEstimateCleared = Boolean(queueEndSummary);
  function dismissQueueEndSummary(): void {
    if (queueSummarySig) dismissedQueueSummarySig = queueSummarySig;
    if (!hasInflightWork && skippedStartNote) skippedStartNote = '';
  }
  // The host estimates the same whole job Start would enqueue.
  const startEstimate = createStartEstimate();
  const startSeconds = startEstimate.seconds;
  const startAnswer = startEstimate.estimate;
  const startPending = startEstimate.pending;
  $: estimateSelection = queueSelection.length
    ? queueSelection
    : runBusy && selectedMedia && mediaMatchesTask
      ? [selectedMedia]
      : [];
  $: startWanted =
    !booting &&
    !holdFootEstimateCleared &&
    settings.task &&
    (settings.task !== 'edit' || Boolean(settings.then_upscale)) &&
    $planState.status === 'ready' &&
    !startingJob &&
    !movingModels &&
    estimateSelection.length > 0 &&
    estimateSelection.every((media) => media.probe_status === 'ready') &&
    (settings.task !== 'edit' ||
      (!editReferenceReason &&
        editInstructionReady &&
        Boolean(editModel) &&
        Boolean(editingDevice) &&
        estimateSelection.every((media) => media.kind === 'image')))
      ? {
          mediaIds: estimateSelection.map((media) => media.id),
          input:
            settings.task === 'edit'
              ? buildChainedUpscaleInput(sharedSettings, {
                  mediaIds: estimateSelection.map((media) => media.id),
                  batchMode: settings.batch_mode,
                  recipes: snapshot.recipes,
                  catalog: snapshot.catalog,
                  capabilities: snapshot.capabilities,
                })
              : (() => {
                  const useShared = estimateSelection.length > 1;
                  const targetSettings = useShared
                    ? sharedSettings
                    : effectiveSettings(sharedSettings, estimateSelection[0]);
                  return makeStartInput(
                    estimateSelection.map((media) => media.id),
                    targetSettings.task || settings.task,
                    settings.batch_mode,
                    null,
                    targetSettings,
                    useShared,
                  );
                })(),
          stamp: `${$planState.stages.map((stage) => (stage.installed ? '1' : '0')).join('')}${allQueuePlanInfo.stages
            .map((stage) => (stage.installed ? '1' : '0'))
            .join('')}${chainedUpscaleStages
            .map((stage) => (stage.installed ? '1' : '0'))
            .join('')}${startRepairDownload ? '0' : ''}|${
            snapshot.jobs.filter((job) => job.status === 'completed' && job.elapsed_seconds).length
          }|${snapshot.runtime.speed_revision ?? 0}|${queueMutationVersion}|${JSON.stringify(
            estimateSelection.map((media) => media.own_settings ?? null),
          )}`,
        }
      : null;
  $: startEstimate.want(startWanted);
  // The same for an edit, which has its own work profile: model, quality, steps, size, hardware.
  const editEstimate = createEditEstimate();
  const editSeconds = editEstimate.seconds;
  const editAnswer = editEstimate.estimate;
  const editPending = editEstimate.pending;
  $: editWanted =
    (void [editSpeedNow, editAddon, editSizeShown, editExpertState, editRuntime, editReferences],
    !booting && !holdFootEstimateCleared) &&
    settings.task === 'edit' &&
    $planState.status === 'ready' &&
    !startingJob &&
    !movingModels &&
    !editReferenceReason &&
    editInstructionReady &&
    estimateSelection.length > 0 &&
    estimateSelection.every((media) => media.kind === 'image' && media.probe_status === 'ready') &&
    editModel &&
    editingDevice
      ? {
          // One edit per photo: the host sums them once each size was measured twice.
          mediaIds: estimateSelection.map((media) => media.id),
          // The words and the seed do not change how long an edit takes.
          input: {
            ...makeEditInput(estimateSelection[0].id, editModel, editingDevice.id),
            prompt: 'edit',
          },
          stamp: `${snapshot.jobs.filter((job) => job.status === 'completed' && job.elapsed_seconds).length}|${snapshot.runtime.speed_revision ?? 0}|${queueMutationVersion}`,
        }
      : null;
  $: editEstimate.want(editWanted);
  // Keep after both `.want(...)` statements: `.want(null)` clears the estimate store synchronously
  // during the same reactive flush, so reading `$editAnswer` / `$startAnswer` earlier would miss it.
  $: effectiveEditAnswer = settings.then_upscale
    ? combineEstimates($editAnswer, $startAnswer)
    : $editAnswer;
  $: effectiveEditSeconds = effectiveEditAnswer?.seconds ?? null;
  $: if ($planState.status === 'error' && !planErrorRecorded) {
    planErrorRecorded = true;
    void api.recordFrontendError(`plan_job: ${$planState.message}`, '').catch(() => {});
  }
  $: downloads = pendingDownloads(
    [...plan, ...(startRepairDownload ? [startRepairDownload] : []), ...chainedUpscaleStages],
    $keptDownloadBytes,
  );
  $: planUsesPreparing =
    preparingModelIds.size > 0 &&
    [...plan, ...(startRepairDownload ? [startRepairDownload] : []), ...chainedUpscaleStages].some(
      (stage) => stageTargets(stage).some((target) => preparingModelIds.has(target.model_id)),
    );
  $: anyDownloadBlockingStart =
    Boolean(runningDownload || planUsesPreparing) && downloads.stages.length > 0;
  // Every model the plan still needs is already downloading (started from the library, say):
  // Start can wait for it instead of refusing.
  $: planNeeds = downloads.stages
    .flatMap((stage) => stageTargets(stage))
    .filter((t) => !t.installed);
  $: planTargetsDownloading =
    planNeeds.length > 0 && planNeeds.every((target) => runningDownloadMap.has(target.model_id));
  // `Edit when downloaded`: the start the click asked for, as `startIntent()`, and the models
  // it waits for. It runs once they are installed, only for the same task, scope and pictures.
  let startAfterDownload = '';
  let startAfterIds: string[] = [];
  $: startAfterOffer =
    anyDownloadBlockingStart &&
    planTargetsDownloading &&
    !sizeProblemQueue &&
    !removeProblemQueue &&
    !preparing &&
    !snapshot.runtime.active_job_id &&
    queueSelection.length > 0 &&
    downloads.stages.every((stage) =>
      stageTargets(stage).every(
        (target) =>
          !('terms_acceptance_required' in target && target.terms_acceptance_required) ||
          termsAccepted[target.model_id],
      ),
    ) &&
    !(
      settings.task === 'edit' &&
      (!editInstructionReady ||
        editBlockReason ||
        (editModel?.terms_acceptance_required && !termsAccepted[editModel.model_id]))
    );
  $: if (startAfterDownload && startAfterIds.some((id) => $downloadErrors[id])) {
    startAfterDownload = '';
    startAfterIds = [];
  }
  $: if (
    startAfterDownload &&
    startAfterIds.every((id) => !downloadMap.has(id)) &&
    downloads.stages.length === 0 &&
    $planState.status === 'ready'
  ) {
    void runStartAfterDownload();
  }
  let startAfterFolder: string | undefined;
  async function armStartAfterDownload(): Promise<void> {
    if (startAfterDownload) {
      startAfterDownload = '';
      startAfterIds = [];
      startAfterFolder = undefined;
      return;
    }
    if (!flushTargetSizeDraft()) return;
    if (hasEditPreview && settings.task === 'edit') {
      const results = await refreshEditMemory();
      const checked = editPreviewChoice(results ?? [], settings.edit_model_id ?? '');
      if (
        checked?.model_id !== editModel?.model_id ||
        checked?.plan?.max_dimension !== editSizeShown
      )
        return;
    }
    const chosen = await pickStartFolder();
    if (chosen === null) return;
    startAfterFolder = chosen;
    startAfterIds = planNeeds.map((target) => target.model_id);
    startAfterDownload = startIntent();
  }
  async function runStartAfterDownload(): Promise<void> {
    const wanted = startAfterDownload;
    const chosen = startAfterFolder;
    startAfterFolder = undefined;
    startAfterDownload = '';
    startAfterIds = [];
    await tick();
    await planClient.settled();
    await tick();
    if (startIntent() === wanted && canStart)
      await start(undefined, [], undefined, undefined, false, chosen);
    else downloadedNote = $t('app.status.downloadedPressStart');
  }
  $: neededDownloadModelIds = new Set<string>([
    ...downloads.stages.flatMap((stage) => stageTargets(stage).map((target) => target.model_id)),
    ...patchDownloads.targets.map((target) => target.model_id),
    ...(snapshot.runtime.autopilot?.reason?.code === 'model_missing' &&
    typeof snapshot.runtime.autopilot.reason.args?.model_id === 'string'
      ? [snapshot.runtime.autopilot.reason.args.model_id]
      : []),
  ]);
  $: downloadFailureLine = (() => {
    const failures = visibleDownloadFailures({
      ids: $rememberedFailureIds,
      failures: $downloadFailures,
      scopes: $rememberedFailureScopes,
      selectedMediaId: selectedMedia?.id ?? '',
      neededModelIds: neededDownloadModelIds,
    });
    if (!failures.length) return null;
    const first = failures[0];
    const copy = downloadFailureText(first, true);
    const moreCount = failures.length - 1;
    return {
      modelId: first.modelId,
      title: copy.title,
      detail:
        moreCount > 0
          ? $t('app.status.moreFailed', { detail: copy.detail, count: moreCount })
          : copy.detail,
      tooltip: failures
        .map((entry) => entry.message)
        .filter(Boolean)
        .join('\n'),
      inPlan: downloads.stages.some((stage) =>
        stageTargets(stage).some((target) => target.model_id === first.modelId),
      ),
    };
  })();
  $: planNeedsFile = [...plan, ...chainedUpscaleStages].some((stage) => stage.needsFile);
  $: planMissing = [...plan, ...chainedUpscaleStages].some((stage) => stage.missing);
  $: prepareReady =
    !snapshot.runtime.active_job_id &&
    !runningDownload &&
    !planUsesPreparing &&
    !preparing &&
    !startingJob &&
    !movingModels &&
    !cancelling &&
    $planState.status !== 'error' &&
    !($planState.status === 'loading' && $planState.first) &&
    !hasNothingToRun &&
    downloads.stages.length > 0 &&
    !planNeedsFile &&
    !planMissing &&
    fixPlanSupported &&
    downloads.stages.every((stage) =>
      stageTargets(stage).every(
        (target) =>
          !('terms_acceptance_required' in target && target.terms_acceptance_required) ||
          termsAccepted[target.model_id],
      ),
    ) &&
    snapshot.runtime.worker === 'ready' &&
    Boolean(settings.task) &&
    hdrModelCompatible &&
    !videoFormatBlockReason &&
    (!usingTemporalVideo || !temporalUnavailableReason) &&
    !photoModelReason &&
    // "Download …, then edit/expand" only while the edit could start once the files are in. A
    // Change prompt may still be typed during the download; an expand needs its size first.
    (settings.task !== 'edit' ||
      (!editBlockReason && !editReferenceReason && (!expandModeNow || editInstructionReady)));
  $: canPrepare =
    prepareReady && !sizeProblemQueue && !removeProblemQueue && allReady(queueSelection);
  $: canPrepareOne = prepareReady && !sizeProblemOne && !removeProblemOne && allReady(selectedOnly);
  $: canPrepareAll =
    (allHasOwnSettings ? allOwnPrepareReady : prepareReady) &&
    !sizeProblemAll &&
    !removeProblemAll &&
    allReady(queueableMedia);
  $: startVerb =
    settings.task === 'video'
      ? restoring
        ? $t('startReasons.verbRestore')
        : $t('startReasons.verbUpscale')
      : settings.task === 'denoise' || (chosenPhotoModel && settings.output_scale === 1)
        ? $t('startReasons.verbRestore')
        : settings.task === 'edit'
          ? $t('startReasons.verbEdit')
          : $t('startReasons.verbUpscale');
  $: activeDevice = snapshot.capabilities.devices.find(
    (device) => device.id === settings.device_id,
  );
  $: presetDevice = (settings.hardware_aware_presets ?? true) ? activeDevice : undefined;
  let seenSectionJobIds = new Set<string>();
  $: if (sectionRun?.jobId && !seenSectionJobIds.has(sectionRun.jobId)) {
    seenSectionJobIds = new Set([...seenSectionJobIds, sectionRun.jobId]);
  }
  $: sectionJobIds = (() => {
    const ids = new Set<string>(seenSectionJobIds);
    // The host marks every job that ran a part of a video, also one that left no clip.
    for (const job of snapshot.jobs) if (job.section) ids.add(job.id);
    for (const list of Object.values(sectionClips)) {
      for (const row of list) ids.add(row.job_id);
    }
    return ids;
  })();
  $: sectionOutputPaths = (() => {
    const paths = new Set<string>();
    for (const list of Object.values(sectionClips)) {
      for (const row of list) if (row.output_path) paths.add(row.output_path);
    }
    return paths;
  })();
  let lastCompletedMediaId = '';
  let lastFailureMediaId = '';
  $: selectedLatestJob = statusText.selectedLatestJob({
    selectedMedia,
    snapshot,
    excludeJobIds: sectionJobIds,
  });
  $: completedMediaId = statusText.completedMediaId({
    lastCompletedMediaId,
    snapshot: statusSnapshot,
  });
  $: completeBelongsElsewhere = statusText.completeBelongsElsewhere(
    {
      snapshot: statusSnapshot,
      selectedOutputPath,
      selectedMedia,
      completedMediaId,
    },
    $t,
  );
  $: idleHardwareTag = statusText.idleHardwareTag(
    {
      settings,
      editingDevice,
      plan,
      snapshot,
      activeDevice,
    },
    $t,
  );
  // The last failure also stands above Advanced, next to the setting that can fix it. It stays
  // until the next job starts, also while the engine restarts after it (a driver reset) and
  // the status line moves on to "Starting engine" and "Ready".
  let lastFailureRaw = '';
  let lastFailureJobId = '';
  $: if (snapshot.runtime.active_job_id) {
    lastFailureRaw = '';
    lastFailureJobId = '';
    lastFailureMediaId = '';
  } else if (statusText.isCouldNotFinishTitle(snapshot.runtime.status_title, $t)) {
    lastFailureRaw = snapshot.runtime.status_detail;
  }
  $: lastFailure = plainFailureReason(lastFailureRaw);
  // The app-wide lines of every `Copy details`: version and the engine in use.
  $: setErrorContext({
    version: snapshot.app_version,
    engine: snapshot.engines?.active_backend
      ? engineDisplayName(snapshot.engines.active_backend)
      : '',
  });
  $: failedMediaId = statusText.failedMediaId({ lastFailureMediaId, lastFailureJobId, snapshot });
  // The job-kind fallback reads the current catalog without making snapshot a dependency.
  function jobOutcomeKind(job: JobRecord | undefined): string | undefined {
    return statusText.jobOutcomeKind({ job, snapshot });
  }
  $: shownOutcomeKind =
    statusText.shownOutcomeKind({ selectedMedia, videoResult, showingRow }) ||
    jobOutcomeKind(selectedLatestJob);
  $: outcomeFromOtherTask = statusText.outcomeFromOtherTask({
    selectedMedia,
    selectedPinned,
    settings,
    shownOutcomeKind,
  });
  $: failureBelongsElsewhere = statusText.failureBelongsElsewhere({
    outcomeFromOtherTask,
    failedMediaId,
    selectedMedia,
    selectedLatestJob,
  });
  let resumedQueueNote = '';
  let savingResultCopy = false;
  let savedCopyNote = '';
  let savedCopyContext = '';
  let savedCopyTimer: ReturnType<typeof setTimeout> | undefined;
  let trashNote = '';
  let trashNoteTimer: ReturnType<typeof setTimeout> | undefined;
  let trashError: TrashErrorState | null = null;
  let trashingJobIds = new Set<string>();
  let trashingAllOutputs = false;
  let prevActiveJobId = '';

  function showTrashNote(text: string): void {
    if (trashNoteTimer) {
      clearTimeout(trashNoteTimer);
      trashNoteTimer = undefined;
    }
    trashNote = text;
    if (!text) return;
    trashNoteTimer = setTimeout(() => {
      trashNote = '';
      trashNoteTimer = undefined;
    }, TRASH_STATUS_MS);
  }

  function clearSavedCopyNote(): void {
    if (savedCopyTimer) {
      clearTimeout(savedCopyTimer);
      savedCopyTimer = undefined;
    }
    savedCopyNote = '';
    savedCopyContext = '';
  }

  $: if (savedCopyNote && `${selectedMedia?.id ?? ''}|${selectedOutputPath}` !== savedCopyContext) {
    clearSavedCopyNote();
  }
  $: {
    const activeId = snapshot.runtime.active_job_id;
    if (activeId && !prevActiveJobId && savedCopyNote) {
      clearSavedCopyNote();
    }
    prevActiveJobId = activeId;
  }
  $: if (
    resumedQueueNote &&
    (cancelling ||
      (!booting &&
        !snapshot.runtime.active_job_id &&
        !snapshot.jobs.some((job) =>
          ['queued', 'starting', 'running', 'cancelling'].includes(job.status),
        )))
  ) {
    resumedQueueNote = '';
  }
  $: batchFailureTitle = statusText.batchFailureTitle({ snapshot: statusSnapshot }, $t);
  $: selectedPinned = statusText.selectedPinned({ selectedMedia, videoChoice, pairChoices });
  $: selectedCancelled = statusText.selectedCancelled({
    snapshot: statusSnapshot,
    selectedLatestJob,
    selectedPinned,
    outcomeFromOtherTask,
  });
  $: latestJobFailed = statusText.latestJobFailed({
    snapshot: statusSnapshot,
    selectedLatestJob,
    pairChoices,
  });
  $: selectedFailed = statusText.selectedFailed(
    {
      latestJobFailed,
      outcomeFromOtherTask,
      snapshot: statusSnapshot,
      batchFailureTitle,
    },
    $t,
  );
  $: selectedInterrupted = statusText.selectedInterrupted(
    {
      snapshot: statusSnapshot,
      selectedLatestJob,
      selectedPinned,
      outcomeFromOtherTask,
    },
    $t,
  );
  $: runtimeIsSectionOutcome = Boolean(
    !statusSnapshot.runtime.active_job_id &&
    ((statusSnapshot.runtime.last_output_path &&
      sectionOutputPaths.has(statusSnapshot.runtime.last_output_path)) ||
      (lastFailureJobId && sectionJobIds.has(lastFailureJobId)) ||
      (statusText.isCompleteTitle(statusSnapshot.runtime.status_title, $t) &&
        !selectedOutputPath &&
        selectedMedia &&
        statusSnapshot.jobs.some(
          (job) =>
            job.media_id === selectedMedia.id &&
            sectionJobIds.has(job.id) &&
            job.status === 'completed',
        ))),
  );
  $: statusOutcomeElsewhere =
    statusText.statusOutcomeElsewhere(
      {
        completeBelongsElsewhere,
        snapshot: statusSnapshot,
        failureBelongsElsewhere,
        selectedCancelled,
      },
      $t,
    ) ||
    (runtimeIsSectionOutcome && statusText.outcomeTitleOnRuntime({ snapshot: statusSnapshot }, $t));
  $: selectedKeptTitle = statusText.selectedKeptTitle(
    {
      selectedOutputPath,
      outcomeFromOtherTask,
      videoResult,
      showingRow,
      selectedLatestJob,
    },
    $t,
  );
  $: outcomeTitleOnRuntime = statusText.outcomeTitleOnRuntime({ snapshot: statusSnapshot }, $t);
  $: rawEffectiveStatusTitle = statusText.effectiveStatusTitle(
    {
      selectedCancelled,
      selectedInterrupted,
      selectedFailed,
      batchFailureTitle,
      snapshot: statusSnapshot,
      outcomeFromOtherTask,
      outcomeTitleOnRuntime,
      selectedKeptTitle,
      statusOutcomeElsewhere,
      selectedOutputPath,
    },
    $t,
  );
  $: rawEffectiveStatusDetail = statusText.effectiveStatusDetail(
    {
      selectedCancelled,
      selectedLatestJob,
      selectedInterrupted,
      selectedFailed,
      snapshot: statusSnapshot,
      outcomeFromOtherTask,
      outcomeTitleOnRuntime,
      batchFailureTitle,
      selectedOutputPath,
      runningStatusDetail,
      statusOutcomeElsewhere,
      showingRow,
      videoResult,
      effectiveStatusTitle: rawEffectiveStatusTitle,
    },
    $t,
  );
  $: silentEngineStartup =
    engineBooting &&
    !startingEngine &&
    !statusSnapshot.runtime.active_job_id &&
    !selectedFailed &&
    !selectedCancelled &&
    !selectedInterrupted &&
    !batchFailureTitle;
  $: effectiveStatusTitle =
    silentEngineStartup &&
    (rawEffectiveStatusTitle === 'Starting engine' ||
      rawEffectiveStatusTitle === $t('statusBar.status.startingEngine') ||
      rawEffectiveStatusTitle === 'Checking engine' ||
      rawEffectiveStatusTitle === $t('statusBar.status.checkingEngine') ||
      rawEffectiveStatusTitle === statusSnapshot.runtime.status_title ||
      rawEffectiveStatusTitle ===
        statusText.translateRuntimeTitle(statusSnapshot.runtime.status_title, $t))
      ? $t('statusBar.status.ready')
      : rawEffectiveStatusTitle;
  $: effectiveStatusDetail =
    silentEngineStartup &&
    (rawEffectiveStatusDetail === 'The inference process is loading.' ||
      rawEffectiveStatusDetail === 'Negotiating a compatible inference protocol.' ||
      rawEffectiveStatusDetail === statusSnapshot.runtime.status_detail ||
      rawEffectiveStatusDetail ===
        statusText.translateRuntimeDetail(statusSnapshot.runtime.status_detail, $t))
      ? ''
      : rawEffectiveStatusDetail;
  // A finished job keeps its own message while its result is selected.
  $: idleSummary = statusText.idleSummary(
    {
      selectedMedia,
      effectiveStatusTitle,
      selectedOutputPath,
      activeDownload,
      preparing,
      booting,
      sizeProblem,
      canStart,
      canPrepare,
      outputDimensions,
      idleHardwareTag,
    },
    $t,
  );
  $: failedJobIdForRetry = startReasons.failedJobIdForRetry({
    lastFailureJobId,
    selectedLatestJob,
    snapshot,
  });
  $: failedJobForRetry = failedJobIdForRetry
    ? snapshot.jobs.find((job) => job.id === failedJobIdForRetry)
    : undefined;
  $: selectedFailedJob =
    !snapshot.runtime.active_job_id &&
    !outcomeFromOtherTask &&
    selectedLatestJob?.status === 'failed'
      ? selectedLatestJob
      : undefined;
  $: effectiveLastFailureRaw = failureBelongsElsewhere
    ? (selectedFailedJob?.error ?? '')
    : lastFailureRaw || (selectedFailedJob?.error ?? '');
  $: effectiveLastFailure = failureBelongsElsewhere
    ? selectedFailedJob
      ? plainFailureReason(selectedFailedJob.error)
      : ''
    : lastFailure || (selectedFailedJob ? plainFailureReason(selectedFailedJob.error) : '');
  // A GPU or NPU that failed (a rejected check, a driver reset) can be retried once on the CPU;
  // editing needs a GPU, so it gets no such button.
  $: acceleratorFailure = startReasons.acceleratorFailure({
    settings,
    failedJobIdForRetry,
    lastFailureRaw: effectiveLastFailureRaw,
    failedJob: failedJobForRetry,
  });
  $: safeMemoryFixOffered = startReasons.safeMemoryFixOffered({
    settings,
    failedJobIdForRetry,
    lastFailureRaw: effectiveLastFailureRaw,
    failedJob: failedJobForRetry,
  });
  $: upscaleAt2xFixOffered = startReasons.upscaleAt2xFixOffered({
    settings,
    selectedMedia,
    failedJobIdForRetry,
    lastFailureRaw: effectiveLastFailureRaw,
    failedJob: failedJobForRetry,
  });
  // What the engine said about the route (a check, a slow GPU, a partial CPU fallback): progress
  // ticks replace the detail line, so the note keeps its own line until the job ends.
  $: formattedHardwareNote = startReasons.formattedHardwareNote({ snapshot }, $t);
  $: hardwareNote = startReasons.hardwareNote({ formattedHardwareNote, snapshot });
  // The idle status line can explain an incompatible CUDA engine or a CPU-only run.
  $: cudaUnavailableReason = startReasons.cudaUnavailableReason({ snapshot });
  $: hardwareHint = startReasons.hardwareHint(
    {
      snapshot,
      activeDownload,
      preparing,
      booting,
      lastFailure,
      downloadFailureLine,
      cudaUnavailableReason,
      engineOffer,
      settings,
      get platform() {
        return detectPlatform();
      },
    },
    $t,
  );
  $: unreadyMedia = startReasons.unreadyMedia({ media: queueSelection });
  const preparingNote = (media: MediaItem): string => startReasons.preparingNote({ media }, $t);
  $: incompatibleNote = startReasons.incompatibleNote(
    {
      settings,
      taskMedia,
      snapshot,
      queueableMedia,
    },
    $t,
  );
  // What the choice alone does not say; empty when there is nothing to explain.
  $: scopeHint = startReasons.scopeHint(
    {
      unreadyMedia,
      settings,
      queueableMedia,
      runnableMedia,
      incompatibleNote,
      selectedMedia,
      mediaMatchesTask,
    },
    $t,
  );
  $: mismatchNote = startReasons.mismatchNote({ selectedMedia, mediaMatchesTask, settings }, $t);
  // The lone start button of several inputs says what limits it; with a choice of two
  // buttons each carries its own note.
  $: singleHint = startReasons.singleHint(
    {
      planState: $planState,
      sizeProblemQueue,
      removeProblemQueue,
      hasNothingToRun,
      nothingToRunReason,
      anyDownloadBlockingStart,
      snapshot,
      unreadyMedia,
      mismatchNote,
      queueableMedia,
      runnableMedia,
      canStart,
      canPrepare,
      incompatibleNote,
    },
    $t,
  );
  $: oneUnready = startReasons.unreadyMedia({ media: selectedOnly });
  $: allUnready = startReasons.unreadyMedia({ media: queueableMedia });
  $: oneTitle = startReasons.oneTitle(
    {
      planState: $planState,
      anyDownloadBlockingStart,
      sizeProblemOne,
      removeProblemOne,
      oneUnready,
      hasNothingToRun,
      nothingToRunReason,
      mismatchNote,
      canPrepareOne,
      downloads,
    },
    $t,
  );
  $: skippedUnreadableNote = startReasons.skippedUnreadableNote(
    {
      snapshot,
      unreadableTaskMedia,
      queueableMedia,
    },
    $t,
  );
  $: hasReadableTaskMedia = startReasons.hasReadableTaskMedia({ taskMedia });
  $: allTitle = startReasons.allTitle(
    {
      planState: $planState,
      anyDownloadBlockingStart,
      sizeProblemAll,
      removeProblemAll,
      allUnready,
      queueHasNothingToRun,
      hasReadableTaskMedia,
      nothingToRunReason,
      queueableMedia,
      unreadableTaskMedia,
      canStartAll,
      canPrepareAll,
      skippedUnreadableNote,
      incompatibleNote,
      settings,
      runnableMedia,
      editPaintedCount: editQueueablePaintedCount,
      batchSkippedNote,
    },
    $t,
  );
  // What the primary button says it does to all: "Upscale all 52", "Start all 5 videos".
  // The download line's "then …": an expand says expand, not edit (GUI R2 C2-16).
  $: prepareVerb = expandModeNow ? $t('startReasons.verbExpand') : startVerb;
  $: allPhrase = startReasons.allPhrase(
    { startVerb, queueableMedia, skippedIds: new Set(rowSkipReasons.keys()), settings },
    $t,
  );
  $: lockReason = startReasons.lockReason({ cancelling }, $t);
  $: headBlockReason = startReasons.headBlockReason(
    {
      snapshot,
      movingModels,
      anyDownloadBlockingStart,
      planState: $planState,
      settings,
    },
    $t,
  );
  $: tailBlockReason = startReasons.tailBlockReason(
    {
      editBlockReason: editBlockShown,
      editReferenceReason,
      videoFormatBlockReason,
      settings,
      editInstructionReady,
      expanding: expandModeNow,
      modelReady,
      fixesReady,
      interpolationReady,
      stepsReady,
      modelReason: modelBlockReason,
      hdrReason:
        settings.task === 'video' && preservingHdr && !hdrModelCompatible
          ? $t('enhance.panel.hdr.chooseHat', { model: 'HAT' })
          : '',
      audioReady,
    },
    $t,
  );
  $: startBlockReason = startReasons.startBlockReason(
    {
      headBlockReason,
      queueSelection,
      hasNothingToRun,
      settings,
      hasReadableTaskMedia,
      selectedMedia,
      nothingToRunReason,
      unreadableTaskMedia,
      unreadyMedia,
      scopeHint,
      sizeProblemQueue,
      removeProblemQueue,
      tailBlockReason,
    },
    $t,
  );
  $: allBlockReason = startReasons.allBlockReason(
    {
      headBlockReason,
      queueableMedia,
      queueHasNothingToRun,
      hasReadableTaskMedia,
      nothingToRunReason,
      unreadableTaskMedia,
      allUnready,
      sizeProblemAll,
      removeProblemAll,
      tailBlockReason,
    },
    $t,
  );
  // Show why the all-button is disabled in the status bar whenever nothing runs and the reason
  // is not already shown in the status detail or panel foot (e.g. another photo in the batch
  // exceeds the output format limit while a smaller photo is selected).
  $: allBlockedCandidate = startReasons.allBlockedCandidate({
    scopeChoice,
    canStartAll,
    canPrepareAll,
    booting,
    activeDownload,
    preparing,
    downloadStatus,
    downloadFailureLine,
    allTitle,
    allBlockReason,
  });
  $: allBlockedNote = startReasons.allBlockedNote({
    allBlockedCandidate,
    idleSummary,
    effectiveStatusDetail,
    hasNothingToRun,
    nothingToRunReason,
  });
  // W-26 L207: whenever every Start button is disabled and idle, draw its reason in the foot.
  $: anyStartEnabled = scopeChoice
    ? canStartOne ||
      canPrepareOne ||
      canStartAll ||
      canPrepareAll ||
      (offerEditRest && canStartRest)
    : canStart || canPrepare || startAfterOffer;
  $: idleForStartNote =
    !booting &&
    !(
      snapshot.runtime.worker === 'unavailable' &&
      (snapshot.runtime.status_title === 'Interface preview' ||
        snapshot.runtime.status_title === $t('statusBar.status.interfacePreview'))
    ) &&
    !startingJob &&
    !startingEngine &&
    !snapshot.runtime.active_job_id &&
    !optimisticRun &&
    !queueStuck &&
    !preparing &&
    !movingModels &&
    !cancelling &&
    !($planState.status === 'loading' && $planState.first);
  $: disabledStartReason =
    !anyStartEnabled && idleForStartNote && !$targetSizeDraftProblem
      ? scopeChoice
        ? oneTitle || startBlockReason || allTitle || allBlockReason
        : singleHint || startBlockReason
      : '';

  let themeForRefresh: (
    settings: Pick<
      UiSettings,
      | 'appearance'
      | 'colour_blind_palette'
      | 'contrast'
      | 'viewer_background'
      | 'accent'
      | 'accent_custom'
      | 'interface_font'
      | 'interface_scale'
    >,
  ) => void = () => {};

  onMount(() => {
    const stopScrollbarWidth = trackScrollbarWidth();
    const theme = createThemeController(undefined, (value) => {
      if (api.isTauri()) {
        void import('@tauri-apps/api/window')
          .then(({ getCurrentWindow }) => getCurrentWindow().setTheme(value))
          .catch((error) => console.error('Could not set window theme', error));
      }
    });
    const accent = createAccentController();
    themeForRefresh = (nextSettings) => {
      theme.apply(nextSettings);
      accent.apply(nextSettings);
    };
    const unlisteners: (() => void)[] = [];
    let disposed = false;
    unlisteners.push(
      activeLocale.subscribe((locale) => {
        if (api.isTauri()) {
          void api.setNativeStrings?.(buildNativeStrings(locale)).catch(() => {});
        }
      }),
    );
    const syncWindowSize = (): void => {
      windowWidth = window.innerWidth;
      windowHeight = window.innerHeight;
      const next = layoutFor(windowWidth, settings.interface_scale);
      document.documentElement.dataset.layout = next.mode;
      document.documentElement.dataset.mediaTabs = next.mediaTabs;
    };
    syncWindowSize();
    window.addEventListener('resize', syncWindowSize);
    const resizeObserver =
      typeof ResizeObserver !== 'undefined' ? new ResizeObserver(syncWindowSize) : null;
    resizeObserver?.observe(document.documentElement);
    window.addEventListener('keydown', appShortcutKeyDown);
    async function subscribe(register: () => Promise<() => void>): Promise<void> {
      if (disposed) return;
      const unlisten = await register();
      if (disposed) unlisten();
      else unlisteners.push(unlisten);
    }
    void (async () => {
      try {
        snapshot = withoutProbeJob(await api.bootstrap());
        const resumedCount =
          snapshot.runtime.resumed_queued_jobs ||
          (snapshot.jobs.some((job) => job.status === 'interrupted')
            ? snapshot.jobs.filter((job) => ['queued', 'starting', 'running'].includes(job.status))
                .length
            : 0);
        if (resumedCount > 0) {
          resumedQueueNote = $t('app.queue.continuing', {
            jobs: jobCountText(resumedCount, $t),
          });
        }
        normalizeLoadedSettings();
        if (snapshot.settings.task && snapshot.settings.task !== 'video') {
          lastImageTask = snapshot.settings.task;
        }
        ensureEditSpeed();
        setupAppearance = snapshot.settings.appearance ?? 'dark';
        setupColourBlind = snapshot.settings.colour_blind_palette ?? false;
        setupContrast = snapshot.settings.contrast ?? 'system';
        setupMenuBar = snapshot.settings.show_in_menu_bar ?? true;
        setupSound = snapshot.settings.completion_sound ?? false;
        setupCheckAtLaunch = snapshot.settings.check_updates_at_launch ?? true;
        setupAnonymousCount = snapshot.settings.anonymous_update_count ?? true;
        setupCrashReports = snapshot.settings.crash_reports ?? true;
        if (snapshot.settings.crash_reports) {
          await refreshCrashReports();
          crashNotice.set(noticeCrashes($crashReports).length > 0);
        }
        theme.apply(snapshot.settings);
        accent.apply(snapshot.settings);
        if (getLocale() !== 'pseudo') {
          setLocalePreference(snapshot.settings.language ?? 'system');
        }
        document.documentElement.classList.remove('theme-loading');
        await tick();
        if (disposed) return;
        ensureTaskMatchesSelection();
        chooseInitialModel();
        if (
          settings.task === 'video' &&
          settings.video_hdr_mode === 'preserve' &&
          settings.selected_video_model_id === 'frame_by_frame' &&
          !supportsHdrPreservation(settings)
        ) {
          updateSettings({ video_hdr_mode: 'tone_map' });
        }
        if (snapshot.runtime.active_job_id) {
          runThresholdsArmed = true;
          showJobProgress = true;
          showProgressNumbers = true;
          const bootSavingIds = (snapshot.runtime.saving ?? []).map((entry) => entry.job_id);
          if (bootSavingIds.length) {
            savingShownIds = new Set(bootSavingIds);
          } else if (isSaving(snapshot.runtime.progress)) {
            bootSavingFallbackJobId = snapshot.runtime.active_job_id;
            savingShownIds = new Set([snapshot.runtime.active_job_id]);
          }
        }
        booting = false;
        void settlePatchPreferences();
        await subscribe(() => api.listenForWorker(handleWorkerMessage));
        if (disposed) return;
        const checkUpdatesAtLaunch =
          (snapshot.settings.privacy_choice_made ?? true) &&
          (snapshot.settings.check_updates_at_launch ?? true);
        await Promise.all([
          subscribe(() => api.listenForStateChange(scheduleRefresh)),
          subscribe(() => api.listenForNativeMenu((action) => void handleNativeMenuAction(action))),
          subscribe(() => api.listenForLaunchIntent(() => void consumeLaunchIntents())),
          subscribe(() => api.listenForModelMove((progress) => (modelMoveProgress = progress))),
          subscribe(() => api.listenForEngineStatus(handleEngineStatus)),
          // A second start of another copy (a portable and an installed one) only brings this
          // window forward; it says which copy this window is.
          subscribe(() =>
            api.listenForSecondCopy((copy) =>
              showModal(
                $t('app.secondCopy.title'),
                $t('app.secondCopy.body', { other: copy.other_path, own: copy.own_path }),
              ),
            ),
          ),
          subscribe(() =>
            startUpdateWatcher(checkUpdatesAtLaunch, () => {
              if (
                !disposed &&
                snapshot.engines?.supported &&
                !snapshot.engines.managed_by_store &&
                !snapshot.engines.catalog.length
              ) {
                void refresh();
              }
            }),
          ),
          subscribe(() =>
            api.listenForFileDrops({
              hover: (active, position, paths) => {
                if (whatsNewOpen) {
                  filesDragging = false;
                  dropPathsCount = 0;
                  droppingOverComposer = false;
                  return;
                }
                filesDragging = active;
                if (!active) {
                  dropPathsCount = 0;
                  droppingOverComposer = false;
                } else {
                  if (paths !== undefined) dropPathsCount = paths.length || 1;
                  else if (dropPathsCount === 0) dropPathsCount = 1;
                  droppingOverComposer = pointOverComposer(position);
                }
              },
              drop: (paths, position) => {
                if (whatsNewOpen) return;
                void addDroppedMedia(paths, position);
              },
            }),
          ),
        ]);
        if (!disposed) await consumeLaunchIntents();
      } catch (error) {
        document.documentElement.classList.remove('theme-loading');
        if (!disposed) showDetailsDialog($t('app.error.startApp'), error);
      } finally {
        booting = false;
      }
    })();

    return () => {
      disposed = true;
      unmounted = true;
      stopScrollbarWidth();
      theme.dispose();
      accent.dispose();
      if (stateRefresh) clearTimeout(stateRefresh);
      if (runtimePulseTimer) clearTimeout(runtimePulseTimer);
      if (skippedStepTimer) clearTimeout(skippedStepTimer);
      launchIntents.dispose();
      if (savedCopyTimer) clearTimeout(savedCopyTimer);
      if (panelNoteTimer) clearTimeout(panelNoteTimer);
      if (trashNoteTimer) clearTimeout(trashNoteTimer);
      if (diagnosticsCopiedTimer) clearTimeout(diagnosticsCopiedTimer);
      clearRunThresholdTimers();
      for (const timer of savingTimers.values()) clearTimeout(timer);
      savingTimers.clear();
      previewSquare.clearRequestTimers();
      if (etaTimer) clearInterval(etaTimer);
      // A pending run-time request must not reach the host once the window is gone.
      mediaSettingsWrites.dispose();
      startEstimate.dispose();
      editEstimate.dispose();
      window.removeEventListener('resize', syncWindowSize);
      resizeObserver?.disconnect();
      window.removeEventListener('keydown', appShortcutKeyDown);
      for (const unlisten of unlisteners) unlisten();
    };
  });

  // Changes within 80 ms share one refresh. The timer is not moved by later changes: a fast
  // batch reports one every few milliseconds, and a refresh that waited for quiet would not
  // show a finished photo until the whole batch ended.
  function scheduleRefresh(): void {
    if (stateRefresh) return;
    stateRefresh = setTimeout(() => {
      stateRefresh = undefined;
      void refresh();
    }, 80);
  }

  // Refreshes can overlap; an answer to an older request than the one already shown is
  // dropped, so it cannot undo a change (an update switch, for one) that a newer answer
  // showed. Refreshes are not queued behind each other: an auto-start inside a refresh
  // waits for a refresh of its own.
  let refreshesStarted = 0;
  let refreshShown = 0;
  /** Counts the window's own settings writes. A refresh that a write overtook brings the
   *  host's settings from before it, so it keeps the window's settings; the next refresh
   *  brings the saved ones. */
  let settingsWrites = 0;

  async function refresh(): Promise<void> {
    if (!api.isTauri()) return;
    const order = ++refreshesStarted;
    const writesBefore = settingsWrites;
    const mediaRefresh = mediaSettingsWrites.beginRefresh();
    try {
      // The parts of `latest` are shared with the next answer (`api.refreshSnapshot`): replace
      // them, never change them in place.
      const latest = withoutProbeJob(await api.refreshSnapshot());
      if (order < refreshShown) return;
      refreshShown = order;
      if (settingsWrites !== writesBefore) latest.settings = snapshot.settings;
      latest.media = mediaSettingsWrites.applyRefresh(latest.media, mediaRefresh);
      // An answer from before a click must not take its highlight back.
      if (selecting && order <= selecting.before)
        latest.media = withSelected(latest.media, selecting.id);
      if (snapshot.media.length > 0 && latest.media.length > 0) {
        const pendingById = new Map<string, MediaItem>();
        for (const item of snapshot.media) {
          if (item.probe_status === 'pending') pendingById.set(item.id, item);
        }
        if (pendingById.size > 0) {
          let carried = false;
          const media = latest.media.map((item) => {
            const previous = item.probe_status === 'pending' ? pendingById.get(item.id) : undefined;
            if (
              !previous ||
              (item.probe_stage === previous.probe_stage &&
                item.probe_started_at === previous.probe_started_at)
            ) {
              return item;
            }
            carried = true;
            return {
              ...item,
              probe_stage: previous.probe_stage,
              probe_started_at: previous.probe_started_at,
            };
          });
          if (carried) latest.media = media;
        }
      }
      const sameJob =
        latest.runtime.active_job_id &&
        latest.runtime.active_job_id === snapshot.runtime.active_job_id;
      // Preserve a progressive worker preview only while the same active job
      // is being refreshed. Carrying it across media changes would compare a
      // newly selected source with an unrelated previous result.
      const carryPreview = sameJob && !latest.runtime.result_preview_data_url;
      // The window counts a photo's finished tiles from its progress; the host's snapshot
      // has no such count to replace it with.
      if (sameJob) {
        const runtime = { ...latest.runtime };
        if (carryPreview)
          runtime.result_preview_data_url = snapshot.runtime.result_preview_data_url;
        runtime.tiles_completed ??= snapshot.runtime.tiles_completed;
        runtime.tiles_total ??= snapshot.runtime.tiles_total;
        runtime.main_model ??= snapshot.runtime.main_model;
        runtime.job_steps ??= snapshot.runtime.job_steps;
        if (!sameFields(runtime, latest.runtime)) latest.runtime = runtime;
      }
      // An answer with nothing new leaves the window's state, and everything that follows
      // from it, as it is.
      if (!sameFields(latest, snapshot)) snapshot = latest;
      if (!latest.settings.crash_reports) {
        crashNotice.set(false);
      }
      if (modalKind === 'performance') {
        void refreshCrashReports();
      }
      themeForRefresh(
        latest.settings.privacy_choice_made === false
          ? {
              ...latest.settings,
              appearance: setupAppearance,
              colour_blind_palette: setupColourBlind,
              contrast: setupContrast,
            }
          : latest.settings,
      );
      if (getLocale() !== 'pseudo') {
        setLocalePreference(latest.settings.language ?? 'system');
      }
      chooseInitialModel();
      await maybeAutoStart();
    } catch (error) {
      console.error('Could not refresh LocalSR state', error);
    }
  }

  let batchRunIds = new Set<string>();
  let batchRunFailures: Array<{ id: string; reason: string }> = [];

  function recordBatchProgress(message: WorkerEnvelope, before: AppSnapshot): void {
    const messageJob = String(message.data.job_id ?? '');
    const batchIds = before.runtime.active_batch_job_ids ?? [];
    if (batchIds.length > 1) {
      for (const id of batchIds) batchRunIds.add(id);
    } else if (message.type === 'job_started' && messageJob && !batchRunIds.has(messageJob)) {
      if (
        !before.jobs.some(
          (job) => job.id !== messageJob && ['queued', 'starting', 'running'].includes(job.status),
        )
      ) {
        batchRunIds = new Set();
        batchRunFailures = [];
      }
      batchRunIds.add(messageJob);
    }
    if (message.type === 'job_failed' && messageJob) {
      batchRunIds.add(messageJob);
      batchRunFailures.push({
        id: messageJob,
        reason: plainFailureReason(String(message.data.error_message ?? '')),
      });
    }
  }

  function finalizeBatchStatus(message: WorkerEnvelope): void {
    const messageJob = String(message.data.job_id ?? '');
    const runEnded =
      !snapshot.runtime.active_job_id &&
      !(snapshot.runtime.active_batch_job_ids?.length ?? 0) &&
      !snapshot.jobs.some(
        (job) => job.id !== messageJob && ['queued', 'starting', 'running'].includes(job.status),
      );
    if (!runEnded) return;
    if (
      (message.type === 'job_completed' ||
        message.type === 'video_job_completed' ||
        message.type === 'job_failed') &&
      batchRunIds.size > 1 &&
      batchRunFailures.length > 0
    ) {
      const total = batchRunIds.size;
      const failedCount = new Set(batchRunFailures.map((entry) => entry.id)).size;
      const firstReason =
        batchRunFailures.find((entry) => entry.reason)?.reason ||
        $t('statusBar.status.batchSomeNotSaved');
      snapshot = {
        ...snapshot,
        runtime: {
          ...snapshot.runtime,
          status_title: $t('statusBar.status.batchFailedTitle', { failed: failedCount, total }),
          status_detail: firstReason,
        },
      };
    }
    batchRunIds = new Set();
    batchRunFailures = [];
  }

  function handleWorkerMessage(message: WorkerEnvelope): void {
    if (
      cancelling &&
      [
        'progress',
        'video_tile_progress',
        'video_stage_progress',
        'video_frame_started',
        'video_frame_completed',
        'benchmark_progress',
        'tile_update',
        'live_preview_frame',
      ].includes(message.type)
    )
      return;
    if (message.type === 'benchmark_started') {
      dismissedBenchmarkKey = '';
      benchmarkRenders = [];
      benchmarkTile = undefined;
    }
    if (message.type === 'benchmark_tile') {
      if (String(message.data.job_id ?? '') === snapshot.runtime.active_job_id)
        benchmarkTile = message;
      return;
    }
    if (['benchmark_completed', 'benchmark_cancelled', 'benchmark_failed'].includes(message.type))
      benchmarkRenders = [];
    if (message.type === 'benchmark_preview') {
      if (String(message.data.job_id ?? '') !== snapshot.runtime.active_job_id) return;
      const render = message.data.render as BenchmarkRender | undefined;
      if (
        render?.input_data_url?.startsWith('data:image/jpeg;base64,') &&
        render?.output_data_url?.startsWith('data:image/jpeg;base64,')
      ) {
        benchmarkRenders = [
          ...benchmarkRenders.filter(
            (item) => item.device !== render.device || item.scene_id !== render.scene_id,
          ),
          render,
        ];
      }
      return;
    }
    // Tile pixels go to the live canvas; completed counts also keep the stop question current.
    // A fast model finishes many tiles a second: the count goes out with the next pulse.
    if (message.type === 'tile_update') {
      if (
        message.data.job_id === snapshot.runtime.active_job_id &&
        message.data.phase === 'completed' &&
        typeof message.data.completed_tiles === 'number'
      ) {
        queueRuntimePulse(message);
      }
      if (activeJobMediaId && selectedMedia?.id !== activeJobMediaId) return;
      if (selectedMedia?.kind === 'video' && videoChoice.pinned) return;
      queueProgressiveTile(message);
      return;
    }
    if (message.type === 'live_preview_frame') {
      const jobId = String(message.data.job_id ?? '');
      if (selectedMedia?.kind === 'video' && videoChoice.pinned) return;
      if (message.data.preview_kind === 'source_video') {
        if (
          jobId === snapshot.runtime.active_job_id &&
          (!activeJobMediaId || selectedMedia?.id === activeJobMediaId)
        ) {
          previewPane?.queueVideoSource(message, jobId);
        }
        return;
      }
      const sequence = Number(message.data.sequence ?? 0);
      if (
        jobId !== snapshot.runtime.active_job_id ||
        (activeJobMediaId && selectedMedia?.id !== activeJobMediaId) ||
        sequence <= lastLivePreviewSequence
      )
        return;
      lastLivePreviewSequence = sequence;
      if (['tile', 'video'].includes(String(message.data.preview_kind ?? ''))) {
        queueProgressiveTile({
          type: 'tile_update',
          data: { ...message.data, phase: 'completed' },
        });
      } else {
        snapshot = applyWorkerEnvelope(snapshot, message);
      }
      return;
    }
    if (message.type === 'video_memory') {
      snapshot = applyWorkerEnvelope(snapshot, message);
      return;
    }
    if (message.type === 'live_preview_warning') {
      livePreviewWarning = backendDetail(
        String(message.data.message ?? $t('app.preview.sampledFailed')),
        $t,
      );
      return;
    }

    if (
      message.type === 'progress' ||
      message.type === 'video_tile_progress' ||
      message.type === 'video_stage_progress' ||
      message.type === 'video_frame_started' ||
      message.type === 'video_frame_completed' ||
      message.type === 'benchmark_progress'
    ) {
      // Only the newest pulse is kept: one from a batch photo saving off screen
      // must not push out the shown photo's.
      const jobId = String(message.data.job_id ?? '');
      if (
        jobId !== snapshot.runtime.active_job_id &&
        (snapshot.runtime.active_batch_job_ids ?? []).includes(jobId)
      )
        return;
      queueRuntimePulse(message);
      return;
    }

    // Any other message (a download's progress comes every second) shows the pulse that
    // waits first, so that it is neither lost nor applied after this message.
    flushRuntimePulse();

    // A batch photo that ends off screen (it was saving) must not reset the one shown.
    const messageJob = String(message.data.job_id ?? '');
    const offScreen =
      messageJob !== snapshot.runtime.active_job_id &&
      (snapshot.runtime.active_batch_job_ids ?? []).includes(messageJob);
    recordBatchProgress(message, snapshot);
    if (
      (message.type === 'job_completed' || message.type === 'video_job_completed') &&
      message.data.partial
    )
      keptJobIds.add(messageJob);
    const prevActiveId = snapshot.runtime.active_job_id;
    // Invalidate the answer immediately, before the dialog's next DOM update.
    if (
      stopPrompt &&
      (messageJob || prevActiveId) === stopPrompt.jobId &&
      ['job_completed', 'video_job_completed', 'job_failed', 'job_cancelled'].includes(message.type)
    ) {
      closeEndedStopModal();
    }
    const prevActiveMediaId = activeJobMediaId;
    const hadActiveDownloads = Boolean(
      snapshot.runtime.downloads?.length || snapshot.runtime.download_model_id,
    );
    snapshot = applyWorkerEnvelope(snapshot, message);
    finalizeBatchStatus(message);
    // A pinned pair keeps its zoom, pan and divider while other runs start and finish.
    const pinned = Boolean(selectedMedia && pairChoices[selectedMedia.id]?.pinned);
    const jobMediaId =
      snapshot.jobs.find((job) => job.id === messageJob)?.media_id ??
      String(message.data.media_id ?? '');
    const resolvedJobMediaId =
      jobMediaId || (messageJob && messageJob === prevActiveId ? prevActiveMediaId : '');
    const isOpenPhoto = Boolean(
      !offScreen &&
      !pinned &&
      mainTab === 'preview' &&
      selectedMedia &&
      resolvedJobMediaId === selectedMedia.id,
    );
    if (message.type === 'job_started') {
      lastCompletedMediaId = '';
      lastFailureMediaId = '';
      modelDownloads.clearRememberedFailures();
      livePreviewWarning = '';
      resetProgressivePreview(messageJob);
    } else if (message.type === 'result_picture_ready' || message.type === 'preview_ready') {
      if (isOpenPhoto && snapshot.runtime.saving?.some((entry) => entry.job_id === messageJob)) {
        previewPane?.landInSplit();
      }
    } else if (
      !offScreen &&
      (message.type === 'job_completed' || message.type === 'video_job_completed')
    ) {
      if (!sectionJobIds.has(messageJob) && sectionRun?.jobId !== messageJob) {
        lastCompletedMediaId =
          snapshot.jobs.find((job) => job.id === messageJob)?.media_id ??
          (String(message.data.media_id ?? '') || selectedMedia?.id || '');
      }
      livePreviewWarning = '';
      resetProgressivePreview();
      if (isOpenPhoto) previewPane?.landInSplit();
    } else if (!offScreen && (message.type === 'job_cancelled' || message.type === 'job_failed')) {
      lastCompletedMediaId = '';
      livePreviewWarning = '';
      resetProgressivePreview();
      if (
        message.type === 'job_failed' &&
        !sectionJobIds.has(messageJob) &&
        sectionRun?.jobId !== messageJob
      ) {
        lastFailureJobId = messageJob;
        lastFailureMediaId =
          snapshot.jobs.find((job) => job.id === messageJob)?.media_id ??
          (String(message.data.media_id ?? '') || selectedMedia?.id || '');
      }
    }
    if (message.type === 'media_info') {
      const infoPath = String(message.data.media_path ?? '');
      if (infoPath) requestedThumbnails.delete(infoPath);
      if (
        infoPath === selectedMedia?.path &&
        (message.data.preview_url || message.data.jpeg_base64)
      ) {
        previewPane?.allowPreviewRetry();
      }
      scheduleRefresh();
    } else if (message.type === 'media_probe_failed') {
      const failedPath = String(message.data.media_path ?? '');
      if (failedPath) requestedThumbnails.delete(failedPath);
      noteFfmpegProbeFailure(message.data);
      scheduleRefresh();
    }
    if (message.type === 'job_completed' || message.type === 'video_job_completed') {
      scheduleRefresh();
    }
    modelDownloads.handleWorkerDownload(message, hadActiveDownloads);
    if (message.type === 'download-completed') scheduleRefresh();
  }

  function queueRuntimePulse(message: WorkerEnvelope): void {
    // Coalesce repeated pulses of the same kind, but keep distinct kinds in arrival
    // order so video_frame_started never drops the preceding tile/frame progress and ETA.
    const next = pendingRuntimePulses.filter((entry) => entry.type !== message.type);
    next.push(message);
    pendingRuntimePulses = next;
    if (runtimePulseTimer) return;
    runtimePulseTimer = setTimeout(flushRuntimePulse, 100);
  }

  function flushRuntimePulse(): void {
    if (runtimePulseTimer) clearTimeout(runtimePulseTimer);
    runtimePulseTimer = undefined;
    const batch = pendingRuntimePulses;
    pendingRuntimePulses = [];
    if (!batch.length) return;
    let next = snapshot;
    let changed = false;
    for (const pulse of batch) {
      const jobId = String(pulse.data.job_id ?? '');
      if (jobId && jobId !== next.runtime.active_job_id) continue;
      const applied =
        pulse.type === 'tile_update'
          ? withFinishedTiles(next, pulse)
          : applyWorkerEnvelope(next, pulse);
      changed ||= applied !== next;
      next = applied;
    }
    if (changed) snapshot = next;
  }

  function discardRuntimePulse(): void {
    if (runtimePulseTimer) clearTimeout(runtimePulseTimer);
    runtimePulseTimer = undefined;
    pendingRuntimePulses = [];
  }

  /** Keep a valid bundle chosen: the saved one, or the largest that fits this computer. */
  function ensureEditModel(): void {
    if (!snapshot.engine || snapshot.engine.features.includes(EDIT_PREVIEW_FEATURE)) return;
    if (snapshot.settings.edit_model_id === '__custom__' && snapshot.edit.custom_model) return;
    const device = editDevice(snapshot.capabilities, snapshot.settings);
    const availableEdits = available(snapshot.edit.models);
    const current = availableEdits.find(
      (model) => model.model_id === snapshot.settings.edit_model_id,
    );
    const anyFits = availableEdits.some((model) =>
      editModelFits(model, snapshot.capabilities, device),
    );
    const currentExpert = editExpert(
      snapshot.settings,
      current,
      device,
      snapshot.engine?.features ?? [],
    );
    // Keep the saved choice unless it cannot start here while another bundle can.
    if (
      current &&
      (editModelFits(current, snapshot.capabilities, device) ||
        editModelOverMinimum(current, snapshot.capabilities, device, currentExpert) ||
        !anyFits)
    ) {
      return;
    }
    const features = snapshot.engine?.features ?? [];
    const model = recommendAnyEditModel(snapshot.edit.models, snapshot.capabilities, device, (m) =>
      editRunsQuick(snapshot.settings, m, snapshot.edit.addons, features),
    );
    if (model && model.model_id !== current?.model_id)
      updateSettings({ edit_model_id: model.model_id, edit_steps: 0 });
  }

  /**
   * Decide the Quick default once and save it, so the row never flips on its own later
   * (a download, a removed file or a failed download changes what is installed, not the
   * choice). A bundle of the add-on's family without the add-on is a 0.6 install: Best.
   */
  function ensureEditSpeed(): void {
    if (snapshot.settings.edit_speed) return;
    // Right after loading, `settingsLocked` has not caught up yet: read the queue itself. With
    // a job running the host refuses to save, so the choice is made at a later start.
    const busy =
      Boolean(snapshot.runtime.active_job_id) ||
      snapshot.jobs.some((job) => job.status === 'queued' || job.status === 'starting');
    if (busy) return;
    const addon = available(snapshot.edit.addons ?? []).find(
      (item) => item.kind === 'speed_addon' && item.speed === 'lightning',
    );
    if (!addon) return;
    const bundleInstalled = available(snapshot.edit.models).some(
      (model) => model.family === addon.family && model.installed,
    );
    updateSettings({ edit_speed: bundleInstalled && !addon.installed ? 'full' : 'lightning' });
  }

  /** Migrate loaded Upscale 1×, no-chip video Restore, and Faces settings. */
  function normalizeLoadedSettings(): void {
    const patch = normalizedSettingsPatch(snapshot);
    if (patch) updateSettings(patch, { recordHistory: false });
    const device =
      (snapshot.settings.hardware_aware_presets ?? true)
        ? snapshot.capabilities.devices.find((d) => d.id === snapshot.settings.device_id)
        : undefined;
    for (const item of snapshot.media) {
      const cleaned = scrubbedOwnSettings(item, snapshot, device);
      if (cleaned) persistMediaSettings(item.id, cleaned);
    }
  }

  function chooseInitialModel(): void {
    const task = snapshot.settings.task;
    if (task === 'edit') {
      ensureEditModel();
      return;
    }
    if (!task) return;
    const hasEmptyFix = snapshot.settings.fix_stages.some((stage) => !stage.model_id);
    const needsPrimary = !isRestoreTask(snapshot.settings) && !snapshot.settings.selected_model_id;
    if (!needsPrimary && !hasEmptyFix) return;
    const shared = Boolean(currentOpenMedia()?.own_settings);
    resolveRecipe(
      { quality: snapshot.settings.quality || 'quick' },
      {
        keepVideoEngine: true,
        keepScale: shared || snapshot.settings.quality === 'custom',
        shared,
        recordHistory: false,
      },
    );
  }

  /** Synchronously reads the effective settings for the currently selected item. */
  function currentEffectiveSettings(): UiSettings {
    const open = snapshot.media.find((media) => media.selected) ?? snapshot.media[0];
    return effectiveSettings({ ...snapshot.settings, ...sessionChoice }, open);
  }

  /**
   * Resolve the plan for the active recipe from the catalog. Reads the
   * synchronously updated effective settings so callers can chain it after a
   * task or content change within the same tick.
   */
  function resolveRecipe(
    patch: Partial<
      Pick<UiSettings, 'quality' | 'content' | 'fixes' | 'fix_stages' | 'video_task' | 'task'>
    >,
    options: {
      keepVideoEngine?: boolean;
      keepScale?: boolean;
      preserveSize?: boolean;
      recordHistory?: boolean;
      coalesceHistory?: boolean;
      shared?: boolean;
    } = {},
  ): boolean {
    const current = {
      ...(options.shared ? { ...snapshot.settings, ...sessionChoice } : currentEffectiveSettings()),
      ...patch,
    };
    const task = current.task;
    if (!task || task === 'edit') return false;
    const quality = qualitySlot(current.quality);
    // The saved pins with this job's picks over the pressed quality's slots.
    const pins = pinsFor(current, options.shared ? NO_PICKS : sessionPicks);
    const byId = (id: string): CatalogModel | undefined =>
      available(snapshot.catalog.models).find((model) => model.model_id === id);
    const keepPrimary = current.quality === 'custom';
    const currentVideoTask = effectiveVideoTask(current);
    const isRestoring = isRestoreTask(current);
    const chosenVideo = available(snapshot.catalog.video_models).find(
      (model) => model.model_id === current.selected_video_model_id,
    );
    const temporal =
      task === 'video' &&
      !isRestoring &&
      current.selected_video_model_id !== 'frame_by_frame' &&
      Boolean(options.keepVideoEngine) &&
      !keepsSteps(chosenVideo);
    const appliedSuggestion = snapshot.runtime.autopilot?.applied;
    const selectedPhotoId = snapshot.media.find((media) => media.selected)?.id;
    // Quick and Best choose every fix model again; a job set up by hand keeps each one
    // that still fixes its problem.
    const chosen = new Set<Exclude<FixKind, 'faces'>>();
    const fix_stages = (temporal ? [] : current.fix_stages).map((selection, index, all) => {
      const own = byId(selection.model_id);
      if (keepPrimary && own && fitsFix(own, selection.fix)) return selection;
      // A Restore model picked by hand becomes the new last fix when it can do that job.
      const picked = byId(current.selected_model_id);
      if (
        isRestoring &&
        keepPrimary &&
        index === all.length - 1 &&
        !selection.model_id &&
        picked &&
        fitsFix(picked, selection.fix)
      )
        return { ...selection, model_id: picked.model_id };
      // What Use wrote for this photo (a suggestion's model) stays until the row changes or Undo.
      if (suggestionHolds(selection, appliedSuggestion, selectedPhotoId)) return selection;
      chosen.add(selection.fix);
      return {
        ...selection,
        model_id:
          chooseFixModel(snapshot, selection.fix, quality, pins, presetDevice, current.content)
            ?.model_id ?? '',
      };
    });
    const patchSettings: Partial<UiSettings> = {
      quality: current.quality || quality,
      content: current.content,
      ...(patch.task
        ? { task: patch.task, ...(patch.task === 'denoise' ? { target_size: null } : {}) }
        : {}),
      ...(temporal
        ? {}
        : {
            fix_stages,
            fixes: fix_stages.map((selection) => selection.fix),
          }),
    };
    if (isRestoring) {
      // Same size's model is its last fix, or your own file when nothing is ticked.
      const final = fix_stages.at(-1);
      const kept =
        keepPrimary &&
        (final
          ? final.model_id === current.selected_model_id
          : current.selected_model_id === '__custom__');
      if (!kept) {
        if (final) {
          const model = byId(final.model_id);
          patchSettings.selected_model_id = final.model_id;
          if (model) patchSettings.halo = model.recommended_halo;
          // A pick by hand that cannot fix the problem gives way to the preset's model.
          if (keepPrimary && chosen.has(final.fix)) patchSettings.quality = quality;
        } else {
          patchSettings.selected_model_id = '';
        }
      }
      if (task === 'video') patchSettings.selected_video_model_id = 'frame_by_frame';
      patchSettings.output_scale = 1;
    } else {
      const hasValidCustomPrimary =
        keepPrimary &&
        (current.selected_model_id === '__custom__' ||
          Boolean(byId(current.selected_model_id)) ||
          Boolean(photoModel(snapshot, current.selected_model_id)) ||
          (task === 'video' &&
            current.selected_video_model_id !== 'frame_by_frame' &&
            Boolean(chosenVideo)));
      const primary = hasValidCustomPrimary
        ? undefined
        : choosePresetModel(
            snapshot,
            task,
            quality,
            current.content,
            pins,
            currentVideoTask,
            presetDevice,
          );
      if (primary) {
        if (keepPrimary && !hasValidCustomPrimary) patchSettings.quality = quality;
        patchSettings.selected_model_id = primary.model_id;
        // Quick and Best are frame-by-frame recipes; a saved SeedVR2 or FlashVSR
        // choice survives only the initial resolution and task changes.
        if (!options.keepVideoEngine) patchSettings.selected_video_model_id = 'frame_by_frame';
        const keepingVideo =
          task === 'video' &&
          current.selected_video_model_id !== 'frame_by_frame' &&
          Boolean(options.keepVideoEngine) &&
          Boolean(chosenVideo);
        const minScale = 2;
        if (keepingVideo) {
          if (chosenVideo?.scales?.length && !chosenVideo.scales.includes(current.output_scale)) {
            patchSettings.output_scale = chosenVideo.scales[0];
          }
        } else if (
          !options.preserveSize &&
          (!options.keepScale ||
            current.output_scale < minScale ||
            current.output_scale > primary.native_scale)
        ) {
          patchSettings.output_scale = primary.native_scale;
        }
        patchSettings.halo = primary.recommended_halo;
        patchSettings.safe_memory = quality === 'best' ? current.safe_memory : false;
      }
    }
    const updateOptions = {
      recordHistory: options.recordHistory,
      coalesceHistory: options.coalesceHistory,
    };
    if (options.shared) {
      if (settingsLocked) return false;
      updateSettings(patchSettings, updateOptions);
    } else if (!applyEnhance(patchSettings, updateOptions)) return false;
    termsAccepted = {};
    return true;
  }

  let manualContentByMediaId = loadManualContent();
  // The reason is kept as a key and translated when shown, so a language switch re-translates it.
  let contentAutoByMediaId = new Map<
    string,
    { content: UiSettings['content']; reasonKey: MessageKey | '' }
  >();
  let lastAutoContentKey = '';
  let lastPixelContentKey = '';

  function applyAutoContent(
    mediaId: string,
    guessed: UiSettings['content'],
    reasonKey: MessageKey | '',
  ): void {
    if (selectedMedia?.id !== mediaId) return;
    if (contentIsManual(manualContentByMediaId, selectedMedia)) return;
    if (workLocked || !settings.task || settings.task === 'edit') return;
    if (guessed === 'astro' && settings.task === 'upscale' && selectedMedia.own_settings) return;
    const nextMap = new Map(contentAutoByMediaId);
    nextMap.set(mediaId, { content: guessed, reasonKey });
    contentAutoByMediaId = nextMap;
    if (settings.content !== guessed) {
      sessionPicks = clearedOn(sessionPicks, { type: 'content' });
      if (guessed === 'astro' && settings.task === 'upscale') {
        resolveRecipe(
          { content: guessed, quality: activeQuality, task: 'denoise' },
          { keepScale: true, keepVideoEngine: true, recordHistory: false },
        );
      } else {
        resolveRecipe(
          { content: guessed, quality: activeQuality },
          { keepScale: true, keepVideoEngine: true, recordHistory: false },
        );
      }
    }
  }

  $: contentAutoEntry = selectedMedia ? contentAutoByMediaId.get(selectedMedia.id) : undefined;
  $: contentAuto = Boolean(
    (settings.auto_detect_content ?? true) &&
    selectedMedia &&
    !contentIsManual(manualContentByMediaId, selectedMedia) &&
    contentAutoEntry &&
    contentAutoEntry.content === settings.content,
  );
  $: contentAutoReason =
    contentAuto && contentAutoEntry?.reasonKey ? $t(contentAutoEntry.reasonKey) : '';

  // Automatically guess Content whenever a new media item opens, its metadata
  // arrives, or Autopilot reports a detected domain (never overriding manual picks).
  $: if (
    !booting &&
    (settings.auto_detect_content ?? true) &&
    selectedMedia &&
    !workLocked &&
    settings.task &&
    settings.task !== 'edit' &&
    !contentIsManual(manualContentByMediaId, selectedMedia)
  ) {
    const apContent = contentFromAutopilot(snapshot.runtime.autopilot, selectedMedia.id);
    const key = [
      selectedMedia.id,
      selectedMedia.probe_status,
      selectedMedia.width,
      selectedMedia.height,
      selectedMedia.fps,
      selectedMedia.field_order ?? '',
      selectedMedia.source_format ?? '',
      hasAvailableAstroModel(snapshot.catalog.models) ? 'astro' : '',
      apContent ?? '',
    ].join('|');
    if (key !== lastAutoContentKey) {
      lastAutoContentKey = key;
      if (apContent) {
        applyAutoContent(selectedMedia.id, apContent, 'app.content.detectedBySuggest');
      } else {
        const meta = guessContentFromMetadata(selectedMedia, { models: snapshot.catalog.models });
        applyAutoContent(selectedMedia.id, meta.content, meta.reasonKey);
        if (meta.confidence === 'default' && selectedMedia.preview_data_url) {
          const pxKey = `${selectedMedia.id}|${selectedMedia.preview_data_url.slice(0, 96)}`;
          if (pxKey !== lastPixelContentKey) {
            lastPixelContentKey = pxKey;
            const targetId = selectedMedia.id;
            const targetKind = selectedMedia.kind;
            void guessContentFromPreviewUrl(selectedMedia.preview_data_url, targetKind).then(
              (pixelGuess) => {
                if (!pixelGuess || selectedMedia?.id !== targetId) return;
                if (contentIsManual(manualContentByMediaId, selectedMedia)) return;
                applyAutoContent(targetId, pixelGuess.content, pixelGuess.reasonKey);
              },
            );
          }
        }
      }
    }
  }

  const autoDiagnosedMediaIds = new Set<string>();
  $: if (
    !booting &&
    selectedMedia &&
    selectedMedia.probe_status === 'ready' &&
    !workLocked &&
    settings.suggestions &&
    settings.auto_recipe_on_open &&
    settings.task &&
    settings.task !== 'edit' &&
    snapshot.engine?.features.includes('diagnosis') &&
    !autoDiagnosedMediaIds.has(selectedMedia.id) &&
    snapshot.runtime.autopilot?.media_id !== selectedMedia.id
  ) {
    autoDiagnosedMediaIds.add(selectedMedia.id);
    void api
      .requestDiagnosis(selectedMedia.id)
      .catch((error) => console.debug('Auto recipe on open skipped', error));
  }

  const knownCompletedJobIds = new Set<string>();
  let completedJobsPrimed = false;
  $: if (!booting) {
    const completed = snapshot.jobs.filter(
      (job) => job.status === 'completed' && Boolean(job.output_path),
    );
    if (!completedJobsPrimed) {
      for (const job of completed) knownCompletedJobIds.add(job.id);
      completedJobsPrimed = true;
    } else {
      for (const job of completed) {
        if (!knownCompletedJobIds.has(job.id)) {
          knownCompletedJobIds.add(job.id);
          if (settings.open_output_on_finish && api.isTauri()) {
            void api
              .revealResult(job.output_path)
              .catch((error) => console.debug('Could not reveal finished output', error));
          }
        }
      }
    }
  }

  /** "Next to each original" and "Ask when I start" have no fixed folder: open the one that
   * holds the newest result, or say there is none yet. Folder mode opens the fixed folder. */
  async function openOutputFolder(): Promise<void> {
    const location = settings.output_location ?? 'folder';
    if (location === 'folder') {
      await api.openOutputDirectory();
      return;
    }
    const newest = snapshot.jobs
      .filter((job) => job.status === 'completed' && Boolean(job.output_path))
      .reduce<JobRecord | undefined>(
        (best, job) => (!best || job.created_at >= best.created_at ? job : best),
        undefined,
      );
    if (!newest) {
      showModal($t('native.menu.openOutput'), $t('app.openOutput.noResultYet'));
      return;
    }
    try {
      await api.revealResult(newest.output_path);
    } catch {
      showModal($t('native.menu.openOutput'), $t('app.openOutput.noResultYet'));
    }
  }

  function setContent(content: UiSettings['content'], preserveSize = false): void {
    if (
      settings.content !== content &&
      content === 'astro' &&
      !preserveSize &&
      settings.task === 'upscale' &&
      rejectIncompatibleOwnSettings({ content, task: 'denoise' })
    ) {
      return;
    }
    if (selectedMedia) {
      const nextManual = new Map(manualContentByMediaId);
      nextManual.set(selectedMedia.id, content);
      // A pick for the shared settings holds for every file that uses them.
      if (!selectedMedia.own_settings && settings.task !== 'edit') {
        nextManual.delete(SHARED_MANUAL_CONTENT_KEY);
        nextManual.set(SHARED_MANUAL_CONTENT_KEY, content);
      }
      manualContentByMediaId = nextManual;
      saveManualContent(nextManual);
    }
    if (settings.content === content) return;
    // The upscaler pick was for the other content's slot.
    sessionPicks = clearedOn(sessionPicks, { type: 'content' });
    if (content === 'astro' && !preserveSize && settings.task === 'upscale') {
      resolveRecipe(
        { content, quality: activeQuality, task: 'denoise' },
        { keepScale: true, preserveSize },
      );
      return;
    }
    resolveRecipe({ content, quality: activeQuality }, { keepScale: true, preserveSize });
  }

  function toggleFix(fix: FixKind): void {
    if (fix === 'faces') return;
    // Unticking a fix ends its pick.
    if (settings.fix_stages.some((stage) => stage.fix === fix)) {
      sessionPicks = clearedOn(sessionPicks, { type: 'unticked', fix });
    }
    // Noise, JPEG and blur each run as their own fix before the main model.
    resolveRecipe(
      { fix_stages: toggleFixStage(settings.fix_stages, fix), quality: activeQuality },
      { keepScale: true },
    );
  }

  async function moveFix(fix: Exclude<FixKind, 'faces'>, offset: -1 | 1): Promise<void> {
    const fix_stages = moveFixStage(settings.fix_stages, fix, offset);
    if (fix_stages === settings.fix_stages) return;
    // Moving changes the order and nothing else: every model, the scale and the overlap
    // stay. In Restore the last fix is the model, so a new last fix brings its model
    // and the overlap that model needs.
    const final = fix_stages[fix_stages.length - 1];
    const model = available(snapshot.catalog.models).find(
      (entry) => entry.model_id === final.model_id,
    );
    applyEnhance({
      fix_stages,
      fixes: fix_stages.map((selection) => selection.fix),
      ...(restoring && final.fix !== settings.fix_stages.at(-1)?.fix
        ? { selected_model_id: final.model_id, ...(model ? { halo: model.recommended_halo } : {}) }
        : {}),
    });
    // Keep the keyboard on the fix that moved: the same way if it can go on, else back.
    await tick();
    const ways = offset < 0 ? (['earlier', 'later'] as const) : (['later', 'earlier'] as const);
    for (const way of ways) {
      const label = $t(
        way === 'earlier' ? 'plan.sheet.moveFixEarlierAria' : 'plan.sheet.moveFixLaterAria',
        { fix: fixShortName(fix, $t) },
      );
      const button = document.querySelector<HTMLButtonElement>(
        `button[aria-label="${label.replace(/"/g, '\\"')}"]`,
      );
      if (button) {
        button.focus();
        return;
      }
    }
  }

  function useModelForJob(model: CatalogModel | undefined): void {
    if (!model) return;
    // With Quick or Best pressed the library's `Use for this job` is a pick: the preset stays
    // pressed and later fixes still take its models. Otherwise the model replaces the setup.
    if (!restoring && (activeQuality === 'quick' || activeQuality === 'best')) pickUpscaler(model);
    else selectPrimaryModel(model.model_id);
    libraryOpen = false;
  }

  /**
   * The upscaler for this job, chosen in its list or in the library. While Quick or Best is
   * pressed it is a pick (window state, nothing saved) and Size stays when the model reaches
   * it; choosing the model the preset would use ends the pick.
   */
  function pickUpscaler(model: CatalogModel): void {
    const quality = activeQuality;
    if (!settings.task || settings.task === 'edit' || restoring) return;
    if (quality !== 'quick' && quality !== 'best') {
      selectPrimaryModel(model.model_id);
      return;
    }
    const preset = choosePresetModel(
      snapshot,
      settings.task,
      quality,
      settings.content,
      settings.preset_pins,
      videoTask,
      presetDevice,
    );
    sessionPicks =
      preset?.model_id === model.model_id
        ? withoutPick(sessionPicks, 'upscaler')
        : withPick(sessionPicks, 'upscaler', model.model_id);
    resolveRecipe({ quality }, { keepScale: true });
  }

  /**
   * A fix model for this job, chosen in its row's list. A pick while Quick or Best is
   * pressed; with neither pressed the model is swapped in as it is (nothing is saved).
   */
  function pickFixModel(model: CatalogModel, fix: Exclude<FixKind, 'faces'>): void {
    const quality = activeQuality;
    if (quality !== 'quick' && quality !== 'best') {
      const fix_stages = settings.fix_stages.map((selection) =>
        selection.fix === fix ? { ...selection, model_id: model.model_id } : selection,
      );
      applyEnhance({
        fix_stages,
        ...(restoring && fix_stages.at(-1)?.fix === fix
          ? { selected_model_id: model.model_id, output_scale: 1, halo: model.recommended_halo }
          : {}),
      });
      return;
    }
    const preset = chooseFixModel(
      snapshot,
      fix,
      quality,
      settings.preset_pins,
      presetDevice,
      settings.content,
    );
    sessionPicks =
      preset?.model_id === model.model_id
        ? withoutPick(sessionPicks, fix)
        : withPick(sessionPicks, fix, model.model_id);
    resolveRecipe({ quality }, { keepScale: true });
  }

  /** Forgets every pick and resolves the plan again with the pressed preset's models. */
  function resetPicks(): void {
    sessionPicks = clearedOn(sessionPicks, { type: 'reset' });
    if (activeQuality === 'quick' || activeQuality === 'best') {
      resolveRecipe({ quality: activeQuality }, { keepScale: true });
    }
  }

  function pinPreset(model: CatalogModel, quality: 'quick' | 'best'): void {
    if (!settings.task) return;
    const preset_pins = {
      ...settings.preset_pins,
      [presetSlot(settings.task, settings.content, quality)]: model.model_id,
    };
    applyEnhance({ preset_pins });
    resolveRecipe({ quality }, { recordHistory: false });
    libraryOpen = false;
  }

  function openLibrary(
    slot: 'primary' | 'fix' | 'face' | 'browse' | 'edit' | 'try',
    fix = settings.fix_stages.at(-1)?.fix,
    select?: string,
  ): void {
    // From Expand with a model that cannot expand, the library opens on the one that can
    // (GUI R2 C2-10).
    if (slot === 'edit' && !select && expandModelBlocked && expandModelChoice)
      select = expandModelChoice.model_id;
    // Restore's model is the fix itself, so with a chip on it is chosen like one.
    libraryContext =
      slot === 'fix' || ((slot === 'primary' || slot === 'try') && restoring && fix)
        ? { slot, fix, select }
        : { slot, select };
    // Try others… keeps the settings the plan card shows now, whatever the
    // library changes before the runs are queued.
    trialBase =
      slot === 'try' &&
      selectedImage &&
      (settings.task === 'upscale' || settings.task === 'denoise')
        ? makeStartInput([selectedImage.id], settings.task, false)
        : undefined;
    trialMedia =
      trialBase && selectedImage ? { id: selectedImage.id, name: selectedImage.name } : undefined;
    libraryOpen = true;
    ensureModelLibrary();
  }

  let trialBase: StartBatchInput | undefined;
  let trialMedia: { id: string; name: string } | undefined;

  function closeLibrary(): void {
    const returnToTry = libraryContext.slot === 'try';
    libraryOpen = false;
    actionError = null;
    // Focus goes back to where the sheet was opened, as for Change….
    if (returnToTry)
      void tick().then(() =>
        document.querySelector<HTMLButtonElement>('.try-others button')?.focus(),
      );
  }

  /** One ordinary job per model for the image, admitted together by the host. */
  async function runTrials(modelIds: string[]): Promise<void> {
    if (!trialBase || !trialMedia || startingJob || hasLiveStartInFlight() || trialsInFlight)
      return;
    trialsInFlight = true;
    try {
      const media = trialMedia;
      const base: StartBatchInput = { ...trialBase };
      const chosen = await pickStartFolder();
      if (chosen === null) return;
      if (chosen) {
        base.output_directory = chosen;
        base.ask_output_directory = chosen;
      }
      if (!trialBase || !trialMedia || startingJob || hasLiveStartInFlight()) return;
      clearSavedCopyNote();
      startingJob = true;
      measurementAnnouncement.set('');
      settingsHistory = createHistory();
      await api.startModelTrials(media.id, modelIds, base);
      keepBenchmarkModelsUsed(modelIds);
      unpinResults([media.id]);
      closeLibrary();
      await refresh();
    } catch (error) {
      reportError($t('app.error.runModels'), error);
    } finally {
      trialsInFlight = false;
      startingJob = false;
    }
  }

  /**
   * The user's own model for a problem, remembered for the quality whose fixes this job
   * uses, so a chip click, the content switch or Quick and back keeps it.
   */
  function rememberFixModel(model: CatalogModel, fix: Exclude<FixKind, 'faces'>): void {
    const preset_pins = {
      ...settings.preset_pins,
      [fixSlot(fix, fixQuality(activeQuality))]: model.model_id,
    };
    const fix_stages = settings.fix_stages.map((selection) =>
      selection.fix === fix ? { ...selection, model_id: model.model_id } : selection,
    );
    applyEnhance({
      preset_pins,
      fix_stages,
      ...(restoring && fix_stages.at(-1)?.fix === fix
        ? {
            selected_model_id: model.model_id,
            output_scale: 1,
            halo: model.recommended_halo,
          }
        : {}),
    });
    libraryOpen = false;
  }

  function forgetFixModel(fix: Exclude<FixKind, 'faces'>): void {
    const slot = fixSlot(fix, fixQuality(activeQuality));
    applyEnhance({
      fix_stages: settings.fix_stages.map((selection) =>
        selection.fix === fix ? { ...selection, model_id: '' } : selection,
      ),
      preset_pins: Object.fromEntries(
        Object.entries(settings.preset_pins).filter(([key]) => key !== slot),
      ),
    });
    // In Restore the model is the fix itself, so the default replaces a hand-picked one too.
    resolveRecipe(
      {
        quality: restoring ? fixQuality(activeQuality) : activeQuality,
      },
      { recordHistory: false },
    );
    libraryOpen = false;
  }

  async function removeModel(model: CatalogModel | CatalogVideoModel | EditModel): Promise<void> {
    clearActionError();
    try {
      await api.removeModel(model.model_id);
      if (benchmarkAddedIds.includes(model.model_id))
        setBenchmarkAdded(benchmarkAddedIds.filter((id) => id !== model.model_id));
      await refresh();
    } catch (error) {
      reportError($t('app.error.removeModel'), error);
    }
  }

  function downloadModels(
    models: (CatalogModel | CatalogVideoModel | EditModel | undefined)[],
    thenText = prepareVerb,
  ): Promise<boolean> {
    return modelDownloads.downloadModels(models, thenText);
  }

  async function prepareAndStart(
    thenText?: string,
    pressedAt = snapshot.runtime.timing_stamps_enabled ? performance.now() : undefined,
    batchOverride?: boolean,
  ): Promise<void> {
    if (prepareInFlight || hasLiveStartInFlight() || startingJob) return;
    prepareInFlight = true;
    try {
      if (!flushTargetSizeDraft()) return;
      clearActionError();
      dismissQueueEndSummary();
      await tick();
      const settled = await planClient.settled();
      if (settled.status === 'error') return;
      await tick();
      const forBatch = batchOverride ?? (scopeChoice && settings.batch_mode);
      const prepareAllowed = forBatch ? canPrepareAll : canPrepare;
      if (!prepareAllowed) return;
      if (hasEditPreview && settings.task === 'edit') {
        const wanted = startIntent(forBatch);
        const results = await refreshEditMemory();
        const checked = editPreviewChoice(results ?? [], settings.edit_model_id ?? '');
        if (
          !checked?.plan ||
          wanted !== startIntent(forBatch) ||
          checked.model_id !== editModel?.model_id ||
          checked.plan.max_dimension !== editSizeShown
        )
          return;
      }
      const chosen = await pickStartFolder(forBatch);
      if (chosen === null) return;
      const targetStages = forBatch ? allDownloads.stages : downloads.stages;
      const targets = targetStages.flatMap((stage) => stageTargets(stage));
      const label = thenText ?? (scopeChoice && settings.batch_mode ? allPhrase : prepareVerb);
      // What the click was for. The panel stays open during the download (another model may be
      // chosen), so the start afterwards runs only if the task, the scope and the pictures are
      // still these; otherwise the status line asks for Start.
      const pressedFor = startIntent(forBatch);
      if (!(await downloadModels(targets, label))) return;
      // The plan the downloads changed (an installed add-on or step model is a stage of it)
      // must be the one `canStart` reads, or the job that was waiting for the last file never
      // starts.
      await tick();
      await planClient.settled();
      await tick();
      if (startIntent(forBatch) !== pressedFor) {
        downloadedNote = $t('app.status.downloadedPressStart');
        return;
      }
      if (forBatch ? canStartAll : canStart) {
        await start(undefined, [], undefined, undefined, false, chosen, pressedAt);
      }
    } finally {
      prepareInFlight = false;
    }
  }

  /** The job-relevant intent a start after download waits for. Non-Edit tasks allow switching
   *  models during the download, while Edit locks all edit and chained-upscale settings. */
  function startIntent(forBatch = scopeChoice && settings.batch_mode): string {
    if (settings.task === 'edit') {
      return JSON.stringify(captureCurrentStartIntent(forBatch, targetIdsForScope(forBatch)));
    }
    return JSON.stringify([
      settings.task,
      forBatch,
      [...targetIdsForScope(forBatch)].sort(),
      settings.task === 'video' ? settings.video_task : '',
    ]);
  }

  /** `Edit the other 3`: the photos of the last Edit batch that have no result yet. */
  async function startEditRest(): Promise<void> {
    if (hasLiveStartInFlight() || prepareInFlight || startingJob) return;
    editRestInFlight = true;
    try {
      clearActionError();
      const settled = await planClient.settled();
      if (settled.status === 'error') return;
      await tick();
      const key = editBatchKey;
      const ids = editBatchLeft.map((media) => media.id);
      if (!canStartRest || !ids.length || editBatch?.key !== key) return;
      const chosen = await pickStartFolder();
      if (chosen === null) return;
      await tick();
      const nextIds = editBatchLeft.map((media) => media.id);
      if (!canStartRest || !nextIds.length || editBatch?.key !== key || editBatchKey !== key) {
        return;
      }
      await startEdit(nextIds, true, [], undefined, false, chosen);
    } finally {
      editRestInFlight = false;
    }
  }

  /** The status bar's two start buttons. The scope used is kept in the settings, so File > Start
   *  and automatic starts repeat it. */
  async function startScope(
    batch: boolean,
    pressedAtOverride?: number,
    resumed?: StartAdmissionContext,
  ): Promise<void> {
    if (
      !resumed &&
      (hasLiveStartInFlight() ||
        prepareInFlight ||
        startingJob ||
        isAttemptSettling(activeStartAttempt) ||
        (activeStartAttempt && !activeStartAttempt.cancelled))
    ) {
      return;
    }
    const myScopeToken: { attempt: StartAttempt | null } = { attempt: resumed?.attempt ?? null };
    inFlightScopeToken = myScopeToken;
    let attempt: StartAttempt | null = resumed?.attempt ?? null;
    let handedOffToStart = false;
    try {
      const pressedAt =
        pressedAtOverride ??
        (snapshot.runtime.timing_stamps_enabled ? performance.now() : undefined);
      if (!flushTargetSizeDraft()) {
        return;
      }
      clearActionError();
      const chainMultiplier = settings.task === 'edit' && settings.then_upscale ? 2 : 1;
      const targetIds = targetIdsForScope(batch);
      const intent = resumed?.intent ?? captureCurrentStartIntent(batch, targetIds);
      if (isEngineBootingWorker(snapshot.runtime.worker, snapshot.capabilities)) {
        if (!intent.targetIds.length) {
          return;
        }
        downloadedNote = '';
        const bootAttempt =
          attempt ??
          beginOptimisticAttempt(
            (batch ? Math.max(2, intent.targetIds.length) : 1) * chainMultiplier,
            intent,
            false,
          );
        myScopeToken.attempt = bootAttempt;
        handedOffToStart = true;
        pendingEngineStart = { kind: 'scope', batch, pressedAt, intent, attempt: bootAttempt };
        return;
      }
      const immediateSwap =
        !(batch ? canPrepareAll : canPrepareOne) &&
        settings.output_location !== 'ask' &&
        (batch ? canStartAll : canStartOne);
      attempt =
        attempt ??
        (immediateSwap
          ? beginOptimisticAttempt(
              (batch ? Math.max(2, queueableMedia.length) : 1) * chainMultiplier,
              intent,
              true,
            )
          : null);
      myScopeToken.attempt = attempt;
      if (attempt?.cancelled) return;
      await tick();
      const settled = await planClient.settled();
      if (settled.status === 'error' || attempt?.cancelled) return;
      if (settings.batch_mode !== batch) updateSettings({ batch_mode: batch });
      await tick();
      if (settings.batch_mode !== batch || attempt?.cancelled) return;
      const settledAfter = await planClient.settled();
      if (settledAfter.status === 'error' || attempt?.cancelled) return;
      await tick();
      if (attempt?.cancelled) return;
      const mismatch = validateCurrentStartIntent(intent);
      if (mismatch) {
        noteStartIntentChanged(mismatch);
        return;
      }
      if (batch ? canPrepareAll : canPrepareOne) {
        finishStartAttempt(attempt);
        attempt = null;
        if (inFlightScopeToken === myScopeToken) inFlightScopeToken = null;
        await prepareAndStart(batch ? allPhrase : prepareVerb, pressedAt, batch);
      } else {
        handedOffToStart = true;
        if (inFlightScopeToken === myScopeToken) inFlightScopeToken = null;
        await start(undefined, [], undefined, undefined, false, undefined, pressedAt, {
          attempt,
          intent,
        });
      }
    } finally {
      if (inFlightScopeToken === myScopeToken) inFlightScopeToken = null;
      if (!handedOffToStart) finishStartAttempt(attempt);
    }
  }

  /** Re-queue only the failed job on CPU, leaving the saved device preference unchanged. */
  async function retryOnCpu(): Promise<void> {
    const jobId = failedJobIdForRetry;
    if (!jobId) return;
    await attempt($t('app.error.retryOnCpu'), async () => {
      await api.retryJobOnCpu(jobId);
      lastFailureRaw = '';
      lastFailureJobId = '';
      lastFailureMediaId = '';
      if (api.isTauri()) await refresh();
    });
  }

  /** Re-queue only the failed job with Safe memory enabled, without changing global settings (G-8). */
  async function retryWithSafeMemory(): Promise<void> {
    const jobId = failedJobIdForRetry;
    if (!jobId) return;
    await attempt($t('app.error.retrySafeMemory'), async () => {
      await api.retryJobWith(jobId, { safe_memory: true });
      lastFailureRaw = '';
      lastFailureJobId = '';
      lastFailureMediaId = '';
      if (api.isTauri()) await refresh();
    });
  }

  /** Re-queue only the failed upscale job at 2×, without changing global settings (G-8). */
  async function retryAt2x(): Promise<void> {
    const jobId = failedJobIdForRetry;
    if (!jobId) return;
    await attempt($t('app.error.retryAt2x'), async () => {
      await api.retryJobWith(jobId, { scale: 2 });
      lastFailureRaw = '';
      lastFailureJobId = '';
      lastFailureMediaId = '';
      if (api.isTauri()) await refresh();
    });
  }

  /** Re-queue a single retryable failed queue row by its job ID (R2-7). */
  async function retrySingleJob(jobId: string): Promise<void> {
    if (!jobId) return;
    await attempt($t('app.error.retryGeneric'), async () => {
      await api.retryJob(jobId);
      if (jobId === lastFailureJobId) {
        lastFailureRaw = '';
        lastFailureJobId = '';
        lastFailureMediaId = '';
      }
      if (api.isTauri()) await refresh();
    });
  }

  function supportsHdrPreservation(candidate: UiSettings): boolean {
    return catalogSupportsHdrPreservation(candidate, snapshot.catalog);
  }

  const pendingSettingsSaves = new Set<Promise<void>>();
  // C27 is read from saved settings by the host at admission. If a window save is still in
  // flight, settle every older save and send the current settings once more before admission.
  async function settleSettingsForDestination(): Promise<void> {
    if (!api.isTauri() || !pendingSettingsSaves.size) return;
    await Promise.all([...pendingSettingsSaves]);
    await api.saveSettings(snapshot.settings);
  }

  interface SettingsUpdateOptions {
    label?: string;
    recordHistory?: boolean;
    coalesceHistory?: boolean;
  }

  const mediaSettingsWrites = createMediaSettingsWriter({
    write: (mediaId, next) => api.setMediaSettings(mediaId, next),
    onError: (error) => reportError($t('app.error.saveSettings'), error),
  });

  function persistMediaSettings(mediaId: string, next: EnhanceSettings | null): void {
    snapshot = {
      ...snapshot,
      media: snapshot.media.map((item) =>
        item.id === mediaId ? { ...item, own_settings: next } : item,
      ),
    };
    if (api.isTauri()) {
      mediaSettingsWrites.enqueue(mediaId, next);
    }
  }

  function currentOpenMedia(): MediaItem | undefined {
    return snapshot.media.find((media) => media.selected) ?? snapshot.media[0];
  }

  function reportIncompatibleOwnSettings(
    reason: OwnSettingsIncompatibleReason,
    media: MediaItem,
  ): void {
    const labels = scopeLabel(media.kind, isMixedMedia(snapshot.media), $t);
    const { title, message } = incompatibleOwnSettingsError(reason, labels, $t);
    reportError(title, '', { message });
  }

  function rejectIncompatibleOwnSettings(
    patch: Partial<UiSettings>,
    media = currentOpenMedia(),
  ): boolean {
    if (settingsLocked) return false;
    const reason = incompatibleOwnSettingsReason(snapshot.settings, media, patch);
    if (!reason || !media) return false;
    reportIncompatibleOwnSettings(reason, media);
    return true;
  }

  /**
   * Routes any Enhance panel change to the open item's own settings when it has them
   * (`set_media_settings`), or to the shared settings (`updateSettings`) otherwise (W-24).
   * Rejects item-scoped patches that require changing shared checkpoint paths, tasks,
   * video tasks, or target-resolution modes before any partial update happens.
   */
  function applyEnhance(patch: Partial<UiSettings>, options: SettingsUpdateOptions = {}): boolean {
    if (settingsLocked) return false;
    const open = currentOpenMedia();
    if (rejectIncompatibleOwnSettings(patch, open)) return false;
    if (!booting) dismissQueueEndSummary();
    if (open?.own_settings && snapshot.settings.task !== 'edit' && patch.task !== 'edit') {
      if (!hasEnhanceKeys(patch)) return false;
      const { enhance } = splitEnhancePatch(patch);
      const before = enhancePart(effectiveSettings(snapshot.settings, open));
      const nextOwn = enhancePart({ ...effectiveSettings(snapshot.settings, open), ...enhance });
      if (options.recordHistory !== false && !booting) {
        settingsHistory = pushSettingsHistory(settingsHistory, before, nextOwn, {
          scope: { kind: 'item', mediaId: open.id },
          label: options.label,
        });
      }
      persistMediaSettings(open.id, nextOwn);
      return true;
    }
    updateSettings(patch, options);
    return true;
  }

  /** Switches the open item between shared Enhance settings (`all`) and its own copy (`one`) (W-24). */
  function setMediaScope(scope: 'all' | 'one'): void {
    if (settingsLocked || !selectedMedia || !settings.task || settings.task === 'edit') return;
    dismissQueueEndSummary();
    clearActionError();
    if (scope === 'one') {
      if (selectedMedia.own_settings) return;
      persistMediaSettings(selectedMedia.id, enhancePart(snapshot.settings));
      return;
    }
    if (!selectedMedia.own_settings) return;
    settingsHistory = pruneMedia(settingsHistory, selectedMedia.id);
    persistMediaSettings(selectedMedia.id, null);
    notePanelStatus(sharedAgainStatus(selectedMedia.name, $t));
  }

  function historyTaskMeta(state: UiSettings): HistoryTaskMeta {
    return {
      ...(state.task ? { task: state.task } : {}),
      ...(state.task === 'video'
        ? { video_task: effectiveVideoTask(state) }
        : state.video_task !== undefined
          ? { video_task: state.video_task }
          : {}),
    };
  }

  function canRestoreHistoryTask(
    task: HistoryTaskMeta | undefined,
    media: MediaItem | undefined,
  ): boolean {
    if (!task?.task) return true;
    if (task.task === 'edit') return false;
    if (media && (task.task === 'video') !== (media.kind === 'video')) return false;
    return true;
  }

  function stepPanelHistory(direction: 'undo' | 'redo'): boolean {
    if (!settings.task || settings.task === 'edit') return false;
    let history = settingsHistory;
    while (true) {
      const result =
        direction === 'undo' ? undoSettingsHistory(history, $t) : redoSettingsHistory(history, $t);
      if (!result) {
        settingsHistory = history;
        return false;
      }
      history = result.history;
      if (result.scope.kind === 'item') {
        const mediaId = result.scope.mediaId;
        const target = snapshot.media.find((item) => item.id === mediaId);
        if (!target) continue;
        settingsHistory = history;
        persistMediaSettings(target.id, result.settings);
      } else {
        if (!canRestoreHistoryTask(result.task, selectedMedia)) return false;
        settingsHistory = history;
        updateSettings(result.task ? { ...result.settings, ...result.task } : result.settings, {
          recordHistory: false,
        });
      }
      notePanelStatus(
        $t(direction === 'undo' ? 'app.history.undone' : 'app.history.redone', {
          label: result.label,
        }),
      );
      return true;
    }
  }

  function undoPanel(): boolean {
    return stepPanelHistory('undo');
  }

  function redoPanel(): boolean {
    return stepPanelHistory('redo');
  }

  function updateSettings(patch: Partial<UiSettings>, options: SettingsUpdateOptions = {}): void {
    if (settingsLocked) return;
    if (!booting) dismissQueueEndSummary();
    const recordHistory =
      options.recordHistory !== false &&
      !booting &&
      snapshot.settings.task !== 'edit' &&
      patch.task !== 'edit' &&
      hasEnhanceKeys(patch);
    const beforeEnhance = recordHistory ? enhancePart(snapshot.settings) : null;
    const beforeTask = recordHistory ? historyTaskMeta(snapshot.settings) : undefined;
    const next = { ...snapshot.settings, ...patch };
    // Apply the model/output contract for selectors, saved recipes and launch presets.
    if (
      next.task === 'video' &&
      next.video_hdr_mode === 'preserve' &&
      next.selected_video_model_id === 'frame_by_frame' &&
      patch.selected_video_model_id === undefined
    ) {
      if (!supportsHdrPreservation(next)) next.video_hdr_mode = 'tone_map';
      else if (selectedMedia?.hdr_format) {
        next.precision = 'fp32';
        next.deflicker = false;
        next.step_stages = withStepStage(next.step_stages, 'stabilise', null);
        next.video_interpolation = 'off';
      }
    }
    snapshot = { ...snapshot, settings: next };
    settingsWrites += 1;
    if (beforeEnhance) {
      settingsHistory = pushSettingsHistory(settingsHistory, beforeEnhance, enhancePart(next), {
        scope: { kind: 'shared' },
        label: options.label,
        beforeTask,
        afterTask: historyTaskMeta(next),
        coalesce: options.coalesceHistory,
      });
    }
    if (api.isTauri()) {
      const saved = api
        .saveSettings(snapshot.settings)
        // The host computes the suggestion from the saved settings: ask again for it.
        .then(() => {
          if (snapshot.settings.suggestions) scheduleRefresh();
        })
        .catch((error) => reportError($t('app.error.saveSettings'), error));
      pendingSettingsSaves.add(saved);
      void saved.then(() => pendingSettingsSaves.delete(saved));
    }
  }

  /**
   * App-wide preferences are saved by the host on its own and may change during a job.
   * The window shows the host's value afterwards, also when saving failed.
   */
  /** Advanced: hardware and low priority hold for this session, the rest is saved. */
  function chooseInAdvanced(patch: Partial<UiSettings>): void {
    const rest: Partial<UiSettings> = { ...patch };
    let next = { ...sessionChoice };
    for (const key of sessionKeys) {
      if (!(key in patch)) continue;
      delete rest[key];
      // A concrete session choice must stay pinned while the Automatic default can change.
      const explicitDevice =
        key === 'device_id' &&
        snapshot.settings.automatic_device &&
        (patch.automatic_device ?? next.automatic_device) === false;
      if (patch[key] === snapshot.settings[key] && !explicitDevice) {
        const { [key]: _dropped, ...kept } = next;
        next = kept;
      } else {
        next = { ...next, [key]: patch[key] };
      }
    }
    if ('low_priority' in patch) {
      void api
        .setRunLowPriority(Boolean(patch.low_priority))
        .catch((error) => reportError($t('app.error.changePriority'), error));
    }
    sessionChoice = next;
    if (
      hasEditPreview &&
      settings.task === 'edit' &&
      editModel &&
      !settings.edit_model_id &&
      (rest.edit_allow_over_minimum === true ||
        (rest.edit_text_encoder && rest.edit_text_encoder !== 'auto') ||
        (rest.edit_vae && rest.edit_vae !== 'auto'))
    ) {
      rest.edit_model_id = editModel.model_id;
    }
    if (Object.keys(rest).length) updateSettings(rest);
  }

  function useDefaultsForSession(): void {
    if ('low_priority' in sessionChoice) {
      void api
        .setRunLowPriority(Boolean(snapshot.settings.low_priority))
        .catch((error) => reportError($t('app.error.changePriority'), error));
    }
    sessionChoice = {};
  }

  /** Settings: a new default also replaces the session choice for that setting. */
  function updateDefaults(patch: Partial<UiSettings>): void {
    let next = { ...sessionChoice };
    for (const key of sessionKeys) {
      if (key in patch) {
        const { [key]: _dropped, ...kept } = next;
        next = kept;
      }
    }
    sessionChoice = next;
    updateSettings(patch);
  }

  async function setPreference(
    name: api.PreferenceName,
    value:
      | boolean
      | UiSettings['appearance']
      | UiSettings['interface_scale']
      | NonNullable<UiSettings['contrast']>
      | NonNullable<UiSettings['viewer_background']>
      | NonNullable<UiSettings['preview_patch']>
      | NonNullable<UiSettings['preview_patch_size']>
      | NonNullable<UiSettings['accent']>
      | NonNullable<UiSettings['accent_custom']>
      | NonNullable<UiSettings['interface_font']>
      | NonNullable<UiSettings['stopped_job_result']>
      | NonNullable<UiSettings['folder_frames']>
      | NonNullable<UiSettings['language']>,
  ): Promise<boolean> {
    if (!api.isTauri()) {
      snapshot = { ...snapshot, settings: { ...snapshot.settings, [name]: value } };
      if (name === 'language') {
        setLocalePreference(value as NonNullable<UiSettings['language']>);
      } else if (
        name === 'appearance' ||
        name === 'colour_blind_palette' ||
        name === 'contrast' ||
        name === 'viewer_background' ||
        name === 'accent' ||
        name === 'accent_custom' ||
        name === 'interface_font' ||
        name === 'interface_scale'
      ) {
        themeForRefresh(snapshot.settings);
      }
      return true;
    }
    try {
      await api.setPreference(name, value);
      if (name === 'low_priority') {
        const { low_priority: _ended, ...kept } = sessionChoice;
        sessionChoice = kept;
      }
      snapshot = { ...snapshot, settings: { ...snapshot.settings, [name]: value } };
      settingsWrites += 1;
      if (name === 'language') {
        setLocalePreference(value as NonNullable<UiSettings['language']>);
      } else if (
        name === 'appearance' ||
        name === 'colour_blind_palette' ||
        name === 'contrast' ||
        name === 'viewer_background' ||
        name === 'accent' ||
        name === 'accent_custom' ||
        name === 'interface_font' ||
        name === 'interface_scale'
      ) {
        themeForRefresh(snapshot.settings);
      }
      return true;
    } catch (error) {
      reportError($t('app.error.saveSettings'), error);
      return false;
    } finally {
      scheduleRefresh();
      if (name === 'crash_reports') void refreshCrashReports();
    }
  }

  function setSize(scale: 1 | 2 | 3 | 4): void {
    const clearTarget = settings.target_size ? { target_size: null } : {};
    if (usingTemporalVideo && keepsSteps(selectedVideoModel)) {
      if (
        settings.output_scale !== scale ||
        settings.video_target_resolution ||
        settings.target_size
      ) {
        applyEnhance({ ...clearTarget, output_scale: scale, video_target_resolution: 0 });
      }
      return;
    }
    if (chosenPhotoModel && photoModelRunsAt1x(chosenPhotoModel)) {
      // Kandinsky ImageSR enhances at the same size itself: Same is another scale, not Restore.
      if (settings.output_scale !== scale || settings.target_size) {
        applyEnhance({ ...clearTarget, output_scale: scale });
      }
      return;
    }
    if (scale === 1) {
      if (restoring) return;
      const open = currentOpenMedia();
      if (open?.own_settings && settings.task !== 'edit') {
        reportIncompatibleOwnSettings(settings.task === 'video' ? 'video_task' : 'task', open);
        return;
      }
      const clearedTarget = Boolean(settings.target_size);
      if (clearedTarget) applyEnhance({ target_size: null });
      const remembered = activeQuality === 'custom' ? settings.selected_model_id : '';
      setTask(settings.task === 'video' ? 'video' : 'denoise', 'denoise', undefined, {
        coalesceHistory: clearedTarget,
      });
      upscalerBeforeSameSize = remembered;
      return;
    }
    if (restoring) {
      const open = currentOpenMedia();
      if (open?.own_settings) {
        reportIncompatibleOwnSettings(settings.task === 'video' ? 'video_task' : 'task', open);
        return;
      }
      const clearedTarget = Boolean(settings.target_size);
      if (clearedTarget) applyEnhance({ target_size: null });
      setTask(
        settings.task === 'video' ? 'video' : 'upscale',
        'upscale',
        {
          scale,
          modelId: upscalerBeforeSameSize,
        },
        { coalesceHistory: clearedTarget },
      );
      return;
    }
    if (settings.output_scale !== scale || settings.target_size) {
      applyEnhance({ ...clearTarget, output_scale: scale });
    }
  }

  function setTask(
    task: TaskKind,
    nextVideoTask?: 'upscale' | 'denoise',
    enlarge?: { scale: number; modelId: string },
    options: SettingsUpdateOptions = {},
  ): void {
    if (selectedMedia && (task === 'video') !== (selectedMedia.kind === 'video')) return;
    upscalerBeforeSameSize = '';
    if (task !== 'video') lastImageTask = task;
    if (task === 'edit') {
      // Editing leaves the upscale and restore setup untouched for when you switch back.
      updateSettings({ task });
      termsAccepted = {};
      ensureEditModel();
      return;
    }
    const wasRestoring = restoring;
    // The task is shared. An automatic switch to an item with its own plan must
    // resolve the shared plan independently of that item's Enhance settings.
    const shared = Boolean(selectedMedia?.own_settings);
    const taskSettings = sharedSettings;
    const prevQuality = shared
      ? taskSettings.quality || (taskSettings.selected_model_id ? 'custom' : 'quick')
      : activeQuality;
    const targetVideoTask = task === 'video' ? (nextVideoTask ?? videoTask) : undefined;
    const targetRestoring =
      task === 'denoise' || (task === 'video' && targetVideoTask === 'denoise');
    // Colour picked for photos is not carried to a video: on a colour video it would
    // replace the real colours, so a video gets Colour only when it is chosen there.
    const enteringVideo = task === 'video' && taskSettings.task !== 'video';
    const videoFixes = enteringVideo
      ? taskSettings.fix_stages.filter((selection) => selection.fix !== 'colour')
      : taskSettings.fix_stages;
    const models = modelsForTask(snapshot, task, targetVideoTask);
    const enlargeCustom =
      !targetRestoring &&
      enlarge?.modelId === '__custom__' &&
      Boolean(taskSettings.custom_model_path);
    const enlargeCatalog =
      !targetRestoring && enlarge?.modelId && !enlargeCustom
        ? models.find((model) => model.model_id === enlarge.modelId)
        : undefined;
    // Keep a manual choice that still fits the task (or the upscaler remembered before Same size);
    // otherwise the active recipe (Quick until one is chosen) resolves the plan for the new task.
    const kept = enlargeCustom
      ? undefined
      : enlargeCatalog
        ? enlargeCatalog
        : prevQuality === 'custom'
          ? models.find((model) => model.model_id === taskSettings.selected_model_id)
          : undefined;
    // A photo bundle chosen by hand (Kandinsky ImageSR) comes back with Upscale: its size is kept.
    const keptBundle =
      task === 'upscale' && !enlarge && prevQuality === 'custom'
        ? photoModel(snapshot, taskSettings.selected_model_id)
        : undefined;
    const keptId = enlargeCustom ? '__custom__' : (kept?.model_id ?? keptBundle?.model_id ?? '');
    const targetScale = enlarge
      ? enlarge.scale
      : taskSettings.output_scale >= 2
        ? taskSettings.output_scale
        : 4;
    const prevTop = settingsHistory.past.at(-1);
    updateSettings(
      {
        task,
        ...(task === 'video' ? { video_task: targetVideoTask } : {}),
        ...(videoFixes !== taskSettings.fix_stages
          ? { fix_stages: videoFixes, fixes: videoFixes.map((selection) => selection.fix) }
          : {}),
        ...(targetRestoring ? { selected_video_model_id: 'frame_by_frame' } : {}),
        ...(enlargeCustom || enlargeCatalog ? { quality: 'custom' } : {}),
        ...(enlargeCatalog ? { halo: enlargeCatalog.recommended_halo } : {}),
        selected_model_id: keptId,
        output_scale: targetRestoring
          ? 1
          : keptBundle
            ? Math.min(4, Math.max(1, taskSettings.output_scale))
            : Math.min(kept?.native_scale ?? 4, Math.max(2, targetScale)),
      },
      { recordHistory: options.recordHistory, coalesceHistory: options.coalesceHistory },
    );
    const recordedTaskTransition =
      options.recordHistory !== false && settingsHistory.past.at(-1) !== prevTop;
    termsAccepted = {};
    if (!keptId) {
      const fallbackQuality =
        wasRestoring !== targetRestoring
          ? fixQuality(prevQuality)
          : prevQuality === 'quick' || prevQuality === 'best'
            ? prevQuality
            : 'quick';
      resolveRecipe(
        {
          quality: fallbackQuality,
          fix_stages: videoFixes,
          fixes: videoFixes.map((selection) => selection.fix),
          ...(task === 'video' ? { video_task: targetVideoTask } : {}),
        },
        {
          keepVideoEngine: !targetRestoring,
          keepScale: true,
          recordHistory: options.recordHistory,
          coalesceHistory: recordedTaskTransition,
          shared,
        },
      );
    }
  }

  function ensureTaskMatchesSelection(): void {
    if (!selectedMedia) return;
    if (selectedMedia.kind === 'video' && settings.task !== 'video') {
      if (settings.task) lastImageTask = settings.task;
      setTask('video', undefined, undefined, { recordHistory: false });
    } else if (selectedMedia.kind === 'image' && (settings.task === 'video' || !settings.task)) {
      setTask(lastImageTask, undefined, undefined, { recordHistory: false });
    }
  }

  let scanMediaId: string | undefined;
  $: if (!booting && selectedMedia?.id) {
    if (
      scanMediaId &&
      scanMediaId !== selectedMedia.id &&
      !selectedMedia.own_settings &&
      scanChoice(settings) !== 'auto'
    ) {
      if (!settingsLocked) {
        updateSettings(
          {
            step_stages: withStepStage(settings.step_stages, SCAN_STEP, null),
          },
          { recordHistory: false },
        );
        scanMediaId = selectedMedia.id;
      }
    } else if (!settingsLocked || !scanMediaId) {
      scanMediaId = selectedMedia.id;
    }
  }

  /** The item clicked, and the last refresh started before the host took the click (all of
   *  them while it has not answered): their answers may still show the old selection. */
  let selecting: { id: string; before: number } | undefined;

  function showSelected(id: string | undefined): void {
    const media = withSelected(snapshot.media, id);
    if (media !== snapshot.media) snapshot = { ...snapshot, media };
  }

  async function selectQueueMedia(id: string, restoreLive = true): Promise<void> {
    dismissQueueEndSummary();
    if (restoreLive && id === activeJobMediaId && pairChoices[id]?.pinned)
      pairChoices = without(pairChoices, id);
    if (settings.task && settings.task !== 'video') lastImageTask = settings.task;
    // The row and its preview answer the click in the next frame; the host's state follows.
    const before = snapshot.media.find((media) => media.selected)?.id;
    if (snapshot.media.some((media) => media.id === id)) {
      selecting = { id, before: Infinity };
      showSelected(id);
    }
    clearActionError();
    try {
      await api.selectMedia(id);
    } catch (error) {
      if (selecting?.id === id) selecting = undefined;
      if (snapshot.media.find((media) => media.selected)?.id === id) showSelected(before);
      reportError($t('app.error.selectItem'), error);
      // `before` is what the window showed, which an earlier click may have guessed: the
      // host says what is selected.
      void refresh();
      return;
    }
    // The host has the click: what it answers from now on is the selection.
    if (selecting?.id === id) selecting = { id, before: refreshesStarted };
    await refresh();
    if (selecting?.id === id) selecting = undefined;
    ensureTaskMatchesSelection();
    page = 'preview';
  }

  async function loadImageComparison(key: string): Promise<void> {
    imageComparisonKey = key;
    imageComparisonError = '';
    if (!key || !completedImageJob || resultPreview || !api.isTauri()) return;
    const mediaId = completedImageJob.media_id;
    try {
      await api.requestImageComparison(mediaId);
      if (key === imageComparisonKey) await refresh();
    } catch (error) {
      if (key === imageComparisonKey) imageComparisonError = String(error);
    }
  }

  async function loadResultHistory(key: string): Promise<void> {
    historyKey = key;
    const request = ++historyRequest;
    const media = selectedImage;
    if (!key || !media || !api.isTauri()) return;
    try {
      const loaded = await api.listMediaResults(media.id);
      // A late answer for an earlier request, or for another image, is dropped.
      if (request !== historyRequest || loaded.media_id !== media.id) return;
      histories = { ...histories, [media.id]: loaded };
      if (historyFailures[media.id]) historyFailures = without(historyFailures, media.id);
    } catch (error) {
      if (request === historyRequest)
        historyFailures = { ...historyFailures, [media.id]: String(error) };
    }
  }

  async function requestPair(key: string): Promise<void> {
    pairKey = key;
    const request = ++pairRequest;
    pairError = '';
    if (!key || !api.isTauri()) return;
    const [mediaId, showing, against] = key.split('|');
    try {
      await api.requestImageComparison(mediaId, { showing, against });
      if (request === pairRequest && key === pairKey) await refresh();
    } catch (error) {
      if (request === pairRequest && key === pairKey)
        pairError = error || $t('errors.plain.unknownFailure');
    }
  }

  // The Outputs row that matches what the centre pane shows.
  $: shownPick = ((): ComparePick | null => {
    if (mainTab !== 'preview') return null;
    if (
      selectedMedia?.kind === 'video' &&
      videoHistory &&
      (selectedMedia.id !== activeJobMediaId || videoChoice.pinned)
    )
      return videoChoice.showing === ORIGINAL
        ? { kind: 'original', media_id: selectedMedia.id }
        : { kind: 'output', media_id: selectedMedia.id, job_id: videoChoice.showing };
    if (!selectedImage || !pairShown) return null;
    return choice.showing === ORIGINAL
      ? { kind: 'original', media_id: selectedImage.id }
      : { kind: 'output', media_id: selectedImage.id, job_id: choice.showing };
  })();

  /** A click on an Outputs row: that input and that result in the centre pane's Preview. */
  async function showResult(pick: ComparePick): Promise<void> {
    const results = bulkHistories.find((entry) => entry.media_id === pick.media_id)?.results ?? [];
    const showing = pick.kind === 'original' ? ORIGINAL : pick.job_id;
    // A row shows its own picture against the Original (or the Original alone): the
    // result-against-result view is entered only from the pair menus.
    const against = ORIGINAL;
    const remembered = { ...rememberedResults };
    for (const row of results)
      if ([showing, against].includes(row.job_id)) remembered[row.job_id] = row;
    rememberedResults = remembered;
    pairChoices = { ...pairChoices, [pick.media_id]: { showing, against, pinned: true } };
    mainTab = 'preview';
    await selectQueueMedia(pick.media_id, false);
  }

  /** A manual choice pins the pair of this image until a new run starts. */
  function choosePair(side: 'showing' | 'against', target: string): void {
    if (!selectedImage) return;
    const remembered = { ...rememberedResults };
    for (const id of [target, choice.showing, choice.against]) {
      const row = resultRows.find((candidate) => candidate.job_id === id);
      if (row) remembered[id] = row;
    }
    rememberedResults = remembered;
    pairChoices = { ...pairChoices, [selectedImage.id]: chooseTarget(choice, side, target) };
  }

  // Entering Expand with two saved results in view shows the Original once, framed (C2-07).
  let expandOriginalFor = '';
  $: {
    const key = expandModeNow && selectedImage && pairMode ? selectedImage.id : '';
    if (key !== expandOriginalFor) {
      expandOriginalFor = key;
      if (key) showExpandOriginal();
    }
  }
  /** Expand's shape or size changed while a result is in view: the Original comes back, framed. */
  function showExpandOriginal(): void {
    if (!selectedImage || !pairMode || choice.showing === ORIGINAL) return;
    pairChoices = {
      ...pairChoices,
      [selectedImage.id]: { showing: ORIGINAL, against: ORIGINAL, pinned: true },
    };
  }

  /** Previous Result (older) and Next Result (newer) move Showing only. */
  function stepResult(direction: 'older' | 'newer'): void {
    if (!pairMode || !history) return;
    const next = stepShowing(resultRows, choice, direction);
    if (next) choosePair('showing', next);
  }

  /** A new run shows its own results again: the image's pair is no longer pinned. */
  function unpinResults(mediaIds: string[]): void {
    let next = pairChoices;
    for (const id of mediaIds) if (next[id]) next = without(next, id);
    pairChoices = next;
  }

  let filesDragging = false;
  let dropPathsCount = 0;
  let droppingOverComposer = false;

  $: canDropEditReference =
    settings.task === 'edit' &&
    !expandModeNow &&
    Boolean(snapshot.engine?.features.includes('edit_references')) &&
    !settingsLocked &&
    editRefLimit > 0 &&
    editReferences.length < editRefLimit;

  function pointOverComposer(position?: api.FileDropPosition): boolean {
    if (!position || typeof document === 'undefined') return false;
    return Boolean(document.elementFromPoint(position.x, position.y)?.closest('.composer'));
  }

  async function addEditReferences(): Promise<void> {
    if (!api.isTauri()) return;
    clearActionError();
    try {
      await api.chooseEditReferences();
    } catch (error) {
      reportError($t('app.error.addReferences'), error);
      return;
    }
    await refresh();
  }

  let editUserLoraNote = '';
  let editUserLorasPicking = false;

  async function chooseEditUserLoras(): Promise<void> {
    if (!api.isTauri() || settingsLocked || editUserLorasPicking) return;
    clearActionError();
    editUserLorasPicking = true;
    try {
      const result = await api.chooseEditUserLoras();
      if (result.errors.length > 0) {
        editUserLoraNote = formatLoraErrors(result.errors, $t);
      } else if (result.added.length > 0) {
        editUserLoraNote = '';
      }
      if (result.added.length > 0) {
        await refresh();
      }
    } catch (error) {
      reportError($t('app.error.addLoras'), error);
    } finally {
      editUserLorasPicking = false;
    }
  }

  async function removeEditUserLora(id: string): Promise<void> {
    if (settingsLocked) return;
    clearActionError();
    editUserLoraNote = '';
    try {
      await api.removeEditUserLora(id);
    } catch (error) {
      reportError($t('app.error.removeLora'), error);
      return;
    }
    await refresh();
  }

  async function setEditUserLoraWeight(id: string, weight: number): Promise<void> {
    if (settingsLocked) return;
    clearActionError();
    try {
      await api.setEditUserLoraWeight(id, weight);
    } catch (error) {
      reportError($t('app.error.setLoraWeight'), error);
      return;
    }
    await refresh();
  }

  async function removeEditReferences(ids: string[]): Promise<void> {
    clearActionError();
    try {
      await api.removeEditReferences(ids);
    } catch (error) {
      reportError($t('app.error.removeReferences'), error);
      return;
    }
    await refresh();
  }

  async function addDroppedMedia(paths: string[], position?: api.FileDropPosition): Promise<void> {
    if (whatsNewOpen) return;
    clearActionError();
    // A drop answers an open question with Cancel first: a Clear asked about the list as it
    // was must not take the files just dropped with it (A2-15).
    if (modalConfirm) closeModal();
    if (canDropEditReference && pointOverComposer(position)) {
      try {
        await api.addEditReferences(paths);
      } catch (error) {
        reportError($t('app.error.addReferences'), error);
        return;
      }
      await refresh();
      return;
    }
    const duringRun = runBusy;
    if (paths.length) folderScanNote = '';
    const filePaths: string[] = [];
    let skipped: api.AddMediaReply | undefined;
    const questions: AddFolderQuestion[] = [];
    let addedFromFolders = false;
    try {
      for (const path of paths) {
        try {
          const reply = await api.addFolder(path, false);
          if ('question' in reply && reply.question === 'sequence') {
            questions.push(reply);
          } else if ('media_ids' in reply) {
            addedFromFolders ||= reply.media_ids.length > 0;
            if (reply.results_left_out) {
              folderScanNote = $t('app.folderScan.resultsLeftOut', {
                count: reply.results_left_out,
              });
            } else if (!reply.media_ids.length) {
              // Only the folder's own files are added: one with photos only in folders inside
              // it said nothing at all (A2-11).
              folderScanNote = $t('app.folderScan.nothingInFolder', { name: folderName(path) });
            }
          }
        } catch (folderError) {
          const text = String(folderError).toLowerCase();
          if (
            text.includes('not a directory') ||
            text.includes('unknown command') ||
            text.includes('not allowed')
          ) {
            filePaths.push(path);
          } else {
            throw folderError;
          }
        }
      }
      if (filePaths.length) {
        skipped = await api.addMedia(filePaths, false);
      }
    } catch (error) {
      reportError($t('app.error.addDroppedFiles'), error);
      return;
    }
    if (questions.length) {
      openFolderQuestion(questions[0], duringRun, questions.slice(1));
    }
    if (filePaths.length || addedFromFolders) {
      if (!duringRun && !runBusy) {
        page = 'preview';
      }
      await refresh();
      if (!duringRun && !runBusy) ensureTaskMatchesSelection();
    }
    noteSkippedMedia(skipped);
  }

  /** The readable files were added; the ones LocalSR cannot read are named (R1-02). The
   *  status line names three, Details every one. */
  function noteSkippedMedia(reply: api.AddMediaReply | undefined): void {
    const count = reply?.skipped?.length ?? 0;
    if (!reply || !count) return;
    reportError($t('app.error.filesNotAdded', { count }), {
      message: reply.skipped_message || reply.skipped.join(', '),
      detail: reply.skipped_detail || reply.skipped.join('\n'),
    });
  }

  async function addFiles(replace = false): Promise<void> {
    clearActionError();
    if (!api.isTauri()) {
      reportError($t('app.error.desktopRuntimeTitle'), '', {
        message: $t('app.error.desktopRuntimeBody'),
      });
      return;
    }
    const duringRun = runBusy;
    let skipped: api.AddMediaReply | undefined;
    try {
      const paths = await api.chooseMediaFiles();
      if (!paths.length) return;
      folderScanNote = '';
      skipped = await api.addMedia(paths, replace);
    } catch (error) {
      reportError($t('app.error.addFiles'), error);
      return;
    }
    if (!duringRun && !runBusy) {
      page = 'preview';
    }
    await refresh();
    if (!duringRun && !runBusy) ensureTaskMatchesSelection();
    noteSkippedMedia(skipped);
  }

  let folderScanNote = '';
  /** The last part of a folder path, with either separator. */
  const folderName = (path: string): string =>
    path
      .replace(/[\\/]+$/, '')
      .split(/[\\/]/)
      .pop() || path;
  function openFolderQuestion(
    question: AddFolderQuestion,
    duringRun: boolean,
    rest: AddFolderQuestion[] = [],
  ): void {
    folderQuestion = question;
    folderQuestionQueue = rest;
    folderQuestionRemember = false;
    folderQuestionDuringRun = duringRun;
  }

  function advanceFolderQuestion(): void {
    const [next, ...rest] = folderQuestionQueue;
    if (next) {
      folderQuestion = next;
      folderQuestionQueue = rest;
      folderQuestionRemember = false;
    } else {
      folderQuestion = null;
      folderQuestionQueue = [];
      folderQuestionRemember = false;
    }
  }

  function cancelFolderQuestion(): void {
    advanceFolderQuestion();
  }

  function onFolderQuestionKeydown(event: KeyboardEvent): void {
    if (event.key !== 'Enter') return;
    const target = event.target as HTMLElement | null;
    if (target?.closest('button, a')) return;
    if (!folderQuestion) return;
    event.preventDefault();
    void answerFolderQuestion(folderQuestion.count >= 24 ? 'sequence' : 'photos');
  }

  async function answerFolderQuestion(mode: 'sequence' | 'photos'): Promise<void> {
    const current = folderQuestion;
    if (!current) return;
    const remember = folderQuestionRemember;
    const duringRun = folderQuestionDuringRun || runBusy;
    advanceFolderQuestion();
    try {
      const added = await api.addFolderAs(current.folder, mode, remember);
      folderScanNote = added.results_left_out
        ? $t('app.folderScan.resultsLeftOut', { count: added.results_left_out })
        : '';
      if (mode === 'photos' && added.media_ids.length > 0 && !duringRun && !runBusy) {
        await api.saveSettings(
          {
            ...snapshot.settings,
            batch_mode: true,
            ...((settings.output_location ?? 'folder') === 'folder' && added.output_directory
              ? { output_directory: added.output_directory }
              : {}),
          },
          true,
        );
      }
    } catch (error) {
      reportError($t('app.error.addFolder'), error);
      return;
    }
    if (!duringRun && !runBusy) {
      page = 'preview';
    }
    await refresh();
    if (!duringRun && !runBusy) ensureTaskMatchesSelection();
  }

  async function addFolder(): Promise<void> {
    let duringRun = runBusy;
    try {
      if (!duringRun) await settleSettingsForDestination();
      const folder = await api.chooseMediaFolder();
      if (!folder) return;
      if (folder.question) {
        openFolderQuestion(folder.question, duringRun || runBusy);
        return;
      }
      folderScanNote = folder.resultsLeftOut
        ? $t('app.folderScan.resultsLeftOut', { count: folder.resultsLeftOut })
        : folder.mediaIds && !folder.mediaIds.length && folder.folder
          ? $t('app.folderScan.nothingInFolder', { name: folderName(folder.folder) })
          : '';
      if (folder.mediaIds) {
        if (!folder.mediaIds.length) return;
        duringRun ||= Boolean(folder.queueRunning) || runBusy;
        if (!duringRun && folder.mode !== 'sequence') {
          await api.saveSettings(
            {
              ...snapshot.settings,
              batch_mode: true,
              ...((settings.output_location ?? 'folder') === 'folder' && folder.outputDirectory
                ? { output_directory: folder.outputDirectory }
                : {}),
            },
            true,
          );
        }
      } else {
        if (!folder.paths?.length) return;
        duringRun ||= Boolean(folder.queueRunning) || runBusy;
        noteSkippedMedia(await api.addMedia(folder.paths, false));
        duringRun ||= runBusy;
        if (!duringRun) {
          await api.saveSettings(
            {
              ...snapshot.settings,
              batch_mode: true,
              ...((settings.output_location ?? 'folder') === 'folder' && folder.outputDirectory
                ? { output_directory: folder.outputDirectory }
                : {}),
            },
            true,
          );
        }
      }
    } catch (error) {
      reportError($t('app.error.addFolder'), error);
      return;
    }
    if (!duringRun && !runBusy) {
      page = 'preview';
    }
    await refresh();
    if (!duringRun && !runBusy) ensureTaskMatchesSelection();
  }

  /** Opens a numbered PNG or TIFF sequence as one video: the host asks for the folder or frame. */
  async function openImageSequence(firstFrame: boolean): Promise<void> {
    clearActionError();
    if (!snapshot.engine?.features.includes(SEQUENCE_INPUT_FEATURE)) {
      reportError($t('app.error.openSequence'), '', {
        message: $t('app.error.openSequenceUnsupported'),
      });
      return;
    }
    try {
      await api.importImageSequence(firstFrame);
      folderScanNote = '';
    } catch (error) {
      reportError($t('app.error.openSequence'), error);
      return;
    }
    page = 'preview';
    await refresh();
    ensureTaskMatchesSelection();
  }

  /** Sets the rate an image sequence is read at; the host probes it again. */
  async function setSequenceRate(mediaId: string, fps: number | null): Promise<void> {
    clearActionError();
    try {
      await api.setImageSequenceFps(mediaId, fps);
      // The host invalidates copies built at the old rate, including in-flight ones.
      requestedSequenceProxies.delete(mediaId);
    } catch (error) {
      reportError($t('app.error.setRate'), error);
    }
    await refresh();
  }

  async function chooseOutput(): Promise<void> {
    clearActionError();
    try {
      const path = await api.chooseOutputDirectory(settings.output_directory);
      if (path) updateSettings({ output_directory: path });
      // A small or nearly full drive is named at the pick, not first at the start (A2-12).
      const room = path ? await api.outputFolderRoom(path) : null;
      if (room !== null)
        notePanelStatus($t('app.output.lowRoom', { size: formatBytes(room) }), false, 10000);
    } catch (error) {
      reportError($t('app.error.chooseFolder'), error);
    }
  }

  async function chooseModelFolder(): Promise<void> {
    // Preparing rows count too: the host refuses a move while a model is converted into it.
    if (movingModels || workLocked || activeDownloads.length > 0) return;
    clearActionError();
    try {
      const path = await api.chooseModelDirectory(settings.model_directory ?? '');
      if (!path) return;
      movingModels = true;
      modelMoveProgress = null;
      await api.setModelDirectory(path);
      await refresh();
    } catch (error) {
      reportError($t('app.error.moveModelFolder'), error);
    } finally {
      movingModels = false;
      modelMoveProgress = null;
      await maybeAutoStart();
    }
  }

  async function resetModelFolder(): Promise<void> {
    if (movingModels || workLocked || activeDownloads.length > 0) return;
    clearActionError();
    try {
      movingModels = true;
      modelMoveProgress = null;
      await api.resetModelDirectory();
      await refresh();
    } catch (error) {
      reportError($t('app.error.resetModelFolder'), error);
    } finally {
      movingModels = false;
      modelMoveProgress = null;
      await maybeAutoStart();
    }
  }

  let updateNoticeVisible = false;
  const {
    engineDialogOpen,
    engineActionBusy,
    engineRefreshingCatalog,
    engineError,
    engineVerifiedBackend,
    handleEngineStatus,
    refreshEngineCatalogList,
    openEngineManager,
    closeEngineManager,
    clearEngineError,
    downloadEngine,
    cancelEngineDownload,
    activateEngine,
    verifyInstalledEngine,
    deleteEngine,
    importEngineFromFile,
  } = createEngineManager({
    api,
    getSnapshot: () => snapshot,
    refresh,
    onSnapshot: (next) => {
      snapshot = next;
    },
  });
  $: engineOffer = recommendedEngineOffer(snapshot.engines, settings, $t);

  const {
    linuxMenuBusy,
    acceptLinuxMenu,
    removeLinuxMenu,
    dismissLinuxMenu,
    dismissGpuDownloadNotice,
  } = createHostNotices({
    getSnapshot: () => snapshot,
    onSnapshot: (next) => {
      snapshot = next;
    },
    reportError,
  });

  let consentPath = '';
  let consentRequest = 0;
  $: if (!workLocked && settings.custom_model_path !== consentPath) {
    consentPath = settings.custom_model_path;
    void refreshCheckpointConsent(consentPath);
  }

  async function refreshCheckpointConsent(path: string): Promise<void> {
    const request = ++consentRequest;
    if (!path || path.toLowerCase().endsWith('.safetensors')) return;
    updateSettings({ allow_unsafe_pickle_model: false });
    try {
      const allowed = await api.checkpointConsent(path);
      if (request === consentRequest && settings.custom_model_path === path) {
        if (workLocked) consentPath = '';
        else updateSettings({ allow_unsafe_pickle_model: allowed });
      }
    } catch {
      if (request === consentRequest && settings.custom_model_path === path) {
        if (workLocked) consentPath = '';
        else updateSettings({ allow_unsafe_pickle_model: false });
      }
    }
  }

  async function changeCheckpointConsent(allow: boolean): Promise<void> {
    const path = settings.custom_model_path;
    const request = ++consentRequest;
    try {
      const allowed = await api.checkpointConsent(path, allow);
      if (request === consentRequest && settings.custom_model_path === path)
        updateSettings({ allow_unsafe_pickle_model: allowed });
    } catch (error) {
      if (request === consentRequest && settings.custom_model_path === path) {
        updateSettings({ allow_unsafe_pickle_model: false });
        reportError($t('app.error.saveCheckpointConsent'), error);
      }
    }
  }

  function selectCustomModel(path: string): void {
    const models = customModels(settings);
    if (!models.some((model) => model.path === path)) {
      models.push({ path, name: defaultCustomModelName(path) });
    }
    if (
      !applyEnhance({
        selected_model_id: '__custom__',
        ...(settings.task === 'video' && settings.selected_video_model_id !== 'frame_by_frame'
          ? { selected_video_model_id: 'frame_by_frame' }
          : {}),
        custom_model_path: path,
        custom_models: models,
        allow_unsafe_pickle_model: false,
        quality: 'custom',
        ...(restoring ? { fix_stages: [], fixes: [] } : {}),
      })
    ) {
      return;
    }
    if (consentPath === path) void refreshCheckpointConsent(path);
    libraryOpen = false;
    termsAccepted = {};
  }

  function renameCustomModel(path: string, name: string): void {
    updateSettings({
      custom_models: customModels(settings).map((model) =>
        model.path === path
          ? { ...model, name: name.trim() || defaultCustomModelName(path) }
          : model,
      ),
    });
  }

  async function chooseCustomModel(): Promise<void> {
    clearActionError();
    const path = await api.chooseCustomModel().catch((error) => {
      reportError($t('app.error.chooseModel'), error);
      return null;
    });
    if (path) selectCustomModel(path);
  }

  function availablePhotoBundlesForDevice(): CatalogVideoModel[] {
    return listedPhotoModels(snapshot.catalog, 'upscale', snapshot.engine?.features ?? []).filter(
      (bundle) =>
        !photoModelUnavailable(bundle, snapshot.engine, snapshot.capabilities, settings.device_id, {
          plan: photoPlans[bundle.model_id],
          liveAvailableRam: runBusy ? 0 : snapshot.runtime.live_system_ram_available,
        }),
    );
  }

  function availableVideoBundlesForDevice(): CatalogVideoModel[] {
    return videoModelsForJob(snapshot.catalog, 'video', 'upscale').filter(
      (bundle) => !videoAvailable[bundle.model_id],
    );
  }

  function useVideoModelForJob(model: CatalogVideoModel | undefined): void {
    if (!model) return;
    const presetKind = qualitySlot(activeQuality);
    const presetBundle = chooseVideoBundleForPreset(
      availableVideoBundlesForDevice(),
      presetKind,
      presetDevice,
      snapshot.capabilities.system_ram_total,
    );
    const scales = model.scales?.length ? model.scales : undefined;
    const nextScale = scales
      ? scales.includes(settings.output_scale)
        ? settings.output_scale
        : scales[0]
      : Math.min(4, Math.max(2, settings.output_scale));
    if (
      !applyEnhance({
        selected_video_model_id: model.model_id,
        quality: presetBundle?.model_id === model.model_id ? presetKind : 'custom',
        output_scale: nextScale,
        ...(keepsSteps(model) && settings.video_target_resolution
          ? { video_target_resolution: 0 }
          : {}),
      })
    ) {
      return;
    }
    termsAccepted = {};
    libraryOpen = false;
  }

  /** Kandinsky ImageSR for this job: an upscale model of a photo, Same size included. */
  function usePhotoModelForJob(model: CatalogVideoModel | undefined): void {
    if (!model) return;
    const presetKind = qualitySlot(activeQuality);
    const presetBundle = choosePhotoBundleForPreset(
      availablePhotoBundlesForDevice(),
      presetKind,
      presetDevice,
      snapshot.capabilities.system_ram_total,
    );
    if (
      !applyEnhance({
        selected_model_id: model.model_id,
        task: 'upscale',
        quality: presetBundle?.model_id === model.model_id ? presetKind : 'custom',
        allow_unsafe_pickle_model: false,
        output_scale: restoring ? 1 : Math.min(4, Math.max(1, settings.output_scale)),
      })
    ) {
      return;
    }
    upscalerBeforeSameSize = '';
    termsAccepted = {};
    libraryOpen = false;
  }

  /** Switch Upscale Method between classical faithful/frame-by-frame and Redraw · AI / Video AI. */
  function setUpscaleMethod(method: 'faithful' | 'generative', preserveSize = false): void {
    if (refusedWhileLocked() || !settings.task || settings.task === 'edit') return;
    const targetQuality = qualitySlot(activeQuality);
    if (method === 'generative') {
      const inRedraw =
        settings.task === 'video'
          ? usingTemporalVideo
          : availablePhotoBundlesForDevice().some(
              (bundle) => bundle.model_id === settings.selected_model_id,
            );
      picksBeforeRedraw =
        !inRedraw && sessionPicks !== NO_PICKS && activeQuality === targetQuality
          ? { picks: sessionPicks, quality: targetQuality }
          : inRedraw
            ? picksBeforeRedraw
            : null;
      if (settings.task === 'video') {
        const bundle = chooseVideoBundleForPreset(
          availableVideoBundlesForDevice(),
          targetQuality,
          presetDevice,
          snapshot.capabilities.system_ram_total,
        );
        if (!bundle) return;
        if (
          !applyEnhance({
            video_task: 'upscale',
            selected_video_model_id: bundle.model_id,
            quality: targetQuality,
            output_scale: Math.min(4, Math.max(2, settings.output_scale)),
          })
        ) {
          return;
        }
        termsAccepted = {};
        return;
      }
      const bundle = choosePhotoBundleForPreset(
        availablePhotoBundlesForDevice(),
        targetQuality,
        presetDevice,
        snapshot.capabilities.system_ram_total,
      );
      if (!bundle) return;
      if (
        !applyEnhance({
          selected_model_id: bundle.model_id,
          task: 'upscale',
          quality: targetQuality,
          allow_unsafe_pickle_model: false,
          output_scale: restoring ? 1 : Math.min(4, Math.max(1, settings.output_scale)),
        })
      ) {
        return;
      }
      upscalerBeforeSameSize = '';
      termsAccepted = {};
      return;
    }
    // Switching back to Faithful (photo) or Per frame (video): restore the active Preset's classical
    // model; after a Redraw model pick (custom), the preset that was in use before it.
    const faithfulQuality =
      activeQuality === 'custom' && lastPresetQuality ? lastPresetQuality : targetQuality;
    let switchedTask = false;
    if (chosenPhotoModel && settings.output_scale === 1) {
      const open = currentOpenMedia();
      if (open?.own_settings) {
        reportIncompatibleOwnSettings('task', open);
        return;
      }
      const prevTop = settingsHistory.past.at(-1);
      setTask('denoise');
      switchedTask = settingsHistory.past.at(-1) !== prevTop;
    }
    if (
      picksBeforeRedraw &&
      sessionPicks === picksBeforeRedraw.picks &&
      activeQuality === picksBeforeRedraw.quality
    ) {
      // Nothing changed the preset or the picks inside Redraw: the picks come back with it.
    } else {
      sessionPicks = clearedOn(sessionPicks, { type: 'quality' });
    }
    picksBeforeRedraw = null;
    resolveRecipe(
      { quality: faithfulQuality },
      { keepScale: true, preserveSize, coalesceHistory: switchedTask },
    );
  }

  function selectPrimaryModel(modelId: string): void {
    const model = snapshot.catalog.models.find((candidate) => candidate.model_id === modelId);
    if (restoring && model) {
      const fix = fixesOf(model).find(
        (entry): entry is Exclude<FixKind, 'faces'> => entry !== 'faces',
      );
      if (fix) {
        if (
          !applyEnhance({
            selected_model_id: modelId,
            ...(settings.task === 'video' && settings.selected_video_model_id !== 'frame_by_frame'
              ? { selected_video_model_id: 'frame_by_frame' }
              : {}),
            fix_stages: [{ fix, model_id: modelId }],
            fixes: [fix],
            halo: model.recommended_halo,
            output_scale: 1,
            allow_unsafe_pickle_model: false,
            quality: 'custom',
          })
        ) {
          return;
        }
        termsAccepted = {};
        return;
      }
    }
    if (
      !applyEnhance({
        selected_model_id: modelId,
        ...(settings.task === 'video' && settings.selected_video_model_id !== 'frame_by_frame'
          ? { selected_video_model_id: 'frame_by_frame' }
          : {}),
        output_scale: restoring
          ? 1
          : model
            ? Math.min(model.native_scale, Math.max(2, settings.output_scale))
            : settings.output_scale,
        // As the presets do: some models need a wider overlap between tiles.
        halo: model ? model.recommended_halo : settings.halo,
        allow_unsafe_pickle_model: false,
        quality: 'custom',
      })
    ) {
      return;
    }
    termsAccepted = {};
  }

  /** A preset, recipe or workflow changes the settings, which a run locks: nothing of it is
   *  applied then (not even which recipe Update would save to), and the lock says why. */
  function refusedWhileLocked(): boolean {
    if (settingsLocked)
      reportError($t('app.error.settingsLockedTitle'), '', { message: lockReason });
    return settingsLocked;
  }

  function applyPreset(kind: 'quick' | 'best', preserveSize = false): void {
    if (refusedWhileLocked()) return;
    if (settings.task === 'edit') {
      reportError($t('app.error.noPresetForEditTitle'), '', {
        message: $t('app.error.noPresetForEditBody'),
      });
      return;
    }
    if (!settings.task) {
      reportError($t('app.error.chooseTaskTitle'), '', {
        message: $t('app.error.chooseTaskBody'),
      });
      return;
    }
    upscalerBeforeSameSize = '';
    lastAppliedRecipeId = '';
    // Every press, also on the pressed segment, forgets the picks.
    sessionPicks = clearedOn(sessionPicks, { type: 'quality' });
    // In Video AI mode, Quick picks FlashVSR v1.1 and Best picks hardware-sized SeedVR2.
    // When no temporal video model fits this hardware, fall through to frame-by-frame.
    if (usingTemporalVideo) {
      const bundle = chooseVideoBundleForPreset(
        availableVideoBundlesForDevice(),
        kind,
        presetDevice,
        snapshot.capabilities.system_ram_total,
      );
      if (bundle) {
        applyEnhance({
          quality: kind,
          selected_video_model_id: bundle.model_id,
        });
        termsAccepted = {};
        return;
      }
    }
    // In Redraw · AI (Kandinsky) mode, keep Kandinsky (Q8 vs BF16 by hardware) and update all fix models.
    if (chosenPhotoModel) {
      const bundle = choosePhotoBundleForPreset(
        availablePhotoBundlesForDevice(),
        kind,
        presetDevice,
        snapshot.capabilities.system_ram_total,
      );
      const appliedSuggestion = snapshot.runtime.autopilot?.applied;
      const selectedPhotoId = snapshot.media.find((media) => media.selected)?.id;
      const fix_stages = settings.fix_stages.map((selection) => {
        if (suggestionHolds(selection, appliedSuggestion, selectedPhotoId)) return selection;
        return {
          ...selection,
          model_id:
            chooseFixModel(
              snapshot,
              selection.fix,
              kind,
              settings.preset_pins,
              presetDevice,
              settings.content,
            )?.model_id ?? '',
        };
      });
      applyEnhance({
        quality: kind,
        ...(bundle ? { selected_model_id: bundle.model_id } : {}),
        fix_stages,
        fixes: fix_stages.map((selection) => selection.fix),
      });
      termsAccepted = {};
      return;
    }
    // Keep the current size: Quick and Best choose the upscaler and every fix model.
    resolveRecipe({ quality: kind }, { keepScale: true, preserveSize });
  }

  async function runDownload(
    target: CatalogModel | CatalogVideoModel | EditModel | undefined = currentDownloadTarget,
    accepted?: boolean,
    options?: { fromLibrary?: boolean },
  ): Promise<void> {
    if (
      hasEditPreview &&
      target &&
      editModels.some((model) => model.model_id === target.model_id)
    ) {
      const results = await refreshEditMemory();
      const result = results?.find((entry) => entry.model_id === target.model_id);
      if (!result?.plan) {
        reportError($t('app.edit.checkDownloadFailed'), '', {
          message: result?.message || $t('app.edit.blockCannotCheckMemory'),
        });
        return;
      }
    }
    return modelDownloads.runDownload(target, accepted, options);
  }

  function makeStartInput(
    ids: string[],
    task: TaskKind,
    batchMode: boolean,
    videoRange: FrameRange | null = null,
    current: UiSettings = settings,
    preserveOutputFormat = false,
  ): StartBatchInput {
    return buildStartInput(current, {
      mediaIds: ids,
      task,
      batchMode,
      videoRange,
      hasAudio: audioHasSource,
      catalog: snapshot.catalog,
      capabilities: snapshot.capabilities,
      recipeName: snapshot.recipes.find((recipe) => activeRecipeIds.has(recipe.id))?.name ?? '',
      preserveOutputFormat,
    });
  }

  // The preview patch (spec section 3). The pane owns where the frame is and reports moves;
  // here the plan and the settings turn into requests for the host, which decides whether to run.
  let patchRegions: Record<string, PatchRegion> = {};
  let patchFrames: Record<string, number> = {};
  let patchPending: Record<PatchSlot, boolean> = { a: false, b: false };
  let patchErrors: Record<PatchSlot, string> = { a: '', b: '' };
  const patchPendingStore = writable(patchPending);
  const patchErrorsStore = writable(patchErrors);
  patchPendingStore.subscribe((value) => (patchPending = value));
  patchErrorsStore.subscribe((value) => (patchErrors = value));
  const previewSquare: PreviewSquare = new PreviewSquare({
    isOpen: () => Boolean(patchOwnerId),
    patchState: (slot) => snapshot.runtime.patches?.[slot],
    setPending: patchPendingStore.set,
    setErrors: patchErrorsStore.set,
    // Keep the settle effect's legacy invalidations at the same writes to these records.
    onWantedKeyChange: () => (patchWantedKey = previewSquare.patchWantedKey),
    onAnsweredKeyChange: () => (patchAnsweredKey = previewSquare.patchAnsweredKey),
    onSettleTimersChange: () => (patchSettleTimers = previewSquare.patchSettleTimers),
  });
  let { patchWantedKey, patchAnsweredKey, patchSettleTimers } = previewSquare;
  function setPatchPending(slot: PatchSlot, pending: boolean): void {
    previewSquare.setPatchPending(slot, pending);
  }
  $: for (const slot of ['a', 'b'] as const) {
    const state = snapshot.runtime.patches?.[slot]?.state;
    if (
      patchSettleTimers[slot] &&
      patchWantedKey[slot] === patchAnsweredKey[slot] &&
      (state === 'running' || state === 'ready' || state === 'stale' || state === 'failed')
    ) {
      clearTimeout(patchSettleTimers[slot]);
      patchSettleTimers[slot] = undefined;
      setPatchPending(slot, false);
    }
  }
  // Two models: the library's candidate for one slot of the plan, shown as variant B. `fix` is
  // the fix it replaces, or `upscale` for the size step. It outlives a running job, which only
  // hides the patch, and ends with Done, Use B, or when the plan no longer has that slot.
  let patchBPick: PatchReplace | null = null;
  let suggestionPick: SuggestionPick | null = null;
  let patchSide: PatchSlot = 'a';
  const patchSeen = { pick: '' };
  // The preview is a tool that is opened and left: it is window state, never saved. Offered for
  // photos and for frame-by-frame videos (temporal video models use section clip preview instead).
  let patchOwnerId = '';
  function isPatchOnNow(): boolean {
    return Boolean(patchOwnerId && patchOwnerId === selectedMedia?.id && mediaMatchesTask);
  }
  $: patchOn = Boolean(patchOwnerId && patchOwnerId === selectedMedia?.id && mediaMatchesTask);
  $: patchShown = patchOn;
  $: patchRunningMediaId =
    patchOwnerId &&
    (['a', 'b'] as const).some(
      (slot) =>
        snapshot.runtime.patches?.[slot]?.media_id === patchOwnerId &&
        snapshot.runtime.patches[slot].state === 'running',
    )
      ? patchOwnerId
      : '';
  let patchSettling = false;
  $: patchAvailable =
    Boolean(snapshot.engine?.features.includes('patch_preview')) &&
    (settings.task === 'upscale' || settings.task === 'denoise' || settings.task === 'video') &&
    !patchSettling;
  // An image sequence waits for its playback copy before the square on a frame is enabled (W-20).
  $: patchSequence = Boolean(
    patchAvailable &&
    selectedMedia?.kind === 'video' &&
    selectedMedia.image_sequence &&
    !isSequenceProxyReady(selectedMedia) &&
    settings.task === 'video' &&
    !usingTemporalVideo,
  );
  // The file the patch is cut from.
  $: patchMedia =
    patchAvailable &&
    (selectedMedia?.kind === 'image' ||
      (selectedMedia?.kind === 'video' &&
        settings.task === 'video' &&
        !usingTemporalVideo &&
        !patchSequence))
      ? selectedMedia
      : undefined;
  $: patchJobBusy =
    Boolean(snapshot.runtime.active_job_id) ||
    startingJob ||
    snapshot.jobs.some((job) => job.status === 'queued' || job.status === 'starting');
  // A job that starts or waits, removing the owner, a task without the preview, or painting ends
  // it. Opening Compare keeps the square state so returning to Preview restores it.
  $: if (
    patchOwnerId &&
    (patchJobBusy ||
      !snapshot.media.some((media) => media.id === patchOwnerId) ||
      (patchOn && (!patchAvailable || paintingRepair)))
  ) {
    closePatch();
  }
  // The section preview of a video: window state like the preview on a photo, never saved. It
  // is offered for a video of a known frame count and rate (the host runs a range of frames), in
  // Upscale or Restore with a video model. The open range and its job belong to the video
  // that opened the preview, even when the viewer shows another file.
  let sectionOwnerId = '';
  $: sectionOwnerSelected = Boolean(sectionOwnerId && sectionOwnerId === selectedMedia?.id);
  $: sectionOn = sectionOwnerSelected && sectionOffered && !otherJobBusy;
  let sectionRanges: Record<string, SectionRange> = {};
  let sectionRun: SectionRun | null = null;
  /** The clip on show: made by `jobId` from the settings and range of `key`, starting `offset` seconds into the video. */
  let sectionClip: SectionClip | null = null;
  /** What the plan and the range say now: a clip made from anything else is out of date. */
  function sectionKeyFor(media: MediaItem, range: SectionRange, current: UiSettings): string {
    return JSON.stringify([
      makeStartInput([media.id], current.task as TaskKind, false, null, current),
      range,
    ]);
  }
  const sectionPreview = createSectionPreview({
    getSnapshot: () => snapshot,
    getSettings: () => settings,
    getSelectedMedia: () => selectedMedia,
    getStartingJob: () => startingJob,
    setStartingJob: (value) => (startingJob = value),
    getPreparing: () => preparing,
    getCanPrepare: () => canPrepare,
    getDownloads: () => downloads,
    getShown: () =>
      Boolean(sectionOwnerId && sectionOwnerId === selectedMedia?.id && sectionOffered),
    getRanges: () => sectionRanges,
    getRun: () => sectionRun,
    setRun: (next) => (sectionRun = next),
    getClip: () => sectionClip,
    setClip: (next) => (sectionClip = next),
    getSectionRunning: () => sectionRunning,
    sectionKeyFor,
    makeStartInput,
    downloadModels,
    waitForPlan: async () => {
      await tick();
      await planClient.settled();
      await tick();
    },
    keepBenchmarkModelsUsed,
    refresh,
    reportError,
    api: {
      startJobs: async (input) => {
        if (api.isTauri()) {
          const settled = await mediaSettingsWrites.settle(input.media_ids);
          if (!settled.ok) {
            throw settled.error ?? new Error($t('app.error.saveSettings'));
          }
        }
        return api.startJobs(input);
      },
      cancelJobsForMedia: (mediaId) => api.cancelJobsForMedia(mediaId),
    },
  });
  $: sectionOffered = sectionPreview.isOffered(selectedMedia, settings);
  $: sectionJob = sectionPreview.jobFor(sectionRun, snapshot);
  $: sectionClipRow = sectionPreview.clipRowFor(sectionRun, sectionJob, sectionClips);
  $: sectionAwaitsClip = sectionPreview.awaitsClip(
    sectionRun,
    sectionJob,
    sectionClipRow,
    bulkLoadedKey,
    desiredBulkKey,
  );
  $: sectionRunning = sectionPreview.isRunning(
    sectionRun,
    sectionJob,
    sectionClipRow,
    sectionAwaitsClip,
  );
  $: otherJobBusy = sectionPreview.isOtherJobBusy(sectionRun, snapshot, startingJob);
  // The row of the preview's own job may reach the list after the start has answered.
  $: if (sectionRun && !sectionRun.jobId && !startingJob) {
    const next = sectionPreview.resolveJobId(sectionRun, snapshot);
    if (next) sectionRun = next;
  }
  $: if (sectionRun && sectionClipRow && sectionClip?.jobId !== sectionClipRow.job_id) {
    sectionClip = sectionPreview.clipFromRow(
      sectionRun,
      sectionClipRow,
      snapshot.media.find((media) => media.id === sectionRun?.mediaId),
    );
  }
  $: sectionFailure = sectionPreview.failureFor(sectionRun, sectionJob);
  $: sectionKeyNow = sectionPreview.keyNow(
    sectionOn,
    sectionClip,
    selectedMedia,
    sectionRanges,
    settings,
  );
  $: sectionOpenClip = sectionPreview.openClipFor(sectionClip, selectedMedia);
  $: sectionRangeNow = sectionPreview.rangeFor(sectionRanges, selectedMedia);
  $: sectionState = sectionPreview.stateFor({
    hasNothingToRun,
    nothingToRunReason,
    sectionRunning,
    snapshot,
    sectionRun,
    sectionFailure,
    sectionOpenClip,
    sectionKeyNow,
    canPrepare,
    downloads,
    sectionRangeNow,
    selectedMedia,
    startSeconds: $startSeconds,
  });

  const startSection = (): Promise<void> =>
    offline && canPrepare && downloads.stages.length > 0
      ? Promise.resolve()
      : sectionPreview.start();
  const stopSection = (): Promise<void> => sectionPreview.stop();
  function closeSection(): void {
    sectionOwnerId = '';
    sectionPreview.end();
  }
  let sectionWasOn = false;
  function restoreStatusAfterPreview(): void {
    livePreviewWarning = '';
    panelNote = '';
    downloadedNote = '';
    if (
      !snapshot.runtime.active_job_id &&
      (snapshot.runtime.status_title === 'Model ready' ||
        snapshot.runtime.status_title === $t('statusBar.status.modelReady') ||
        runtimeIsSectionOutcome)
    ) {
      snapshot = {
        ...snapshot,
        runtime: {
          ...snapshot.runtime,
          status_title: $t('statusBar.status.ready'),
          status_detail: '',
        },
      };
    }
  }
  $: if (!sectionOwnerId) {
    if (sectionWasOn) {
      sectionWasOn = false;
      restoreStatusAfterPreview();
    }
  } else {
    sectionWasOn = true;
  }
  $: if (
    sectionOwnerId &&
    (!snapshot.media.some((media) => media.id === sectionOwnerId) ||
      otherJobBusy ||
      (sectionOwnerSelected && mediaMatchesTask && !sectionOffered) ||
      (!sectionOwnerSelected && !sectionRun))
  ) {
    closeSection();
  }
  let offline = typeof navigator !== 'undefined' && navigator.onLine === false;
  let patchDownloadToken = 0;
  let patchPreparing = false;
  let patchPreparingIds: string[] = [];
  let patchDownloadArmed = false;
  let patchDownloadArmedKey = '';
  $: patchPlan = patchPlanEntries(plan, settings);
  $: patchDownloads = patchPendingDownloads({
    plan,
    snapshot,
    primaryParams: settings.primary_params,
    patchBPick,
    suggestionPick,
    patchAnswerA,
    patchAnswerB,
    kept: $keptDownloadBytes,
    termsAccepted,
  });
  $: patchNeedsDownload =
    patchDownloads.targets.length > 0 && !patchDownloads.hasManualOrTermsMissing;
  $: patchDownloadSize = patchDownloads.sizeLabel;
  $: patchPendingDownloadSummary = patchNeedsDownload
    ? {
        targetsCount: patchDownloads.targets.length,
        fileCount: patchDownloads.fileCount,
        onlyTaef1: patchDownloads.onlyTaef1,
        resumable: patchDownloads.resumable,
        singleName: patchDownloads.singleName,
        sizeLabel: patchDownloads.sizeLabel,
        tooltip: patchDownloads.tooltip,
      }
    : null;
  // The request belongs to the photo that owns the preview: browsing another file keeps it.
  $: patchDownloadRequestKey = JSON.stringify({
    mediaId: patchOwnerId,
    task: settings.task,
    plan: patchPlan.map((entry) => [entry.key, entry.modelId]),
    taef1: Boolean(settings.primary_params?.fast_preview_decoder),
    b: patchBPick ? `${patchBPick.fix}|${patchBPick.model_id}` : '',
    s: suggestionPick ? `${suggestionPick.planId}|${(suggestionPick.offers ?? []).join(',')}` : '',
  });
  $: if (patchDownloadArmed && patchDownloadRequestKey !== patchDownloadArmedKey) {
    patchDownloadArmed = false;
    previewSquare.patchForceNext = false;
  }
  $: patchMatchingDownloads = (() => {
    const relevantIds = new Set<string>([
      ...patchDownloads.targets.map((target) => target.model_id),
      ...patchPreparingIds,
    ]);
    return activeDownloads.filter((item) => relevantIds.has(item.model_id));
  })();
  $: patchDownloading = patchMatchingDownloads.length > 0 || patchPreparing;
  $: patchDownloadProgress = (() => {
    if (!patchOn || !patchDownloading) return null;
    const source = patchMatchingDownloads;
    const verifying = source.length > 0 && source.every((item) => item.phase === 'verifying');
    const preparingOnly = source.length > 0 && source.every((item) => item.phase === 'preparing');
    let percent = 0;
    if (source.length > 0) {
      let done = 0;
      let total = 0;
      let pctSum = 0;
      let unknown = false;
      for (const item of source) {
        const size = item.total_bytes || modelDownloadSize(snapshot, item.model_id) || 0;
        if (size > 0) {
          total += size;
          done += Math.min(size, item.downloaded_bytes ?? (size * item.progress) / 100);
        } else {
          unknown = true;
        }
        pctSum += item.progress;
      }
      percent = !unknown && total > 0 ? (done / total) * 100 : pctSum / source.length;
    } else if (patchPreparing && downloadStatus) {
      percent = downloadStatus.percent;
    }
    const rounded = Math.max(0, Math.min(100, Math.round(percent)));
    const totalTargets = Math.max(
      patchPreparingIds.length,
      patchDownloads.targets.length,
      source.length,
      1,
    );
    const doneTargets =
      patchPreparingIds.length > 1
        ? patchPreparingIds.filter(
            (id) =>
              !patchDownloads.targets.some((target) => target.model_id === id) &&
              !source.some((item) => item.model_id === id),
          ).length
        : 0;
    const currentTarget = Math.min(totalTargets, doneTargets + 1);
    const started =
      rounded > 0 ||
      verifying ||
      preparingOnly ||
      source.some((item) => (item.downloaded_bytes ?? 0) > 0 || item.progress > 0);
    return {
      phase: verifying
        ? ('verifying' as const)
        : preparingOnly
          ? ('preparing' as const)
          : ('downloading' as const),
      percent: rounded,
      started,
      current: currentTarget,
      total: totalTargets,
    };
  })();
  $: patchPreferredSize = normalizePatchSize(settings.preview_patch_size);
  $: primaryPhotoBundle = plan.find((stage) => stage.role === 'primary')?.photoModel;
  let heldPatchMemoryLimit: PreviewPatchSize | null = null;
  $: patchIsRunningNow =
    snapshot.runtime.patches?.a?.state === 'running' ||
    snapshot.runtime.patches?.b?.state === 'running';
  $: computedPatchMemoryLimit = (() => {
    if (!patchMedia || patchMedia.width <= 0 || patchMedia.height <= 0) return null;
    const models = [primaryPhotoBundle, patchBBundle].filter((model): model is CatalogVideoModel =>
      Boolean(model),
    );
    if (!models.length) return null;
    const limited = memoryLimitedPatchSizeFor({
      preferredSize: patchPreferredSize,
      imageWidth: patchMedia.width,
      imageHeight: patchMedia.height,
      outputScale: settings.output_scale || 4,
      precision: settings.precision,
      deviceId: activeDevice?.id ?? '',
      capabilities: snapshot.capabilities,
      liveAvailableRam: runBusy ? 0 : snapshot.runtime.live_system_ram_available,
      models,
    });
    return limited < patchPreferredSize ? limited : null;
  })();
  $: if (!patchIsRunningNow) {
    heldPatchMemoryLimit = computedPatchMemoryLimit;
  }
  $: patchMemoryLimitedSize =
    heldPatchMemoryLimit !== null && heldPatchMemoryLimit < patchPreferredSize
      ? heldPatchMemoryLimit
      : null;
  $: activePatchBundle =
    patchCompare && patchSide === 'b' && patchBBundle ? patchBBundle : primaryPhotoBundle;
  $: patchKandinskyTileScale =
    activePatchBundle && activePatchBundle.family === 'kandinsky_imagesr_2'
      ? settings.output_scale || 4
      : null;
  function selectPatchSize(size: PreviewPatchSize): void {
    void setPreference('preview_patch_size', normalizePatchSize(size));
  }
  $: patchRegion = patchMedia ? (patchRegions[patchMedia.id] ?? null) : null;
  $: patchFrame = patchMedia?.kind === 'video' ? (patchFrames[patchMedia.id] ?? 0) : -1;
  $: patchActive = isPatchActive({
    patchAvailable,
    patchOn,
    patchJobBusy,
    speedProbeState: snapshot.runtime.speed_probe?.state,
    patchMedia,
    patchPlan,
    suggestionPick,
    patchRegion,
    paintingRepair,
    planStatus: $planState.status,
  });
  $: patchEstimateSeconds = patchEstimateSecondsFor({
    patchActive,
    patchMedia,
    patchRegion,
    startSeconds: $startSeconds,
    usingTemporalVideo,
  });
  // A step's parameters while its slider moves (Low light): the patch follows them, nothing
  // is saved. A job that starts ends the draft.
  let stepDraft: StepDraft | null = null;
  function previewStepParams(step: string, params: Record<string, unknown> | null): void {
    stepDraft = params ? { step, params } : null;
  }
  $: if (patchJobBusy) stepDraft = null;
  $: draftSettings = draftSettingsFor(settings, stepDraft);
  $: patchStageLimit = patchStageLimitFor(plan, stepDraft);
  // A moving slider asks only once the stage it moves is finished for this photo and position
  // (the photo is analysed) and the request before it is answered: the host takes a stage that
  // is still running for a stage to run again. The answer lets the latest request go out.
  $: patchDragReady = patchDragReadyFor({
    patches: snapshot.runtime.patches,
    patchMedia,
    patchRegion,
    patchStageLimit,
  });
  $: patchInput = patchInputFor({
    patchActive,
    patchMedia,
    draftSettings,
    task: settings.task as TaskKind,
    audioHasSource,
    capabilities: snapshot.capabilities,
  });
  // While the plan is worked out again nothing changes: the picture on screen stays and no
  // request goes out for a plan that is about to be replaced.
  // While browsing another file, the owner keeps its requests and the host keeps answering.
  // On return, wait for its plan instead of dropping the in-flight request for the old plan.
  let patchSuspended = false;
  $: if (patchOwnerId && !patchOn) {
    patchSuspended = true;
  } else if ($planState.status !== 'loading') {
    patchSuspended = false;
    const taef1Installed = (snapshot.catalog.step_downloads ?? []).some(
      (entry) => entry.model_id === TAEF1_MODEL_ID && entry.installed,
    );
    const needsTaef1Bit =
      bundleUsesTaef1(primaryPhotoBundle?.model_id, snapshot, draftSettings.primary_params) ||
      (patchBPick?.fix === 'upscale' &&
        bundleUsesTaef1(patchBPick.model_id, snapshot, draftSettings.primary_params));
    const installed = `${plan.map((stage) => (stage.installed ? '1' : '0')).join('')}${
      needsTaef1Bit ? (taef1Installed ? '1' : '0') : ''
    }`;
    const sync = patchSyncPlanFor({
      installed,
      seenPick: patchSeen.pick,
      patchBPick,
      suggestionPick,
      catalog: snapshot.catalog,
      patchInput,
      patchMedia,
      patchRegion,
      patchFrame,
      patchPlan,
      patchStageLimit,
      patchDragReady,
    });
    patchSeen.pick = sync.pickKey;
    syncPatch('a', sync.a.request, sync.a.installed, sync.a.renewed, sync.a.dragReady);
    syncPatch('b', sync.b.request, sync.b.installed, sync.b.renewed, sync.b.dragReady);
  } else if (!patchSuspended) {
    // The plan of a newer change is being worked out: what waits for its delay, and what was
    // sent before, belongs to the settings that are going away.
    holdPatch('a');
    holdPatch('b');
  }
  function holdPatch(slot: PatchSlot): void {
    previewSquare.holdPatch(slot);
  }
  function patchSlotStage(fix: string): PlanStage | undefined {
    return patchSlotStageFor(plan, fix);
  }
  $: patchBModel = patchBModelFor(snapshot.catalog, patchBPick);
  // A photo bundle (Kandinsky ImageSR) can be B for the size step too.
  $: patchBBundle = patchBBundleFor(snapshot.catalog, patchBPick);
  $: patchBName = patchBNameFor(patchBModel, patchBBundle);
  let patchCompareEnded = '';
  let usingSuggestion = false;
  let patchBInstalledSeen = false;
  // The candidate ends with the plan slot it replaces, its removal after install, or the patch being off.
  $: if (patchBPick && (!patchOwnerId || patchOn)) {
    const installedNow =
      snapshot.catalog.models.some(
        (model) => model.model_id === patchBPick?.model_id && model.installed,
      ) ||
      (patchBPick.fix === 'upscale' &&
        (snapshot.catalog.photo_models ?? []).some(
          (model) => model.model_id === patchBPick?.model_id && model.installed,
        ));
    if (installedNow) patchBInstalledSeen = true;
    if (
      !patchAvailable ||
      (patchBInstalledSeen && !installedNow) ||
      ($planState.status !== 'loading' && !patchSlotStage(patchBPick.fix))
    ) {
      const slotRemoved =
        patchOn &&
        patchAvailable &&
        $planState.status !== 'loading' &&
        !patchSlotStage(patchBPick.fix);
      patchBPick = null;
      patchBInstalledSeen = false;
      if (slotRemoved) patchCompareEnded = $t('app.patch.compareEnded');
    }
  } else if (!patchBPick) {
    patchBInstalledSeen = false;
  }
  $: if (
    suggestionPick &&
    (!patchOwnerId || patchOn) &&
    (!patchAvailable ||
      patchMedia?.id !== suggestionPick.mediaId ||
      ((!snapshot.settings.suggestions ||
        snapshot.runtime.autopilot?.media_id === suggestionPick.mediaId) &&
        !carriesOn(suggestionPick, snapshot.runtime.autopilot)))
  ) {
    const settingsChanged =
      patchOn &&
      patchAvailable &&
      patchMedia?.id === suggestionPick.mediaId &&
      !usingSuggestion &&
      !snapshot.runtime.autopilot?.applied &&
      !carriesOn(suggestionPick, snapshot.runtime.autopilot);
    suggestionPick = null;
    if (settingsChanged) patchCompareEnded = $t('app.patch.compareEnded');
  } else if (
    suggestionPick &&
    (!patchOwnerId || patchOn) &&
    snapshot.runtime.autopilot?.media_id === suggestionPick.mediaId
  ) {
    const next = followAutopilotSuggestionPick(suggestionPick, snapshot.runtime.autopilot);
    if (next !== suggestionPick) suggestionPick = next;
  }
  $: if (!patchBPick && !suggestionPick) patchSide = 'a';
  $: suggestionModelName = suggestionModelNameFor(snapshot, suggestionPick);
  $: patchCompare = patchCompareFor({
    patchBPick,
    patchBModel,
    patchBBundle,
    patchBName,
    getSlotStage: patchSlotStage,
    suggestionPick,
    patchPlan,
    patchAnswerB,
    suggestionModelName,
    snapshot,
  });

  // Shared shell-layout decision for Svelte and CSS (exported via root data attributes).
  $: layout = layoutFor(windowWidth, settings.interface_scale);
  $: compactLayout = layout.compact;
  $: if (typeof document !== 'undefined') {
    document.documentElement.dataset.layout = layout.mode;
    document.documentElement.dataset.mediaTabs = layout.mediaTabs;
  }
  // The key of the row that opened the preview (`noise`, `upscale`), until it closes.
  let patchOpener = '';
  $: patchBackTo = compactLayout && patchOn ? patchRowLabel(patchOpener) : '';

  /** `Back to Noise`: the Enhance page, with focus on the row the preview was opened from. */
  async function backToPatchRow(): Promise<void> {
    const key = patchOpener;
    page = 'enhance';
    await tick();
    if (key === 'upscale') {
      document
        .querySelector<HTMLElement>(
          '[data-upscale-library], button[aria-label="Change the upscaler"], button[aria-label="Change the restore model"]',
        )
        ?.focus();
      return;
    }
    const label = patchRowLabel(key);
    const row = [...document.querySelectorAll('.fix-row')].find(
      (entry) => entry.querySelector('.fix-name')?.textContent?.trim() === label,
    );
    // The value that opened the preview, else the row's checkbox.
    (
      row?.querySelector<HTMLElement>('.fix-value') ?? row?.querySelector<HTMLElement>('input')
    )?.focus();
  }

  function openPatch(): void {
    if (snapshot.runtime.speed_probe?.state === 'running') {
      measurementAnnouncement.set('');
      void api.cancelImproveEstimate().catch(() => {
        measurementAnnouncement.set($t('estimate.improve.couldNotStop'));
      });
    }
    if (!patchMedia || patchOwnerId === patchMedia.id) return;
    if (patchOwnerId) closePatch();
    if (sectionOwnerId) closeSection();
    patchOwnerId = patchMedia.id;
    void queuePatchShown(true);
  }

  let previewMenuOpen = false;
  let previewMenuAnchor: HTMLElement | undefined;
  let previewMenuBtn: HTMLButtonElement | undefined;
  let previewVideoReady = false;
  let previewVideoWaiting = false;
  let previewVideoFailed = false;
  $: previewMediaReason = previewMediaReasonFor(selectedMedia, preparingNote);
  $: squareOffered = isSquareOffered({
    task: settings.task,
    singleFrame: Boolean(shownView.singleFrame),
    patchAvailable,
    patchMedia,
    patchSequence,
  });
  $: sectionOffer = isSectionOffer({
    sectionOffered,
    task: settings.task,
    selectedMedia,
  });
  $: sectionOfferInMenu = sectionOffer && !previewVideoWaiting;
  $: anyPreviewOn = patchOn || sectionOn;
  $: bothPreviewsOffered = squareOffered && sectionOfferInMenu;
  $: squareDisabled = isSquareDisabled({
    patchJobBusy,
    previewMediaReason,
    patchSequence,
    patchPlan,
    suggestionPick: patchOwnerId && !patchOn ? null : suggestionPick,
  });
  $: squareDisabledReason = squareDisabledReasonFor({
    patchJobBusy,
    previewMediaReason,
    patchSequence,
    patchPlan,
    suggestionPick: patchOwnerId && !patchOn ? null : suggestionPick,
  });
  // A section is chosen in the player, and a folder of frames does not play (yet).
  $: sectionSequence = isSectionSequence(selectedMedia);
  $: sectionDisabled = isSectionDisabled({
    otherJobBusy,
    previewMediaReason,
    sectionSequence,
    previewVideoWaiting,
    previewVideoReady,
    hasNothingToRun,
  });
  $: sectionDisabledReason = sectionDisabledReasonFor({
    otherJobBusy,
    previewMediaReason,
    sectionSequence,
    previewVideoWaiting,
    previewVideoReady,
    previewVideoFailed,
    hasNothingToRun,
  });
  $: footPreviewDisabled = isFootPreviewDisabled({
    anyPreviewOn,
    patchOn,
    bothPreviewsOffered,
    patchJobBusy,
    otherJobBusy,
    previewMediaReason,
    squareOffered,
    squareDisabled,
    sectionDisabled,
    patchNeedsDownload,
    patchDownloading,
    offline,
  });
  $: footPreviewTitle = footPreviewTitleFor({
    anyPreviewOn,
    patchOn,
    sectionOn,
    sectionState,
    bothPreviewsOffered,
    patchJobBusy,
    otherJobBusy,
    previewMediaReason,
    squareOffered,
    squareDisabled,
    patchSequence,
    selectedMediaKind: selectedMedia?.kind,
    sectionOffer,
    sectionDisabled,
    sectionDisabledReason,
    patchNeedsDownload,
    patchDownloading,
    patchDownloadSize,
    offline,
  });
  $: if (previewMenuOpen && (!bothPreviewsOffered || anyPreviewOn)) previewMenuOpen = false;

  async function ensurePreviewVisible(): Promise<void> {
    if (compactLayout || mainTab === 'compare') {
      mainTab = 'preview';
      page = 'preview';
      await tick();
    }
  }

  /** `tryOffline`: the user said yes to the download although the window thinks it is offline. */
  async function openSquarePreview(tryOffline = false): Promise<void> {
    if (!squareOffered || squareDisabled) return;
    if (patchNeedsDownload && !patchDownloading && offline && !tryOffline) return;
    const shouldDownload = patchNeedsDownload && !patchDownloading;
    const targets = shouldDownload ? [...patchDownloads.targets] : [];
    await ensurePreviewVisible();
    previewPane?.showPatch();
    await tick();
    if (shouldDownload && targets.length > 0) {
      await downloadPatchTargets(targets, tryOffline);
    }
  }

  /** The paint bar's Preview: the square of the paint, and what it needs downloaded, as the
   * status bar's "Download …, then preview" does (GUI R2 C2-06). */
  async function previewRemovalAndDownload(): Promise<void> {
    const targets = patchNeedsDownload && !offline ? [...patchDownloads.targets] : [];
    await previewRemoval();
    await tick();
    if (targets.length > 0 && patchOn) await downloadPatchTargets(targets);
  }

  // P on a square whose models are not downloaded asks first, with the size (every time).
  let patchDownloadAsk = false;
  function answerPatchDownloadAsk(download: boolean): void {
    patchDownloadAsk = false;
    if (!download) return;
    // A false "offline" (VPNs, WebKitGTK) must not stop it: the host tries and reports a failure.
    void (patchOn ? downloadPatchTargets(undefined, true) : openSquarePreview(true));
  }

  async function openSectionPreview(): Promise<void> {
    if (!sectionOffer || sectionDisabled) return;
    await ensurePreviewVisible();
    previewPane?.showSection();
  }

  async function clickFootPreview(): Promise<void> {
    if (anyPreviewOn) {
      if (patchOn) closePatch();
      if (sectionOn) {
        if (previewPane) previewPane.toggleSection();
        else closeSection();
      }
      previewMenuOpen = false;
      return;
    }
    if (bothPreviewsOffered) {
      previewMenuOpen = !previewMenuOpen;
      return;
    }
    if (squareOffered) {
      await openSquarePreview();
      return;
    }
    if (sectionOffer) {
      await openSectionPreview();
    }
  }

  function previewMenuPointerDown(event: PointerEvent): void {
    if (!previewMenuOpen) return;
    const target = event.target instanceof Node ? event.target : null;
    if (!target || !previewMenuAnchor?.contains(target)) previewMenuOpen = false;
  }

  function previewMenuKeyDown(event: KeyboardEvent): void {
    // Cmd/Ctrl+A outside a text field selected every label of the window (GUI campaign A-17).
    if (isStraySelectAll(event)) {
      event.preventDefault();
      return;
    }
    if (!previewMenuOpen) return;
    if (event.key === 'Escape') {
      previewMenuOpen = false;
      event.preventDefault();
      previewMenuBtn?.focus();
    }
  }

  function closePatch(): void {
    const wasOn = Boolean(patchOwnerId);
    patchDownloadToken += 1;
    patchDownloadArmed = false;
    patchPreparing = false;
    patchPreparingIds = [];
    patchOwnerId = '';
    patchSuspended = false;
    patchOpener = '';
    patchBPick = null;
    patchBInstalledSeen = false;
    suggestionPick = null;
    patchCompareEnded = '';
    previewSquare.patchForceNext = false;
    for (const slot of ['a', 'b'] as const) syncPatch(slot, null, '');
    if (wasOn) {
      restoreStatusAfterPreview();
      void queuePatchShown(false);
    }
  }

  // The host keeps one saved value for the preview. Writes go one after the other and only the
  // newest value is sent once the one before has answered, so a late "false" cannot follow a
  // newer "true".
  let patchWriteNext: boolean | null = null;
  let patchWriteLast: boolean | null = null;
  let patchWriting = false;
  async function queuePatchShown(value: boolean): Promise<void> {
    patchWriteNext = value;
    if (patchWriting) return;
    patchWriting = true;
    try {
      while (patchWriteNext !== null) {
        const next: boolean = patchWriteNext;
        patchWriteNext = null;
        if (next === patchWriteLast) continue;
        patchWriteLast = next;
        await setPreference('preview_patch_shown', next);
      }
    } finally {
      patchWriting = false;
    }
  }

  /** Once, at start: a preview left open is closed, and the two retired Settings values move. */
  async function settlePatchPreferences(): Promise<void> {
    const stored = snapshot.settings;
    if (
      !stored.preview_patch_shown &&
      stored.preview_patch !== 'off' &&
      stored.preview_patch !== 'live'
    ) {
      return;
    }
    // No preview is offered while the old values are being written: a request must not reach the
    // host under `off`, and a mode the user picks meanwhile is theirs.
    patchSettling = true;
    try {
      if (stored.preview_patch_shown) await queuePatchShown(false);
      const mode = snapshot.settings.preview_patch;
      if (mode === 'off') await setPreference('preview_patch', 'manual');
      else if (mode === 'live') await setPreference('preview_patch', 'auto');
    } finally {
      patchSettling = false;
    }
  }

  /** The library's `Try on this photo`: the candidate for the slot the library was opened for. */
  async function tryOnPhoto(model: StageTarget, fix: string, accepted?: boolean): Promise<void> {
    if (!patchMedia || !patchAvailable) return;
    const target = findDownloadModel(snapshot, model.model_id) ?? model;
    if (!target.installed) {
      if (offline || !target.automated_download_allowed) return;
      if (target.terms_acceptance_required) {
        if (accepted) {
          termsAccepted = { ...termsAccepted, [target.model_id]: true };
        } else if (!termsAccepted[target.model_id]) {
          return;
        }
      }
    }
    if (patchOwnerId && patchOwnerId !== patchMedia.id) closePatch();
    patchCompareEnded = '';
    suggestionPick = null;
    patchBInstalledSeen = Boolean(target.installed);
    patchBPick = { slot: 'b', fix, model_id: target.model_id };
    patchSide = 'b';
    libraryOpen = false;
    page = 'preview';
    await tick();
    previewPane?.showPatch();
    if (isPatchOnNow()) patchOpener = fix;
    await tick();
    if (!target.installed) {
      const targets = patchDownloads.targets.length > 0 ? [...patchDownloads.targets] : [target];
      await downloadPatchTargets(targets);
    }
  }

  /** Suggestions' `Preview`: opens slot b with the suggested plan on the strongest place. */
  async function previewSuggestion(plan: AutopilotPlan, offers?: string[]): Promise<void> {
    if (!patchMedia || !patchAvailable || patchJobBusy) return;
    const chosenOffers = offers?.filter(Boolean) ?? [];
    if ((plan.state !== 'suggest' || !plan.change) && chosenOffers.length === 0) return;
    if (patchOwnerId && patchOwnerId !== patchMedia.id) closePatch();
    const baseChange: AutopilotChange = plan.change
      ? {
          ...plan.change,
          fixes: plan.change.fixes ? [...plan.change.fixes] : undefined,
          steps: plan.change.steps ? [...plan.change.steps] : undefined,
        }
      : { fix: '', model_id: '', strength: 1, fixes: [], steps: [] };
    if (chosenOffers.length > 0) {
      const fixes = baseChange.fixes
        ? [...baseChange.fixes]
        : baseChange.fix && baseChange.model_id
          ? [
              {
                fix: baseChange.fix as Exclude<FixKind, 'faces'>,
                model_id: baseChange.model_id,
                strength: baseChange.strength,
              },
            ]
          : [];
      const steps = baseChange.steps ? [...baseChange.steps] : [];
      for (const offer of chosenOffers) {
        if (offer === 'colour' && !fixes.some((entry) => entry.fix === 'colour')) {
          const colourModel = available(snapshot.catalog.models).find(
            (entry) => entry.native_scale === 1 && entry.fixes?.includes('colour'),
          );
          if (colourModel) {
            fixes.push({ fix: 'colour', model_id: colourModel.model_id, strength: 1 });
          }
        } else if (offer === 'repair' && !steps.some((entry) => entry.step === 'repair')) {
          steps.push({ step: 'repair' });
        } else if (offer === 'dereflect' && !steps.some((entry) => entry.step === 'dereflect')) {
          steps.push({ step: 'dereflect' });
        }
      }
      baseChange.fixes = fixes;
      baseChange.steps = steps;
    }
    const place = strongestPlace(plan.regions, baseChange.fix);
    const sameOffers =
      JSON.stringify(suggestionPick?.offers ?? []) === JSON.stringify(chosenOffers);
    if (suggestionPick && suggestionPick.planId === plan.plan_id && sameOffers) {
      page = 'preview';
      await tick();
      previewPane?.showPatch(place);
      return;
    }
    patchCompareEnded = '';
    patchBPick = null;
    suggestionPick = {
      planId: plan.plan_id,
      mediaId: plan.media_id,
      change: baseChange,
      ...(chosenOffers.length > 0 ? { offers: chosenOffers } : {}),
    };
    patchSide = 'b';
    page = 'preview';
    await tick();
    previewPane?.showPatch(place);
  }

  async function focusShowSquare(): Promise<void> {
    await tick();
    previewPane?.focusPatchSquare();
  }

  function useCandidate(): void {
    const pick = patchBPick;
    const model = patchBModel;
    const bundle = patchBBundle;
    patchCompareEnded = '';
    patchBPick = null;
    void focusShowSquare();
    if (pick?.fix === 'upscale' && bundle) {
      usePhotoModelForJob(bundle);
      return;
    }
    if (!pick || !model) return;
    if (pick.fix === 'upscale') useModelForJob(model);
    else rememberFixModel(model, pick.fix as Exclude<FixKind, 'faces'>);
  }

  let patchLinkOffer: 'photo' | 'example' | '';
  $: patchLinkOffer = patchAvailable ? (patchMedia ? 'photo' : 'example') : '';

  $: patchAnswerA = patchAnswer(
    snapshot.runtime.patches?.a,
    patchOn ? patchErrors.a : '',
    patchMedia?.id,
    patchRegion,
  );
  $: patchAnswerB = patchAnswer(
    snapshot.runtime.patches?.b,
    patchOn ? patchErrors.b : '',
    patchMedia?.id,
    patchRegion,
  );

  function syncPatch(
    slot: PatchSlot,
    request: PatchWanted | null,
    installed: string,
    renewed = false,
    dragReady = false,
  ): void {
    previewSquare.syncPatch(slot, request, installed, renewed, dragReady);
  }

  function updatePatch(): void {
    // A move the bar has just reported reaches the requests on the next update of the window.
    void tick().then(() => previewSquare.updatePatch());
  }

  async function downloadPatchTargets(
    explicitTargets?: StageTarget[],
    tryOffline = false,
  ): Promise<void> {
    if ((offline && !tryOffline) || preparing) return;
    const targets = explicitTargets ?? patchDownloads.targets;
    if (!targets.length) return;
    const token = ++patchDownloadToken;
    patchDownloadArmedKey = patchDownloadRequestKey;
    patchDownloadArmed = true;
    patchPreparing = true;
    patchPreparingIds = targets.map((target) => target.model_id);
    let ok = false;
    try {
      ok = await downloadModels(targets, $t('startReasons.verbPreview'));
    } finally {
      if (token === patchDownloadToken) {
        patchPreparing = false;
        patchPreparingIds = [];
      }
    }
    if (!ok || token !== patchDownloadToken || !patchDownloadArmed || !patchOwnerId) {
      if (token === patchDownloadToken) {
        patchDownloadArmed = false;
        previewSquare.patchForceNext = false;
      }
      return;
    }
    await planClient.settled();
    await tick();
    if (
      token !== patchDownloadToken ||
      !patchDownloadArmed ||
      !patchOwnerId ||
      patchDownloadRequestKey !== patchDownloadArmedKey
    ) {
      patchDownloadArmed = false;
      previewSquare.patchForceNext = false;
      return;
    }
    patchDownloadArmed = false;
    previewSquare.patchForceNext = true;
    // On another file the forced request waits for the return to the owner (closing ends it).
    if (patchOn) previewSquare.updatePatch();
  }

  const {
    noPaint: NO_PAINT,
    editMaskTarget,
    paintTarget,
    paintHistories,
    paintBrush,
    lastEditMaskMediaId,
    editMaskHover,
    editMaskLinger,
    editMaskLingerTimer,
    searches,
    findSensitivity,
    answeredSearches,
    textLines,
    stampSearches,
    foundMask,
    foundBoxes,
    foundMaskKey,
    cropGuide,
    resetEditMask,
    showEditMask,
    removeFillBlocked,
    chooseRemoveMethod,
    previewRemoval,
    paintRepair,
    paintRemove,
    paintText,
    paintArea,
    clearArea,
    loadPaint,
    followPaintedPhoto,
    paintChanged,
    setPaintSize,
    ensureTextLines,
    setTextSensitivity,
    findMarksOpen,
    setFindSensitivity,
    loadFoundMask,
    stopFind,
    clearFound,
    findStampsOpen,
    stopFindStamps,
    toggleStampRegion,
    clearFoundStamps,
    paintOverStamps,
    savePaints,
    endPainting,
    showCropGuide,
    seeFixOnPhoto,
  } = createPaintSession({
    read: () => ({
      snapshot,
      settings,
      selectedImage,
      settingsLocked,
      paintClosedHere,
      editMaskOpen,
      editMasked,
      repairOpen: repairFacts.open,
      removeEntry,
      removeGan,
      removeGenerativeInstalled,
      openPaint,
      removePreviewBlocked,
      removeFindOffered,
      removeFindDetectorMissing,
      textEntry,
      textOffered,
      textSensitivity,
      mainTab,
      previewPane,
      patchOn: isPatchOnNow(),
    }),
    refresh,
    reportError,
    updateSettings,
    onMainTab: (tab) => (mainTab = tab),
    onPage: (next) => (page = next),
    onPatchOpener: (step) => (patchOpener = step),
  });

  $: paintingRepair = $paintTarget !== null;
  $: repairTicked = (settings.step_stages ?? []).some(
    (selection) => selection.step === REPAIR_STEP,
  );
  $: photosInQueue = snapshot.media.filter((media) => media.kind === 'image');
  let repairFacts: MediaFacts;
  $: repairFacts = {
    marks: marksCount(selectedImage),
    marked: photosInQueue.filter((media) => marksCount(media) > 0).length,
    photos: photosInQueue.length,
    open: Boolean(selectedImage) && (settings.task === 'upscale' || settings.task === 'denoise'),
  };
  // Expand mode has no mask tool: painting ends when it is chosen; the mask stays for Change.
  $: editMaskOpen = Boolean(
    selectedImage &&
    settings.task === 'edit' &&
    !expandModeNow &&
    snapshot.engine?.features.includes('edit_mask'),
  );
  $: editMaskHistory = selectedImage
    ? $paintHistories[paintKey(editMaskTarget, selectedImage.id)]
    : undefined;
  $: editMaskStrokes = editMaskHistory ? editMaskHistory.strokes : [];
  $: editMasked = Boolean(
    selectedImage &&
    settings.task === 'edit' &&
    (editMaskHistory
      ? stepMarks(EDIT_MASK_STEP, editMaskHistory.strokes) > 0
      : (selectedImage.step_areas?.edit ?? 0) > 0),
  );
  $: editPaintOverride = (id: string): boolean | undefined => {
    const history = $paintHistories[paintKey(editMaskTarget, id)];
    return history ? stepMarks(EDIT_MASK_STEP, history.strokes) > 0 : undefined;
  };
  $: editBatchCount = settings.task === 'edit' ? runnableMedia.length : 0;
  $: editPaintedCount =
    settings.task === 'edit' ? editMaskedPhotoIds(runnableMedia, editPaintOverride).length : 0;
  $: editQueueablePaintedCount =
    settings.task === 'edit' ? editMaskedPhotoIds(queueableMedia, editPaintOverride).length : 0;
  $: editMaskBounds =
    editMasked && selectedImage
      ? paintBounds(editMaskStrokes, {
          width: selectedImage.width,
          height: selectedImage.height,
        })
      : null;
  $: if (editMaskOpen && selectedImage && (selectedImage.step_areas?.edit ?? 0) > 0) {
    void loadPaint(editMaskTarget, selectedImage.id);
  }
  $: if (
    (selectedImage?.id ?? '') !== $lastEditMaskMediaId ||
    settings.task !== 'edit' ||
    !editMasked
  ) {
    resetEditMask(
      selectedImage?.id ?? '',
      settings.task === 'edit' && editMasked,
      $editMaskLingerTimer,
    );
  }
  $: peekEditMask = Boolean(
    settings.task === 'edit' &&
    !paintingRepair &&
    editMasked &&
    ($editMaskHover || $editMaskLinger),
  );
  $: openPaint =
    selectedImage && $paintTarget
      ? ($paintHistories[paintKey($paintTarget, selectedImage.id)] ?? NO_PAINT)
      : NO_PAINT;
  // The row of the target is ticked: unticking it, a job and a task that paints nothing end it.
  $: paintTicked =
    $paintTarget !== null &&
    ((targetStep($paintTarget) === EDIT_MASK_STEP && editMaskOpen) ||
      (settings.step_stages ?? []).some(
        (selection) => selection.step === targetStep($paintTarget!),
      ) ||
      settings.fix_stages.some((selection) => selection.fix === targetStep($paintTarget!)));
  // The area of a step: the host feature, an open photo and the strokes of each painted area.
  $: if (
    snapshot.engine?.features.includes('step_areas') &&
    selectedImage &&
    (settings.task === 'upscale' || settings.task === 'denoise')
  ) {
    for (const [step, count] of Object.entries(selectedImage.step_areas ?? {})) {
      if (count > 0 && takesArea(step)) {
        void loadPaint({ kind: 'area', step, label: step }, selectedImage.id);
      }
    }
  }
  $: invertedAreas = ((): Record<string, boolean> => {
    if (!selectedImage) return {};
    const size = { width: selectedImage.width, height: selectedImage.height };
    const result: Record<string, boolean> = {};
    for (const [step, count] of Object.entries(selectedImage.step_areas ?? {})) {
      if (!(count > 0) || !takesArea(step)) continue;
      const history =
        $paintHistories[paintKey({ kind: 'area', step, label: step }, selectedImage.id)];
      if (history && isAreaInverted(history.strokes, size)) {
        result[step] = true;
      }
    }
    return result;
  })();
  let areaFacts: AreaFacts;
  $: areaFacts = {
    offered: Boolean(snapshot.engine?.features.includes('step_areas')),
    open: repairFacts.open,
    painted: selectedImage?.step_areas ?? {},
    inverted: invertedAreas,
  };
  $: removeFacts = {
    marks: selectedImage?.remove_marks ?? 0,
    marked: photosInQueue.filter((media) => (media.remove_marks ?? 0) > 0).length,
    photos: photosInQueue.length,
    open: repairFacts.open,
  } as MediaFacts;
  let textFacts: MediaFacts;
  $: textFacts = {
    marks: selectedImage?.step_areas?.text ?? 0,
    marked: photosInQueue.filter((media) => (media.step_areas?.text ?? 0) > 0).length,
    photos: photosInQueue.length,
    open: repairFacts.open,
  };
  $: removeEntry = (settings.step_stages ?? []).find((selection) => selection.step === REMOVE_STEP);
  $: removeMethod = removeMethodOf(removeEntry);
  $: removeGan = removeFillModel(snapshot.catalog.models, snapshot.engine?.features ?? []);
  $: removeGenerativeInstalled = (snapshot.edit.step_models ?? []).some(
    (model) => model.kind === 'step_model' && model.task === 'remove' && model.installed,
  );
  $: removePreviewOffered = Boolean(
    snapshot.engine?.features.includes('patch_preview') &&
    snapshot.engine?.features.includes('patch_remove'),
  );
  $: removePreviewBlocked = patchJobBusy
    ? $t('modelPicker.availableWhenFinished')
    : paintMarks(openPaint.strokes) === 0
      ? $t('app.preview.paintFirst')
      : '';

  // The viewer shows the running job's result as it arrives: its photo takes no paint until the
  // job is done. Every other photo does (EQ-1).
  $: paintClosedHere = Boolean(
    snapshot.runtime.active_job_id && selectedImage && selectedImage.id === activeJobMediaId,
  );
  $: if (
    $paintTarget &&
    (!paintTicked ||
      settingsLocked ||
      paintClosedHere ||
      (targetStep($paintTarget) === EDIT_MASK_STEP ? !editMaskOpen : !repairFacts.open))
  ) {
    void endPainting(false);
  }
  $: if ($paintTarget) followPaintedPhoto(selectedImage?.id ?? '', snapshot.media);

  $: findOffered = Boolean(snapshot.engine?.features.includes('dust_find'));
  $: openSearch = selectedImage ? searchOf($searches, selectedImage.id) : searchOf($searches, '');

  $: textEntry = (settings.step_stages ?? []).find((selection) => selection.step === TEXT_STEP);
  $: textSensitivity = textSensitivityOf(textEntry);
  $: textOffered = Boolean(
    snapshot.engine?.features.includes(TEXT_MASK_FEATURE) &&
    snapshot.engine?.features.includes(TEXT_DETECT_FEATURE),
  );
  $: openTextSearch = selectedImage
    ? textSearchState($textLines, selectedImage.id, textSensitivity)
    : ({ status: 'idle' } as const);
  $: openTextLines = openTextSearch.status === 'found' ? openTextSearch.result.lines : [];

  $: removeFindOffered = Boolean(
    snapshot.engine?.features.includes('remove_find') &&
    snapshot.engine?.features.includes(TEXT_DETECT_FEATURE),
  );
  $: textDetectorDownload = (snapshot.catalog.step_downloads ?? []).find(
    (model) => model.model_id === 'ppocrv4_text_detector',
  );
  $: removeFindDetectorMissing = Boolean(textDetectorDownload && !textDetectorDownload.installed);
  $: removeFindDetectorSize = textDetectorDownload?.size_bytes ?? 0;
  $: openStampSearch = selectedImage
    ? stampSearchState($stampSearches, selectedImage.id)
    : ({ status: 'idle' } as const);
  $: openStampRegions = openStampSearch.status === 'found' ? openStampSearch.result.regions : [];
  $: openStampOmitted =
    openStampSearch.status === 'found' ? openStampSearch.omitted : new Set<number>();

  // The found marks as a picture, drawn over the photo while painting Dust & scratches. They are
  // fetched when the photo's paint revision changes (a search, Remove found marks) and not again.
  $: foundKey =
    $paintTarget?.kind === 'repair' && selectedImage && (selectedImage.repair_found ?? 0) > 0
      ? `${selectedImage.id}:${selectedImage.repair_rev ?? 0}`
      : '';
  $: if (foundKey !== $foundMaskKey) void loadFoundMask(foundKey);

  let pickingStartFolder = false;
  /** Undefined means no picker is needed; null means the action was cancelled. */
  async function pickStartFolder(
    forBatch = scopeChoice && settings.batch_mode,
  ): Promise<string | undefined | null> {
    if (settings.output_location !== 'ask' || runBusy) return undefined;
    if (pickingStartFolder) return null;
    pickingStartFolder = true;
    try {
      const sourceFolder = inputFolder(selectedMedia?.path ?? '') || settings.output_directory;
      const intent = startIntent(forBatch);
      let lastAskFolder = '';
      try {
        lastAskFolder = localStorage.getItem('localsr.lastAskFolder') ?? '';
      } catch {
        /* Storage may be unavailable. */
      }
      const picked = await api.chooseOutputDirectory(lastAskFolder || sourceFolder, true);
      if (settings.output_location !== 'ask' || runBusy || startIntent(forBatch) !== intent)
        return null;
      if (picked) {
        // Keep the pick even if a later download is cancelled or fails.
        await settleSettingsForDestination();
        const chosenSettings = { ...snapshot.settings, output_directory: picked };
        if (api.isTauri()) await api.saveSettings(chosenSettings);
        snapshot = { ...snapshot, settings: { ...snapshot.settings, output_directory: picked } };
        settingsWrites += 1;
        try {
          localStorage.setItem('localsr.lastAskFolder', picked);
        } catch {
          /* The host still stores the accepted destination. */
        }
      }
      return picked;
    } catch (error) {
      reportError($t('app.error.chooseFolder'), error);
      return null;
    } finally {
      pickingStartFolder = false;
    }
  }

  async function start(
    mediaIds?: string[],
    launchIds: string[] = [],
    editPromptOverride?: string,
    expectedSettings?: UiSettings,
    adding = false,
    chosenFolder?: string,
    pressedAt = snapshot.runtime.timing_stamps_enabled ? performance.now() : undefined,
    resumed?: StartAdmissionContext,
  ): Promise<boolean> {
    if (hasLiveStartInFlight() || startingJob) {
      return false;
    }
    if (
      !adding &&
      !resumed &&
      (isAttemptSettling(activeStartAttempt) ||
        (!mediaIds && activeStartAttempt && !activeStartAttempt.cancelled))
    ) {
      return false;
    }
    const myStartToken: { attempt: StartAttempt | null } = { attempt: resumed?.attempt ?? null };
    inFlightStartToken = myStartToken;
    let attempt: StartAttempt | null = resumed?.attempt ?? null;
    try {
      if (!adding) clearActionError();
      if (!mediaIds && !flushTargetSizeDraft()) {
        finishStartAttempt(attempt);
        return false;
      }
      const intent =
        !mediaIds && !adding
          ? (resumed?.intent ??
            captureCurrentStartIntent(
              batchScope,
              targetIdsForScope(batchScope),
              editPromptOverride,
            ))
          : null;
      if (
        !mediaIds &&
        !adding &&
        isEngineBootingWorker(snapshot.runtime.worker, snapshot.capabilities)
      ) {
        if (!intent?.targetIds.length) {
          finishStartAttempt(attempt);
          return false;
        }
        downloadedNote = '';
        folderScanNote = '';
        const bootAttempt =
          attempt ?? beginOptimisticAttempt(Math.max(1, intent.targetIds.length), intent, false);
        myStartToken.attempt = bootAttempt;
        attempt = null;
        pendingEngineStart = {
          kind: 'start',
          mediaIds,
          launchIds,
          editPromptOverride,
          chosenFolder,
          pressedAt,
          intent,
          attempt: bootAttempt,
        };
        return true;
      }
      const ownsOptimistic =
        !resumed?.attempt &&
        !activeStartAttempt &&
        !adding &&
        !mediaIds &&
        chosenFolder === undefined &&
        settings.output_location !== 'ask' &&
        !movingModels &&
        canQueue &&
        Boolean(selectedMedia) &&
        Boolean(settings.task) &&
        queueSelection.length > 0;
      attempt =
        resumed?.attempt ??
        (ownsOptimistic ? beginOptimisticAttempt(queueSelection.length, intent, true) : null);
      myStartToken.attempt = attempt;
      if (attempt?.cancelled) return false;
      const settled = await planClient.settled();
      if (settled.status === 'error' || attempt?.cancelled) return false;
      await tick();
      if (attempt?.cancelled) return false;
      if (
        expectedSettings &&
        JSON.stringify(snapshot.settings) !== JSON.stringify(expectedSettings)
      ) {
        return false;
      }
      if (
        movingModels ||
        (!mediaIds && !(batchScope && allHasOwnSettings ? canStartAll : canQueue)) ||
        !selectedMedia ||
        !settings.task
      ) {
        return false;
      }
      if (intent) {
        const mismatch = validateCurrentStartIntent(intent, editPromptOverride);
        if (mismatch) {
          noteStartIntentChanged(mismatch);
          return false;
        }
      }
      const ids = mediaIds ?? queueSelection.map((media) => media.id);
      if (!ids.length) return false;
      if (!mediaIds && !adding && chosenFolder === undefined) {
        const chosen = await pickStartFolder();
        if (chosen === null || attempt?.cancelled) return false;
        chosenFolder = chosen;
      }
      if (attempt && activeStartAttempt === attempt && optimisticRun) {
        // Wait until the Cancel swap has painted before invoking the host (FINAL U1 / F-1b).
        await afterPaint();
        if (unmounted || attempt.cancelled) return false;
      }
      downloadedNote = '';
      resumedQueueNote = '';
      skippedStartNote = '';
      folderScanNote = '';
      dismissQueueEndSummary();
      clearSavedCopyNote();
      if (settings.task === 'edit') {
        return await startEdit(ids, false, launchIds, editPromptOverride, adding, chosenFolder, {
          attempt,
          intent,
        });
      }
      if (exportNeedsExternalFFmpeg(settings, snapshot.capabilities)) {
        ffmpegNotice = { context: 'export', paths: [] };
        return false;
      }
      const batchMode = mediaIds ? ids.length > 1 : settings.batch_mode;
      const task = settings.task;
      modelDownloads.clearRememberedFailures();
      // The host takes no paint once a job waits: what was painted is sent first.
      const saved = await savePaints(ids);
      if (attempt?.cancelled) return false;
      if (!saved.ok) {
        if (adding) {
          noteAdd(
            saved.error ? plainError(saved.error).message : $t('paint.session.saveMarksFailed'),
          );
        } else {
          if (saved.held && !saved.error) {
            reportError($t('paint.session.saveMarksFailed'), '');
          }
          finishStartAttempt(attempt);
          await tick();
          const startButton = settings.batch_mode
            ? '.button.start:not(.scope-one)'
            : '.button.start';
          document.querySelector<HTMLElement>(`.status-actions ${startButton}`)?.focus();
        }
        return false;
      }
      const mediaSettingsSaved = api.isTauri()
        ? await mediaSettingsWrites.settle(ids)
        : ({ ok: true } as const);
      if (unmounted || attempt?.cancelled) return false;
      if (!mediaSettingsSaved.ok) {
        if (adding) {
          noteAdd(
            mediaSettingsSaved.error
              ? plainError(mediaSettingsSaved.error).message
              : $t('app.error.saveSettings'),
          );
        } else {
          reportError($t('app.error.saveSettings'), mediaSettingsSaved.error ?? '');
          finishStartAttempt(attempt);
          await tick();
          const startButton = settings.batch_mode
            ? '.button.start:not(.scope-one)'
            : '.button.start';
          document.querySelector<HTMLElement>(`.status-actions ${startButton}`)?.focus();
        }
        return false;
      }
      const isBatchInput = batchMode || ids.length > 1;
      const singleTarget =
        !isBatchInput && ids.length === 1
          ? snapshot.media.find((media) => media.id === ids[0])
          : undefined;
      const input = makeStartInput(
        ids,
        task,
        batchMode,
        null,
        isBatchInput
          ? sharedSettings
          : singleTarget
            ? effectiveSettings(sharedSettings, singleTarget)
            : settings,
        isBatchInput,
      );
      if (adding) input.append = true;
      if (launchIds.length) input.launch_ids = launchIds;
      if (chosenFolder) input.ask_output_directory = chosenFolder;
      // Start runs the whole video: the section preview ends.
      closeSection();
      startingJob = true;
      const key = currentKey;
      const before = new Set(snapshot.jobs.map((job) => job.id));
      try {
        measurementAnnouncement.set('');
        settingsHistory = createHistory();
        await settleSettingsForDestination();
        if (attempt?.cancelled) return false;
        if (intent) {
          const mismatch = validateCurrentStartIntent(intent, editPromptOverride);
          if (mismatch) {
            noteStartIntentChanged(mismatch);
            return false;
          }
        }
        if (attempt && !beginAttemptSubmission(attempt)) return false;
        if (pressedAt === undefined) await api.startJobs(input);
        else await api.startJobs(input, pressedAt);
        if (attempt && completeAttemptSubmission(attempt)) {
          await forwardAttemptCancellation(attempt);
          return false;
        }
        keepBenchmarkModelsUsed([
          input.model_id,
          input.video_model_id,
          ...input.fix_stages.map((stage) => stage.model_id),
          ...(input.step_stages ?? []).map((stage) => stage.model_id),
        ]);
        editBatch = null;
        unpinResults(ids);
        // An add during a run never moves the view or the selected file (EQ-2).
        if (!adding) {
          page = 'preview';
        }
        await refresh();
        rememberQueued(ids, before, key);
        if (attempt?.cancelled) {
          await forwardAttemptCancellation(attempt);
          return false;
        }
        const startedIdSet = new Set(ids);
        const skippedItems = snapshot.media.filter(
          (item) => startedIdSet.has(item.id) && Boolean(item.skip_reason),
        );
        if (skippedItems.length > 0) {
          const noun = isMixedMedia(skippedItems)
            ? 'file'
            : skippedItems[0].kind === 'video'
              ? 'video'
              : 'photo';
          skippedStartNote = skippedNote(
            skippedItems.map((item) => backendDetail(item.skip_reason ?? '', $t)),
            noun,
            $t,
          );
        }
        return true;
      } catch (error) {
        if (attempt) failAttemptSubmission(attempt);
        if (attempt?.cancelled) return false;
        if (adding) {
          noteAdd(plainError(error).message);
        } else {
          startingJob = false;
          finishStartAttempt(attempt);
          await tick();
          const startButton = settings.batch_mode
            ? '.button.start:not(.scope-one)'
            : '.button.start';
          document.querySelector<HTMLElement>(`.status-actions ${startButton}`)?.focus();
          reportError($t('app.error.start'), error);
        }
        return false;
      } finally {
        startingJob = false;
      }
    } finally {
      if (inFlightStartToken === myStartToken) inFlightStartToken = null;
      finishStartAttempt(attempt);
    }
  }

  /** What Start sends for an edit, and what the time estimate asks about. */
  function makeEditInput(
    mediaId: string,
    model: EditModel,
    deviceId: string,
    promptOverride?: string,
  ): StartEditInput {
    return buildEditStartInput(settings, {
      mediaId,
      modelId: model.model_id,
      prompt: promptOverride !== undefined ? promptOverride : editPromptNow,
      runtimePath: editRuntime,
      deviceId,
      maxDimension: editSizeShown,
      // Expand has its own speed: the full path with the add-on's four steps, never Quick.
      steps:
        editExpandNow && expandAddon
          ? expandAddon.default_steps
          : editStepsFor(settings, model, editSpeedNow, editAddon),
      speed: editExpandNow ? 'full' : (editSpeedNow ?? 'full'),
      acceptedTerms: Boolean(termsAccepted[model.model_id]),
      editTextEncoder: editExpertState.textEncoder,
      editVae: editExpertState.vae,
      editVramLimitMb: editExpertState.vramLimitMb,
      editAllowAnySize: editExpertState.allowAnySize,
      editAllowOverMinimum: editExpertState.allowOverMinimum,
      // Expand uses the photo only: attached references stay for Change.
      referenceIds: expandModeNow ? [] : editReferences.map((ref) => ref.id),
      expand: editExpandNow ? toRequest(get(expandSides)[mediaId]) : undefined,
      userLoras: effectiveEditUserLoras.map((lora) => ({ id: lora.id, weight: lora.weight })),
    });
  }

  /**
   * One edit per photo, in list order. The worker rechecks memory before each one loads the
   * bundle. `rest` continues the last batch (`Edit the other 3`), which keeps its record.
   */
  async function startEdit(
    ids: string[],
    rest = false,
    launchIds: string[] = [],
    promptOverride?: string,
    adding = false,
    chosenFolder?: string,
    admission?: StartAdmissionContext,
  ): Promise<boolean> {
    const attempt = admission?.attempt ?? null;
    const intent = admission?.intent ?? null;
    // Expand works on one photo at a time: always the open one, whatever the scope says.
    if (expandModeNow) ids = ids.filter((id) => id === selectedMedia?.id).slice(0, 1);
    let sentExpand: StartEditInput['expand'] = undefined;
    if (!editModel || !editingDevice || !ids.length || attempt?.cancelled) return false;
    const modelId = editModel.model_id;
    const agreedSize = editSizeShown;
    if (hasEditPreview) {
      const refreshed = await refreshEditMemory();
      if (attempt?.cancelled) return false;
      const checked = editPreviewChoice(refreshed ?? [], settings.edit_model_id ?? '');
      if (checked?.model_id !== modelId || checked.plan?.max_dimension !== agreedSize) return false;
    }
    if (attempt?.cancelled) return false;
    modelDownloads.clearRememberedFailures();
    resumedQueueNote = '';
    clearSavedCopyNote();
    const saved = await savePaints(ids);
    if (attempt?.cancelled) return false;
    if (!saved.ok) {
      if (adding) {
        noteAdd(
          saved.error ? plainError(saved.error).message : $t('paint.session.saveMarksFailed'),
        );
      } else if (saved.held && !saved.error) {
        reportError($t('paint.session.saveMarksFailed'), '');
      }
      return false;
    }
    startingJob = true;
    const key = currentKey;
    const before = new Set(snapshot.jobs.map((job) => job.id));
    try {
      measurementAnnouncement.set('');
      settingsHistory = createHistory();
      await settleSettingsForDestination();
      if (attempt?.cancelled) return false;
      if (intent) {
        const mismatch = validateCurrentStartIntent(intent, promptOverride);
        if (mismatch) {
          noteStartIntentChanged(mismatch);
          return false;
        }
      }
      if (!editModel || !editingDevice) return false;
      if (attempt && !beginAttemptSubmission(attempt)) return false;
      const editInput = makeEditInput(ids[0], editModel, editingDevice.id, promptOverride);
      sentExpand = editInput.expand;
      await api.startEdit({
        ...editInput,
        media_ids: ids,
        ...(chosenFolder ? { ask_output_directory: chosenFolder } : {}),
        ...(launchIds.length ? { launch_ids: launchIds } : {}),
      });
      if (attempt && completeAttemptSubmission(attempt)) {
        await forwardAttemptCancellation(attempt);
        return false;
      }
      if (!(rest && editBatch)) {
        editBatch =
          ids.length > 1
            ? {
                key: editBatchKey,
                list: mediaListKey,
                modelId: editModel.model_id,
                mediaIds: ids,
                thenUpscale: Boolean(settings.then_upscale),
                before,
              }
            : null;
      }
      unpinResults(ids);
      if (!adding) {
        page = 'preview';
      }
      const expandKeyAtStart = expandKeyNow;
      const expandSizeAtStart =
        sentExpand && selectedMedia?.id === ids[0]
          ? {
              width: selectedMedia.width + sentExpand.left + sentExpand.right,
              height: selectedMedia.height + sentExpand.top + sentExpand.bottom,
            }
          : null;
      await refresh();
      rememberQueued(ids, before, key);
      if (sentExpand && ids.length === 1) {
        const started = snapshot.jobs.find(
          (job) => !before.has(job.id) && job.media_id === ids[0] && job.kind === 'edit',
        );
        if (started && expandKeyAtStart)
          expandRuns = { ...expandRuns, [ids[0]]: { key: expandKeyAtStart, jobId: started.id } };
        if (started && expandSizeAtStart)
          expandJobs = { ...expandJobs, [started.id]: expandSizeAtStart };
      }
      if (attempt?.cancelled) {
        await forwardAttemptCancellation(attempt);
        return false;
      }
      const startedIdSet = new Set(ids);
      const skippedItems = snapshot.media.filter(
        (item) => startedIdSet.has(item.id) && Boolean(item.skip_reason),
      );
      if (skippedItems.length > 0) {
        const noun = isMixedMedia(skippedItems)
          ? 'file'
          : skippedItems[0].kind === 'video'
            ? 'video'
            : 'photo';
        skippedStartNote = skippedNote(
          skippedItems.map((item) => backendDetail(item.skip_reason ?? '', $t)),
          noun,
          $t,
        );
      }
      return true;
    } catch (error) {
      if (attempt) failAttemptSubmission(attempt);
      if (attempt?.cancelled) return false;
      if (adding) noteAdd(plainError(error).message);
      else reportError($t('app.error.startEdit'), error);
      return false;
    } finally {
      startingJob = false;
    }
  }

  async function chooseEditRuntime(): Promise<void> {
    clearActionError();
    const path = await api.chooseEditRuntime().catch((error) => {
      reportError($t('app.error.chooseEditRuntime'), error);
      return null;
    });
    if (path) editRuntimeOverride = path;
  }

  function useEditModel(model: EditModel): void {
    // A new model brings its own step count; a chosen override is reset with it.
    updateSettings({ edit_model_id: model.model_id, edit_steps: 0 });
    termsAccepted = {};
    libraryOpen = false;
  }

  function openAnyLicense(modelId: string, part?: string): Promise<void> {
    return attempt($t('app.error.openLink'), () =>
      isEditModelId(modelId, snapshot.edit)
        ? api.openEditLink(modelId, 'license')
        : part === undefined
          ? api.openModelLicense(modelId)
          : api.openModelLicense(modelId, part),
    );
  }

  function openAnySource(modelId: string): Promise<void> {
    return attempt($t('app.error.openLink'), () =>
      isEditModelId(modelId, snapshot.edit)
        ? api.openEditLink(modelId, 'source')
        : api.openModelSource(modelId),
    );
  }

  // Only when it differs from Cancel queue, or names what a trial is doing.
  $: selectedInflight = selectedMedia
    ? snapshot.jobs.filter(
        (job) =>
          job.media_id === selectedMedia?.id &&
          ['queued', 'starting', 'running', 'cancelling'].includes(job.status),
      ).length
    : 0;
  $: selectedIsRunning = Boolean(
    selectedMedia &&
    (selectedMedia.id === activeJobMediaId ||
      beingWorkedOn(snapshot.jobs, selectedMedia.id, snapshot.runtime.active_batch_job_ids ?? [])),
  );
  $: canCancelSelectedImage =
    !cancelling && selectedInflight > 0 && (selectedInflight > 1 || inflightMediaIds.size > 1);
  // One job is just cancelled; "queue" is for several running or waiting.
  // Work waits and nothing will start it on its own: the queue is paused or the engine is
  // gone. Cancel stays in reach; a job that only waits a moment for its turn keeps Preview.
  $: queueStuck =
    !snapshot.runtime.active_job_id &&
    inflightJobCount > 0 &&
    (Boolean(snapshot.runtime.queue_paused) ||
      snapshot.runtime.worker === 'failed' ||
      snapshot.runtime.worker === 'unavailable');
  $: inflightJobCount = Math.max(
    snapshot.jobs.filter((job) =>
      ['queued', 'starting', 'running', 'cancelling'].includes(job.status),
    ).length,
    snapshot.runtime.active_batch_job_ids?.length ?? 0,
  );
  let cancellingImage = false;
  let retryingEngine = false;

  function activeJobSupportsPartial(): boolean {
    const activeId = snapshot.runtime.active_job_id;
    if (!activeId) return false;
    const activeJob = snapshot.jobs.find((job) => job.id === activeId);
    if (!activeJob) return false;
    // A photo is kept only when the host says so; an older host never does.
    if (activeJob.media_kind !== 'video') return snapshot.runtime.can_keep_partial === true;
    if (snapshot.runtime.can_keep_partial !== undefined) {
      return snapshot.runtime.can_keep_partial;
    }
    const codec = settings.video_codec ?? 'auto';
    if (codec === 'h264' || codec === 'hevc' || codec === 'prores') {
      const system = systemCodecs(snapshot.capabilities);
      const container = settings.video_container ?? 'mp4';
      const media = snapshot.media.find((item) => item.id === activeJob.media_id);
      const preserving =
        (settings.video_hdr_mode ?? 'tone_map') === 'preserve' && Boolean(media?.hdr_format);
      if (
        !system ||
        preserving ||
        !system.encode.includes(codec) ||
        !system.containers.includes(container)
      ) {
        return false;
      }
    }
    return true;
  }

  /** Something is finished that could be kept: a frame of a video, a tile of a photo. */
  function activeJobCanKeepPartial(): boolean {
    if (!activeJobSupportsPartial()) return false;
    const activeJob = snapshot.jobs.find((job) => job.id === snapshot.runtime.active_job_id);
    if (activeJob?.media_kind === 'video') return (snapshot.runtime.frames_processed ?? 0) > 0;
    // Only the main model's tiles can be kept, and once it is done, the whole photo.
    const mainModel = snapshot.runtime.main_model;
    return (
      mainModel === 'done' ||
      (mainModel !== 'waiting' && (snapshot.runtime.tiles_completed ?? 0) > 0)
    );
  }

  async function performCancelSelectedImage(
    mediaId: string,
    keepPartial: boolean,
    cannotKeepJobId = '',
  ): Promise<void> {
    cancellingImage = true;
    keepingStoppedPart = keepPartial;
    stoppedNote = '';
    stoppedJobIds = new Set();
    stopCannotKeep = cannotKeepJobId
      ? { jobId: cannotKeepJobId, text: $t('app.stop.nothingBeforeMain') }
      : null;
    try {
      await api.cancelJobsForMedia(mediaId, keepPartial);
      await refresh();
    } catch (error) {
      reportError($t('app.error.cancel'), error);
    } finally {
      cancellingImage = false;
    }
  }

  async function cancelSelectedImage(): Promise<void> {
    if (!selectedMedia || stopPrompt) return;
    // A tile finished since the last pulse counts: it can be kept.
    flushRuntimePulse();
    const activeId = snapshot.runtime.active_job_id;
    const stopsActive = Boolean(activeId && activeJobMediaId === selectedMedia.id);
    const choice = settings.stopped_job_result ?? 'ask';
    if (stopsActive && activeJobCanKeepPartial() && choice === 'ask') {
      stopDontAskAgain = false;
      stopPrompt = {
        scope: 'media',
        mediaId: selectedMedia.id,
        jobId: activeId,
        fileName: selectedMedia.name,
      };
      return;
    }
    const cannotKeepJobId =
      stopsActive && choice === 'ask' && snapshot.runtime.main_model === 'waiting' ? activeId : '';
    const keepPartial = stopsActive && activeJobSupportsPartial() && choice === 'keep';
    await performCancelSelectedImage(selectedMedia.id, keepPartial, cannotKeepJobId);
  }

  async function performCancelWork(keepPartial: boolean, cannotKeepJobId = ''): Promise<void> {
    if (cancelling) return;
    markAttemptCancelHandled(activeStartAttempt);
    requestingCancel = true;
    keepingStoppedPart = keepPartial;
    stoppedNote = '';
    stoppedJobIds = new Set();
    stopCannotKeep = cannotKeepJobId
      ? { jobId: cannotKeepJobId, text: $t('app.stop.nothingBeforeMain') }
      : null;
    discardRuntimePulse();
    try {
      await api.cancelJobs(keepPartial);
      await refresh();
    } catch (error) {
      reportError($t('app.error.cancel'), error);
    } finally {
      requestingCancel = false;
    }
  }

  async function cancelWork(): Promise<void> {
    if (ignoreCancelUntilMicrotask || cancelling || stopPrompt) return;
    if (pendingEngineStart) {
      const pending = pendingEngineStart;
      pendingEngineStart = null;
      cancelStartAttempt(pending.attempt);
      finishStartAttempt(pending.attempt);
      return;
    }
    if ((activeStartAttempt || optimisticRun) && !snapshot.runtime.active_job_id) {
      const attempt = activeStartAttempt;
      optimisticRun = null;
      if (!attempt) return;
      const needsForward = cancelStartAttempt(attempt);
      if (needsForward) {
        await forwardAttemptCancellation(attempt);
        return;
      }
      if (!isAttemptSettling(attempt) && activeStartAttempt === attempt) {
        activeStartAttempt = null;
      }
      return;
    }
    // Once the write has begun on a lone photo, the photo is kept (FINAL U3).
    if (saving && inflightJobCount <= 1) return;
    // A tile finished since the last pulse counts: it can be kept.
    flushRuntimePulse();
    // In a queue during a save, Cancel all cancels only the waiting files without partial-keep prompt.
    if (saving && inflightJobCount > 1) {
      await performCancelWork(false);
      return;
    }
    const activeId = snapshot.runtime.active_job_id;
    const choice = settings.stopped_job_result ?? 'ask';
    if (activeId && activeJobCanKeepPartial() && choice === 'ask') {
      const activeJob = snapshot.jobs.find((job) => job.id === activeId);
      const media = activeJob
        ? snapshot.media.find((item) => item.id === activeJob.media_id)
        : undefined;
      stopDontAskAgain = false;
      stopPrompt = {
        scope: 'queue',
        mediaId: activeJob?.media_id ?? '',
        jobId: activeId,
        fileName:
          media?.name ||
          activeJob?.media_name ||
          (activeJob?.media_kind === 'image' ? $t('app.stop.thisPhoto') : $t('app.stop.thisVideo')),
      };
      return;
    }
    const cannotKeepJobId =
      activeId && choice === 'ask' && snapshot.runtime.main_model === 'waiting' ? activeId : '';
    const keepPartial = activeJobSupportsPartial() && choice === 'keep';
    await performCancelWork(keepPartial, cannotKeepJobId);
  }

  function closeStopModal(): void {
    stopPrompt = null;
    stopDontAskAgain = false;
  }

  function closeEndedStopModal(): void {
    if (!stopPrompt) return;
    notePanelStatus($t('app.stop.endedBeforeStop', { name: stopPrompt.fileName }), true);
    closeStopModal();
  }

  async function confirmStopModal(keepPartial: boolean): Promise<void> {
    const prompt = stopPrompt;
    const remember = stopDontAskAgain;
    if (!prompt || snapshot.runtime.active_job_id !== prompt.jobId) return;
    stopPrompt = null;
    stopDontAskAgain = false;
    if (remember) {
      await setPreference('stopped_job_result', keepPartial ? 'keep' : 'discard');
    }
    if (snapshot.runtime.active_job_id !== prompt.jobId) return;
    if (prompt.scope === 'media') {
      await performCancelSelectedImage(prompt.mediaId, keepPartial);
    } else {
      await performCancelWork(keepPartial);
    }
  }

  function buildCurrentRecipe(id: string, name: string): Recipe | undefined {
    return buildRecipe({
      id,
      name,
      settings:
        hasEditPreview && settings.task === 'edit' && editModel
          ? { ...settings, edit_model_id: editModel.model_id, edit_max_dimension: editSizeShown }
          : settings,
      catalog: snapshot.catalog,
      videoTask,
      restoring,
      usingTemporalVideo,
      imageFixes,
      activeQuality,
      noRestoreModel,
      chosenPhotoModel,
      editPrompt,
      editSpeedNow,
    });
  }

  async function addRecipe(): Promise<void> {
    const name = recipeName.trim();
    if (!name) return;
    const recipe = buildCurrentRecipe(crypto.randomUUID(), name);
    if (!recipe) return;
    clearActionError();
    try {
      await api.saveRecipe(recipe);
    } catch (error) {
      reportError($t('app.error.saveRecipe'), error);
      return;
    }
    recipeName = '';
    recipeEditorOpen = false;
    lastAppliedRecipeId = recipe.id;
    await refresh();
  }

  // The recipe applied last in this session; Update offers to save the changes back to it.
  // Suppressed while item-scoped settings are active because `own_settings` omits shared output/tiling fields.
  let lastAppliedRecipeId = '';
  $: itemScopedRecipeView = Boolean(selectedMedia?.own_settings && settings.task !== 'edit');
  $: updatableRecipe = itemScopedRecipeView
    ? undefined
    : snapshot.recipes.find(
        (recipe) => recipe.id === lastAppliedRecipeId && !activeRecipeIds.has(recipe.id),
      );

  async function updateRecipe(): Promise<void> {
    const target = updatableRecipe;
    if (!target) return;
    const recipe = buildCurrentRecipe(target.id, target.name);
    if (!recipe || (target.task === 'video') !== (recipe.task === 'video')) return;
    clearActionError();
    try {
      await api.saveRecipe(recipe);
    } catch (error) {
      reportError($t('app.error.saveRecipe'), error);
      return;
    }
    if (api.isTauri()) await refresh();
    else {
      snapshot = {
        ...snapshot,
        recipes: snapshot.recipes.map((entry) => (entry.id === recipe.id ? recipe : entry)),
      };
    }
  }

  async function openRecipeEditor(): Promise<void> {
    recipeName = nextRecipeName(snapshot.recipes);
    recipeEditorOpen = true;
    await tick();
    const input = document.querySelector<HTMLInputElement>('.enhance-pane .recipe-input input');
    input?.focus();
    input?.select();
  }

  // An Edit recipe matches the Quality that runs, which the settings leave unset until chosen.
  $: activeRecipeIds = new Set(
    snapshot.recipes
      .filter((recipe) =>
        recipeMatches(
          recipe,
          editSpeedNow ? { ...settings, edit_speed: editSpeedNow } : settings,
          snapshot.catalog,
          editPrompt,
          { itemScoped: itemScopedRecipeView },
        ),
      )
      .map((recipe) => recipe.id),
  );

  function applyRecipe(recipe: Recipe): boolean {
    if (refusedWhileLocked()) return false;
    if (selectedMedia && (recipe.task === 'video') !== (selectedMedia.kind === 'video')) {
      reportError($t('app.error.recipeMismatchTitle'), '', {
        message: $t(
          recipe.task === 'video'
            ? 'app.error.recipeMismatchBodyVideo'
            : 'app.error.recipeMismatchBodyPhoto',
          { name: recipe.name },
        ),
      });
      return false;
    }
    const patch = recipeSettingsPatch(recipe, snapshot, settings);
    const fullPatch: Partial<UiSettings> = {
      ...patch,
      recipe_recent: recordUse(snapshot.settings.recipe_recent, recipe.id),
    };
    const open = currentOpenMedia();
    if (rejectIncompatibleOwnSettings(fullPatch, open)) return false;
    upscalerBeforeSameSize = '';
    const itemScopedApply = Boolean(open?.own_settings && recipe.task !== 'edit');
    lastAppliedRecipeId = itemScopedApply ? '' : recipe.id;
    if (patch.task && patch.task !== 'video') lastImageTask = patch.task;
    sessionPicks = picksOfRecipe({ applied: { ...settings, ...patch }, snapshot, presetDevice });
    if (!applyEnhance(fullPatch, { label: $t('recipes.defaultBaseName') })) return false;
    termsAccepted = {};
    if (recipe.task === 'edit' && !settingsLocked) setEditPrompt(recipe.edit_prompt ?? '');
    return true;
  }

  /**
   * Replace the instruction. While the field is on screen this goes through its own editing,
   * so ⌘Z brings the old text back, as with a prompt example; before the task was Edit there
   * is no field yet and the value is set directly.
   */
  function setEditPrompt(text: string): void {
    // The Change prompt only: Expand's own box is never filled from a recipe or a workflow.
    const field = document.querySelector<HTMLTextAreaElement>(
      'textarea.edit-prompt:not([data-prompt="expand"])',
    );
    if (!field) {
      editPrompt = text;
      return;
    }
    const old = field.value;
    if (old === text) return;
    const result = insertPrompt(field, text, { slots: false });
    if (!result.undoable && old !== '') keepForUndo(field, old);
    editPrompt = field.value;
  }

  function applyWorkflow(workflow: Workflow): boolean {
    if (refusedWhileLocked()) return false;
    if (selectedMedia && (workflow.media === 'video') !== (selectedMedia.kind === 'video')) {
      reportError($t('app.error.workflowMismatchTitle'), '', {
        message: $t(
          workflow.media === 'video'
            ? 'app.error.workflowMismatchBodyVideo'
            : 'app.error.workflowMismatchBodyPhoto',
          { name: workflow.name },
        ),
      });
      return false;
    }
    const patch = workflowSettings(workflow, snapshot, settings);
    const fullPatch: Partial<UiSettings> = {
      ...patch,
      recipe_recent: recordUse(snapshot.settings.recipe_recent, workflow.id),
    };
    if (rejectIncompatibleOwnSettings(fullPatch)) return false;
    upscalerBeforeSameSize = '';
    // A workflow is not a stored recipe, so Update has nothing to save it back to.
    lastAppliedRecipeId = '';
    if (patch.task && patch.task !== 'video') lastImageTask = patch.task;
    sessionPicks = NO_PICKS;
    if (!applyEnhance(fullPatch, { label: $t('recipes.defaultBaseName') })) return false;
    termsAccepted = {};
    return true;
  }

  async function duplicateWorkflow(workflow: Workflow): Promise<string | undefined> {
    if (snapshot.recipes.length >= 100) return undefined;
    const taken = snapshot.recipes.some(
      (recipe) => recipe.name.trim().toLowerCase() === workflow.name.toLowerCase(),
    );
    const name = taken ? duplicateName(workflow.name, snapshot.recipes) : workflow.name;
    const recipe = workflowRecipe(workflow, snapshot, settings, crypto.randomUUID(), name);
    clearActionError();
    try {
      await api.saveRecipe(recipe);
      if (api.isTauri()) await refresh();
      else snapshot = { ...snapshot, recipes: [...snapshot.recipes, recipe] };
      return recipe.id;
    } catch (error) {
      reportError($t('app.error.saveRecipe'), error);
      return undefined;
    }
  }

  const launchIntents = createLaunchIntentsController({
    getContext: () => ({
      snapshot,
      settings,
      editPrompt,
      patchOn: isPatchOnNow(),
      workLocked,
      runnableMedia,
      selectedMedia,
      movingModels,
      startingJob,
      ffmpegNotice: Boolean(ffmpegNotice),
      modelReady,
      hdrModelCompatible,
      fixesReady,
      interpolationReady,
      stepsReady,
    }),
    showModal: (title, message) => showModal(title, message),
    reportError,
    setModalDetails: (details) => {
      modalDetails = details;
    },
    setModalConfirm: (confirm) => {
      modalConfirm = confirm;
    },
    setMainTab: (tab) => {
      mainTab = tab;
    },
    setPage: (nextPage) => {
      page = nextPage;
    },
    setEditPrompt: (value) => {
      editPrompt = value;
    },
    setHandlingLaunchIntents: (value) => {
      handlingLaunchIntents = value;
    },
    setStartingRequest: (value) => {
      startingRequest = value;
    },
    refresh,
    ensureTaskMatchesSelection,
    applyPreset: (kind) => applyPreset(kind),
    applyRecipe,
    updateSettings,
    start: (mediaIds, launchIds, editPromptOverride, expectedSettings) =>
      start(mediaIds, launchIds, editPromptOverride, expectedSettings),
  });

  function consumeLaunchIntents(): Promise<void> {
    return launchIntents.consumeLaunchIntents();
  }

  function maybeAutoStart(): Promise<void> {
    return launchIntents.maybeAutoStart();
  }

  async function handleNativeMenuAction(action: string): Promise<void> {
    // A dialog takes the input until it is answered; only Cancel, which ends work, still acts.
    if (
      (modalTitle ||
        detailsDialog ||
        aboutOpen ||
        whatsNewOpen ||
        stopPrompt ||
        folderQuestion ||
        $reportOpen ||
        settings.privacy_choice_made === false ||
        libraryOpen ||
        recipesLibraryOpen ||
        settingsOpen ||
        ffmpegNotice ||
        $updateDialogOpen) &&
      action !== 'file.cancel'
    )
      return;
    try {
      if (action.startsWith('preset.recipe.')) {
        const id = action.slice('preset.recipe.'.length);
        const recipe = snapshot.recipes.find((candidate) => candidate.id === id);
        // A pinned workflow carries its own id; it is not a stored recipe.
        const workflow = WORKFLOWS.find((candidate) => candidate.id === id);
        if (recipe) applyRecipe(recipe);
        else if (workflow) applyWorkflow(workflow);
        else if (!refusedWhileLocked()) lastAppliedRecipeId = '';
        return;
      }
      switch (action) {
        case 'preset.browse':
          openRecipesLibrary();
          break;
        case 'file.add-media':
          await addFiles(false);
          break;
        case 'file.add-folder':
          await addFolder();
          break;
        case 'file.open-sequence-folder':
          await openImageSequence(false);
          break;
        case 'file.open-sequence-frame':
          await openImageSequence(true);
          break;
        case 'file.open-output':
          await openOutputFolder();
          break;
        case 'file.save-result-as':
          if (canSaveResultAs && !savingResultCopy) await saveResultAs();
          break;
        case 'file.clear':
          askClearMedia();
          break;
        case 'file.start': {
          if (snapshot.runtime.active_job_id || queueStuck) {
            await addFromKeyboard();
            break;
          }
          const writesBefore = settingsWrites;
          if (!flushTargetSizeDraft()) {
            reportError($t('app.error.cannotStartYet'), '', { message: startBlockReason });
            break;
          }
          if (settingsWrites !== writesBefore) await tick();
          const forBatch = scopeChoice && settings.batch_mode;
          if (forBatch ? canStartAll : canStart) await start();
          else if (forBatch ? canPrepareAll : canPrepare)
            await prepareAndStart(undefined, undefined, forBatch);
          else
            reportError($t('app.error.cannotStartYet'), '', {
              message: (forBatch ? allBlockReason : startBlockReason) || startBlockReason,
            });
          break;
        }
        case 'file.cancel':
          if (preparing) await cancelPreparation();
          else await cancelWork();
          break;
        case 'preset.quick':
          applyPreset('quick');
          break;
        case 'preset.best':
          applyPreset('best');
          break;
        case 'view.fit':
          if (mainTab === 'compare') comparePane?.fitView();
          else previewPane?.fitView();
          break;
        case 'view.actual':
          if (mainTab === 'compare') comparePane?.actualSize();
          else previewPane?.actualSize();
          break;
        case 'view.compare':
          enterCompare();
          break;
        case 'view.compare-original':
          if (mainTab !== 'compare') previewPane?.setComparisonView('original');
          break;
        case 'view.compare-split':
          if (mainTab !== 'compare') previewPane?.setComparisonView('split');
          break;
        case 'view.compare-enhanced':
          if (mainTab !== 'compare') previewPane?.setComparisonView('enhanced');
          break;
        case 'view.previous-result':
          if (mainTab !== 'compare') stepResult('older');
          break;
        case 'view.next-result':
          if (mainTab !== 'compare') stepResult('newer');
          break;
        case 'view.refresh-hardware':
          await api.refreshCapabilities();
          scheduleRefresh();
          break;
        case 'view.performance':
          showPerformance();
          break;
        case 'view.models':
          openLibrary('browse');
          break;
        case 'help.whats-new':
          openWhatsNew();
          break;
        case 'help.report-problem':
          await showReport();
          break;
        case 'app.settings':
          openSettings('general');
          break;
        case 'app.updates':
          updateDialogOpen.set(true);
          break;
        case 'open_about':
          aboutOpen = true;
          break;
      }
    } catch (error) {
      reportError($t('app.error.nativeAction'), error);
    }
  }

  function showPerformance(): void {
    void refreshCrashReports();
    const openPerformanceModal = () =>
      showModal($t('app.diagnostics.modalTitle'), $t('app.diagnostics.modalIntro'), 'performance');
    if (performanceDialogComponent) {
      openPerformanceModal();
      return;
    }
    void ensurePerformanceDialog().then((ready) => {
      if (ready) openPerformanceModal();
    });
  }

  async function showIntegrations(): Promise<void> {
    clearActionError();
    try {
      integration = await api.integrationStatus();
      showModal($t('integrations.title'), integrationSummary(integration, $t), 'integrations');
    } catch (error) {
      reportError($t('integrations.title'), error);
    }
  }

  async function changeIntegrations(install: boolean): Promise<void> {
    clearActionError();
    try {
      integration = install ? await api.installIntegrations() : await api.uninstallIntegrations();
      modalMessage = integrationSummary(integration, $t);
    } catch (error) {
      reportError($t('integrations.title'), error);
    }
  }

  async function copyDiagnostics(): Promise<void> {
    clearActionError();
    diagnostics = '';
    try {
      diagnostics = await api.diagnosticSummary(true);
      await navigator.clipboard.writeText(diagnostics);
      diagnosticsCopied = true;
      if (diagnosticsCopiedTimer) clearTimeout(diagnosticsCopiedTimer);
      diagnosticsCopiedTimer = setTimeout(() => {
        diagnosticsCopied = false;
        diagnosticsCopiedTimer = undefined;
      }, 2000);
    } catch (error) {
      if (diagnostics) {
        showDetailsDialog($t('app.diagnostics.dialogTitle'), diagnostics, {
          message: $t('app.diagnostics.copyFailed'),
        });
      } else {
        reportError($t('app.diagnostics.collectFailed'), error);
      }
    }
  }

  async function runBenchmark(installedOnly = false): Promise<void> {
    if (benchmarkSetup !== 'idle' || benchmarkRunning || benchmarkStartBlockReason) return;
    if (installedOnly && !benchmarkInstalledPresets.length) return;
    const targets = installedOnly ? [] : benchmarkMissingPresets.map((entry) => entry.model);
    const restricted = targets.find(
      (model) => model.terms_acceptance_required || !model.automated_download_allowed,
    );
    if (restricted) {
      settingsOpen = false;
      if (modalTitle) closeModal();
      openLibrary('browse', undefined, restricted.model_id);
      return;
    }
    benchmarkError = '';
    benchmarkCancelled = false;
    benchmarkSetup = targets.length ? 'downloading' : 'starting';
    try {
      for (const model of targets) {
        if (benchmarkCancelled) return;
        // Never join, cancel, or claim a download started elsewhere.
        if (
          snapshot.runtime.active_job_id ||
          runningDownload ||
          modelDownloads.hasInflightDownload(model.model_id)
        )
          return;
        benchmarkDownloadId = model.model_id;
        let request: Promise<void> | undefined;
        try {
          request = modelDownloads.beginBenchmarkDownload(model.model_id);
          await request;
          setBenchmarkAdded([...new Set([...benchmarkAddedIds, model.model_id])]);
          await refresh();
          await tick();
        } catch (error) {
          if (!benchmarkCancelled && !String(error).includes('download cancelled')) {
            benchmarkError =
              $downloadFailures[model.model_id]?.reason === 'offline'
                ? $t('app.benchmark.downloadServerUnreachable')
                : $t('app.benchmark.downloadFailed', { model: model.name });
          }
          return;
        } finally {
          modelDownloads.forgetInflightDownload(model.model_id, request);
          benchmarkDownloadId = '';
        }
      }
      await refresh();
      await tick();
      if (
        benchmarkCancelled ||
        benchmarkRunning ||
        benchmarkStartBlockReason ||
        (!installedOnly && benchmarkMissingPresets.length)
      )
        return;
      benchmarkSetup = 'starting';
      dismissedBenchmarkKey = '';
      const { modelSpeeds, kandinsky } = readBenchmarkRunPrefs();
      const gpuOnly = readBenchmarkGpuOnly();
      const hasAccelerator = snapshot.capabilities.devices.some(
        (device) => device.type !== 'cpu' && device.id !== 'cpu',
      );
      await api.startBenchmark(undefined, {
        // v4 always times the model types after the score; a tick cleared under 0.8.0's
        // earlier checkbox applies to older engines only.
        model_speeds: benchmarkV4 || modelSpeeds,
        kandinsky: modelSpeeds && kandinsky,
        ...(hasAccelerator && gpuOnly ? { gpu_only: true } : {}),
      });
      await refresh();
    } catch (error) {
      benchmarkError = $t('app.benchmark.cannotStart', {
        message: plainError(error, '', $t).message,
      });
    } finally {
      benchmarkSetup = 'idle';
    }
  }

  async function cancelBenchmarkDownload(): Promise<void> {
    if (benchmarkSetup !== 'downloading') return;
    benchmarkCancelled = true;
    const id = benchmarkDownloadId;
    if (!id) return;
    // The host may register the request just after the click.
    for (let attempt = 0; attempt < 30 && benchmarkDownloadId === id; attempt += 1) {
      try {
        await api.cancelDownload(id);
        return;
      } catch {
        await new Promise((resolve) => setTimeout(resolve, 100));
      }
    }
  }

  async function removeBenchmarkModels(): Promise<void> {
    if (
      benchmarkSetup !== 'idle' ||
      snapshot.runtime.active_job_id ||
      runningDownload ||
      startingJob ||
      movingModels ||
      preparing
    )
      return;
    benchmarkSetup = 'removing';
    benchmarkRemovalMessage = '';
    let freed = 0;
    try {
      for (const id of [...benchmarkAddedIds]) {
        const model = snapshot.catalog.models.find(
          (item) => item.model_id === id && item.installed,
        );
        if (!model) continue;
        if (
          snapshot.runtime.active_job_id ||
          runningDownload ||
          startingJob ||
          movingModels ||
          preparing
        )
          break;
        try {
          await api.removeModel(id);
          freed += model.size_bytes || 0;
          setBenchmarkAdded(benchmarkAddedIds.filter((item) => item !== id));
          await refresh();
          await tick();
        } catch {
          benchmarkRemovalMessage = $t('app.benchmark.removeModelFailed', { model: model.name });
          return;
        }
      }
      if (freed) {
        benchmarkRemovalMessage = $t('app.benchmark.removedFreed', { size: formatBytes(freed) });
        clearTimeout(benchmarkRemovalTimer);
        benchmarkRemovalTimer = setTimeout(() => {
          benchmarkRemovalMessage = '';
        }, 3000);
      }
    } finally {
      benchmarkSetup = 'idle';
    }
  }

  async function copyBenchmark(): Promise<void> {
    if (!snapshot.latest_benchmark) return;
    clearActionError();
    try {
      await navigator.clipboard.writeText(JSON.stringify(snapshot.latest_benchmark, null, 2));
      modalMessage = $t('app.benchmark.jsonCopied');
    } catch (error) {
      reportError($t('app.benchmark.copyJsonFailed'), error);
    }
  }

  async function exportBenchmark(): Promise<void> {
    clearActionError();
    try {
      if (await api.exportBenchmark()) {
        modalMessage = $t('app.benchmark.jsonExported');
      }
    } catch (error) {
      reportError($t('app.benchmark.exportJsonFailed'), error);
    }
  }

  function noteFfmpegProbeFailure(data: Record<string, unknown>): void {
    if (!probeNeedsExternalFFmpeg(data) || (settings.external_ffmpeg_path ?? '').trim()) return;
    const path = String(data.media_path ?? '');
    if (ffmpegNotice?.context === 'open') {
      if (path && !ffmpegNotice.paths.includes(path)) {
        ffmpegNotice = { ...ffmpegNotice, paths: [...ffmpegNotice.paths, path] };
      }
      return;
    }
    if (ffmpegNotice) return;
    ffmpegNotice = { context: 'open', paths: path ? [path] : [] };
  }

  /** Save the FFmpeg the user chose, then re-inspect the videos that failed without it. */
  async function useExternalFFmpeg(path: string): Promise<void> {
    const notice = ffmpegNotice;
    ffmpegNotice = null;
    if (workLocked) {
      reportError($t('app.error.settingsLockedTitle'), '', {
        message: $t('app.error.settingsLockedFfmpeg'),
      });
      return;
    }
    snapshot = { ...snapshot, settings: { ...snapshot.settings, external_ffmpeg_path: path } };
    settingsWrites += 1;
    try {
      if (api.isTauri()) await api.saveSettings(snapshot.settings);
    } catch (error) {
      reportError($t('app.error.saveSettings'), error);
      return;
    }
    if (notice?.context !== 'open') return;
    const retry = snapshot.media.filter(
      (media) =>
        media.probe_status === 'failed' &&
        (notice.paths.includes(media.path) || media.kind === 'video'),
    );
    for (const media of retry) {
      try {
        await api.probePath(media.path);
      } catch (error) {
        console.error('Could not re-inspect the video', media.path, error);
      }
    }
    await refresh();
  }

  function mediaNamesFor(paths: string[]): string[] {
    return mediaNamesForPaths(paths, snapshot.media);
  }

  function buildActionContext(extra?: string): string {
    const lines: string[] = [];
    const activeModel =
      settings.task === 'edit'
        ? editModel
        : settings.task === 'video'
          ? selectedVideoModel
          : selectedModel;
    const modelName = activeModel ? modelDisplayName(snapshot, activeModel.model_id) : '';
    if (modelName) lines.push(`Model: ${modelName}`);
    if (selectedMedia?.kind) {
      lines.push(`File type: ${selectedMedia.kind === 'video' ? 'video' : 'photo'}`);
    }
    if (extra?.trim()) lines.push(extra.trim());
    return lines.join('\n');
  }

  function clearActionError(): void {
    actionError = null;
  }

  /** Route a recoverable failure to Level 2 (status bar or open sheet InlineMessage), with Details on demand (G-4). */
  function reportError(title: string, raw: unknown, options?: MakeActionErrorOptions): void {
    const context = buildActionContext(options?.context);
    actionError = makeActionError(title, raw, {
      ...options,
      ...(context ? { context } : {}),
    });
  }

  function openDetailsDialog(error: ActionError): void {
    detailsDialog = error;
  }

  /** Open the Level 3 structured Details dialog directly (for unexpected/fatal failures or user-clicked Details). */
  function showDetailsDialog(title: string, raw: unknown, options?: MakeActionErrorOptions): void {
    const context = buildActionContext(options?.context);
    detailsDialog = makeActionError(title, raw, {
      ...options,
      ...(context ? { context } : {}),
    });
  }

  function closeDetailsDialog(): void {
    detailsDialog = null;
  }

  function showModal(
    title: string,
    message: string,
    kind: 'message' | 'performance' | 'integrations' = 'message',
  ): void {
    const replacedCancel = modalConfirm?.cancel;
    detailsDialog = null;
    modalTitle = title;
    modalMessage = message;
    modalDetails = [];
    modalKind = kind;
    // A new dialog replaces a question that was open, answers included.
    modalConfirm = null;
    modalDontAskAgain = false;
    replacedCancel?.();
    // The button that had the keyboard may go with the dialog it replaces.
    void tick().then(() => {
      if (modalElement && !modalElement.contains(document.activeElement))
        (modalElement.querySelector<HTMLElement>('[data-autofocus]') ?? modalElement).focus();
    });
  }

  /** Runs a host call the user asked for; a refusal surfaces as a Level 2 inline alert. */
  async function attempt(title: string, run: () => Promise<unknown>): Promise<void> {
    clearActionError();
    try {
      await run();
    } catch (error) {
      reportError(title, error);
    }
  }

  /** Saves a copy of the shown result under a chosen name and folder via the native save panel. */
  async function saveResultAs(): Promise<void> {
    if (!canSaveResultAs || savingResultCopy) return;
    clearActionError();
    const path = selectedOutputPath;
    const context = `${selectedMedia?.id ?? ''}|${path}`;
    savingResultCopy = true;
    try {
      const saved = await api.saveResultAs(path);
      if (saved && `${selectedMedia?.id ?? ''}|${selectedOutputPath}` === context) {
        clearSavedCopyNote();
        savedCopyNote = saved.name;
        savedCopyContext = context;
        savedCopyTimer = setTimeout(clearSavedCopyNote, 20_000);
      }
    } catch (error) {
      // The host's sentence names the folder that failed; this names what was copied (A2-13).
      reportError($t('app.error.saveCopy'), error, {
        context: path ? `Copy of: ${path}` : undefined,
      });
    } finally {
      savingResultCopy = false;
    }
  }

  /** The result on screen becomes an input: it is added (or found) on the host and selected here. */
  async function useResultAsInput(): Promise<void> {
    if (!resultActionsVisible || !selectedOutputPath) return;
    clearActionError();
    let id: string;
    try {
      id = await api.useResultAsInput(selectedOutputPath);
    } catch (error) {
      reportError($t('app.error.useAsInput'), error, {
        context: selectedOutputPath ? `File: ${selectedOutputPath}` : undefined,
      });
      return;
    }
    await refresh();
    ensureTaskMatchesSelection();
    await mediaQueue?.showInput(id);
  }

  async function retryEngine(): Promise<void> {
    retryingEngine = true;
    engineRestartRequested = true;
    try {
      await attempt($t('app.error.restartEngine'), async () => {
        try {
          await api.retryEngine();
        } catch (error) {
          engineRestartRequested = false;
          throw error;
        }
      });
    } finally {
      retryingEngine = false;
    }
  }

  function closeModal(): void {
    resetModal(true);
  }

  function resetModal(cancelled: boolean): void {
    const onCancel = cancelled ? modalConfirm?.cancel : undefined;
    modalTitle = '';
    modalMessage = '';
    modalDetails = [];
    modalConfirm = null;
    modalDontAskAgain = false;
    modalKind = 'message';
    diagnostics = '';
    diagnosticsCopied = false;
    if (diagnosticsCopiedTimer) {
      clearTimeout(diagnosticsCopiedTimer);
      diagnosticsCopiedTimer = undefined;
    }
    integration = null;
    actionError = null;
    onCancel?.();
  }

  async function removeMedia(id: string): Promise<void> {
    clearActionError();
    if (
      inflightMediaIds.has(id) ||
      beingWorkedOn(snapshot.jobs, id, snapshot.runtime.active_batch_job_ids ?? emptyBatchJobIds)
    ) {
      reportError($t('app.error.removeItem'), '', {
        message: $t('queue.row.cannotRemoveRunning'),
      });
      return;
    }
    try {
      if (settings.task && settings.task !== 'video') lastImageTask = settings.task;
      await api.removeMedia(id);
      mediaSettingsWrites.forget(id);
      settingsHistory = pruneMedia(settingsHistory, id);
      histories = without(histories, id);
      historyFailures = without(historyFailures, id);
      pairChoices = without(pairChoices, id);
      await refresh();
      ensureTaskMatchesSelection();
    } catch (error) {
      reportError($t('app.error.removeItem'), error);
    }
  }

  async function removeQueuedJob(jobId: string, mediaId: string): Promise<void> {
    clearActionError();
    try {
      await api.removeQueued(jobId);
      queuedJobKeys.delete(jobId);
      fallbackMediaQueuedKeys.delete(mediaId);
      queuedKeysVersion += 1;
      queueMutationVersion += 1;
      await refresh();
    } catch (error) {
      reportError($t('app.error.takeOutOfQueue'), error);
    }
  }

  async function reorderQueueJobs(jobIds: string[]): Promise<string[]> {
    clearActionError();
    try {
      const order = await api.reorderQueue(jobIds);
      queueMutationVersion += 1;
      await refresh();
      return order;
    } catch (error) {
      reportError($t('app.error.reorderQueue'), error);
      await refresh();
      return [];
    }
  }

  /** Clear removes the list entries only, so it asks first and says what stays. */
  function askClearMedia(): void {
    const count = snapshot.media.length;
    if (count === 0 || snapshot.runtime.active_job_id) return;
    const titleFor = (n: number) => $t('app.clearList.title', { count: n });
    showModal(titleFor(count), $t('app.clearList.body'));
    modalConfirm = {
      label: $t('shell.media.clear'),
      titleFor,
      run: async () => {
        clearActionError();
        try {
          await api.clearMedia();
          folderScanNote = '';
          mediaSettingsWrites.clear();
          // The files a shared Content pick was for are gone; new ones are guessed again.
          if (manualContentByMediaId.has(SHARED_MANUAL_CONTENT_KEY)) {
            const nextManual = new Map(manualContentByMediaId);
            nextManual.delete(SHARED_MANUAL_CONTENT_KEY);
            manualContentByMediaId = nextManual;
            saveManualContent(nextManual);
          }
          await refresh();
        } catch (error) {
          reportError($t('app.clearList.failed'), error);
        }
      },
    };
  }

  const outputTotal = () => compareGroups.reduce((n, group) => n + group.outputs.length, 0);
  const movableOutputJobIds = (): string[] =>
    compareGroups.flatMap((group) =>
      group.outputs
        .filter((entry) => entry.result.available !== false && !trashBlockReasonFor(entry.result))
        .map((entry) => entry.result.job_id),
    );
  const movableOutputTotal = () => movableOutputJobIds().length;

  function removeResultLocally(mediaId: string, jobId: string): void {
    const showingThis =
      (selectedMedia?.id === mediaId &&
        (selectedMedia.kind === 'video'
          ? videoChoice.showing === jobId || selectedOutputJobId === jobId
          : choice.showing === jobId ||
            choice.against === jobId ||
            selectedOutputJobId === jobId)) ||
      pairChoices[mediaId]?.showing === jobId ||
      pairChoices[mediaId]?.against === jobId;

    bulkHistories = bulkHistories.map((entry) => {
      if (entry.media_id !== mediaId) return entry;
      const results = entry.results.filter((row) => row.job_id !== jobId);
      const nextDefault = results.find((row) => row.available)?.job_id ?? null;
      return {
        ...entry,
        results,
        total_count: results.length,
        completed_count: results.filter((row) => row.status === 'completed').length,
        available_count: results.filter((row) => row.available).length,
        default_result_id: nextDefault,
      };
    });
    if (histories[mediaId]) {
      const results = histories[mediaId].results.filter((row) => row.job_id !== jobId);
      const nextDefault = results.find((row) => row.available)?.job_id ?? null;
      histories = {
        ...histories,
        [mediaId]: {
          ...histories[mediaId],
          results,
          total_count: results.length,
          completed_count: results.filter((row) => row.status === 'completed').length,
          available_count: results.filter((row) => row.available).length,
          default_result_id: nextDefault,
        },
      };
    }
    if (comparePicks.some((pick) => pick.kind === 'output' && pick.job_id === jobId)) {
      setComparePicks(
        comparePicks.filter((pick) => !(pick.kind === 'output' && pick.job_id === jobId)),
      );
    }
    if (rememberedResults[jobId]) {
      const { [jobId]: _dropped, ...restRemembered } = rememberedResults;
      rememberedResults = restRemembered;
    }
    if (showingThis) {
      pairChoices = {
        ...pairChoices,
        [mediaId]: { showing: ORIGINAL, against: ORIGINAL, pinned: true },
      };
    }
  }

  function markResultMissingLocally(mediaId: string, jobId: string): void {
    const mark = (entry: MediaResults): MediaResults => {
      if (entry.media_id !== mediaId) return entry;
      const results = entry.results.map((row) =>
        row.job_id === jobId ? { ...row, available: false } : row,
      );
      return {
        ...entry,
        results,
        available_count: results.filter((row) => row.available).length,
      };
    };
    bulkHistories = bulkHistories.map(mark);
    if (histories[mediaId]) {
      histories = { ...histories, [mediaId]: mark(histories[mediaId]) };
    }
  }

  async function reloadHistoriesAfterTrash(mediaIds: string[]): Promise<void> {
    await loadBulkHistories(bulkKey);
    if (
      selectedImage &&
      desiredHistoryKey &&
      (mediaIds.length === 0 || mediaIds.includes(selectedImage.id))
    ) {
      await loadResultHistory(desiredHistoryKey);
    }
  }

  function showTrashDetailsModal(err: TrashErrorState): void {
    showDetailsDialog($t('app.error.moveToTrash', { trash: trashWord }), err.raw ?? '', {
      message: trashErrorMessage(err, trashWord, $t),
      context: err.path ? `File: ${err.path}` : undefined,
    });
  }

  async function hideSingleResult(mediaId: string, result: ResultSummary): Promise<void> {
    if (trashingJobIds.has(result.job_id)) return;
    const next = new Set(trashingJobIds);
    next.add(result.job_id);
    trashingJobIds = next;
    if (trashError?.jobId === result.job_id) trashError = null;
    try {
      await api.hideResult(result.job_id);
      removeResultLocally(mediaId, result.job_id);
      await refresh();
      await reloadHistoriesAfterTrash([mediaId]);
    } catch (error) {
      trashError = {
        jobId: result.job_id,
        mediaId,
        name: outputDisplayName(result),
        path: result.output_path,
        kind: 'error',
        raw: error,
        source: 'outputs',
      };
    } finally {
      const done = new Set(trashingJobIds);
      done.delete(result.job_id);
      trashingJobIds = done;
    }
  }

  function askTrashSingleResult(
    mediaId: string,
    result: Pick<ResultSummary, 'job_id' | 'output_path' | 'output_name' | 'model_label'>,
    source: 'outputs' | 'statusbar' = 'outputs',
  ): Promise<void> {
    if (trashingJobIds.has(result.job_id) || trashBlockReasonFor(result)) {
      return Promise.resolve();
    }
    if (settings.confirm_trash_output === false) {
      return trashSingleResult(mediaId, result, source);
    }
    const name = outputDisplayName(result, $t);
    return new Promise<void>((resolve) => {
      let settled = false;
      const finish = () => {
        if (settled) return;
        settled = true;
        resolve();
      };
      showModal(
        trashMoveOneDialogTitle(name, trashWord, $t),
        trashMoveAllDialogBody(trashWord, $t, 1),
      );
      modalConfirm = {
        label: $t('statusBar.action.moveToTrash', { trash: trashWord }),
        confirmDefault: true,
        dontAskAgain: {
          label: $t('stopPrompt.dontAskAgain'),
          hint: $t('outputs.trash.dontAskHint'),
        },
        cancel: finish,
        run: async (dontAsk = false) => {
          try {
            if (dontAsk) {
              await setPreference('confirm_trash_output', false);
            }
            await trashSingleResult(mediaId, result, source);
          } finally {
            finish();
          }
        },
      };
    });
  }

  async function trashSingleResult(
    mediaId: string,
    result: Pick<ResultSummary, 'job_id' | 'output_path' | 'output_name' | 'model_label'>,
    source: 'outputs' | 'statusbar' = 'outputs',
  ): Promise<void> {
    if (trashingJobIds.has(result.job_id) || trashBlockReasonFor(result)) return;
    const name = outputDisplayName(result);
    const next = new Set(trashingJobIds);
    next.add(result.job_id);
    trashingJobIds = next;
    if (trashError?.jobId === result.job_id) trashError = null;
    try {
      const answer = await api.trashResult(result.job_id);
      if (answer.code === 'moved' || answer.code === 'deleted') {
        removeResultLocally(mediaId, result.job_id);
        showTrashNote(
          answer.code === 'deleted'
            ? trashDeleteOneStatus(name)
            : trashMoveOneStatus(name, trashWord),
        );
        await refresh();
        await reloadHistoriesAfterTrash([mediaId]);
      } else if (answer.code === 'missing') {
        markResultMissingLocally(mediaId, result.job_id);
        await reloadHistoriesAfterTrash([mediaId]);
      } else if (answer.code === 'no_trash') {
        trashError = {
          jobId: result.job_id,
          mediaId,
          name,
          path: result.output_path,
          kind: 'no_trash',
          source,
        };
      } else if (answer.code === 'in_use') {
        trashError = {
          jobId: result.job_id,
          mediaId,
          name,
          path: result.output_path,
          kind: 'in_use',
          source,
        };
      } else if (answer.code === 'blocked') {
        await refresh();
        await reloadHistoriesAfterTrash([mediaId]);
      }
    } catch (error) {
      trashError = {
        jobId: result.job_id,
        mediaId,
        name,
        path: result.output_path,
        kind: 'error',
        raw: error,
        source,
      };
    } finally {
      const done = new Set(trashingJobIds);
      done.delete(result.job_id);
      trashingJobIds = done;
    }
  }

  /** Move all eligible listed outputs to the system Trash; confirms with Cancel as default. */
  function askTrashAllOutputs(): void {
    const count = movableOutputTotal();
    if (count === 0 || snapshot.runtime.active_job_id || trashingAllOutputs) return;
    const titleFor = (n: number) => trashMoveAllDialogTitle(n, trashWord);
    showModal(titleFor(count), trashMoveAllDialogBody(trashWord, $t, count));
    modalConfirm = {
      label: $t('statusBar.action.moveToTrash', { trash: trashWord }),
      cancelLast: true,
      titleFor,
      countOf: movableOutputTotal,
      run: async () => {
        const jobIds = movableOutputJobIds();
        if (trashingAllOutputs || jobIds.length === 0) return;
        trashingAllOutputs = true;
        trashError = null;
        const shownMediaId = selectedMedia?.id ?? '';
        const shownJobId = selectedOutputJobId;
        try {
          const summary = await api.trashAllResults(jobIds);
          await refresh();
          await reloadHistoriesAfterTrash([]);
          const remainingIds = new Set(
            bulkHistories.flatMap((entry) => entry.results.map((row) => row.job_id)),
          );
          const nextPicks = comparePicks.filter(
            (pick) => pick.kind === 'original' || remainingIds.has(pick.job_id),
          );
          if (nextPicks.length !== comparePicks.length) {
            setComparePicks(nextPicks);
          }
          const trashedIdSet = new Set(jobIds.filter((id) => !remainingIds.has(id)));
          if (trashedIdSet.size > 0) {
            const nextRemembered: Record<string, ResultSummary> = {};
            for (const [id, entry] of Object.entries(rememberedResults)) {
              if (!trashedIdSet.has(id) && remainingIds.has(id)) nextRemembered[id] = entry;
            }
            rememberedResults = nextRemembered;
            const nextHistories: Record<string, MediaResults> = {};
            for (const [mId, hist] of Object.entries(histories)) {
              const filtered = hist.results.filter((row) => !trashedIdSet.has(row.job_id));
              nextHistories[mId] =
                filtered.length === hist.results.length
                  ? hist
                  : {
                      ...hist,
                      results: filtered,
                      total_count: filtered.length,
                      completed_count: filtered.filter((r) => r.status === 'completed').length,
                      available_count: filtered.filter((r) => r.available).length,
                      default_result_id: filtered.find((r) => r.available)?.job_id ?? null,
                    };
            }
            histories = nextHistories;
          }
          let nextChoices = { ...pairChoices };
          let choicesChanged = false;
          for (const [mId, currentChoice] of Object.entries(nextChoices)) {
            const showingGone =
              currentChoice.showing !== ORIGINAL && !remainingIds.has(currentChoice.showing);
            const againstGone =
              currentChoice.against !== ORIGINAL && !remainingIds.has(currentChoice.against);
            if (showingGone || againstGone) {
              nextChoices[mId] = {
                showing: showingGone ? ORIGINAL : currentChoice.showing,
                against: showingGone || againstGone ? ORIGINAL : currentChoice.against,
                pinned: true,
              };
              choicesChanged = true;
            }
          }
          if (
            shownMediaId &&
            shownJobId &&
            !remainingIds.has(shownJobId) &&
            !nextChoices[shownMediaId]
          ) {
            nextChoices[shownMediaId] = { showing: ORIGINAL, against: ORIGINAL, pinned: true };
            choicesChanged = true;
          }
          if (choicesChanged) pairChoices = nextChoices;
          const line = trashMoveAllStatus(
            summary.moved,
            summary.stayed,
            trashWord,
            undefined,
            summary.deleted ?? 0,
          );
          if (line) showTrashNote(line);
        } catch (error) {
          trashError = {
            jobId: '',
            mediaId: '',
            name: $t('app.trash.theseOutputs'),
            path: '',
            kind: 'error',
            raw: error,
            source: 'statusbar',
          };
        } finally {
          trashingAllOutputs = false;
        }
      },
    };
  }

  /** Clear in Outputs empties the list of results only; the files stay where they are. */
  function askClearOutputs(): void {
    const count = outputTotal();
    if (count === 0 || snapshot.runtime.active_job_id) return;
    const titleFor = (n: number) => $t('app.clearOutputs.title', { count: n });
    showModal(titleFor(count), $t('app.clearOutputs.body'));
    modalConfirm = {
      label: $t('shell.media.clear'),
      titleFor,
      countOf: outputTotal,
      run: async () => {
        clearActionError();
        try {
          await api.clearResults();
          setComparePicks([]);
          unpinResults(snapshot.media.map((media) => media.id));
          await refresh();
          await loadBulkHistories(bulkKey);
        } catch (error) {
          reportError($t('app.clearOutputs.failed'), error);
        }
      },
    };
  }

  async function confirmModal(): Promise<void> {
    const confirm = modalConfirm;
    const dontAsk = modalDontAskAgain;
    resetModal(false);
    await confirm?.run(dontAsk);
  }

  function resetView(): void {
    previewPane?.resetView();
  }

  function resetProgressivePreview(jobId = ''): void {
    lastLivePreviewSequence = 0;
    previewPane?.resetProgressivePreview(jobId);
  }

  function queueProgressiveTile(message: WorkerEnvelope): void {
    previewPane?.queueProgressiveTile(message, snapshot.runtime.active_job_id);
  }

  let recipesLibraryGroup: 'recommended' | undefined;

  function openRecipesLibrary(): void {
    recipesLibraryGroup = undefined;
    recipesLibraryOpen = true;
    ensureRecipesLibrary();
  }

  function openWorkflows(): void {
    recipesLibraryGroup = 'recommended';
    recipesLibraryOpen = true;
    ensureRecipesLibrary();
  }

  function closeRecipesLibrary(): void {
    recipesLibraryOpen = false;
    actionError = null;
    void tick().then(() => document.querySelector<HTMLButtonElement>('.recipes-trigger')?.focus());
  }

  function togglePinRecipe(id: string): void {
    updateSettings({ recipe_pins: togglePin(snapshot.settings.recipe_pins, id) });
  }

  async function duplicateRecipe(recipe: Recipe): Promise<string | undefined> {
    if (snapshot.recipes.length >= 100) return undefined;
    clearActionError();
    const copy: Recipe = {
      ...structuredClone(recipe),
      id: crypto.randomUUID(),
      name: duplicateName(recipe.name, snapshot.recipes),
    };
    try {
      await api.saveRecipe(copy);
      if (api.isTauri()) await refresh();
      else snapshot = { ...snapshot, recipes: [...snapshot.recipes, copy] };
      return copy.id;
    } catch (error) {
      reportError($t('app.error.saveRecipe'), error);
      return undefined;
    }
  }

  async function renameRecipe(recipe: Recipe, name: string): Promise<boolean> {
    const trimmed = name.trim().slice(0, 60);
    if (!trimmed) return false;
    clearActionError();
    const updated: Recipe = { ...structuredClone(recipe), name: trimmed };
    try {
      await api.saveRecipe(updated);
      if (api.isTauri()) await refresh();
      else {
        snapshot = {
          ...snapshot,
          recipes: snapshot.recipes.map((entry) => (entry.id === updated.id ? updated : entry)),
        };
      }
      return true;
    } catch (error) {
      reportError($t('app.error.saveRecipe'), error);
      return false;
    }
  }

  async function deleteRecipe(recipeId: string): Promise<boolean> {
    clearActionError();
    try {
      await api.deleteRecipe(recipeId);
      if (api.isTauri()) await refresh();
      else {
        snapshot = {
          ...snapshot,
          recipes: snapshot.recipes.filter((entry) => entry.id !== recipeId),
          settings: {
            ...snapshot.settings,
            recipe_pins: (snapshot.settings.recipe_pins ?? []).filter((id) => id !== recipeId),
            recipe_recent: (snapshot.settings.recipe_recent ?? []).filter((id) => id !== recipeId),
          },
        };
      }
      return true;
    } catch (error) {
      reportError($t('app.error.deleteRecipe'), error);
      return false;
    }
  }

  const statusBarActions: StatusBarActions = {
    openDownloadLibrary: (modelId) => openLibrary('browse', undefined, modelId),
    revealSavedCopy: async () => {
      clearActionError();
      try {
        await api.revealSavedCopy();
      } catch (error) {
        reportError($t('app.error.showSavedCopy'), error);
      }
    },
    openDownloadPage: () => attempt($t('app.error.openDownloadPage'), () => api.openDownloadPage()),
    retryEngine,
    revealResult: () =>
      !resultActionsVisible || !selectedOutputPath
        ? Promise.resolve()
        : runResultOpener($t('app.error.showResult'), selectedOutputPath, () =>
            api.revealResult(selectedOutputPath),
          ),
    openResult: () =>
      !resultActionsVisible || !selectedOutputPath
        ? Promise.resolve()
        : runResultOpener($t('app.error.openResult'), selectedOutputPath, () =>
            api.openResult(selectedOutputPath),
          ),
    saveResultAs,
    useResultAsInput,
    trashResult: () =>
      !canTrashResult || !selectedOutput || !selectedMedia
        ? Promise.resolve()
        : askTrashSingleResult(selectedMedia.id, selectedOutput, 'statusbar'),
    retryTrashError: () => {
      const err = trashError;
      if (!err || !err.jobId || !err.mediaId) return Promise.resolve();
      return trashSingleResult(
        err.mediaId,
        {
          job_id: err.jobId,
          output_path: err.path,
          output_name: err.name,
          model_label: err.name,
        },
        err.source ?? 'statusbar',
      );
    },
    revealTrashError: () => {
      const err = trashError;
      if (!err?.path) return Promise.resolve();
      return runResultOpener($t('app.error.showResult'), err.path, () =>
        api.revealResult(err.path),
      );
    },
    showTrashErrorDetails: () => {
      if (trashError) showTrashDetailsModal(trashError);
    },
    showActionErrorDetails: () => {
      if (actionError) openDetailsDialog(actionError);
    },
    addToQueue,
    cancelSelectedImage,
    cancelWork,
    cancelPreparation,
    cancelAllDownloads,
    clickFootPreview,
    startSection,
    stopSection,
    openSquarePreview,
    openSectionPreview,
    startScope,
    startEditRest,
    prepareAndStart,
    armStartAfterDownload,
    start,
    tryAnother: expandTryAnotherRun,
    openBenchmark: () => {
      if (rawBenchmarkOutcomeKey) dismissedBenchmarkKey = rawBenchmarkOutcomeKey;
      openSettings('benchmark');
    },
    dismissBenchmark: () => {
      if (rawBenchmarkOutcomeKey) dismissedBenchmarkKey = rawBenchmarkOutcomeKey;
    },
  };

  const enhanceActions: EnhancePanelActions = {
    setTask,
    setMediaScope,
    updateSettings: (patch) => applyEnhance(patch),
    openRecipeEditor,
    openRecipesLibrary,
    applyPreset,
    applyRecipe,
    addRecipe,
    updateRecipe,
    applyWorkflow,
    setContent,
    setUpscaleMethod,
    radioGroupKeydown,
    toggleFix,
    checkPhoto: api.requestDiagnosis,
    cancelCheckDownload: cancelDownloadById,
    useSuggestion: async (planId, offers) => {
      usingSuggestion = true;
      patchCompareEnded = '';
      try {
        const open = snapshot.media.find((media) => media.selected) ?? snapshot.media[0];
        if (open?.own_settings && snapshot.settings.task !== 'edit') {
          const patch = suggestionEnhancePatch(
            snapshot.runtime.autopilot,
            planId,
            offers ?? [],
            effectiveSettings(sharedSettings, open),
            snapshot,
          );
          if (!patch) throw new Error('The photo or the settings changed.');
          applyEnhance(patch, { label: $t('app.history.suggestionLabel') });
          return;
        }
        const before = enhancePart(snapshot.settings);
        const beforeTask = historyTaskMeta(snapshot.settings);
        if (offers?.length) await api.useSuggestion(planId, offers);
        else await api.useSuggestion(planId);
        if (api.isTauri()) await refresh();
        if (beforeTask.task !== 'edit' && snapshot.settings.task !== 'edit') {
          settingsHistory = pushSettingsHistory(
            settingsHistory,
            before,
            enhancePart(snapshot.settings),
            {
              scope: { kind: 'shared' },
              beforeTask,
              afterTask: historyTaskMeta(snapshot.settings),
            },
          );
        }
      } catch (error) {
        if (errorMessageText(error) === 'The photo or the settings changed.') await refresh();
        throw error;
      } finally {
        usingSuggestion = false;
      }
    },
    undoSuggestion: async () => {
      const before = enhancePart(snapshot.settings);
      const beforeTask = historyTaskMeta(snapshot.settings);
      await api.undoSuggestion();
      if (api.isTauri()) await refresh();
      if (beforeTask.task !== 'edit' && snapshot.settings.task !== 'edit') {
        settingsHistory = pushSettingsHistory(
          settingsHistory,
          before,
          enhancePart(snapshot.settings),
          {
            scope: { kind: 'shared' },
            beforeTask,
            afterTask: historyTaskMeta(snapshot.settings),
          },
        );
      }
    },
    suggestionCost: api.suggestionCost,
    previewSuggestion: (plan, offers) => void previewSuggestion(plan, offers),
    dismissSuggestion: () => {
      patchCompareEnded = '';
      suggestionPick = null;
    },
    loadSpeeds: api.modelSpeeds,
    pickFixModel,
    pickUpscaler,
    pickPhotoModel: (model) => usePhotoModelForJob(model),
    pickVideoModel: (model) => useVideoModelForJob(model),
    resetPicks,
    seeFixOnPhoto,
    previewStepParams,
    showCropGuide,
    setSequenceRate: (mediaId, fps) => void setSequenceRate(mediaId, fps),
    paintRepair: () => void paintRepair(),
    paintRemove: () => void paintRemove(),
    useRemoveMiGan: () => chooseRemoveMethod('gan'),
    paintText: () => void paintText(),
    paintArea: (step, label) => void paintArea(step, label),
    clearArea: (step) => void clearArea(step),
    paintEditMask: () => {
      if ($paintTarget && targetStep($paintTarget) === EDIT_MASK_STEP) {
        void endPainting(true);
      } else {
        void paintArea(EDIT_MASK_STEP, $t('statusBar.action.edit'));
      }
    },
    clearEditMask: () => void clearArea(EDIT_MASK_STEP),
    expandChanged: showExpandOriginal,
    showEditMask,
    addEditReferences: () => void addEditReferences(),
    removeEditReferences: (ids) => void removeEditReferences(ids),
    chooseEditUserLoras,
    removeEditUserLora,
    setEditUserLoraWeight,
    setSize,
    openLibrary,
    moveFix,
    chooseCustomModel,
    changeCheckpointConsent,
    openAnyLicense,
    openAnySource,
    openCustomEdit: () => {
      customEditOpen = true;
    },
    runDownload,
    retryPlan: () => planClient.retry(),
    useEditAlternative,
    useRecommendedEdit,
    checkEditMemory: () => {
      if (editRequestKey) void refreshEditMemory();
      else
        void api
          .refreshCapabilities()
          .then(refresh)
          .catch(() => undefined);
    },
    chooseEditRuntime,
    retryOnCpu,
    retryWithSafeMemory,
    retryAt2x,
    chooseModelFolder,
    resetModelFolder,
    chooseInAdvanced,
    useDefaultsForSession,
    chooseOutput,
    openSettings,
    refreshCapabilities: async () => {
      clearActionError();
      try {
        await api.refreshCapabilities();
        return true;
      } catch (error) {
        reportError($t('app.error.refreshHardware'), error);
        return false;
      }
    },
  };

  let enhanceView: EnhancePanelView;
  $: enhanceView = {
    page,
    snapshot,
    settings,
    defaultSettings,
    selectedMedia,
    settingsLocked,
    runBusy,
    paintClosedHere,
    movingModels,
    lockReason,
    activeQuality,
    restoring,
    usingTemporalVideo,
    videoTask,
    selectedModel,
    selectedVideoModel,
    editModel,
    editFit,
    editOverMinimum,
    editSpeed: editSpeedNow,
    editAddon,
    editRuntime,
    editingDevice,
    editSupported,
    editBlockReason: editBlockShown,
    editPlanNote: expandDeviceBlocked ? '' : editPlanNote,
    editAlternativeText: expandDeviceBlocked ? '' : editAlternativeText,
    expandNeedsModel,
    editPreviews: visibleEditPreviews,
    editMemoryPreview: hasEditPreview
      ? (activeEditPreview ?? preferredEditPreview ?? null)
      : undefined,
    preservingHdr,
    hdrPreservationAvailable,
    hdrModelCompatible,
    audioDisabled,
    audioModels,
    selectedAudioModel,
    quickDownload,
    bestDownload,
    activeRecipeIds,
    updatableRecipe,
    sizeResult,
    sizePhotos,
    sizeMaxScale,
    bestModel,
    imageFixes,
    noRestoreModel,
    planState: $planState,
    plan,
    changedPicks: pickedChanges,
    videoAvailable,
    activeDevice,
    downloadMap,
    downloadFailures: $downloadFailures,
    canOpenTrials,
    canTryOthers,
    customModelNeedsOptIn,
    intelMacEdition,
    windowsArmEdition,
    licenseReviewModel,
    preparing,
    hasNothingToRun,
    nothingToRunReason,
    disabledStartReason,
    temporalUnavailableReason,
    removeGenerativeNote,
    removeWholeNote,
    chosenPhotoModel,
    photoModelReason,
    photoPlans,
    fixPlanSupported,
    downloads,
    flashVideo,
    videoMemoryEngine,
    selectedMemory,
    outputDimensions,
    lastFailure: effectiveLastFailure,
    lastFailureRaw: effectiveLastFailureRaw,
    acceleratorFailure: Boolean(effectiveLastFailure) && acceleratorFailure,
    safeMemoryFixOffered: Boolean(effectiveLastFailure) && safeMemoryFixOffered,
    upscaleAt2xFixOffered: Boolean(effectiveLastFailure) && upscaleAt2xFixOffered,
    interpolationSupported,
    patchLink: patchLinkOffer,
    suggestionPreviewing: Boolean(suggestionPick && patchOn),
    startSeconds: settings.task === 'edit' ? effectiveEditSeconds : $startSeconds,
    startAnswer: settings.task === 'edit' ? effectiveEditAnswer : $startAnswer,
    estimatePending:
      settings.task === 'edit'
        ? $editPending || (Boolean(settings.then_upscale) && $startPending)
        : $startPending,
    estimateScope:
      settings.task === 'edit' && editWanted
        ? { kind: 'edit', input: { ...editWanted.input, media_ids: editWanted.mediaIds } }
        : startWanted
          ? { kind: 'start', media_ids: startWanted.mediaIds, input: startWanted.input }
          : null,
    // The host counts what Start would queue: a photo it skips is not in the time (A2-06).
    costCount:
      settings.task === 'edit'
        ? estimateSelection.length
        : ($startAnswer?.jobs ??
          (allHasOwnSettings && settings.batch_mode && estimateSelection.length > 1
            ? allQueuePlanInfo.runnableCount
            : estimateSelection.length)),
    repairFacts,
    removeFacts,
    textFacts,
    areaFacts,
    editMasked,
    editMaskPainting: Boolean($paintTarget && targetStep($paintTarget) === EDIT_MASK_STEP),
    editMaskBounds,
    editSeveral: queueSelection.length > 1,
    editBatchCount,
    editPaintedCount,
    editReferences,
    editUserLoras,
    editUserLoraNote,
    editUserLorasPicking,
    editDropCount: canDropEditReference ? dropPathsCount : 0,
    editDropping: canDropEditReference && droppingOverComposer,
    patchOffered: Boolean(
      settings.task !== 'edit' && !shownView.singleFrame && patchAvailable && patchMedia,
    ),
    patchShown: patchOn,
    patchBlocked: patchJobBusy,
    patchEmpty: patchPlan.length === 0 && (!suggestionPick || Boolean(patchOwnerId && !patchOn)),
    contentAuto,
    contentAutoReason,
    compactLayout,
  };
</script>

<svelte:window
  on:pointerdown={previewMenuPointerDown}
  on:keydown={previewMenuKeyDown}
  on:online={() => (offline = false)}
  on:offline={() => (offline = true)}
/>

{#snippet statusBar()}
  {@const statusBarView = {
    runtime: {
      ...statusSnapshot.runtime,
      status_title: statusText.translateRuntimeTitle(statusSnapshot.runtime.status_title, $t),
    },
    settings,
    booting,
    cancelling,
    stoppingOne,
    saving,
    savingShown,
    optimisticRun: Boolean(optimisticRun),
    optimisticRunCount: optimisticRun?.count ?? 0,
    startingEngine,
    showJobProgress,
    showProgressNumbers,
    selectedIsSaving,
    activeStepTitle,
    downloadStatus,
    preparing,
    downloadFailureLine,
    effectiveStatusTitle,
    queueEndSummary,
    queueEndFailure,
    queuedCount,
    activityDetail: panelNoteDuringRun && panelNote ? panelNote : activityDetail,
    downloadedNote,
    visibleStoppedNote,
    idleSummary,
    runningStatusDetail: statusText.translateRuntimeDetail(runningStatusDetail, $t),
    effectiveStatusDetail,
    downloadDetailText,
    folderScanNote,
    resumedQueueNote,
    addNote,
    panelNote,
    skippedStartNote,
    skippedUnreadableNote,
    allBlockedNote,
    savedCopyNote,
    trashNote,
    trashError,
    actionError:
      customEditOpen ||
      recipesLibraryOpen ||
      libraryOpen ||
      settingsOpen ||
      Boolean(modalTitle && (modalKind === 'performance' || modalKind === 'integrations'))
        ? null
        : actionError,
    trashName: trashWord,
    canTrashResult,
    trashingResult: Boolean(selectedOutputJobId && trashingJobIds.has(selectedOutputJobId)),
    trashResultDisabledReason,
    hardwareNote,
    hardwareHint,
    queueEta,
    nextQueueEstimate,
    shownEta,
    livePreviewWarning,
    retryingEngine,
    resultActionsVisible,
    resultOpenerError: resultOpenerError?.error ?? null,
    selectedOutputName,
    resultActions,
    canSaveResultAs,
    savingResultCopy,
    queueStuck,
    addLabel,
    addSingleDisabled,
    addSingleTitle,
    canAddMore,
    addMoreTitle,
    canCancelSelectedImage,
    cancellingImage,
    selectedIsRunning,
    selectedMedia,
    inflightJobCount,
    preparingCancelled,
    activeDownloads,
    preparingPendingIds,
    cancellingDownloads: $cancellingDownloads,
    squareOffered,
    sectionOffer,
    sectionOn,
    sectionState,
    anyPreviewOn,
    patchOn,
    patchNeedsDownload,
    patchDownloading,
    patchDownloadSize,
    offline,
    bothPreviewsOffered,
    footPreviewDisabled,
    footPreviewTitle,
    squareDisabled,
    squareDisabledReason,
    sectionDisabled,
    sectionDisabledReason,
    scopeChoice,
    canStartOne,
    canPrepareOne,
    oneTitle,
    startBlockReason,
    offerEditRest,
    canStartAll,
    canPrepareAll,
    allTitle,
    allBlockReason,
    downloads,
    allDownloads,
    allPhrase,
    canStartRest,
    editBatchLeft,
    canPrepare,
    singleHint,
    startVerb,
    startAfterOffer,
    batchLabel,
    queueSelection,
    startAfterDownload,
    canStart,
    expandMode: expandModeNow,
    expand:
      editExpandNow && selectedMedia
        ? {
            ...((line) => ({
              ...line,
              newWidth: line.newWidth * editResultScale,
              newHeight: line.newHeight * editResultScale,
            }))(expandSizeLine(selectedMedia, editExpandNow)),
            tryAnotherSeed: expandTryAnother ? expandNextSeed : null,
          }
        : null,
  } satisfies StatusBarView}
  <StatusBar
    view={statusBarView}
    actions={statusBarActions}
    bind:anchor={previewMenuAnchor}
    bind:button={previewMenuBtn}
    bind:previewMenuOpen
  />
{/snippet}

<svelte:head>
  <title
    >{selectedMedia
      ? $t('shell.windowTitleWithFile', { name: selectedMedia.name })
      : 'LocalSR'}</title
  >
</svelte:head>

<div
  class="app-shell"
  class:booting
  class:mac={isMac}
  inert={whatsNewOpen}
  style={`--ui-scale:${(settings.interface_scale ?? 100) / 100}`}
>
  <span
    class="visually-hidden"
    role="status"
    aria-label={$t('shell.estimateMeasurementAria')}
    aria-live="polite"
  >
    {$measurementAnnouncement}
  </span>
  {#if settings.appearance === 'christmas' && (settings.festive_snow ?? true)}
    <div class="festive-snow" aria-hidden="true"></div>
  {/if}
  <AppToolbar {snapshot} bind:page {compactLayout} {openSettings} />

  <TopNotices
    {snapshot}
    {settings}
    busy={workLocked || inflightMediaIds.size > 0 || Boolean(runningDownload)}
    bind:updateNoticeVisible
    {engineOffer}
    engineError={$engineError.message}
    engineUnreachable={$engineError.unreachable ?? null}
    linuxMenuBusy={$linuxMenuBusy}
    {booting}
    setupPending={settings.privacy_choice_made === false}
    {setupFinishedInSession}
    onOpenHardware={() => openSettings('performance', 'hardware')}
    onRetrySkippedDevice={async (deviceId, family) => {
      clearActionError();
      try {
        await api.clearDeviceCrash(deviceId, family);
      } catch (error) {
        reportError($t('app.error.refreshHardware'), error);
      }
    }}
    {downloadEngine}
    {cancelEngineDownload}
    {dismissGpuDownloadNotice}
    {acceptLinuxMenu}
    {dismissLinuxMenu}
    {attempt}
  />
  <main
    class="workspace"
    class:compare-media-hidden={mainTab === 'compare' &&
      layout.compareMediaToggle &&
      compareMediaHidden &&
      (!compactLayout || page !== 'media')}
    class:photo-focus={photoFocus}
  >
    <MediaQueue
      bind:this={mediaQueue}
      skipReasons={rowSkipReasons}
      groups={compareGroups}
      thumbnailsActive={!booting &&
        snapshot.runtime.worker === 'ready' &&
        !snapshot.runtime.active_job_id}
      {requestThumbnail}
      picks={comparePicks}
      togglePick={toggleComparePick}
      clearPicks={() => setComparePicks([])}
      clearOutputs={askClearOutputs}
      trashResult={(mediaId, result) => askTrashSingleResult(mediaId, result, 'outputs')}
      retryTrashResult={(mediaId, result) => trashSingleResult(mediaId, result, 'outputs')}
      hideResult={hideSingleResult}
      trashAllOutputs={askTrashAllOutputs}
      trashBlockReason={trashBlockReasonFor}
      {trashError}
      onShowTrashDetails={showTrashDetailsModal}
      revealOutput={(path) => api.revealResult(path)}
      {trashingAllOutputs}
      {trashingJobIds}
      shown={shownPick}
      {showResult}
      openCompare={() => {
        if (comparePicks.length < 2) return;
        enterCompare();
      }}
      compareActive={mainTab === 'compare'}
      {comparePickNote}
      historyError={bulkHistoryError}
      openerError={resultOpenerError}
      items={snapshot.media}
      jobs={snapshot.jobs}
      activeJobId={snapshot.runtime.active_job_id}
      activeProgress={snapshot.runtime.progress}
      {patchRunningMediaId}
      {activeJobSteps}
      {stepNameSettings}
      {showJobProgress}
      {showProgressNumbers}
      savingJobIds={savingShownIds}
      previewJobIds={sectionJobIds}
      engineJobIds={snapshot.runtime.active_batch_job_ids ?? emptyBatchJobIds}
      compactHidden={page !== 'media'}
      scopeWarning={Boolean(selectedMedia) && !mediaMatchesTask}
      {scopeHint}
      {benchmarkRunning}
      {inflightMediaIds}
      selectQueueMedia={(id) => {
        if (mainTab === 'compare') {
          toggleComparePick({ kind: 'original', media_id: id });
          return Promise.resolve();
        }
        return selectQueueMedia(id);
      }}
      {addFiles}
      {addFolder}
      locked={settingsLocked}
      {removeMedia}
      removeQueued={removeQueuedJob}
      reorderQueue={reorderQueueJobs}
      retryJob={retrySingleJob}
      ownPlanLine={ownPlanLineFor}
      clearMedia={askClearMedia}
      onSkipToStart={primaryStartEnabled ? focusPrimaryStart : undefined}
    />

    <div
      class="main-area"
      role="region"
      aria-label={$t('shell.viewer.paneAria')}
      class:compact-hidden={page !== 'preview'}
    >
      {#if mainTab === 'compare'}
        {#if compareRequestError}<div class="compare-request-error">
            <InlineMessage raw={compareRequestError} onTryAgain={retryComparePicks} />
          </div>{/if}
        <ComparePane
          bind:this={comparePane}
          items={compareItems}
          engineBusy={videoEngineBusy}
          generation={effectiveCompareGeneration}
          generationPending={compareGenerationPending}
          onRetry={retryComparePicks}
          requestRegions={(generation, regions) =>
            api.isTauri() ? api.requestCompareRegions(generation, regions) : Promise.resolve()}
          clearRegions={() => (api.isTauri() ? api.clearCompareRegions() : Promise.resolve())}
          layout={compareLayout}
          setLayout={(layout) => (compareLayout = layout)}
          swapItems={(first, second) => setComparePicks(swapSlots(comparePicks, first, second))}
          removeItem={(key) =>
            setComparePicks(comparePicks.filter((pick) => pickKey(pick) !== key))}
          close={() => void leaveCompare(true)}
          savedState={compareViewState}
          onSaveState={(next) => (compareViewState = next)}
          viewerBackground={snapshot.settings.viewer_background ?? 'checker'}
          setViewerBackground={(value) => void setPreference('viewer_background', value)}
          useWebgl={snapshot.settings.video_compare_webgl ?? true}
          detailsFolded={effectiveCompareDetailsFolded}
          setDetailsFolded={(folded) => (compareDetailsFolded = folded)}
          showMediaToggle={layout.compareMediaToggle}
          mediaHidden={compareMediaHidden}
          toggleMedia={() => {
            if (photoFocus) {
              photoFocus = false;
              compareMediaHidden = false;
            } else {
              compareMediaHidden = !compareMediaHidden;
            }
          }}
          {photoFocus}
          onExitPhotoFocus={exitPhotoFocus}
          showOutputs={() => {
            mediaQueue?.showOutputs();
            if (compactLayout) page = 'media';
          }}
        />
      {:else}
        {#if compareLeftNote}
          <p class="viewer-note compare-left-note" role="status">{compareLeftNote}</p>
        {/if}
        <PreviewPane
          bind:this={previewPane}
          viewerBackground={snapshot.settings.viewer_background ?? 'checker'}
          setViewerBackground={(value) => void setPreference('viewer_background', value)}
          useWebgl={snapshot.settings.video_compare_webgl ?? true}
          editing={settings.task === 'edit'}
          expandActive={Boolean(expandModeNow && selectedImage)}
          expandLocked={paintClosedHere}
          processing={Boolean(
            activeJobMediaId &&
            selectedMedia?.id === activeJobMediaId &&
            !(selectedMedia.kind === 'video' && videoChoice.pinned),
          )}
          {videoEngineBusy}
          cropGuide={$cropGuide}
          painting={paintingRepair}
          paintTarget={$paintTarget ?? { kind: 'repair' }}
          paintHistory={openPaint}
          peekMask={peekEditMask}
          peekStrokes={editMaskStrokes}
          editMaskStrokes={editMasked ? editMaskStrokes : []}
          paintSize={$paintBrush}
          onPaint={paintChanged}
          onPaintSize={setPaintSize}
          onPaintDone={() => void endPainting(true)}
          {findOffered}
          found={$foundMask}
          foundMarks={$foundBoxes}
          findFound={selectedImage?.repair_found ?? 0}
          findStatus={openSearch.status}
          findMany={openSearch.many}
          findMessage={openSearch.message}
          findSearched={selectedImage ? $answeredSearches.has(selectedImage.id) : false}
          findSensitivity={$findSensitivity}
          onFindSensitivity={setFindSensitivity}
          onFind={() => void findMarksOpen()}
          onStopFind={() => void stopFind()}
          onClearFound={() => void clearFound()}
          textLines={openTextLines}
          textFindStatus={openTextSearch.status}
          textFindMessage={openTextSearch.status === 'failed' ? openTextSearch.message : ''}
          {textSensitivity}
          onTextSensitivity={setTextSensitivity}
          onRetryTextFind={() => {
            if (selectedImage) void ensureTextLines(selectedImage.id, textSensitivity, true);
          }}
          catalogModels={snapshot.catalog.models}
          stepSettings={settings}
          updateStepSettings={applyEnhance}
          {settingsLocked}
          {activeDevice}
          {removeMethod}
          removeBlocked={removeFillBlocked}
          onRemoveMethod={chooseRemoveMethod}
          removeModelMissing={removeGan && !removeGan.installed
            ? formatBytes(removeGan.size_bytes)
            : ''}
          onRemovePreview={removePreviewOffered
            ? () => void previewRemovalAndDownload()
            : undefined}
          {removePreviewBlocked}
          {removeFindOffered}
          removeFindStatus={openStampSearch.status}
          removeFindRegions={openStampRegions}
          removeFindOmitted={openStampOmitted}
          removeFindMessage={openStampSearch.status === 'failed' ? openStampSearch.message : ''}
          {removeFindDetectorMissing}
          {removeFindDetectorSize}
          onFindStamps={(kinds) => void findStampsOpen(kinds)}
          onStopFindStamps={() => void stopFindStamps()}
          onToggleStampRegion={toggleStampRegion}
          onPaintOverStamps={paintOverStamps}
          onClearFoundStamps={clearFoundStamps}
          repairModel={Boolean(repairModelEntry)}
          repairModelMissing={repairModelEntry && !repairModelEntry.installed
            ? formatBytes(repairModelEntry.size_bytes)
            : ''}
          activeTileSize={snapshot.runtime.active_tile_size}
          stagePreview={!activeJobMediaId || selectedMedia?.id === activeJobMediaId
            ? activeStepPreview
            : ''}
          stepLabel={viewerStepLabel}
          stepChips={viewerStepChips}
          selectStepChip={(target) => {
            if (target !== choice.showing) choosePair('showing', target);
          }}
          {selectedMedia}
          resultPreview={shownView.resultPreview}
          referenceIsResult={shownView.referenceIsResult}
          referencePreview={shownView.referencePreview}
          referenceLabel={shownView.referenceLabel}
          referenceState={againstSide?.state ?? 'ready'}
          referenceError={againstSide?.error ?? ''}
          showingLabel={shownView.showingLabel}
          showingState={showingSide?.state ?? 'ready'}
          showingError={showingSide?.error ?? ''}
          {pairGeneration}
          showingWidth={shownView.showingWidth}
          showingHeight={shownView.showingHeight}
          showingPreviewWidth={shownView.showingPreviewWidth}
          showingPreviewHeight={shownView.showingPreviewHeight}
          showingRegion={shownView.showingRegion}
          referenceWidth={shownView.referenceWidth}
          referenceHeight={shownView.referenceHeight}
          referencePreviewWidth={shownView.referencePreviewWidth}
          referencePreviewHeight={shownView.referencePreviewHeight}
          referenceRegion={shownView.referenceRegion}
          {originalRegion}
          requestRegions={(mediaId, generation, regions) =>
            api.isTauri()
              ? api.requestPreviewRegions(mediaId, generation, regions)
              : Promise.resolve()}
          clearRegions={() => (api.isTauri() ? api.clearPreviewRegions() : Promise.resolve())}
          noteCrop={(kind, detail) =>
            api.isTauri() ? api.notePreviewCrop(kind, detail) : Promise.resolve()}
          singleFrame={shownView.singleFrame}
          showingUnfinished={shownView.showingUnfinished}
          referenceUnfinished={shownView.referenceUnfinished}
          videoFps={(completedVideoOutput && videoResult?.output_fps) ||
            (selectedMedia ? sequenceFps(selectedMedia) : 0)}
          loadingLabel={pairLoadingLabel}
          comparisonNote={comparisonNote || videoPatchMotionNote}
          showLiveTiles={selectedMedia?.kind === 'video' ? !videoChoice.pinned : !choice.pinned}
          comparisonError={selectedComparisonError}
          {completedVideoOutput}
          slowResult={Boolean(completedVideoOutput) &&
            isSlowMotionResult(videoResult, selectedMedia)}
          {stabilisedVideoResult}
          {videoResultId}
          videoResultProxy={videoResult?.proxy ?? null}
          onMakeSequenceProxy={(id) => void requestSequenceProxy(id)}
          onCancelSequenceProxy={(id) => void cancelSequenceProxy(id)}
          compactHidden={page !== 'preview'}
          addFiles={() => void addFiles()}
          addFolder={() => void addFolder()}
          {openWorkflows}
          {openWhatsNew}
          dropping={filesDragging && !(canDropEditReference && droppingOverComposer)}
          {sectionOffered}
          sectionBlocked={otherJobBusy}
          {sectionState}
          sectionClip={sectionOpenClip}
          sectionEmpty={hasNothingToRun}
          sectionShown={sectionOn}
          setSectionShown={(shown) => {
            if (shown && selectedMedia) {
              if (patchOwnerId) closePatch();
              if (sectionOwnerId && sectionOwnerId !== selectedMedia.id) closeSection();
              sectionOwnerId = selectedMedia.id;
            } else {
              closeSection();
            }
          }}
          sectionMoved={(id, range) => (sectionRanges = { ...sectionRanges, [id]: range })}
          patchAvailable={patchAvailable &&
            !patchSequence &&
            (!usingTemporalVideo || selectedMedia?.kind !== 'video')}
          {patchShown}
          setPatchShown={(shown) => (shown ? openPatch() : closePatch())}
          {patchJobBusy}
          bind:videoPlayerReady={previewVideoReady}
          bind:videoWaiting={previewVideoWaiting}
          bind:videoFailed={previewVideoFailed}
          patch={patchAnswerA}
          patchB={(!patchOwnerId || patchOn) && patchCompare ? patchAnswerB : null}
          {patchPending}
          patchCompare={!patchOwnerId || patchOn ? patchCompare : null}
          bind:patchSide
          {useCandidate}
          {patchPlan}
          {patchNeedsDownload}
          {patchDownloadSize}
          {patchDownloadProgress}
          {patchPreferredSize}
          {patchMemoryLimitedSize}
          onSelectPatchSize={selectPatchSize}
          {patchKandinskyTileScale}
          patchPendingDownload={patchPendingDownloadSummary}
          {offline}
          {patchEstimateSeconds}
          patchEmptyReason={nothingToRunReason}
          {patchBackTo}
          patchBack={() => void backToPatchRow()}
          {patchCompareEnded}
          patchOpenEnhanceOffered={compactLayout}
          patchOpenEnhance={() => (page = 'enhance')}
          patchMoved={(mediaId, region) => (patchRegions = { ...patchRegions, [mediaId]: region })}
          {patchFrame}
          patchFrameChanged={(mediaId, frame) =>
            (patchFrames = { ...patchFrames, [mediaId]: frame })}
          {updatePatch}
          onPatchDownloadAndPreview={() =>
            void (patchOn ? downloadPatchTargets() : openSquarePreview())}
          onPatchDownloadAsk={() => (patchDownloadAsk = true)}
          hidePatchToggle={!compactLayout}
          hideSectionToggle={!compactLayout}
          {photoFocus}
          onExitPhotoFocus={exitPhotoFocus}
        />
      {/if}
    </div>

    <EnhancePanel
      view={enhanceView}
      actions={enhanceActions}
      bind:editPrompt
      bind:recipeName
      bind:recipeEditorOpen
      bind:termsAccepted
    />
  </main>

  {@render statusBar()}
</div>

{#if libraryOpen && modelLibraryComponent}
  <svelte:component
    this={modelLibraryComponent}
    {snapshot}
    {settings}
    context={{
      task: settings.task,
      videoTask,
      content: settings.content,
      quality: activeQuality,
      slot: libraryContext.slot,
      fix: libraryContext.fix,
      select: libraryContext.select,
    }}
    device={activeDevice}
    downloads={activeDownloads}
    downloadErrors={$downloadErrors}
    downloadFailures={$downloadFailures}
    {downloadDetails}
    cancelDownload={cancelDownloadById}
    {retryDownload}
    {dismissDownloadError}
    busy={workLocked}
    folderBusy={workLocked || preparing}
    modelDirectoryMissing={Boolean(snapshot.model_directory_missing)}
    {chooseModelFolder}
    {resetModelFolder}
    close={closeLibrary}
    {trialMedia}
    {trialBase}
    trialBusy={startingJob || preparing}
    {runTrials}
    useForJob={useModelForJob}
    tryOnPhoto={patchAvailable &&
    (libraryContext.slot === 'primary' || libraryContext.slot === 'fix')
      ? tryOnPhoto
      : null}
    tryOnLabel={selectedMedia?.kind === 'video'
      ? $t('app.tryOnFrame')
      : $t('modelLibrary.action.tryOnPhoto')}
    tryOnPhotoOpen={Boolean(patchMedia)}
    keptDownloadBytes={$keptDownloadBytes}
    {offline}
    useVideoForJob={useVideoModelForJob}
    usePhotoForJob={usePhotoModelForJob}
    rememberFix={rememberFixModel}
    forgetFix={forgetFixModel}
    editPreviews={visibleEditPreviews}
    activeEditModel={editModel}
    {useEditModel}
    setEditSpeed={(speed) => updateSettings({ edit_speed: speed })}
    pin={pinPreset}
    download={(model, accepted) => runDownload(model, accepted ?? false, { fromLibrary: true })}
    importFile={(model, accepted) => runDownload(model, accepted, { fromLibrary: true })}
    remove={removeModel}
    chooseCustom={chooseCustomModel}
    {selectCustomModel}
    {renameCustomModel}
    openCustomEdit={() => (customEditOpen = true)}
    openLicense={openAnyLicense}
    openSource={openAnySource}
    openExampleSource={api.openExampleSource}
    loadSpeeds={api.modelSpeeds}
    actionError={customEditOpen ? null : actionError}
    onShowErrorDetails={openDetailsDialog}
    {photoPlans}
    jobPhoto={libraryContext.slot !== 'browse' &&
    selectedMedia?.kind === 'image' &&
    selectedMedia.width > 0 &&
    selectedMedia.height > 0
      ? { width: selectedMedia.width, height: selectedMedia.height }
      : undefined}
  />
{/if}

{#if recipesLibraryOpen && recipesLibraryComponent}
  <svelte:component
    this={recipesLibraryComponent}
    {snapshot}
    {settings}
    {activeRecipeIds}
    selectedMediaKind={selectedMedia?.kind}
    workflows={WORKFLOWS}
    initialGroup={recipesLibraryGroup}
    busy={settingsLocked}
    close={closeRecipesLibrary}
    openExampleSource={api.openExampleSource}
    {applyRecipe}
    {applyWorkflow}
    {togglePinRecipe}
    {duplicateRecipe}
    {duplicateWorkflow}
    {renameRecipe}
    {deleteRecipe}
    {actionError}
    onShowErrorDetails={openDetailsDialog}
  />
{/if}

{#if settingsOpen && settingsSheetComponent}
  <svelte:component
    this={settingsSheetComponent}
    {snapshot}
    settings={defaultSettings}
    capabilities={snapshot.capabilities}
    engines={snapshot.engines}
    section={settingsSection}
    focusTarget={settingsFocusTarget}
    settingsLocked={workLocked}
    {benchmarkRunning}
    {benchmarkTile}
    {benchmarkRenders}
    benchmarkBusy={benchmarkSetup !== 'idle' || Boolean(snapshot.runtime.active_job_id)}
    benchmarkBlockReason={benchmarkStartBlockReason}
    {benchmarkError}
    onRunBenchmark={() => runBenchmark()}
    {benchmarkDownloadView}
    onCancelBenchmark={() => void api.cancelJobs(false)}
    onExportBenchmark={exportBenchmark}
    onFetchBenchmarkLeaderboard={api.fetchBenchmarkLeaderboard}
    onSubmitBenchmarkLeaderboard={api.submitBenchmarkLeaderboard}
    suggestionsAvailable={Boolean(snapshot.engine?.features.includes('diagnosis'))}
    defaultModelDirectory={snapshot.default_model_directory ?? ''}
    modelDirectoryMissing={Boolean(snapshot.model_directory_missing)}
    {movingModels}
    {modelMoveProgress}
    {cacheSize}
    cacheBusy={clearingCache ||
      workLocked ||
      Boolean(snapshot.runtime.active_job_id) ||
      Boolean(snapshot.runtime.active_batch_job_ids?.length)}
    linuxMenuAvailable={Boolean(snapshot.linux_menu_available)}
    linuxMenuOffer={Boolean(snapshot.linux_menu_offer)}
    linuxMenuInstalled={Boolean(snapshot.linux_menu_installed)}
    linuxMenuBusy={$linuxMenuBusy}
    {actionError}
    onShowErrorDetails={openDetailsDialog}
    portable={snapshot.portable ?? null}
    setPreference={(name, value) => setPreference(name, value)}
    updateSettings={updateDefaults}
    {chooseModelFolder}
    {resetModelFolder}
    clearCache={askClearCache}
    loadCacheSize={() => void loadCacheSize()}
    loadDataFolder={() => void refresh()}
    revealDataFolder={async () => {
      clearActionError();
      try {
        await api.revealDataFolder();
      } catch (error) {
        reportError($t('app.error.showDataFolder'), error);
      }
    }}
    refreshCapabilities={async () => {
      clearActionError();
      try {
        await api.refreshCapabilities();
        return true;
      } catch (error) {
        reportError($t('app.error.refreshHardware'), error);
        return false;
      }
    }}
    onRetrySkippedDevice={async (deviceId, family) => {
      clearActionError();
      try {
        await api.clearDeviceCrash(deviceId, family);
      } catch (error) {
        reportError($t('app.error.refreshHardware'), error);
      }
    }}
    onOpenEngineManager={() => void openEngineManager()}
    onOpenIntegrations={() => void showIntegrations()}
    onOpenUpdates={() => updateDialogOpen.set(true)}
    onInstallLinuxMenu={acceptLinuxMenu}
    onUninstallLinuxMenu={removeLinuxMenu}
    onClose={() => {
      settingsOpen = false;
      settingsFocusTarget = null;
      actionError = null;
    }}
  />
{/if}

{#if customEditOpen}
  <CustomEditModelModal
    initial={settings.custom_edit_model}
    customModel={snapshot.edit.custom_model ?? undefined}
    capabilities={snapshot.capabilities}
    device={editingDevice}
    expert={editExpertState}
    liveAvailableRam={runBusy ? FREE_MEMORY_UNKNOWN : snapshot.runtime.live_system_ram_available}
    {editRuntime}
    chooseRuntime={chooseEditRuntime}
    saved={async () => {
      await refresh();
      customEditOpen = false;
      libraryOpen = false;
      termsAccepted = {};
    }}
    close={() => {
      customEditOpen = false;
      actionError = null;
    }}
    {actionError}
    onShowErrorDetails={openDetailsDialog}
  />
{/if}

{#if ffmpegNotice}
  <FFmpegNotice
    context={ffmpegNotice.context}
    mediaNames={mediaNamesFor(ffmpegNotice.paths)}
    systemCodecs={systemCodecs(snapshot.capabilities)?.label ?? ''}
    installed={snapshot.capabilities?.media?.external_ffmpeg?.candidates ?? []}
    container={settings.video_container ?? 'mp4'}
    onSelected={useExternalFFmpeg}
    onClose={() => (ffmpegNotice = null)}
  />
{/if}

{#if $crashNotice && settings.crash_reports && !$reportOpen && !booting && settings.privacy_choice_made !== false}
  <CrashNotice
    onClose={() => crashNotice.set(false)}
    onDiscard={discardCrash}
    onReview={reviewCrash}
  />
{/if}

{#if $reportOpen}
  <ReportDialog
    reportDiagnostics={$reportDiagnostics}
    reportLoading={$reportLoading}
    reportMessage={$reportMessage}
    reviewedCrash={$reviewedCrash}
    bind:reportIncludeDiagnostics={$reportIncludeDiagnostics}
    bind:reportHappened={$reportHappened}
    onClose={closeReport}
    onOpenReport={() => openReport(snapshot.app_version, snapshot.build)}
  />
{/if}

{#if aboutOpen}
  <AboutDialog
    about={snapshot.about}
    version={snapshot.app_version}
    portable={snapshot.portable ?? null}
    build={snapshot.build}
    onOpenLicences={() => api.openLicencesPage()}
    onOpenSource={() => api.openSourcePage()}
    onClose={() => (aboutOpen = false)}
  />
{/if}

{#if whatsNewOpen}
  <div class="whats-new-host" style={`--ui-scale:${(settings.interface_scale ?? 100) / 100}`}>
    <WhatsNewDialog
      interfaceScale={settings.interface_scale ?? 100}
      labsAvailable={whatsNewLabsAvailable}
      onOpenNotes={api.openReleaseNotesPage}
      onClose={() => void closeWhatsNew()}
    />
  </div>
{/if}

{#if $engineDialogOpen && snapshot.engines?.supported && !snapshot.engines.managed_by_store}
  <EngineManagerDialog
    engines={snapshot.engines}
    processing={workLocked || inflightMediaIds.size > 0 || Boolean(runningDownload)}
    actionBusy={$engineActionBusy}
    refreshingCatalog={$engineRefreshingCatalog}
    errorMessage={$engineError.message}
    errorBackend={$engineError.backend}
    errorAction={$engineError.action}
    errorUnreachable={$engineError.unreachable ?? null}
    verifiedBackend={$engineVerifiedBackend}
    onClose={closeEngineManager}
    onDismissError={clearEngineError}
    onRefreshCatalog={() => void refreshEngineCatalogList()}
    onDownload={(backend) => void downloadEngine(backend)}
    onCancelDownload={() => void cancelEngineDownload()}
    onUse={(backend) => void activateEngine(backend)}
    onVerify={(id) => void verifyInstalledEngine(id)}
    onRemove={(id) => void deleteEngine(id)}
    onImport={() => void importEngineFromFile()}
  />
{/if}

{#if !booting && settings.privacy_choice_made === false}
  <SetupScreen
    bind:appearance={setupAppearance}
    bind:colourBlind={setupColourBlind}
    bind:contrast={setupContrast}
    bind:sound={setupSound}
    storeBuild={Boolean($updateState.managed_by_store)}
    updatesConfigured={Boolean($updateState.configured)}
    bind:checkAtLaunch={setupCheckAtLaunch}
    bind:anonymousCount={setupAnonymousCount}
    bind:crashReports={setupCrashReports}
    bind:menuBar={setupMenuBar}
    saving={privacySaving}
    error={privacyError}
    on:preview={(event) =>
      previewSetupTheme(event.detail.appearance, event.detail.colourBlind, event.detail.contrast)}
    on:finish={(event) => void finishSetup(event.detail)}
  />
{/if}

{#if stopPrompt}
  <StopPrompt
    {stopPrompt}
    {stopPromptBody}
    bind:stopDontAskAgain
    onClose={closeStopModal}
    onConfirm={confirmStopModal}
  />
{/if}

{#if patchDownloadAsk}
  <Dialog
    dialogClass="patch-download-ask"
    titleId="patch-download-ask-title"
    describedBy="patch-download-ask-body"
    onClose={() => answerPatchDownloadAsk(false)}
  >
    <h2 id="patch-download-ask-title">
      {patchDownloadSize
        ? $t('viewer.patch.askDownloadTitle', { size: patchDownloadSize })
        : $t('viewer.patch.askDownloadTitleUnknown')}
    </h2>
    <p class="modal-message" id="patch-download-ask-body">{$t('viewer.patch.askDownloadBody')}</p>
    {#if offline}
      <p class="modal-message">{$t('viewer.patch.askDownloadOffline')}</p>
    {/if}
    <div class="modal-actions">
      <button type="button" class="button" on:click={() => answerPatchDownloadAsk(false)}>
        {$t('statusBar.action.cancel')}
      </button>
      <button
        type="button"
        class="button primary"
        data-autofocus=""
        on:click={() => answerPatchDownloadAsk(true)}
      >
        {patchDownloadSize
          ? $t('statusBar.downloadThenPreview', { size: patchDownloadSize })
          : $t('statusBar.downloadThenPreviewUnknown')}
      </button>
    </div>
  </Dialog>
{/if}

{#if folderQuestion}
  <Dialog
    dialogClass="folder-question-modal"
    titleId="folder-question-title"
    onClose={cancelFolderQuestion}
    onKeydown={onFolderQuestionKeydown}
  >
    <h2 id="folder-question-title">
      {$t('app.folderQuestion.heading', { count: folderQuestion.count })}
    </h2>
    <p class="modal-message folder-question-range">
      <FileName name={folderQuestion.first} /><span class="folder-question-sep" aria-hidden="true">
        …
      </span><FileName name={folderQuestion.last} />
    </p>
    <div class="folder-question-remember">
      <label class="stop-dont-ask">
        <input type="checkbox" bind:checked={folderQuestionRemember} />
        <span>{$t('app.folderQuestion.remember')}</span>
      </label>
      <HelpTip
        label={$t('settings.general.folderFrames.label')}
        text={$t('app.folderQuestion.rememberTip')}
      />
    </div>
    <div class="modal-actions">
      <button type="button" class="button" on:click={cancelFolderQuestion}>
        {$t('statusBar.action.cancel')}
      </button>
      <button
        type="button"
        class="button"
        class:primary={folderQuestion.count < 24}
        data-autofocus={folderQuestion.count < 24 ? '' : undefined}
        on:click={() => void answerFolderQuestion('photos')}
      >
        {$t('app.folderQuestion.countPhotos', { count: folderQuestion.count })}
      </button>
      <button
        type="button"
        class="button"
        class:primary={folderQuestion.count >= 24}
        data-autofocus={folderQuestion.count >= 24 ? '' : undefined}
        on:click={() => void answerFolderQuestion('sequence')}
      >
        {$t('app.folderQuestion.oneSequence')}
      </button>
    </div>
  </Dialog>
{/if}

{#if modalTitle}
  <Dialog
    dialogClass={modalKind === 'performance' ? 'performance-modal' : ''}
    titleId="modal-title"
    bind:dialogEl={modalElement}
    onClose={closeModal}
  >
    <h2 id="modal-title">{modalTitle}</h2>
    <p class="modal-message">{modalMessage}</p>
    {#if modalDetails.length}
      <ul class="modal-path-list" aria-label={$t('app.modal.candidatePathsAria')}>
        {#each modalDetails as detail}
          <li>{detail}</li>
        {/each}
      </ul>
    {/if}
    {#if modalKind === 'performance' && performanceDialogComponent}
      <svelte:component
        this={performanceDialogComponent}
        {snapshot}
        {settings}
        {cancelling}
        {downloadMap}
        {activeDevice}
        {shownEta}
        crashReports={$crashReports}
        {benchmarkScores}
        {benchmarkSetup}
        {benchmarkDownloadId}
        {benchmarkError}
        {benchmarkRemovalMessage}
        {benchmarkAddedModels}
        {benchmarkDownloadView}
        {benchmarkInstalledPresets}
        {benchmarkMissingPresets}
        {benchmarkPresetModels}
        {benchmarkRunning}
        {benchmarkStartBlockReason}
        {closeModal}
        {openSettings}
        {cancelWork}
        {setBenchmarkAdded}
        {reviewCrash}
        {removeAllCrashes}
        {runBenchmark}
        {cancelBenchmarkDownload}
        {removeBenchmarkModels}
        {copyBenchmark}
        {exportBenchmark}
      />
    {:else if modalKind === 'integrations' && integration}
      <p class="integration-detail">
        {$t('integrations.commandLabel')} <code>{integration.command_name}</code><br />{$t(
          'integrations.platformLabel',
          { platform: integration.platform },
        )}
      </p>
    {:else if diagnostics}
      <textarea readonly>{diagnostics}</textarea>
    {/if}
    {#if actionError && (modalKind === 'performance' || modalKind === 'integrations')}
      {@const activeModalError = actionError}
      <InlineMessage
        raw={activeModalError.details || activeModalError.message}
        message={formatActionErrorLine(activeModalError)}
        context={activeModalError.context ?? ''}
        onDetails={activeModalError.details || activeModalError.context
          ? () => openDetailsDialog(activeModalError)
          : undefined}
      />
    {/if}
    {#if modalConfirm?.dontAskAgain}
      <label class="stop-dont-ask">
        <input
          type="checkbox"
          aria-describedby={modalConfirm.dontAskAgain.hint ? 'modal-dont-ask-hint' : undefined}
          bind:checked={modalDontAskAgain}
        />
        <span>{modalConfirm.dontAskAgain.label}</span>
      </label>
      {#if modalConfirm.dontAskAgain.hint}
        <p class="modal-dont-ask-hint" id="modal-dont-ask-hint">
          {modalConfirm.dontAskAgain.hint}
        </p>
      {/if}
    {/if}
    <div class="modal-actions">
      {#if modalKind === 'performance'}<button class="button" on:click={showReport}>
          {$t('native.menu.reportProblem')}
        </button><button class="button" on:click={copyDiagnostics}>
          {diagnosticsCopied ? $t('common.copied') : $t('app.diagnostics.copyButton')}
        </button>{/if}
      {#if modalKind === 'integrations' && integration}<button
          class="button"
          class:danger={integration.installed}
          on:click={() => changeIntegrations(!integration?.installed)}
        >
          {integration.installed ? $t('integrations.remove') : $t('integrations.install')}
        </button>{/if}
      {#if modalConfirm}
        {#if modalConfirm.cancelLast}
          <button
            class={modalConfirm.primary ? 'button primary' : 'button danger'}
            on:click={confirmModal}
          >
            {modalConfirm.label}
          </button>
          <button class="button" data-autofocus on:click={() => closeModal()}>
            {$t('statusBar.action.cancel')}
          </button>
        {:else}
          <button
            class="button"
            data-autofocus={modalConfirm.confirmDefault ? undefined : ''}
            on:click={() => closeModal()}
          >
            {$t('statusBar.action.cancel')}
          </button>
          <button
            class={modalConfirm.primary ? 'button primary' : 'button danger'}
            data-autofocus={modalConfirm.confirmDefault ? '' : undefined}
            on:click={confirmModal}
          >
            {modalConfirm.label}
          </button>
        {/if}
      {:else}
        <button
          class="button primary"
          data-autofocus={modalKind === 'message' ? '' : undefined}
          on:click={closeModal}
        >
          {$t('common.ok')}
        </button>
      {/if}
    </div>
  </Dialog>
{/if}{#if detailsDialog}
  <DetailsDialog
    title={detailsDialog.title}
    message={detailsDialog.message}
    raw={detailsDialog.details}
    context={detailsDialog.context ?? ''}
    onClose={closeDetailsDialog}
  />
{/if}
