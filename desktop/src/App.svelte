<script lang="ts">
  import Progress from './Progress.svelte';
  import { detectPlatform, fileManagerName, systemPlatform } from './lib/platform';
  import { trackScrollbarWidth } from './lib/scrollbarWidth';
  import {
    highDepthBlockReason,
    highDepthLock,
    isRawName,
    isSequenceName,
    resultActionLabels,
  } from './lib/outputFormats';
  import { downloadFailureText, type DownloadFailure } from './lib/downloadProgress';
  import { DownloadRun } from './lib/downloadSummary';
  import { modelDisplayName, modelDownloadSize } from './lib/modelNames';
  import { createAccentController } from './lib/accent';
  import { createThemeController } from './lib/theme';

  import { tabFromKey } from './lib/keyboard';
  import { recipeMatches, recipeSettingsPatch } from './lib/recipes';
  import { insertPrompt, keepForUndo } from './lib/promptExamples';
  import { WORKFLOWS, workflowRecipe, workflowSettings, type Workflow } from './lib/workflows';
  import { duplicateName, recordUse, togglePin } from './lib/recipeList';
  import {
    benchmarkDeviceBarWidth,
    benchmarkOneMpExample,
    benchmarkSceneLabel,
    benchmarkSpeedBarWidth,
  } from './lib/benchmark';
  import { without, mediaNamesFor as mediaNamesForPaths } from './lib/collections';
  import {
    presetDownload,
    resolveAudioModel,
    supportsHdrPreservation as catalogSupportsHdrPreservation,
  } from './lib/plan';
  import { onMount, tick } from 'svelte';
  import { available, withStoredModels } from './lib/comingSoon';
  import PreviewPane from './PreviewPane.svelte';
  import ComparePane from './ComparePane.svelte';
  import {
    outputGroups,
    resultDetails,
    pickKey,
    toggleSlot,
    swapSlots,
    type CompareItem,
  } from './lib/compareOutputs';
  import { keptTilesText, unfinishedMark, type PaneUnfinished } from './lib/unfinished';
  import {
    ORIGINAL,
    alignedFraming,
    chooseTarget,
    defaultChoice,
    describeSide,
    effectiveChoice,
    framingRounding,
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
    queueMatch,
    queueRunSince,
    type QueueTask,
    type WantedJob,
  } from './lib/queueRun';
  import {
    CANNOT_REMOVE,
    beingWorkedOn,
    interruptedReason,
    isSaving,
    keptPartialLabel,
    plainFailureReason,
  } from './lib/rowRun';
  import EnhancePanel from './EnhancePanel.svelte';
  import {
    savedPhotoFormat,
    inputFolder,
    type EnhancePanelActions,
    type EnhancePanelView,
    type PatchStepId,
  } from './lib/enhancePanel';
  import FileName from './FileName.svelte';
  import FFmpegNotice from './FFmpegNotice.svelte';
  import { exportNeedsExternalFFmpeg, probeNeedsExternalFFmpeg, systemCodecs } from './lib/ffmpeg';
  import UpdateNotice from './UpdateNotice.svelte';
  import GpuDownloadNotice from './GpuDownloadNotice.svelte';
  import LinuxMenuNotice from './LinuxMenuNotice.svelte';
  import EngineRecommendationCard from './EngineRecommendationCard.svelte';
  import EngineManagerDialog from './EngineManagerDialog.svelte';
  import SettingsSheet from './SettingsSheet.svelte';
  import UpdatePanel from './UpdatePanel.svelte';
  import SetupScreen from './SetupScreen.svelte';
  import WelcomeNotice from './WelcomeNotice.svelte';
  import { startUpdateWatcher, updateDialogOpen, updateState } from './lib/updates';
  import { redactDiagnostics, redactDiagnosticText, reportUrl } from './lib/report';
  import { trackBenchmarkRun } from './lib/leaderboardShare';
  import { customModels, defaultCustomModelName } from './lib/customModels';
  import CustomEditModelModal from './CustomEditModelModal.svelte';
  import * as api from './lib/api';
  import ModelLibrary from './ModelLibrary.svelte';
  import RecipesLibrary from './RecipesLibrary.svelte';
  import {
    editDevice,
    editDimensions,
    editExpert,
    editFitFor,
    editHardwareLabel,
    editNeededMemory,
    editModelFits,
    editModelOverMinimum,
    editRunsQuick,
    editRecommendedSize,
    editSizeFor,
    editSpeed,
    editSpeedAddon,
    editStepsFor,
    editSystemMemoryState,
    recommendAnyEditModel,
    FREE_MEMORY_UNKNOWN,
  } from './lib/editing';
  import { referenceBlockReason, referenceLimit } from './lib/editReferences';
  import {
    activeStepStages,
    choosePresetModel,
    displayName,
    effectiveVideoTask,
    fixesOf,
    FIX_LABELS,
    isRestoreTask,
    modelsForTask,
    pendingDownloads,
    slowMotionApplies,
    isSlowMotionResult,
    stageTargets,
    stepStagesReady,
    withKeptBytes,
    presetSlot,
    photoModel,
    photoModelRunsAt1x,
    type PlanStage,
  } from './lib/plan';
  import {
    flushTargetSizeDraft,
    scaleFormatProblem,
    targetDimensions,
    targetProblem,
    targetResult,
    targetSizeDraftProblem,
  } from './lib/targetSize';
  import {
    CREATIVITY_PARAM,
    creativityOf,
    enhancesAtSameSize,
    listedPhotoModels,
    photoModelUnavailable,
  } from './lib/photoBundles';
  import {
    removeFillModel,
    repairModel,
    SCAN_STEP,
    scanChoice,
    SEQUENCE_INPUT_FEATURE,
    startRepairStage,
    withStepStage,
  } from './lib/stepRows';
  import {
    answerSearch,
    DEFAULT_SENSITIVITY,
    failSearch,
    idleSearches,
    searchOf,
    startSearch,
  } from './lib/foundMarks';
  import { TEXT_DETECT_FEATURE, TEXT_MASK_FEATURE, TEXT_STEP } from './lib/finishRows';
  import {
    answerTextSearch,
    DEFAULT_TEXT_SENSITIVITY,
    emptyTextLines,
    failTextSearch,
    keptTextLines,
    startTextSearch,
    textSearchState,
    textSensitivityOf,
  } from './lib/textLines';
  import {
    fillBlock,
    paintedSteps,
    REMOVE_STEP,
    removeMethodOf,
    REPAIR_STEP,
    type MediaFacts,
    type RemoveMethod,
  } from './lib/fixRows';
  import {
    commit,
    defaultBrushSize,
    EDIT_MASK_STEP,
    emptyHistory,
    lastPaintCentre,
    paintBounds,
    paintKey,
    paintMarks,
    stepMarks,
    targetStep,
    type AreaFacts,
    type PaintHistory,
    type PaintTarget,
  } from './lib/maskPaint';
  import { createPlanClient, fetchPlan } from './lib/jobPlanClient';
  import {
    frameRange,
    sectionEstimate,
    sectionPhase,
    splitSections,
    type FrameRange,
    type SectionRange,
  } from './lib/videoSection';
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
    fixSlot,
    fixStageKind,
    moveFixStage,
    toggleFixStage,
  } from './lib/fixStages';
  import { DEFAULT_FIX_ORDER, FIX_NAMES, MULTI_FIX_FEATURE, stepFeature } from './lib/steps';
  import {
    applyWorkerEnvelope,
    formatEngineStatus,
    resultPreviewForSelectedMedia,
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
  import { engineDisplayName, plainEngineError, recommendedEngineOffer } from './lib/engines';
  import { setErrorContext } from './lib/errorContext';
  import {
    choosePhotoBundleForPreset,
    chooseVideoBundleForPreset,
    planHardwareTag,
  } from './lib/hardwarePreset';
  import {
    contentFromAutopilot,
    guessContentFromMetadata,
    guessContentFromPreviewUrl,
    loadManualContent,
    saveManualContent,
  } from './lib/contentGuess';
  import { videoAvailability, videoModelsForJob } from './lib/videoEngines';
  import { buildStartInput } from './lib/startInput';
  import { createEditEstimate, createStartEstimate } from './lib/startEstimate';
  import { timeText } from './lib/timeText';
  import { measurementAnnouncement } from './lib/improveEstimate';
  import { patchPlanEntries, patchRequestKey } from './lib/previewPatch';
  import { carriesOn, strongestPlace, suggestedEntries } from './lib/autopilot';
  import { demoSnapshot } from './lib/demo';
  import { modal } from './lib/modal';
  import { hardwareChoices, hardwarePatch, withListedDevice } from './lib/neuralEngine';
  import { cpuHint, deviceLabel, groupedHardware } from './lib/hardwareRoutes';
  import type {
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
    EngineDownloadStatus,
    FixKind,
    FoundMark,
    FixStageSelection,
    IntegrationStatus,
    JobRecord,
    JobStep,
    LaunchIntent,
    MediaItem,
    MediaResults,
    ModelDownloadStatus,
    PatchRegion,
    PatchState,
    PatchReplace,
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
  import { strengthOf } from './lib/fixRows';

  const emptyBatchJobIds: string[] = [];
  let snapshot: AppSnapshot = demoSnapshot();
  let booting = true;
  let editPrompt = '';
  let editRuntimeOverride = '';
  let customEditOpen = false;
  let benchmarkRenders: BenchmarkRender[] = [];
  let benchmarkSetup: 'idle' | 'downloading' | 'starting' | 'removing' = 'idle';
  const BENCHMARK_ADDED_KEY = 'localsr.benchmark.added-models.v1';
  let benchmarkAddedIds: string[] = readBenchmarkAdded();
  let benchmarkDownloadId = '';
  let benchmarkCancelled = false;
  let benchmarkRemovalMessage = '';
  let benchmarkRemovalTimer: ReturnType<typeof setTimeout> | undefined;

  function readBenchmarkAdded(): string[] {
    try {
      const value: unknown = JSON.parse(localStorage.getItem(BENCHMARK_ADDED_KEY) ?? '[]');
      return Array.isArray(value)
        ? [...new Set(value.filter((id): id is string => typeof id === 'string'))]
        : [];
    } catch {
      return [];
    }
  }
  function setBenchmarkAdded(ids: string[]): void {
    benchmarkAddedIds = ids;
    try {
      localStorage.setItem(BENCHMARK_ADDED_KEY, JSON.stringify(ids));
    } catch {
      /* Keep in memory. */
    }
  }
  function keepBenchmarkModelsUsed(ids: (string | undefined)[]): void {
    if (ids.some((id) => id && benchmarkAddedIds.includes(id))) setBenchmarkAdded([]);
  }

  let benchmarkError = '';
  let benchmarkTile: WorkerEnvelope | undefined;
  let downloadErrors: Record<string, string> = {};
  let downloadFailures: Record<string, DownloadFailure> = {};
  /** What an interrupted or cancelled download kept per model id, until it completes. */
  let keptDownloadBytes: Record<string, number> = {};
  let downloadAcceptedTerms: Record<string, boolean> = {};
  let rememberedFailureIds: string[] = [];
  const cancelledDownloads = new Set<string>();
  const inflightDownloads = new Map<string, Promise<void>>();
  const downloadWaiters = new Map<string, Array<() => void>>();
  let cancellingDownloads = false;
  const downloadRun = new DownloadRun();
  $: benchmarkScores = snapshot.latest_benchmark?.device_history?.length
    ? snapshot.latest_benchmark.device_history
    : (snapshot.latest_benchmark?.device_results ?? []);

  let page: 'media' | 'preview' | 'enhance' = 'preview';
  let mainTab: 'preview' | 'compare' = 'preview';
  let mediaQueue: MediaQueue | undefined;
  let compareLayout: 'slider' | 'boxes' = 'slider';
  let comparePicks: ComparePick[] = [];
  let bulkHistories: MediaResults[] = [];
  /** The clips of the section previews of each video, kept apart from its results. */
  let sectionClips: Record<string, ResultSummary[]> = {};
  let bulkHistoryError = '';
  let bulkKey = '';
  let bulkLoadedKey = '';
  let bulkRequest = 0;
  let compareRequestError = '';
  let comparePending = false;
  let compareRevision = 0;
  $: desiredBulkKey = JSON.stringify([
    snapshot.media.map((m) => m.id),
    snapshot.jobs.map((j) => [j.id, j.status]),
  ]);
  $: if (desiredBulkKey !== bulkKey) void loadBulkHistories(desiredBulkKey);
  $: compareGroups = outputGroups(snapshot.media, bulkHistories);
  $: compareHardware = groupedHardware(hardwareChoices(snapshot.capabilities));
  $: compareItems = comparePicks.map((pick, index): CompareItem => {
    const group = compareGroups.find((entry) => entry.media.id === pick.media_id);
    const media = snapshot.media.find((entry) => entry.id === pick.media_id);
    const result =
      pick.kind === 'output'
        ? group?.outputs.find((entry) => pickKey(entry.pick) === pickKey(pick))?.result
        : undefined;
    const candidate = snapshot.runtime.compare?.slots[index];
    const slot = candidate && pickKey(candidate.pick) === pickKey(pick) ? candidate : undefined;
    return {
      key: pickKey(pick),
      media_kind: media?.kind,
      fps: result?.output_fps || media?.fps || 30,
      has_audio: media?.has_audio,
      framing_rounding: framingRounding(result),
      pick,
      media_name: media?.name ?? 'Image',
      label: pick.kind === 'original' ? 'Original' : result?.model_label || 'Earlier result',
      meta: result
        ? [
            result.partial ? 'Unfinished' : '',
            result.ui?.quality,
            result.scale ? `${result.scale}×` : '',
            result.elapsed_seconds ? formatDuration(result.elapsed_seconds) : '',
          ]
            .filter(Boolean)
            .join(' · ')
        : `${media?.width ?? 0} × ${media?.height ?? 0}`,
      details: result
        ? resultDetails(result, slot?.width, slot?.height, compareHardware)
        : media?.width && media?.height
          ? [`Size: ${media.width} × ${media.height}`]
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
  });
  let mainTabs: HTMLElement | undefined;
  // The update notice docks over the bottom of the stage; what sits there moves up by this.

  async function mainTabKey(event: KeyboardEvent): Promise<void> {
    const next = tabFromKey(event.key, mainTab === 'preview' ? 0 : 1, 2);
    if (next === null) return;
    if (next === 1 && comparePicks.length < 2) return;
    event.preventDefault();
    mainTab = next === 0 ? 'preview' : 'compare';
    // The tabs sit in the header of the pane they show, so they are drawn anew.
    await tick();
    mainTabs?.querySelectorAll<HTMLButtonElement>('[role="tab"]')[next]?.focus();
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
  // A pick whose result has left the list has nothing to show either.
  $: if (
    bulkHistories.length &&
    comparePicks.some(
      (pick) =>
        pick.kind === 'output' &&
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
          compareGroups.some((group) =>
            group.outputs.some((output) => pickKey(output.pick) === pickKey(pick)),
          ),
      ),
    );
  // Compare is open only while there is something to compare.
  $: if (mainTab === 'compare' && comparePicks.length < 2) mainTab = 'preview';
  function setComparePicks(picks: ComparePick[]): void {
    if (picks.length >= 3 && comparePicks.length < 3) compareLayout = 'boxes';
    comparePicks = picks;
    compareRevision++;
    void sendComparePicks();
  }
  async function sendComparePicks(): Promise<void> {
    if (comparePending || !api.isTauri()) return;
    comparePending = true;
    let sent: number;
    do {
      sent = compareRevision;
      try {
        await api.requestCompare(comparePicks);
        if (sent === compareRevision) compareRequestError = '';
      } catch (error) {
        if (sent === compareRevision) compareRequestError = String(error);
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
  let inspectorScroll: HTMLDivElement | undefined;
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
    if (!jobId || steps.length < 2) {
      trackedStepJobId = '';
      trackedStepStates = [];
      clearSkippedStepLabel();
      return;
    }
    const nextStates = steps.map((step) => step.state);
    if (trackedStepJobId !== jobId || trackedStepStates.length !== steps.length) {
      trackedStepJobId = jobId;
      trackedStepStates = nextStates;
      clearSkippedStepLabel();
      return;
    }
    // Keep a newly skipped step in the viewer corner for 4 s before the next step's label.
    for (let index = 0; index < steps.length; index += 1) {
      if (steps[index].state === 'skipped' && trackedStepStates[index] !== 'skipped') {
        const name = stepName(steps[index], currentSettings, isVideo);
        skippedStepLabel = `Step ${index + 1} of ${steps.length} · ${name} skipped`;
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
  let reportOpen = false;
  let reportDiagnostics = '';
  let reportLoading = false;
  let reportIncludeDiagnostics = true;
  let reportHappened = '';
  let reportMessage = '';
  let crashReports: api.StoredCrashReport[] = [];
  let crashNotice = false;
  let reviewedCrash: api.StoredCrashReport | null = null;

  async function showReport(): Promise<void> {
    if (modalTitle) closeModal();
    reviewedCrash = null;
    reportOpen = true;
    reportIncludeDiagnostics = true;
    reportHappened = '';
    reportMessage = '';
    reportDiagnostics = '';
    reportLoading = true;
    try {
      reportDiagnostics = redactDiagnostics(await api.diagnosticSummary());
    } catch (error) {
      reportDiagnostics = '';
      reportMessage = String(error);
    } finally {
      reportLoading = false;
    }
  }
  async function refreshCrashReports(): Promise<void> {
    crashReports = await api.listCrashReports();
  }
  function closeReport(): void {
    reportOpen = false;
    reviewedCrash = null;
  }
  function crashTitle(crash: api.StoredCrashReport): string {
    const shortError =
      redactDiagnosticText(crash.report.message).replace(/\s+/g, ' ').trim().slice(0, 120) ||
      'Unexpected error';
    return `Crash: ${shortError}`;
  }
  function reviewCrash(): void {
    const crash = crashReports[0];
    if (!crash) return;
    if (modalTitle) closeModal();
    crashNotice = false;
    reviewedCrash = crash;
    reportOpen = true;
    reportIncludeDiagnostics = true;
    reportHappened = crashTitle(crash);
    reportDiagnostics = redactDiagnostics(JSON.stringify(crash.report, null, 2));
    reportMessage = '';
    reportLoading = false;
  }
  async function discardCrash(): Promise<void> {
    const crash = crashReports[0];
    if (!crash) return;
    try {
      await api.deleteCrashReport(crash.id);
      await refreshCrashReports();
      crashNotice = false;
    } catch (error) {
      showModal('Could not delete report', String(error));
    }
  }
  async function removeAllCrashes(): Promise<void> {
    try {
      await api.deleteAllCrashReports();
      await refreshCrashReports();
      crashNotice = false;
    } catch (error) {
      showModal('Could not delete reports', String(error));
    }
  }
  async function openReport(): Promise<void> {
    try {
      let platform = '';
      try {
        const parsed = JSON.parse(reportDiagnostics);
        const value = parsed.platform ?? parsed.os;
        platform =
          value === 'macos'
            ? 'macOS'
            : value === 'windows'
              ? 'Windows'
              : value === 'linux'
                ? 'Linux'
                : '';
      } catch {
        /* No diagnostic platform available. */
      }
      const title = reviewedCrash
        ? reportHappened.startsWith('Crash:')
          ? reportHappened
          : crashTitle(reviewedCrash)
        : '';
      let body = reportIncludeDiagnostics ? reportDiagnostics : '';
      let url = reportUrl(reportHappened, snapshot.app_version, platform, body, title);
      if (url.length > 7000 && body) {
        await navigator.clipboard.writeText(body);
        body = 'Diagnostics were copied to your clipboard; paste them here.';
        reportMessage = body;
        url = reportUrl(reportHappened, snapshot.app_version, platform, body, title);
      }
      await api.openBugReport(url);
      if (reviewedCrash) {
        await api.deleteCrashReport(reviewedCrash.id);
        await refreshCrashReports();
        reviewedCrash = null;
        reportOpen = false;
      }
    } catch (error) {
      reportMessage = String(error);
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
      themeForRefresh(snapshot.settings);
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
  let modalElement: HTMLElement | undefined;
  /** Set for a yes/no question: the modal then offers Cancel and the confirm action. */
  let modalConfirm: {
    label: string;
    run: () => Promise<void>;
    cancel?: () => void;
    primary?: boolean;
    /** Words the question for the list as it is now. */
    titleFor?: (count: number) => string;
    /** What the question counts; the Inputs by default. */
    countOf?: () => number;
  } | null = null;
  let stopPrompt: {
    scope: 'queue' | 'media';
    mediaId: string;
    jobId: string;
    fileName: string;
  } | null = null;
  let stopDontAskAgain = false;
  $: if (stopPrompt && snapshot.runtime.active_job_id !== stopPrompt.jobId) {
    stopPrompt = null;
    stopDontAskAgain = false;
  }
  $: stopPromptBody = (() => {
    if (!stopPrompt) return '';
    const activeJob = snapshot.jobs.find((job) => job.id === stopPrompt?.jobId);
    const media = activeJob
      ? snapshot.media.find((item) => item.id === activeJob.media_id)
      : undefined;
    if (activeJob?.media_kind === 'image') {
      if (snapshot.runtime.main_model === 'done')
        return 'The main model is done. If you keep it, the photo is saved without the steps still to run.';
      const finished = snapshot.runtime.tiles_completed ?? 0;
      const tiles = keptTilesText(finished, snapshot.runtime.tiles_total ?? 0);
      return `${tiles ? `${tiles} ${finished === 1 ? 'is' : 'are'} finished.` : 'Part of the photo is finished.'} If you keep it, the photo is saved at full size with the rest left as in the original.`;
    }
    const done = snapshot.runtime.frames_processed ?? 0;
    const totalFrames = snapshot.runtime.total_frames || media?.frame_count || 0;
    const totalDuration = media?.duration_seconds ?? 0;
    if (done > 0 && totalFrames > 0 && totalDuration > 0) {
      const finished = Math.min(totalDuration, Math.max(0, (done / totalFrames) * totalDuration));
      // Under a second a clock would read 0:00, so the frames are counted.
      return finished < 1
        ? `${done} of ${totalFrames} frames ${done === 1 ? 'is' : 'are'} finished.`
        : `${formatVideoClock(finished)} of ${formatVideoClock(totalDuration)} is finished.`;
    }
    return 'Part of the video is finished.';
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
  let autoStartTimer: ReturnType<typeof setTimeout> | undefined;
  let pendingAutoStartIds: string[] = [];
  let stagedAutoStartIds: string[] = [];
  // Requests from request files (`LaunchIntent.launch_id`) start one by one, each with its own
  // media, settings, and edit prompt so one request never runs with another's choices and only
  // its own start uses the output folders it asked for.
  type PendingRequest = {
    mediaIds: string[];
    launchId: string;
    settings: UiSettings;
    editPrompt: string;
  };
  let pendingRequests: PendingRequest[] = [];
  let startingRequest = false;
  let handlingLaunchIntents = false;
  let queuedLaunchIntake = false;
  let lastImageTask: Exclude<TaskKind, 'video'> = 'upscale';
  let upscalerBeforeSameSize = '';
  let livePreviewWarning = '';
  let preparing = false;
  let preparingCancelled = false;
  let preparingThen = '';
  let preparingTotalBytes = 0;
  let preparingIds: string[] = [];
  let preparingPendingIds: string[] = [];
  /** Set when a "Download …, then …" finished but the task or the pictures it was pressed for
   *  changed meanwhile, so nothing started: the status line asks for Start instead. */
  let downloadedNote = '';
  const isMac = typeof navigator !== 'undefined' && /Mac/.test(navigator.platform);
  let libraryOpen = false;
  let libraryContext: {
    slot: 'primary' | 'fix' | 'face' | 'browse' | 'edit' | 'try';
    fix?: Exclude<FixKind, 'faces'>;
    select?: string;
  } = { slot: 'browse' };
  let settingsOpen = false;
  let settingsSection: SettingsSection = 'general';
  let settingsFocusTarget: 'hardware' | 'ffmpeg' | null = null;
  function openSettings(
    section: SettingsSection = 'general',
    focusTarget: 'hardware' | 'ffmpeg' | null = null,
  ): void {
    settingsSection = section;
    settingsFocusTarget = focusTarget;
    settingsOpen = true;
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
      showModal('Could not read the cache', String(error));
    }
  }

  /** Clearing is safe but slows the next start of each model, so it asks first. */
  async function askClearCache(): Promise<void> {
    if (clearingCache) return;
    const size = cacheSize ? ` (${formatBytes(cacheSize)})` : '';
    showModal(
      'Clear the model cache?',
      `This deletes the compiled model copies${size}. Your models, settings and results stay. Each model starts more slowly once, while its copy is rebuilt.`,
    );
    modalConfirm = { label: 'Clear cache', run: clearCache };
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
    clearingCache = true;
    try {
      cacheSize = await api.clearCache();
      requestedThumbnails.clear();
      previewPane?.allowPreviewRetry();
      pairKey = '';
      imageComparisonKey = '';
      compareRevision += 1;
      await refresh();
    } catch (error) {
      showModal('Could not clear the cache', String(error));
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
    (activeJobRow
      ? activeJobRow.status === 'cancelling'
      : snapshot.jobs.some((job) => job.status === 'cancelling'));
  // A cancel asked for, the engine not yet idle: what the window says until it is.
  $: stoppingJobs = snapshot.jobs.filter((job) => job.status === 'cancelling').length;
  let keepingStoppedPart = false;
  let stopCannotKeep: { jobId: string; text: string } | null = null;
  $: stoppingDetail =
    (stopCannotKeep && snapshot.runtime.active_job_id === stopCannotKeep.jobId
      ? stopCannotKeep.text
      : '') ||
    (keepingStoppedPart
      ? 'Finishing the current step and saving the finished part…'
      : stoppingJobs > 1
        ? `Stopping ${stoppingJobs} photos; waiting for the engine.`
        : 'Waiting for the engine to stop.');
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
          ? `Stopped. ${finished} of ${own.length} finished${kept ? `, ${kept} kept unfinished` : ''}.`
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
  let sessionChoice: Partial<Pick<UiSettings, 'device_id' | 'neural_engine' | 'low_priority'>> = {};
  const sessionKeys = ['device_id', 'neural_engine', 'low_priority'] as const;
  $: defaultSettings = withListedDevice(snapshot.settings, snapshot.capabilities);
  $: settings = withListedDevice({ ...snapshot.settings, ...sessionChoice }, snapshot.capabilities);
  // Editing bundle, device and capacity checks.
  $: editModels = available(snapshot.edit.models);
  $: editingDevice = editDevice(snapshot.capabilities, settings);
  $: editModel =
    settings.edit_model_id === '__custom__'
      ? (snapshot.edit.custom_model ?? undefined)
      : editModels.find((model) => model.model_id === settings.edit_model_id);
  // Quick: the model's speed add-on, while the engine lists `edit_lightning`.
  $: editAddon = editSpeedAddon(editModel, snapshot.edit.addons, snapshot.engine?.features ?? []);
  $: editSpeedNow = editSpeed(settings, editModel, editAddon);
  // Quick holds the add-on in memory too, so its fit is judged with the add-on's peak.
  $: editFit = editModel
    ? editFitFor(
        editModel,
        snapshot.capabilities,
        editingDevice,
        editSpeedNow === 'lightning',
        editExpertState,
        editSpeedNow === 'lightning' ? editAddon : undefined,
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
  );
  $: editSizeShown = editSizeFor(settings.edit_max_dimension, editSizeAllowed, editExpertState);
  $: editSysState = editModel
    ? editSystemMemoryState(
        editModel,
        snapshot.capabilities,
        editingDevice,
        editSizeShown,
        editExpertState,
        editSpeedNow === 'lightning' ? editAddon : undefined,
        runBusy ? FREE_MEMORY_UNKNOWN : snapshot.runtime.live_system_ram_available,
      )
    : undefined;
  $: editRuntime = editRuntimeOverride || snapshot.edit.runtime_path;
  $: editSupported = snapshot.engine?.features.includes(stepFeature('edit')) === true;
  $: editBlockReason =
    settings.task !== 'edit'
      ? ''
      : !editingDevice
        ? 'Editing needs Apple Silicon or a CUDA/ROCm GPU; none was detected.'
        : !editSupported
          ? 'This engine cannot edit yet. Update LocalSR.'
          : !editRuntime
            ? 'The editing runtime is missing from this build.'
            : !editModel
              ? 'Choose an editing model.'
              : settings.edit_model_id === '__custom__' && !editModel.installed
                ? 'Choose your custom edit model files again under Change….'
                : (editFit === 'too_heavy' && !editOverMinimum) ||
                    (editOverMinimum && Boolean(editSysState?.minimumExceedsTotal))
                  ? editBlockMemoryMessage(editModel, editingDevice, editSysState)
                  : '';
  // Where a model's memory need is: a Mac's unified memory, system memory (CPU-only or CPU offload), a card's.
  function editNeedsText(model: EditModel, device: DeviceInfo): string {
    const need = editNeededMemory(model, device, snapshot.capabilities, editExpertState);
    if (need.where === 'unified') return `${need.gb} GB of unified memory`;
    return need.where === 'system' ? `${need.gb} GB of memory` : `a GPU with ${need.gb} GB`;
  }
  function editBlockMemoryMessage(
    model: EditModel,
    device: DeviceInfo,
    sysState?: ReturnType<typeof editSystemMemoryState>,
  ): string {
    const pickLine = editModels.some((candidate) =>
      editModelFits(candidate, snapshot.capabilities, device),
    )
      ? 'Choose a smaller model.'
      : 'No listed model fits this computer yet.';
    if (sysState?.minimumExceedsTotal) {
      return `${model.name} needs about ${sysState.neededGb} GB of system memory; this computer has ${sysState.totalGb} GB. ${pickLine}`;
    }
    return `${model.name} needs ${editNeedsText(model, device)} and ${editHardwareLabel(snapshot.capabilities, device, model)}. ${pickLine}`;
  }
  // The instruction Start sends: 1 to 4000 characters once trimmed.
  $: editReferences = snapshot.edit.references ?? [];
  $: editRefLimit = referenceLimit(editModel);
  $: editReferenceReason =
    settings.task === 'edit' && snapshot.engine?.features.includes('edit_references')
      ? referenceBlockReason(editReferences, editRefLimit)
      : '';
  $: editInstructionReady = editPrompt.trim().length > 0 && editPrompt.length <= 4000;
  $: editReady =
    settings.task !== 'edit' ||
    (!editBlockReason &&
      !editReferenceReason &&
      Boolean(editModel?.installed) &&
      (editSpeedNow !== 'lightning' || Boolean(editAddon?.installed)) &&
      editInstructionReady &&
      (!editModel?.terms_acceptance_required || termsAccepted[editModel.model_id]));
  $: selectedMedia = snapshot.media.find((media) => media.selected) ?? snapshot.media[0];
  $: videoTask = effectiveVideoTask(settings);
  $: restoring = isRestoreTask(settings);
  // Kandinsky ImageSR (Labs), a photo bundle chosen in Upscale: its stage, and why it cannot
  // run here ('' when it can).
  $: chosenPhotoModel =
    settings.task === 'upscale' ? photoModel(snapshot, settings.selected_model_id) : undefined;
  $: photoModelReason = chosenPhotoModel
    ? (photoModelUnavailable(
        chosenPhotoModel,
        snapshot.engine,
        snapshot.capabilities,
        settings.device_id,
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
  $: selectedVideoModel = available(snapshot.catalog.video_models).find(
    (model) => model.model_id === settings.selected_video_model_id,
  );
  // The fixes this job runs, in order. In Restore the last one is the model itself.
  $: imageFixes =
    !usingTemporalVideo && settings.task !== 'edit' && Boolean(settings.task)
      ? settings.fix_stages
      : [];
  // Engines without image_multi_fix run one fix at a time.
  $: fixPlanSupported =
    imageFixes.length <= 1 || snapshot.engine?.features.includes(MULTI_FIX_FEATURE) === true;
  $: usingTemporalVideo =
    settings.task === 'video' &&
    !restoring &&
    settings.selected_video_model_id !== 'frame_by_frame';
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
      ? 'Invalid size'
      : targetResult(sizeTarget, sizePhotos)
    : selectedMedia && selectedMedia.width > 0 && selectedMedia.height > 0
      ? restoring
        ? `${selectedMedia.width} × ${selectedMedia.height}`
        : `${selectedMedia.width * settings.output_scale} × ${selectedMedia.height * settings.output_scale}`
      : '';
  // Each video model is judged by its own engine: the worker must list it and the device must suit it.
  $: videoAvailable = videoAvailability(
    available(snapshot.catalog.video_models),
    snapshot.engine,
    snapshot.capabilities,
    settings.device_id,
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
    !usingTemporalVideo &&
    Boolean(selectedMedia?.hdr_format);
  $: hdrPreservationAvailable = supportsHdrPreservation(settings);
  $: hdrModelCompatible = !preservingHdr || hdrPreservationAvailable;
  $: videoHighDepthConflict =
    settings.task === 'video' &&
    highDepthLock(settings, {
      features: snapshot.engine?.features ?? [],
      usingTemporalVideo,
      preservingHdr,
      sourceHdr: Boolean(selectedMedia?.hdr_format),
    })
      ? highDepthBlockReason(settings)
      : null;
  $: videoSequenceHdrConflict =
    preservingHdr &&
    (settings.video_container === 'sequence' ||
      settings.video_codec === 'png16' ||
      settings.video_codec === 'tiff16')
      ? 'Image sequence export supports SDR only.'
      : null;
  $: videoFormatBlockReason = videoSequenceHdrConflict || videoHighDepthConflict || '';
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
  $: for (const id of downloadWaiters.keys()) {
    if (!downloadMap.has(id)) settleDownloadWaiters(id);
  }
  const downloadClock = (_downloads: ModelDownloadStatus[], _second: number) =>
    performance.now() / 1000;
  $: activeDownload = activeDownloads[0]?.model_id ?? '';
  $: if (activeDownloads.length === 0) cancellingDownloads = false;
  $: downloadNow = downloadClock(activeDownloads, etaSecond);
  $: downloadRun.observe(activeDownloads, downloadNow);
  // Downloads own the status line while no job runs; when a job runs, an extra line names them.
  $: downloadStatus = downloadRun.line(
    downloadNow,
    (id) => modelDisplayName(snapshot, id),
    (id) => modelDownloadSize(snapshot, id),
  );
  $: downloadDetailText = downloadStatus
    ? [downloadStatus.detail, preparing && preparingThen ? `then ${preparingThen}` : '']
        .filter(Boolean)
        .join(' · ')
    : preparing
      ? [
          preparingTotalBytes > 0 ? formatBytes(preparingTotalBytes) : '',
          preparingThen ? `then ${preparingThen}` : '',
        ]
          .filter(Boolean)
          .join(' · ')
      : '';
  $: downloadDetails =
    downloadStatus || activeDownloads.length
      ? Object.fromEntries(
          activeDownloads.map((item) => [
            item.model_id,
            downloadRun.detail(item.model_id, downloadNow),
          ]),
        )
      : ({} as Record<string, string>);
  $: benchmarkRunning = snapshot.runtime.active_job_id.startsWith('benchmark-');
  // The question about sharing a finished result waits for the Benchmark panel (lib/leaderboardShare.ts).
  $: trackBenchmarkRun(benchmarkRunning, snapshot.latest_benchmark?.completed_at_unix ?? 0);
  $: benchmarkQuickModel = choosePresetModel(snapshot, 'upscale', 'quick', 'photo', {});
  $: benchmarkBestModel = choosePresetModel(snapshot, 'upscale', 'best', 'photo', {});
  $: benchmarkPresetModels = [
    benchmarkQuickModel ? { preset: 'quick', label: 'Quick', model: benchmarkQuickModel } : null,
    benchmarkBestModel && benchmarkBestModel.model_id !== benchmarkQuickModel?.model_id
      ? { preset: 'best', label: 'Best Quality', model: benchmarkBestModel }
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
      ? snapshot.runtime.status_detail?.trim() || 'The processing engine could not start.'
      : snapshot.runtime.worker !== 'ready'
        ? 'Waiting for the inference engine to become ready.'
        : (snapshot.runtime.active_job_id && !benchmarkRunning) ||
            startingJob ||
            movingModels ||
            preparing
          ? 'Finish or cancel the current work before benchmarking.'
          : activeDownload
            ? 'Wait for the current model download to finish before benchmarking.'
            : !benchmarkPresetModels.length
              ? 'The benchmark preset models are unavailable in this catalog.'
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
      Boolean(activeDownload) ||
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
    activeStepStages(planSettings, usingTemporalVideo, undefined, openMaskedSteps).length > 0;
  // The ticked steps that need paint are all there is to run: a photo without paint is not started.
  $: paintOnlyWork =
    noRestoreModel &&
    !hasVideoOnlyWork &&
    activeStepStages(settings, usingTemporalVideo, undefined, []).length === 0 &&
    activeStepStages(settings, usingTemporalVideo).length > 0;
  const photoRuns = (
    media: MediaItem,
    paintOnly: boolean,
    currentSettings: Pick<UiSettings, 'task' | 'step_stages'>,
    temporalVideo: boolean,
  ): boolean =>
    !paintOnly ||
    activeStepStages(currentSettings, temporalVideo, undefined, paintedSteps(media)).length > 0;
  $: hasNothingToRun = noRestoreModel && !hasVideoOnlyWork && !hasStepWork;
  // A painted photo elsewhere in the queue can still run when the open one has nothing.
  $: queueHasNothingToRun = hasNothingToRun && !(paintOnlyWork && runnableMedia.length > 0);
  $: nothingToRunReason =
    settings.task === 'video'
      ? 'Nothing to run. Pick what to fix, or turn on De-flicker, Frame rate or Clean up audio.'
      : paintOnlyWork
        ? 'Nothing to run. Paint over the marks first, or pick another fix.'
        : 'Nothing to run. Pick what to fix, or choose a larger size.';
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
                (!customModelNeedsOptIn || settings.allow_unsafe_pickle_model)
              : Boolean(selectedModel?.installed);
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
    startMarked: queueSelection.some(
      (media) => media.kind === 'image' && (media.repair_marks ?? 0) > 0,
    ),
    plan,
  });
  $: stepsReady = stepStagesReady(plan) && !startRepairDownload;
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
      ? 'Edit'
      : activeJob?.kind === 'restore'
        ? 'Restore'
        : activeJob?.kind === 'upscale'
          ? 'Upscale'
          : '';
  $: jobIsOtherTask = Boolean(activeJob?.kind) && queueTask !== activeJob?.kind;
  $: viewerStepLabel =
    activeJobMediaId && selectedMedia?.id === activeJobMediaId
      ? activeJobSteps.length >= 2
        ? (jobIsOtherTask && jobKindWord ? `${jobKindWord} · ` : '') +
          (skippedStepLabel || stepLabel(activeJobSteps, stepNameSettings, activeJobIsVideo))
        : jobIsOtherTask && activeJob?.kind === 'edit'
          ? 'Edit'
          : ''
      : '';
  $: activeStepTitle =
    snapshot.runtime.active_job_id &&
    activeJobSteps.length >= 2 &&
    !snapshot.runtime.status_title.startsWith('Step ') &&
    ['Processing', 'Enhancing', ''].includes(snapshot.runtime.status_title)
      ? stepLabel(activeJobSteps, stepNameSettings, activeJobIsVideo)
      : '';
  $: taskMedia = settings.task
    ? snapshot.media.filter((media) => (settings.task === 'video') === (media.kind === 'video'))
    : [];
  $: unreadableTaskMedia = taskMedia.filter(
    (media) => !inflightMediaIds.has(media.id) && media.probe_status === 'failed',
  );
  $: runnableMedia = taskMedia.filter(
    (media) =>
      media.probe_status !== 'failed' &&
      photoRuns(media, paintOnlyWork, settings, usingTemporalVideo),
  );
  $: queueableMedia = runnableMedia.filter((media) => !inflightMediaIds.has(media.id));
  // While a queue runs only new input can be added: a picture with any job in this run
  // (waiting, running, finished, failed or cancelled) is not offered again.
  let runSince: number | null = null;
  $: runSince = queueRunSince(snapshot.jobs, runSince, cancelling);
  $: runMedia = mediaInRun(snapshot.jobs, runSince);
  $: newMedia = runnableMedia.filter((media) => !runMedia.has(media.id));
  // What the status bar adds to the engine's phase text while a picture is processed: the model,
  // the live frame and a note for an HDR source shown as SDR.
  let liveFrame = -1;
  $: jobWhat = activeJob?.kind
    ? activeJob.kind === 'edit'
      ? activeJob.label
        ? `Edit "${activeJob.label}"`
        : 'Edit'
      : (activeJob.model_name ?? activeJob.model_label ?? '')
    : '';
  $: activityModel = jobWhat
    ? jobWhat
    : settings.task === 'edit'
      ? (editModel?.name ?? 'Editing model')
      : noRestoreModel
        ? (plan.find((s) => s.interpolationModel)?.interpolationModel?.name ??
          plan.find((s) => s.audioModel)?.audioModel?.name ??
          (settings.task !== 'video'
            ? (plan.find((s) => s.role === 'step')?.label ?? 'Model')
            : settings.deflicker
              ? 'De-flicker'
              : 'Video'))
        : usingTemporalVideo
          ? (selectedVideoModel?.name ?? 'Video model')
          : (selectedModel?.name ?? 'Model');
  $: activityDetail =
    cancelling && snapshot.runtime.active_job_id
      ? stoppingDetail
      : activeJobMediaId
        ? [
            activityModel,
            runningStatusDetail,
            selectedMedia?.hdr_format && selectedMedia.id === activeJobMediaId
              ? 'SDR display preview'
              : '',
          ]
            .filter(Boolean)
            .join(' · ')
        : '';
  $: queueSelection = cancelling
    ? []
    : settings.batch_mode
      ? snapshot.runtime.active_job_id
        ? newMedia
        : queueableMedia
      : selectedMedia &&
          mediaMatchesTask &&
          photoRuns(selectedMedia, paintOnlyWork, settings, usingTemporalVideo) &&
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
    snapshot.runtime.worker === 'ready' &&
    Boolean(settings.task) &&
    modelReady &&
    hdrModelCompatible &&
    !videoFormatBlockReason &&
    fixesReady &&
    interpolationReady &&
    audioReady &&
    stepsReady &&
    snapshot.runtime.status_title !== 'Cancelling';
  const allReady = (items: MediaItem[]): boolean =>
    items.length > 0 && items.every((media) => media.probe_status === 'ready');
  function targetSizeProblemFor(
    target: UiSettings['target_size'],
    draftProblem: string,
    format: string,
    items: MediaItem[],
    task: UiSettings['task'],
    restoringNow: boolean,
    scale: number,
  ): string {
    const readyImages = items.filter(
      (media) => media.kind === 'image' && media.width > 0 && media.height > 0,
    );
    if (!target) {
      if (task !== 'upscale' && task !== 'denoise') return '';
      const effectiveScale = restoringNow ? 1 : Math.max(1, scale);
      for (const media of readyImages) {
        const problem = scaleFormatProblem(
          effectiveScale,
          format,
          [media.width, media.height],
          readyImages.length === 1 ? undefined : media.name,
        );
        if (problem) return problem;
      }
      return '';
    }
    if (draftProblem) return draftProblem;
    const one =
      readyImages.length === 1
        ? ([readyImages[0].width, readyImages[0].height] as const)
        : undefined;
    const base = targetProblem(target, format, one);
    if (base) return base;
    for (const media of readyImages) {
      const problem = targetProblem(target, format, [media.width, media.height]);
      if (problem) return problem;
    }
    return '';
  }
  $: savedFormatForSize = savedPhotoFormat(settings);
  $: sizeProblemQueue = targetSizeProblemFor(
    sizeTarget,
    $targetSizeDraftProblem,
    savedFormatForSize,
    queueSelection,
    settings.task,
    restoring,
    settings.output_scale,
  );
  $: sizeProblemOne = targetSizeProblemFor(
    sizeTarget,
    $targetSizeDraftProblem,
    savedFormatForSize,
    selectedOnly,
    settings.task,
    restoring,
    settings.output_scale,
  );
  $: sizeProblemAll = targetSizeProblemFor(
    sizeTarget,
    $targetSizeDraftProblem,
    savedFormatForSize,
    queueableMedia,
    settings.task,
    restoring,
    settings.output_scale,
  );
  $: canQueue = queueReady && !sizeProblemQueue && allReady(queueSelection);
  $: canStart = !snapshot.runtime.active_job_id && canQueue;
  // The one picture the selection names, and the batch the task could take: the two scopes
  // the status bar offers side by side when there is a choice.
  $: selectedOnly =
    selectedMedia &&
    mediaMatchesTask &&
    photoRuns(selectedMedia, paintOnlyWork, settings, usingTemporalVideo) &&
    !inflightMediaIds.has(selectedMedia.id)
      ? [selectedMedia]
      : [];
  // The choice stays for a queue of photos without paint, so the all-button can say how few run.
  $: scopeChoice =
    !cancelling &&
    inflightJobCount === 0 &&
    snapshot.media.length > 1 &&
    taskMedia.filter((media) => !inflightMediaIds.has(media.id)).length > 1 &&
    !snapshot.runtime.active_job_id;
  $: canStartOne =
    !snapshot.runtime.active_job_id && queueReady && !sizeProblemOne && allReady(selectedOnly);
  $: canStartAll =
    !snapshot.runtime.active_job_id && queueReady && !sizeProblemAll && allReady(queueableMedia);
  // The last Edit batch of this session: after a stop or failures, `Edit the other 3` edits the
  // photos of it that have no result yet, with the same instruction and settings. It goes with
  // any other start, and is not offered once the settings or the list differ from the batch's.
  let editBatch: {
    key: string;
    list: string;
    modelId: string;
    mediaIds: string[];
    /** The jobs there were before the batch started; every later edit job of its photos is its. */
    before: Set<string>;
  } | null = null;
  $: editBatchKey = editModel
    ? JSON.stringify([
        editPrompt.trim(),
        editModel.model_id,
        editSpeedNow ?? 'full',
        editStepsFor(settings, editModel, editSpeedNow, editAddon),
        editSizeFor(settings.edit_max_dimension, editSizeAllowed, editExpertState),
        settings.edit_seed,
      ])
    : '';
  $: mediaListKey = snapshot.media.map((media) => media.id).join('\n');
  $: editBatchDone = editBatch
    ? new Set(
        snapshot.jobs
          .filter(
            (job) =>
              job.status === 'completed' &&
              !editBatch!.before.has(job.id) &&
              (!job.model_id || job.model_id === editBatch!.modelId),
          )
          .map((job) => job.media_id),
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
  $: batchLabel = settings.batch_mode && snapshot.media.length > 1;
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
  /** The recipe keys of the jobs this window queued, by picture, to tell the same job from
   *  another one of the same photo. Not reactive: `queueMatches` reads it when the jobs change. */
  const queuedKeys = new Map<string, Set<string>>();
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
  function rememberQueued(ids: string[], key: string): void {
    const open = new Set(
      snapshot.jobs
        .filter((job) => ['queued', 'starting', 'running'].includes(job.status))
        .map((job) => job.media_id),
    );
    for (const id of [...queuedKeys.keys()]) if (!open.has(id)) queuedKeys.delete(id);
    for (const id of ids) queuedKeys.set(id, new Set([...(queuedKeys.get(id) ?? []), key]));
    queuedKeysVersion += 1;
  }
  $: currentKey =
    (void [
      settings,
      editPrompt,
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
        ? editJobLabel(editPrompt)
        : photoJobLabel(queueTask, settings.output_scale),
    exact: queueTask !== 'edit' || editPrompt.replace(/\s+/g, ' ').trim().length <= 40,
    model:
      queueTask === 'edit'
        ? ''
        : modelDisplayName(
            snapshot,
            queueTask === 'video' ? settings.selected_video_model_id : settings.selected_model_id,
          ),
  } satisfies WantedJob;
  $: queueMatches =
    (void queuedKeysVersion,
    new Map(
      snapshot.media.map((media) => [
        media.id,
        queueMatch(media.id, snapshot.jobs, queuedKeys, currentKey, queueTask, wantedJob),
      ]),
    ));
  // Another job of the file is no obstacle; a job that equals the one the panel would queue is.
  $: addCandidates = cancelling ? [] : runnableMedia.filter((media) => !queueMatches.get(media.id));
  $: addOpen =
    selectedMedia &&
    mediaMatchesTask &&
    !cancelling &&
    addCandidates.some((media) => media.id === selectedMedia?.id)
      ? selectedMedia
      : null;
  $: addLabel = addLabels(taskMedia.length, addCandidates.length, Boolean(addOpen));
  $: addNeeds =
    queueReady || cancelling
      ? ''
      : editBlockReason ||
        editReferenceReason ||
        videoFormatBlockReason ||
        (!modelReady || !fixesReady || !interpolationReady || !stepsReady
          ? 'Needs a download. Add it when the queue is done.'
          : '');
  $: addSizeProblem = targetSizeProblemFor(
    sizeTarget,
    $targetSizeDraftProblem,
    savedFormatForSize,
    addCandidates,
    settings.task,
    restoring,
    settings.output_scale,
  );
  $: addReady = queueReady && !addSizeProblem && allReady(addCandidates);
  $: addEnabledTitle =
    'Queues this behind the running job, with the settings as they are now. Jobs already in the queue keep theirs.';
  /** Why a press would add nothing; `forOpen` for the open file's button. First match wins. */
  function addReason(forOpen: boolean): string {
    if (cancelling) return 'The queue is being cancelled.';
    if (settings.task === 'edit' && !editInstructionReady) return 'Type what to change first.';
    const open = selectedMedia && mediaMatchesTask ? queueMatches.get(selectedMedia.id) : null;
    if (forOpen && open)
      return settings.task === 'edit'
        ? 'This edit is already in the queue.'
        : 'This file is already in the queue with these settings.';
    if (!forOpen && addCandidates.length === 0)
      return 'Everything here is already in the queue. Change a setting or add files.';
    if (addNeeds === 'Needs a download. Add it when the queue is done.') return addNeeds;
    if (!addOpen && !forOpen && addCandidates.length)
      return startBlockReason || 'The current settings are not ready to start.';
    return (
      addSizeProblem ||
      addNeeds ||
      startBlockReason ||
      'The current settings are not ready to start.'
    );
  }
  $: canAddOpen = Boolean(addOpen) && addReady && !startingJob;
  $: canAddMore = addCandidates.length > 0 && addReady && !startingJob;
  // The single button adds the open file, or the one new file when the open file is that one.
  $: addReasonDeps = [
    queueMatches,
    addCandidates,
    addNeeds,
    addSizeProblem,
    editInstructionReady,
    cancelling,
    startBlockReason,
    addOpen,
    mediaMatchesTask,
  ];
  $: askAddNote =
    settings.output_location === 'ask'
      ? ` Saves to ${snapshot.runtime.active_ask_output_directory || settings.output_directory}.`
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
  // Past the last tile only the file is left to write: nothing remains to estimate.
  $: saving = Boolean(snapshot.runtime.active_job_id) && isSaving(snapshot.runtime.progress);
  $: runningStatusDetail = withEta(snapshot.runtime.status_detail, saving ? null : shownEta.job);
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
  let pairError = '';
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
  $: showingSide =
    showingSideRaw && showingStepLabel
      ? { ...showingSideRaw, label: showingStepLabel }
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
    ? `${showingSide?.label} has a different framing from the original, so it is shown on its own.`
    : againstFramed
      ? `${againstSide?.label} has a different framing, so it cannot share a split with ${showingSide?.label}.`
      : '';
  $: referenceIsResult = Boolean(pairShown && againstSide && !singleFrame);
  $: resultPreview =
    !pairMode || !history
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
    ? stepShowingLabel(loadingTarget, activeLastSteps, stepNameSettings) ||
      (resultRows.find((row) => row.job_id === loadingTarget)?.model_label ?? 'result')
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
    ? resultStepChips(shownLastSteps, choice.showing, stepNameSettings, lastStepsScale)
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
  const paneMark = (
    row: ResultSummary | undefined,
    about: Parameters<typeof unfinishedMark>[1],
  ): PaneUnfinished | null => {
    const mark = unfinishedMark(row, about);
    return row && mark ? { id: row.job_id, ...mark } : null;
  };
  $: videoMark = completedVideoOutput
    ? paneMark(videoResult, { duration: selectedMedia?.duration_seconds, fps: selectedMedia?.fps })
    : null;
  $: paneView = {
    mediaId: selectedImage?.id ?? '',
    resultPreview,
    referenceIsResult,
    referencePreview: referenceIsResult && againstSide?.state === 'ready' ? againstSide.src : '',
    referenceLabel: referenceIsResult ? (againstSide?.label ?? 'Original') : 'Original',
    // Without a result list the newest result is shown on its own terms, not as the
    // chosen side, which then still reads Original.
    showingLabel: pairMode && history ? (showingSide?.label ?? '') : '',
    showingWidth: showingSide?.width ?? 0,
    showingHeight: showingSide?.height ?? 0,
    showingPreviewWidth: showingSide?.previewWidth ?? 0,
    showingPreviewHeight: showingSide?.previewHeight ?? 0,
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
          referenceLabel: 'Original',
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
  // An image sequence, as the source or as a video's result, is shown by its first frame.
  $: sequenceNote =
    selectedMedia?.kind === 'video' &&
    // While its frames are being worked on, the live frames show instead.
    ((selectedMedia.image_sequence && !inflightMediaIds.has(selectedMedia.id)) ||
      (videoChoice.showing !== ORIGINAL && videoResult && isSequenceName(videoResult.output_name)))
      ? 'An image sequence is shown by its first frame.'
      : '';
  $: resultActions = resultActionLabels(selectedOutputPath, fileManagerName(systemPlatform()));
  $: resultActionsVisible = Boolean(
    selectedOutputPath &&
    !selectedCancelled &&
    !latestJobFailed &&
    !(
      snapshot.runtime.active_job_id &&
      selectedMedia?.id === activeJobMediaId &&
      !pairChoices[selectedMedia.id]?.pinned
    ),
  );
  $: canSaveResultAs = Boolean(resultActionsVisible && !isSequenceName(selectedOutputPath));
  $: selectedOutputPath = (() => {
    if (selectedMedia?.kind === 'video') {
      return selectedMedia.id === activeJobMediaId && !videoChoice.pinned
        ? ''
        : (videoResult?.output_path ?? '');
    }
    if (pairShown) {
      return (
        resultRows.find((row) => row.job_id === choice.showing && row.available)?.output_path ?? ''
      );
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
        return completed.output_path;
      }
    }
    return '';
  })();
  $: selectedOutputName = selectedOutputPath.split(/[\\/]/).pop() ?? '';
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
      ? 'Stabilise crops moving edges in Preview section and full video exports.'
      : stabilisedVideoResult && !patchActive
        ? 'Stabilise crops moving edges, so open Compare for side-by-side video views.'
        : '';
  $: videoResultId = completedVideoOutput ? videoChoice.showing : '';
  $: outputDimensions = selectedMedia
    ? settings.task === 'edit'
      ? `${(editMasked ? [selectedMedia.width, selectedMedia.height] : editDimensions(selectedMedia.width, selectedMedia.height, editSizeFor(settings.edit_max_dimension, editSizeAllowed, editExpertState))).join(' × ')} · edited`
      : restoring
        ? `${selectedMedia.width} × ${selectedMedia.height} · original size`
        : sizeTarget &&
            selectedMedia.kind === 'image' &&
            selectedMedia.width > 0 &&
            selectedMedia.height > 0
          ? sizeProblem
            ? 'Invalid size'
            : targetDimensions(sizeTarget, selectedMedia.width, selectedMedia.height)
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
  $: quickDownload = presetDownload('quick', snapshot, settings, presetDevice);
  $: bestDownload = presetDownload('best', snapshot, settings, presetDevice);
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
  // Models chosen in a row's list for this job (docs/design/gui-070-round.md, part 2). They live
  // in the window only: nothing here reaches `preset_pins`, and quitting forgets them.
  let sessionPicks: SessionPicks = NO_PICKS;
  const planClient = createPlanClient(fetchPlan);
  const planState = planClient.state;
  let planErrorRecorded = false;
  $: plansRaw = settings.batch_mode
    ? queueSelection.some((media) => media.kind === 'image' && isRawName(media.path))
    : Boolean(selectedMedia?.kind === 'image' && isRawName(selectedMedia.path));
  $: planSettings =
    !plansRaw && settings.step_stages?.some((stage) => stage.step === 'raw_denoise')
      ? {
          ...settings,
          step_stages: settings.step_stages.filter((stage) => stage.step !== 'raw_denoise'),
        }
      : settings;
  $: if (!booting) {
    planClient.request(snapshot, planSettings, {
      has_audio: audioHasSource,
      masked_steps: openMaskedSteps,
      // Only a target size is worked out from the photos: the plan is not asked again for another photo.
      source_sizes: sizeTarget ? sizePhotos : [],
    });
  }
  $: plan = $planState.stages;
  $: pickedChanges = changedPicks(snapshot, settings, plan, sessionPicks, presetDevice);
  // The host estimates the same whole job Start would enqueue.
  const startEstimate = createStartEstimate();
  const startSeconds = startEstimate.seconds;
  const startAnswer = startEstimate.estimate;
  $: estimateSelection = queueSelection.length
    ? queueSelection
    : runBusy && selectedMedia && mediaMatchesTask
      ? [selectedMedia]
      : [];
  $: startWanted =
    !booting &&
    settings.task &&
    settings.task !== 'edit' &&
    $planState.status === 'ready' &&
    !startingJob &&
    !movingModels &&
    estimateSelection.length > 0 &&
    estimateSelection.every((media) => media.probe_status === 'ready')
      ? {
          mediaIds: estimateSelection.map((media) => media.id),
          input: makeStartInput(
            estimateSelection.map((media) => media.id),
            settings.task,
            settings.batch_mode,
          ),
          stamp: `${$planState.stages.map((stage) => (stage.installed ? '1' : '0')).join('')}${
            startRepairDownload ? '0' : ''
          }|${
            snapshot.jobs.filter((job) => job.status === 'completed' && job.elapsed_seconds).length
          }|${snapshot.runtime.speed_revision ?? 0}`,
        }
      : null;
  $: startEstimate.want(startWanted);
  // The same for an edit, which has its own work profile: model, quality, steps, size, hardware.
  const editEstimate = createEditEstimate();
  const editSeconds = editEstimate.seconds;
  const editAnswer = editEstimate.estimate;
  $: editWanted =
    (void [editSpeedNow, editAddon, editSizeAllowed, editExpertState, editRuntime, editReferences],
    !booting) &&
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
          stamp: `${snapshot.jobs.filter((job) => job.status === 'completed' && job.elapsed_seconds).length}|${snapshot.runtime.speed_revision ?? 0}`,
        }
      : null;
  $: editEstimate.want(editWanted);
  $: if ($planState.status === 'error' && !planErrorRecorded) {
    planErrorRecorded = true;
    void api.recordFrontendError(`plan_job: ${$planState.message}`, '').catch(() => {});
  }
  $: downloads = pendingDownloads(
    startRepairDownload ? [...plan, startRepairDownload] : plan,
    keptDownloadBytes,
  );
  $: anyDownloadBlockingStart = Boolean(activeDownload) && downloads.stages.length > 0;
  // Every model the plan still needs is already downloading (started from the library, say):
  // Start can wait for it instead of refusing.
  $: planNeeds = downloads.stages
    .flatMap((stage) => stageTargets(stage))
    .filter((t) => !t.installed);
  $: planTargetsDownloading =
    planNeeds.length > 0 && planNeeds.every((target) => downloadMap.has(target.model_id));
  // `Edit when downloaded`: the start the click asked for, as `startIntent()`, and the models
  // it waits for. It runs once they are installed, only for the same task, scope and pictures.
  let startAfterDownload = '';
  let startAfterIds: string[] = [];
  $: startAfterOffer =
    anyDownloadBlockingStart &&
    planTargetsDownloading &&
    !sizeProblemQueue &&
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
  $: if (startAfterDownload && startAfterIds.some((id) => downloadErrors[id])) {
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
    else downloadedNote = 'Downloaded. Press Start.';
  }
  $: downloadFailureLine = (() => {
    const failures = rememberedFailureIds
      .map((id) => downloadFailures[id])
      .filter((entry): entry is DownloadFailure => Boolean(entry));
    if (!failures.length) return null;
    const first = failures[0];
    const copy = downloadFailureText(first, true);
    const moreCount = failures.length - 1;
    return {
      modelId: first.modelId,
      title: copy.title,
      detail: moreCount > 0 ? `${copy.detail} ${moreCount} more failed.` : copy.detail,
      tooltip: failures
        .map((entry) => entry.message)
        .filter(Boolean)
        .join('\n'),
      inPlan: downloads.stages.some((stage) =>
        stageTargets(stage).some((target) => target.model_id === first.modelId),
      ),
    };
  })();
  $: planNeedsFile = plan.some((stage) => stage.needsFile);
  $: planMissing = plan.some((stage) => stage.missing);
  $: prepareReady =
    !snapshot.runtime.active_job_id &&
    !activeDownload &&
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
    (settings.task !== 'edit' || !editBlockReason);
  $: canPrepare = prepareReady && !sizeProblemQueue && allReady(queueSelection);
  $: canPrepareOne = prepareReady && !sizeProblemOne && allReady(selectedOnly);
  $: canPrepareAll = prepareReady && !sizeProblemAll && allReady(queueableMedia);
  $: startVerb =
    settings.task === 'video'
      ? 'start video'
      : settings.task === 'denoise' || (chosenPhotoModel && settings.output_scale === 1)
        ? 'restore'
        : settings.task === 'edit'
          ? 'edit'
          : 'upscale';
  $: activeDevice = snapshot.capabilities.devices.find(
    (device) => device.id === settings.device_id,
  );
  $: presetDevice = (settings.hardware_aware_presets ?? true) ? activeDevice : undefined;
  let lastCompletedMediaId = '';
  let lastFailureMediaId = '';
  $: selectedLatestJob = selectedMedia
    ? snapshot.jobs
        .filter((job) => job.media_id === selectedMedia?.id)
        .reduce<JobRecord | undefined>(
          (latest, job) => (!latest || job.created_at > latest.created_at ? job : latest),
          undefined,
        )
    : undefined;
  $: completedMediaId =
    lastCompletedMediaId ||
    (snapshot.runtime.last_output_path
      ? (snapshot.jobs.find((job) => job.output_path === snapshot.runtime.last_output_path)
          ?.media_id ?? '')
      : '');
  $: completeBelongsElsewhere =
    (snapshot.runtime.status_title === 'Complete' ||
      snapshot.runtime.status_title.startsWith('Stopped, kept ')) &&
    !selectedOutputPath &&
    (!selectedMedia || selectedMedia.id !== completedMediaId);
  $: idleHardwareTag =
    settings.task === 'edit' && !editingDevice
      ? 'no supported GPU'
      : planHardwareTag(
          plan,
          settings,
          snapshot.capabilities,
          settings.task === 'edit' ? editingDevice : activeDevice,
        ) || 'detecting hardware';
  // The last failure also stands above Advanced, next to the setting that can fix it. It stays
  // until the next job starts, also while the engine restarts after it (a driver reset) and
  // the status line moves on to "Starting engine" and "Ready".
  let lastFailureRaw = '';
  let lastFailureJobId = '';
  $: if (snapshot.runtime.active_job_id) {
    lastFailureRaw = '';
    lastFailureJobId = '';
    lastFailureMediaId = '';
  } else if (snapshot.runtime.status_title === 'Could not finish') {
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
  $: failedMediaId =
    lastFailureMediaId ||
    (lastFailureJobId
      ? snapshot.jobs.find((job) => job.id === lastFailureJobId)?.media_id
      : undefined) ||
    snapshot.jobs
      .filter((job) => job.status === 'failed')
      .reduce<JobRecord | undefined>(
        (latest, job) => (!latest || job.created_at > latest.created_at ? job : latest),
        undefined,
      )?.media_id ||
    '';
  function resultKindMatchesTask(kind: string | undefined, task: TaskKind | ''): boolean {
    if (!kind || !task) return true;
    if (task === 'edit') return kind === 'edit';
    if (task === 'video') return kind === 'video';
    return kind === 'upscale' || kind === 'restore';
  }
  function jobOutcomeKind(job: JobRecord | undefined): string | undefined {
    if (!job) return undefined;
    if (job.media_kind === 'video') return 'video';
    if (job.work_key?.includes('"edit_job_request"')) return 'edit';
    if (job.work_key?.includes('"job_request"')) return 'upscale';
    if (job.model_id && snapshot.edit.models.some((model) => model.model_id === job.model_id))
      return 'edit';
    if (job.model_id && snapshot.catalog.models.some((model) => model.model_id === job.model_id))
      return 'upscale';
    return undefined;
  }
  $: shownOutcomeKind =
    (selectedMedia?.kind === 'video' ? videoResult?.kind : showingRow?.kind) ||
    jobOutcomeKind(selectedLatestJob);
  $: outcomeFromOtherTask = Boolean(
    selectedMedia?.kind === 'image' &&
    !selectedPinned &&
    settings.task &&
    shownOutcomeKind &&
    !resultKindMatchesTask(shownOutcomeKind, settings.task),
  );
  $: failureBelongsElsewhere =
    outcomeFromOtherTask ||
    Boolean(failedMediaId && (!selectedMedia || selectedMedia.id !== failedMediaId)) ||
    Boolean(selectedLatestJob && selectedLatestJob.status !== 'failed');
  let resumedQueueNote = '';
  let savingResultCopy = false;
  let savedCopyNote = '';
  let savedCopyContext = '';
  let savedCopyTimer: ReturnType<typeof setTimeout> | undefined;
  let prevActiveJobId = '';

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
  $: batchFailureTitle = /^\d+ of \d+ could not be saved$/.test(snapshot.runtime.status_title);
  $: selectedPinned = Boolean(
    selectedMedia?.kind === 'video'
      ? videoChoice.pinned
      : selectedMedia && pairChoices[selectedMedia.id]?.pinned,
  );
  $: selectedCancelled = Boolean(
    !snapshot.runtime.active_job_id &&
    selectedLatestJob?.status === 'cancelled' &&
    !selectedPinned &&
    !outcomeFromOtherTask,
  );
  $: latestJobFailed = Boolean(
    !snapshot.runtime.active_job_id &&
    selectedLatestJob?.status === 'failed' &&
    !pairChoices[selectedLatestJob.media_id]?.pinned,
  );
  $: selectedFailed = Boolean(
    latestJobFailed &&
    !outcomeFromOtherTask &&
    (snapshot.runtime.status_title === 'Could not finish' || batchFailureTitle),
  );
  $: selectedInterrupted = Boolean(
    !snapshot.runtime.active_job_id &&
    selectedLatestJob?.status === 'interrupted' &&
    !selectedPinned &&
    !outcomeFromOtherTask &&
    snapshot.runtime.worker === 'ready' &&
    snapshot.runtime.status_title !== 'Warning',
  );
  $: statusOutcomeElsewhere =
    completeBelongsElsewhere ||
    (snapshot.runtime.status_title === 'Could not finish' && failureBelongsElsewhere) ||
    (snapshot.runtime.status_title === 'Cancelled' && !selectedCancelled);
  $: selectedKeptTitle =
    selectedOutputPath && !outcomeFromOtherTask
      ? keptPartialLabel(videoResult?.notes) ||
        keptPartialLabel(showingRow?.notes) ||
        keptPartialLabel(selectedLatestJob?.error)
      : '';
  $: outcomeTitleOnRuntime =
    snapshot.runtime.status_title === 'Complete' ||
    snapshot.runtime.status_title.startsWith('Stopped, kept ') ||
    snapshot.runtime.status_title === 'Could not finish' ||
    snapshot.runtime.status_title === 'Cancelled';
  $: effectiveStatusTitle = selectedCancelled
    ? 'Cancelled'
    : selectedInterrupted
      ? 'Interrupted'
      : selectedFailed
        ? batchFailureTitle
          ? snapshot.runtime.status_title
          : 'Could not finish'
        : outcomeFromOtherTask
          ? outcomeTitleOnRuntime || batchFailureTitle
            ? 'Ready'
            : snapshot.runtime.status_title
          : batchFailureTitle
            ? snapshot.runtime.status_title
            : selectedKeptTitle &&
                (statusOutcomeElsewhere ||
                  (snapshot.runtime.last_output_path &&
                    selectedOutputPath !== snapshot.runtime.last_output_path) ||
                  snapshot.runtime.status_title === 'Complete')
              ? selectedKeptTitle
              : statusOutcomeElsewhere
                ? selectedOutputPath
                  ? 'Complete'
                  : 'Ready'
                : snapshot.runtime.status_title;
  $: effectiveStatusDetail = selectedCancelled
    ? selectedLatestJob?.error || 'Cancelled.'
    : selectedInterrupted
      ? interruptedReason(selectedLatestJob?.error)
      : selectedFailed
        ? plainFailureReason(selectedLatestJob?.error || snapshot.runtime.status_detail) ||
          'Could not finish the job.'
        : outcomeFromOtherTask
          ? outcomeTitleOnRuntime ||
            batchFailureTitle ||
            (selectedOutputPath &&
              snapshot.runtime.last_output_path &&
              selectedOutputPath !== snapshot.runtime.last_output_path)
            ? snapshot.runtime.worker === 'ready'
              ? 'The isolated inference engine is ready.'
              : ''
            : runningStatusDetail
          : batchFailureTitle
            ? plainFailureReason(snapshot.runtime.status_detail) ||
              'One or more items could not be saved.'
            : statusOutcomeElsewhere
              ? selectedOutputPath
                ? showingRow?.notes || videoResult?.notes || 'The output was written successfully.'
                : snapshot.runtime.worker === 'ready'
                  ? 'The isolated inference engine is ready.'
                  : ''
              : selectedOutputPath &&
                  snapshot.runtime.last_output_path &&
                  selectedOutputPath !== snapshot.runtime.last_output_path &&
                  (effectiveStatusTitle === 'Complete' ||
                    effectiveStatusTitle.startsWith('Stopped, kept '))
                ? showingRow?.notes || videoResult?.notes || 'The output was written successfully.'
                : effectiveStatusTitle === 'Could not finish'
                  ? plainFailureReason(runningStatusDetail)
                  : runningStatusDetail;
  // A finished job keeps its own message while its result is selected.
  $: idleSummary =
    selectedMedia &&
    (['Ready', 'Model ready', 'Download paused', 'Download stopped', 'Cancelled'].includes(
      effectiveStatusTitle,
    ) ||
      (effectiveStatusTitle === 'Complete' && !selectedOutputPath)) &&
    !activeDownload &&
    !preparing &&
    !booting
      ? selectedMedia.probe_status === 'failed' && selectedMedia.error
        ? selectedMedia.error
        : sizeProblem
          ? selectedMedia.width > 0 && selectedMedia.height > 0
            ? `${selectedMedia.width} × ${selectedMedia.height} → Invalid size · ${sizeProblem}`
            : `Invalid size · ${sizeProblem}`
          : canStart || canPrepare
            ? `${selectedMedia.width} × ${selectedMedia.height} → ${outputDimensions} · ${idleHardwareTag}`
            : ''
      : '';
  let failureNote: HTMLElement | undefined;
  $: failedJobIdForRetry =
    lastFailureJobId || snapshot.jobs.find((job) => job.status === 'failed')?.id || '';
  // A GPU or NPU that failed (a rejected check, a driver reset) can be retried once on the CPU;
  // editing needs a GPU, so it gets no such button.
  $: acceleratorFailure =
    settings.task !== 'edit' &&
    settings.device_id !== 'cpu' &&
    Boolean(failedJobIdForRetry) &&
    /\b[GN]PU\b|graphics driver/.test(lastFailureRaw);
  // What the engine said about the route (a check, a slow GPU, a partial CPU fallback): progress
  // ticks replace the detail line, so the note keeps its own line until the job ends.
  $: formattedHardwareNote =
    snapshot.runtime.active_job_id && snapshot.runtime.hardware_note
      ? (formatEngineStatus(snapshot.runtime.hardware_note, snapshot) ?? '')
      : '';
  $: hardwareNote =
    formattedHardwareNote && formattedHardwareNote !== snapshot.runtime.status_detail
      ? formattedHardwareNote
      : '';
  // The idle status line can explain an incompatible CUDA engine or a CPU-only run.
  $: cudaUnavailableReason = snapshot.engines?.recommendation.cuda_unavailable_reason;
  $: hardwareHint =
    snapshot.runtime.worker === 'ready' &&
    !snapshot.runtime.active_job_id &&
    !activeDownload &&
    !preparing &&
    !booting &&
    !lastFailure &&
    !downloadFailureLine &&
    snapshot.runtime.status_title !== 'Warning'
      ? cudaUnavailableReason
        ? engineOffer || snapshot.gpu_download_notice
          ? null
          : { text: cudaUnavailableReason, downloads: false }
        : settings.device_id === 'cpu' && Boolean(settings.task) && settings.task !== 'edit'
          ? cpuHint(snapshot.capabilities, detectPlatform())
          : null
      : null;
  $: unreadyMedia = queueSelection.find((media) => media.probe_status !== 'ready');
  const preparingNote = (media: MediaItem): string =>
    media.probe_status === 'failed'
      ? `“${media.name}” cannot be processed: ${media.error}`
      : `Preparing preview… Wait for “${media.name}” before starting.`;
  $: incompatibleNote =
    settings.task && taskMedia.length < snapshot.media.length
      ? `${queueableMedia.length} ${settings.task === 'video' ? 'video' : 'image'} item${queueableMedia.length === 1 ? '' : 's'} can be queued with this setup; select the other media type to configure it separately.`
      : '';
  // What the choice alone does not say; empty when there is nothing to explain.
  $: scopeHint = unreadyMedia
    ? preparingNote(unreadyMedia)
    : settings.batch_mode
      ? queueableMedia.length === 0 && runnableMedia.length > 0
        ? `All ${runnableMedia.length} compatible item${runnableMedia.length === 1 ? ' is' : 's are'} already running or queued.`
        : incompatibleNote
      : selectedMedia && !mediaMatchesTask
        ? `“${selectedMedia.name}” does not match ${settings.task || 'the chosen task'}; select a compatible item.`
        : '';
  $: mismatchNote =
    selectedMedia && !mediaMatchesTask
      ? `“${selectedMedia.name}” does not match ${settings.task || 'the chosen task'}; select a compatible item.`
      : '';
  // The lone start button of several inputs says what limits it; with a choice of two
  // buttons each carries its own note.
  $: singleHint =
    $planState.status === 'error'
      ? 'Could not work out the plan. Try again.'
      : sizeProblemQueue
        ? sizeProblemQueue
        : hasNothingToRun
          ? nothingToRunReason
          : anyDownloadBlockingStart
            ? 'Wait for the download to finish.'
            : snapshot.media.length < 2
              ? ''
              : unreadyMedia
                ? preparingNote(unreadyMedia)
                : mismatchNote ||
                  (queueableMedia.length === 0 && runnableMedia.length > 0
                    ? `All ${runnableMedia.length} compatible item${runnableMedia.length === 1 ? ' is' : 's are'} already running or queued.`
                    : canStart || canPrepare
                      ? incompatibleNote
                      : '');
  $: oneUnready = selectedOnly.find((media) => media.probe_status !== 'ready');
  $: allUnready = queueableMedia.find((media) => media.probe_status !== 'ready');
  $: oneTitle =
    $planState.status === 'error'
      ? 'Could not work out the plan. Try again.'
      : anyDownloadBlockingStart
        ? 'Wait for the download to finish.'
        : sizeProblemOne
          ? sizeProblemOne
          : oneUnready
            ? preparingNote(oneUnready)
            : hasNothingToRun
              ? nothingToRunReason
              : mismatchNote ||
                (canPrepareOne ? `Downloads ${formatBytes(downloads.bytes)} first.` : '');
  $: skippedUnreadableNote =
    snapshot.media.length > 1 &&
    !snapshot.runtime.active_job_id &&
    unreadableTaskMedia.length > 0 &&
    queueableMedia.length > 0
      ? unreadableTaskMedia.length === 1
        ? "1 file can't be read and is skipped."
        : `${unreadableTaskMedia.length} files can't be read and are skipped.`
      : '';
  $: hasReadableTaskMedia = taskMedia.some((media) => media.probe_status !== 'failed');
  $: allTitle =
    $planState.status === 'error'
      ? 'Could not work out the plan. Try again.'
      : anyDownloadBlockingStart
        ? 'Wait for the download to finish.'
        : sizeProblemAll
          ? sizeProblemAll
          : allUnready
            ? preparingNote(allUnready)
            : queueHasNothingToRun && hasReadableTaskMedia
              ? nothingToRunReason
              : !queueableMedia.length && unreadableTaskMedia.length
                ? preparingNote(unreadableTaskMedia[0])
                : queueHasNothingToRun
                  ? nothingToRunReason
                  : canStartAll || canPrepareAll
                    ? skippedUnreadableNote ||
                      incompatibleNote ||
                      (settings.task === 'edit'
                        ? `Edits ${queueableMedia.length} photos one after another, each with this instruction and seed ${settings.edit_seed}.`
                        : '')
                    : queueableMedia.length === 0 && runnableMedia.length > 0
                      ? `All ${runnableMedia.length} compatible item${runnableMedia.length === 1 ? ' is' : 's are'} already running or queued.`
                      : '';
  // What the primary button says it does to all: "Upscale all 52", "Start all 5 videos".
  $: allPhrase = `${
    startVerb === 'start video' ? 'start' : startVerb
  } all ${queueableMedia.length}${
    settings.task === 'video' ? (queueableMedia.length === 1 ? ' video' : ' videos') : ''
  }`;
  $: lockReason = cancelling
    ? 'Stopping your queue… Controls unlock when processing has stopped and temporary output is removed.'
    : 'Finish or cancel the run to change settings.';
  $: headBlockReason = snapshot.runtime.active_job_id
    ? 'Wait for the current job to finish.'
    : movingModels
      ? 'Wait for models to finish moving.'
      : anyDownloadBlockingStart
        ? 'Wait for the download to finish.'
        : $planState.status === 'error'
          ? 'Could not work out the plan. Try again.'
          : $planState.status === 'loading' && $planState.first
            ? 'Working out the plan…'
            : snapshot.runtime.worker === 'failed' || snapshot.runtime.worker === 'unavailable'
              ? snapshot.runtime.status_detail?.trim() || 'The processing engine could not start.'
              : snapshot.runtime.worker !== 'ready'
                ? 'The processing engine is not ready yet.'
                : !settings.task
                  ? 'Choose a task before starting.'
                  : '';
  $: tailBlockReason =
    editBlockReason ||
    editReferenceReason ||
    videoFormatBlockReason ||
    (settings.task === 'edit' && !editInstructionReady
      ? 'Write what to change first.'
      : !modelReady || !fixesReady || !interpolationReady || !stepsReady
        ? 'Choose or download the required models before starting.'
        : 'The current settings are not ready to start.');
  $: startBlockReason =
    headBlockReason ||
    (!queueSelection.length
      ? hasNothingToRun &&
        (settings.batch_mode ? hasReadableTaskMedia : selectedMedia?.probe_status !== 'failed')
        ? nothingToRunReason
        : unreadableTaskMedia.length
          ? preparingNote(unreadableTaskMedia[0])
          : 'Select a compatible item before starting.'
      : unreadyMedia
        ? scopeHint
        : sizeProblemQueue || (hasNothingToRun ? nothingToRunReason : tailBlockReason));
  $: allBlockReason =
    headBlockReason ||
    (!queueableMedia.length
      ? queueHasNothingToRun && hasReadableTaskMedia
        ? nothingToRunReason
        : unreadableTaskMedia.length
          ? preparingNote(unreadableTaskMedia[0])
          : queueHasNothingToRun
            ? nothingToRunReason
            : 'Select a compatible item before starting.'
      : allUnready
        ? preparingNote(allUnready)
        : sizeProblemAll || (queueHasNothingToRun ? nothingToRunReason : tailBlockReason));
  // Show why the all-button is disabled in the status bar whenever nothing runs and the reason
  // is not already shown in the status detail or panel foot (e.g. another photo in the batch
  // exceeds the output format limit while a smaller photo is selected).
  $: allBlockedCandidate =
    scopeChoice &&
    !canStartAll &&
    !canPrepareAll &&
    !booting &&
    !activeDownload &&
    !preparing &&
    !downloadStatus &&
    !downloadFailureLine
      ? allTitle || allBlockReason
      : '';
  $: allBlockedNote =
    allBlockedCandidate &&
    !(idleSummary && idleSummary.includes(allBlockedCandidate)) &&
    allBlockedCandidate !== effectiveStatusDetail &&
    !(hasNothingToRun && allBlockedCandidate === nothingToRunReason)
      ? allBlockedCandidate
      : '';

  let themeForRefresh: (
    settings: Pick<
      UiSettings,
      'appearance' | 'colour_blind_palette' | 'contrast' | 'viewer_background' | 'accent'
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
    const compactQuery =
      typeof window.matchMedia === 'function' ? window.matchMedia('(max-width: 1279px)') : null;
    const syncCompact = (): void => {
      compactLayout = Boolean(compactQuery?.matches);
    };
    syncCompact();
    compactQuery?.addEventListener?.('change', syncCompact);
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
          resumedQueueNote = `Continuing ${jobCountText(resumedCount)} from before LocalSR closed.`;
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
          crashNotice = crashReports.length > 0;
        }
        theme.apply(snapshot.settings);
        accent.apply(snapshot.settings);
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
                'Only one LocalSR can run at a time',
                `You started another copy from ${copy.other_path}. This window belongs to the copy in ${copy.own_path}, which has its own settings and models. Quit it to use the other one.`,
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
              drop: (paths, position) => void addDroppedMedia(paths, position),
            }),
          ),
        ]);
        if (!disposed) await consumeLaunchIntents();
      } catch (error) {
        document.documentElement.classList.remove('theme-loading');
        if (!disposed) showModal('Could not start LocalSR', String(error));
      } finally {
        booting = false;
      }
    })();

    return () => {
      disposed = true;
      stopScrollbarWidth();
      theme.dispose();
      accent.dispose();
      if (stateRefresh) clearTimeout(stateRefresh);
      if (runtimePulseTimer) clearTimeout(runtimePulseTimer);
      if (skippedStepTimer) clearTimeout(skippedStepTimer);
      if (autoStartTimer) clearTimeout(autoStartTimer);
      if (savedCopyTimer) clearTimeout(savedCopyTimer);
      for (const timer of Object.values(patchTimers)) if (timer) clearTimeout(timer);
      if (etaTimer) clearInterval(etaTimer);
      // A pending run-time request must not reach the host once the window is gone.
      startEstimate.dispose();
      editEstimate.dispose();
      compactQuery?.removeEventListener?.('change', syncCompact);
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

  /** Whether two objects hold the same values (by identity) under the same keys. */
  function sameFields(left: object, right: object): boolean {
    const a = left as Record<string, unknown>;
    const b = right as Record<string, unknown>;
    const keys = Object.keys(a);
    return (
      keys.length === Object.keys(b).length &&
      keys.every((key) => Object.prototype.hasOwnProperty.call(b, key) && a[key] === b[key])
    );
  }

  // The host reserves its worker using an active id for a speed probe. It is not a queued job:
  // keep Start available so the host can stop the probe and accept that job.
  function withoutProbeJob(state: AppSnapshot): AppSnapshot {
    const probe = state.runtime.speed_probe;
    return probe?.state === 'running' && state.runtime.active_job_id === probe.scope_key
      ? { ...state, runtime: { ...state.runtime, active_job_id: '' } }
      : state;
  }

  async function refresh(): Promise<void> {
    if (!api.isTauri()) return;
    const order = ++refreshesStarted;
    const writesBefore = settingsWrites;
    try {
      // The parts of `latest` are shared with the next answer (`api.refreshSnapshot`): replace
      // them, never change them in place.
      const latest = withoutProbeJob(await api.refreshSnapshot());
      if (order < refreshShown) return;
      refreshShown = order;
      if (settingsWrites !== writesBefore) latest.settings = snapshot.settings;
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
        crashNotice = false;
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
        'One or more items could not be saved.';
      snapshot = {
        ...snapshot,
        runtime: {
          ...snapshot.runtime,
          status_title: `${failedCount} of ${total} could not be saved`,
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
      livePreviewWarning = String(
        message.data.message ?? 'A sampled enhanced preview could not be displayed.',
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
    const hadActiveDownloads = Boolean(
      snapshot.runtime.downloads?.length || snapshot.runtime.download_model_id,
    );
    snapshot = applyWorkerEnvelope(snapshot, message);
    finalizeBatchStatus(message);
    // A pinned pair keeps its zoom, pan and divider while other runs start and finish.
    const pinned = Boolean(selectedMedia && pairChoices[selectedMedia.id]?.pinned);
    if (message.type === 'job_started') {
      lastCompletedMediaId = '';
      lastFailureMediaId = '';
      rememberedFailureIds = [];
      livePreviewWarning = '';
      if (!pinned) resetView();
      resetProgressivePreview(messageJob);
    } else if (
      !offScreen &&
      (message.type === 'job_completed' || message.type === 'video_job_completed')
    ) {
      lastCompletedMediaId =
        snapshot.jobs.find((job) => job.id === messageJob)?.media_id ??
        (String(message.data.media_id ?? '') || selectedMedia?.id || '');
      livePreviewWarning = '';
      resetProgressivePreview();
      if (!pinned) resetView();
    } else if (!offScreen && (message.type === 'job_cancelled' || message.type === 'job_failed')) {
      lastCompletedMediaId = '';
      livePreviewWarning = '';
      resetProgressivePreview();
      if (message.type === 'job_failed') {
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
    if (
      message.type === 'download-queued' ||
      message.type === 'download-started' ||
      message.type === 'download-completed' ||
      message.type === 'download-cancelled'
    ) {
      const id = String(message.data.model_id ?? '');
      if (message.type === 'download-queued' || message.type === 'download-started') {
        if (!hadActiveDownloads) {
          rememberedFailureIds = [];
        } else if (id) {
          rememberedFailureIds = rememberedFailureIds.filter((item) => item !== id);
        }
        if (id) {
          cancelledDownloads.delete(id);
        }
      } else if (message.type === 'download-completed' && id) {
        downloadRun.completed(id);
        settleDownloadWaiters(id);
      } else if (message.type === 'download-cancelled' && id) {
        cancelledDownloads.delete(id);
        if (startAfterDownload && startAfterIds.includes(id)) {
          startAfterDownload = '';
          startAfterIds = [];
        }
        downloadRun.dropped(id);
        settleDownloadWaiters(id);
      }
      if (id && (message.type === 'download-completed' || message.type === 'download-cancelled')) {
        keptDownloadBytes = withKeptBytes(keptDownloadBytes, id, message.data.downloaded_bytes);
      }
      if (id && id in downloadErrors) {
        const nextErrors = { ...downloadErrors };
        delete nextErrors[id];
        downloadErrors = nextErrors;
      }
      if (id && id in downloadFailures) {
        const nextFailures = { ...downloadFailures };
        delete nextFailures[id];
        downloadFailures = nextFailures;
      }
      if (message.type === 'download-completed') scheduleRefresh();
    } else if (message.type === 'download-failed') {
      const id = String(message.data.model_id ?? '');
      if (id) settleDownloadWaiters(id);
      if (id && !cancelledDownloads.has(id)) {
        downloadRun.dropped(id);
        keptDownloadBytes = withKeptBytes(keptDownloadBytes, id, message.data.downloaded_bytes);
        const errorMessage = String(message.data.error_message ?? 'Download failed.');
        downloadErrors = {
          ...downloadErrors,
          [id]: errorMessage,
        };
        downloadFailures = {
          ...downloadFailures,
          [id]: {
            modelId: id,
            name: modelDisplayName(snapshot, id),
            reason: parseFailureReason(message.data.reason),
            done: Number(message.data.downloaded_bytes ?? 0) || 0,
            total: Number(message.data.total_bytes ?? 0) || modelDownloadSize(snapshot, id),
            message: errorMessage,
          },
        };
        if (!rememberedFailureIds.includes(id)) {
          rememberedFailureIds = [...rememberedFailureIds, id];
        }
      }
    }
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

  /** The finished-tile count of a completed tile; only the main model's tiles can be kept. */
  function withFinishedTiles(state: AppSnapshot, message: WorkerEnvelope): AppSnapshot {
    const completed = message.data.completed_tiles;
    const mainModel = state.runtime.main_model;
    if (typeof completed !== 'number' || (mainModel && mainModel !== 'running')) return state;
    return {
      ...state,
      runtime: {
        ...state.runtime,
        tiles_completed: Math.max(state.runtime.tiles_completed ?? 0, completed),
        tiles_total:
          typeof message.data.total_tiles === 'number'
            ? message.data.total_tiles
            : state.runtime.tiles_total,
      },
    };
  }

  function discardRuntimePulse(): void {
    if (runtimePulseTimer) clearTimeout(runtimePulseTimer);
    runtimePulseTimer = undefined;
    pendingRuntimePulses = [];
  }

  /** Keep a valid bundle chosen: the saved one, or the largest that fits this computer. */
  function ensureEditModel(): void {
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
    const scrubbed = withStoredModels(snapshot.settings, snapshot.catalog, snapshot.edit);
    const patch: Partial<UiSettings> = {};
    let changed = false;
    if (scrubbed !== snapshot.settings) {
      snapshot = { ...snapshot, settings: scrubbed };
      Object.assign(patch, {
        selected_model_id: scrubbed.selected_model_id,
        selected_video_model_id: scrubbed.selected_video_model_id,
        video_audio_model: scrubbed.video_audio_model,
        edit_model_id: scrubbed.edit_model_id,
        fix_stages: scrubbed.fix_stages,
        step_stages: scrubbed.step_stages,
        preset_pins: scrubbed.preset_pins,
      });
      changed = true;
    }
    const current = snapshot.settings;
    const byId = (id: string): CatalogModel | undefined =>
      available(snapshot.catalog.models).find((model) => model.model_id === id);
    const quality: 'quick' | 'best' =
      current.quality === 'quick' || current.quality === 'best' ? current.quality : 'best';

    const cleanFixes = current.fixes.filter((fix) => fix !== 'faces');
    if (cleanFixes.length !== current.fixes.length) {
      patch.fixes = cleanFixes;
      changed = true;
    }

    const videoUpscale1x =
      current.task === 'video' &&
      (current.video_task || 'upscale') !== 'denoise' &&
      current.output_scale === 1 &&
      (current.selected_video_model_id === 'frame_by_frame' ||
        !(current.video_target_resolution ?? 0));
    // Kandinsky ImageSR has a mode of its own at the same size: Upscale at 1× stays Upscale.
    const photoUpscale1x =
      current.task === 'upscale' &&
      current.output_scale === 1 &&
      !photoModelRunsAt1x(photoModel(snapshot, current.selected_model_id));

    if (photoUpscale1x) {
      patch.task = 'denoise';
      patch.output_scale = 1;
      const stages = current.fix_stages.map((selection) => {
        const own = byId(selection.model_id);
        if (own && fitsFix(own, selection.fix)) return selection;
        return {
          ...selection,
          model_id:
            chooseFixModel(snapshot, selection.fix, quality, current.preset_pins)?.model_id ?? '',
        };
      });
      patch.fix_stages = stages;
      patch.fixes = stages.map((selection) => selection.fix);
      const last = stages.at(-1);
      if (last) {
        patch.selected_model_id = last.model_id;
        const lastModel = byId(last.model_id);
        if (lastModel) patch.halo = lastModel.recommended_halo;
      } else {
        const currentModel = byId(current.selected_model_id);
        if (!currentModel || currentModel.native_scale !== 1) {
          const fallback = choosePresetModel(
            snapshot,
            'denoise',
            quality,
            current.content,
            current.preset_pins,
          );
          if (fallback) {
            patch.selected_model_id = fallback.model_id;
            patch.halo = fallback.recommended_halo;
          }
        }
      }
      changed = true;
    } else if (videoUpscale1x) {
      patch.video_task = 'denoise';
      patch.selected_video_model_id = 'frame_by_frame';
      patch.output_scale = 1;
      const stages = current.fix_stages.map((selection) => {
        const own = byId(selection.model_id);
        if (own && fitsFix(own, selection.fix)) return selection;
        return {
          ...selection,
          model_id:
            chooseFixModel(snapshot, selection.fix, quality, current.preset_pins)?.model_id ?? '',
        };
      });
      patch.fix_stages = stages;
      patch.fixes = stages.map((selection) => selection.fix);
      const last = stages.at(-1);
      patch.selected_model_id = last ? last.model_id : '';
      if (last) {
        const lastModel = byId(last.model_id);
        if (lastModel) patch.halo = lastModel.recommended_halo;
      }
      changed = true;
    } else if (
      current.task === 'denoise' &&
      current.fix_stages.length === 0 &&
      current.selected_model_id !== '__custom__' &&
      current.selected_model_id
    ) {
      const picked = byId(current.selected_model_id);
      const fit = picked ? DEFAULT_FIX_ORDER.find((fix) => fitsFix(picked, fix)) : undefined;
      if (fit && picked) {
        patch.fix_stages = [{ fix: fit, model_id: picked.model_id }];
        patch.fixes = [fit];
        patch.halo = picked.recommended_halo;
      } else {
        patch.selected_model_id = '';
      }
      changed = true;
    } else if (current.task === 'video' && current.video_task === 'denoise') {
      const videoStages = current.fix_stages;
      const hasVideoOption =
        Boolean(current.deflicker) ||
        (current.video_interpolation ?? 'off') !== 'off' ||
        Boolean(current.video_clean_audio);
      if (
        videoStages.length === 0 &&
        current.selected_model_id !== '__custom__' &&
        (current.selected_model_id || !hasVideoOption)
      ) {
        const picked = byId(current.selected_model_id);
        const fit = picked ? DEFAULT_FIX_ORDER.find((fix) => fitsFix(picked, fix)) : undefined;
        if (fit && picked) {
          patch.fix_stages = [{ fix: fit, model_id: picked.model_id }];
          patch.fixes = [fit];
          patch.halo = picked.recommended_halo;
        } else {
          const noiseModel = chooseFixModel(snapshot, 'noise', quality, current.preset_pins);
          patch.fix_stages = [{ fix: 'noise', model_id: noiseModel?.model_id ?? '' }];
          patch.fixes = ['noise'];
          patch.selected_model_id = noiseModel?.model_id ?? '';
          if (noiseModel) patch.halo = noiseModel.recommended_halo;
        }
        changed = true;
      }
    }

    if (changed) updateSettings(patch);
  }

  function chooseInitialModel(): void {
    const task = snapshot.settings.task;
    if (task === 'edit') {
      ensureEditModel();
      return;
    }
    if (!task || snapshot.settings.selected_model_id) return;
    if (isRestoreTask(snapshot.settings)) return;
    resolveRecipe({ quality: snapshot.settings.quality || 'quick' }, { keepVideoEngine: true });
  }

  /**
   * The fix row holds the model `Use` wrote for the selected photo (docs/design/autopilot.md,
   * 4.3): a later tick or Quality changes the other rows but not this one.
   */
  function suggestionHolds(selection: FixStageSelection): boolean {
    const applied = snapshot.runtime.autopilot?.applied;
    const photo = snapshot.media.find((media) => media.selected);
    if (!applied || !photo || applied.media_id !== photo.id) return false;
    if (applied.fields.fix === selection.fix && applied.fields.model_id === selection.model_id) {
      return true;
    }
    const fixes = Array.isArray(applied.fields.fixes) ? applied.fields.fixes : [];
    return fixes.some(
      (entry) =>
        entry &&
        typeof entry === 'object' &&
        (entry as Record<string, unknown>).fix === selection.fix &&
        (entry as Record<string, unknown>).model_id === selection.model_id,
    );
  }

  /**
   * Resolve the plan for the active recipe from the catalog. Reads
   * `snapshot.settings` (updated synchronously by `updateSettings`) so callers
   * can chain it after a task or content change within the same tick.
   */
  function resolveRecipe(
    patch: Partial<Pick<UiSettings, 'quality' | 'content' | 'fixes' | 'fix_stages' | 'video_task'>>,
    options: { keepVideoEngine?: boolean; keepScale?: boolean; preserveSize?: boolean } = {},
  ): void {
    const current = { ...snapshot.settings, ...patch };
    const task = current.task;
    if (!task || task === 'edit') return;
    const quality: 'quick' | 'best' =
      current.quality === 'quick' || current.quality === 'best' ? current.quality : 'best';
    // The saved pins with this job's picks over the pressed quality's slots.
    const pins = pinsFor(current, sessionPicks);
    const byId = (id: string): CatalogModel | undefined =>
      available(snapshot.catalog.models).find((model) => model.model_id === id);
    const keepPrimary = current.quality === 'custom';
    const currentVideoTask = effectiveVideoTask(current);
    const isRestoring = isRestoreTask(current);
    const temporal =
      task === 'video' &&
      !isRestoring &&
      current.selected_video_model_id !== 'frame_by_frame' &&
      Boolean(options.keepVideoEngine);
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
      if (suggestionHolds(selection)) return selection;
      chosen.add(selection.fix);
      return {
        ...selection,
        model_id:
          chooseFixModel(snapshot, selection.fix, quality, pins, presetDevice)?.model_id ?? '',
      };
    });
    const patchSettings: Partial<UiSettings> = {
      quality: current.quality || quality,
      content: current.content,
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
      const primary = keepPrimary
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
        patchSettings.selected_model_id = primary.model_id;
        // Quick and Best are frame-by-frame recipes; a saved SeedVR2 or FlashVSR
        // choice survives only the initial resolution and task changes.
        if (!options.keepVideoEngine) patchSettings.selected_video_model_id = 'frame_by_frame';
        const minScale = 2;
        if (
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
    updateSettings(patchSettings);
    termsAccepted = {};
  }

  let manualContentByMediaId = loadManualContent();
  let contentAutoByMediaId = new Map<string, { content: UiSettings['content']; reason: string }>();
  let lastAutoContentKey = '';
  let lastPixelContentKey = '';

  function applyAutoContent(mediaId: string, guessed: UiSettings['content'], reason: string): void {
    if (manualContentByMediaId.has(mediaId)) return;
    if (selectedMedia?.id !== mediaId) return;
    if (workLocked || !settings.task || settings.task === 'edit') return;
    const nextMap = new Map(contentAutoByMediaId);
    nextMap.set(mediaId, { content: guessed, reason });
    contentAutoByMediaId = nextMap;
    if (settings.content !== guessed) {
      sessionPicks = clearedOn(sessionPicks, { type: 'content' });
      resolveRecipe(
        { content: guessed, quality: activeQuality },
        { keepScale: true, keepVideoEngine: true },
      );
    }
  }

  $: contentAutoEntry = selectedMedia ? contentAutoByMediaId.get(selectedMedia.id) : undefined;
  $: contentAuto = Boolean(
    (settings.auto_detect_content ?? true) &&
    selectedMedia &&
    !manualContentByMediaId.has(selectedMedia.id) &&
    contentAutoEntry &&
    contentAutoEntry.content === settings.content,
  );
  $: contentAutoReason = contentAuto ? (contentAutoEntry?.reason ?? '') : '';

  // Automatically guess Content whenever a new media item opens, its metadata
  // arrives, or Autopilot reports a detected domain (never overriding manual picks).
  $: if (
    !booting &&
    (settings.auto_detect_content ?? true) &&
    selectedMedia &&
    !workLocked &&
    settings.task &&
    settings.task !== 'edit' &&
    !manualContentByMediaId.has(selectedMedia.id)
  ) {
    const apContent = contentFromAutopilot(snapshot.runtime.autopilot, selectedMedia.id);
    const key = [
      selectedMedia.id,
      selectedMedia.probe_status,
      selectedMedia.width,
      selectedMedia.height,
      selectedMedia.fps,
      selectedMedia.field_order ?? '',
      apContent ?? '',
    ].join('|');
    if (key !== lastAutoContentKey) {
      lastAutoContentKey = key;
      if (apContent) {
        applyAutoContent(selectedMedia.id, apContent, 'Detected by Suggest');
      } else {
        const meta = guessContentFromMetadata(selectedMedia);
        applyAutoContent(selectedMedia.id, meta.content, meta.reason);
        if (meta.confidence === 'default' && selectedMedia.preview_data_url) {
          const pxKey = `${selectedMedia.id}|${selectedMedia.preview_data_url.slice(0, 96)}`;
          if (pxKey !== lastPixelContentKey) {
            lastPixelContentKey = pxKey;
            const targetId = selectedMedia.id;
            const targetKind = selectedMedia.kind;
            void guessContentFromPreviewUrl(selectedMedia.preview_data_url, targetKind).then(
              (pixelGuess) => {
                if (!pixelGuess || manualContentByMediaId.has(targetId)) return;
                if (selectedMedia?.id !== targetId) return;
                applyAutoContent(targetId, pixelGuess.content, pixelGuess.reason);
              },
            );
          }
        }
      }
    }
  }

  let autoDiagnosedMediaIds = new Set<string>();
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

  let knownCompletedJobIds = new Set<string>();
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

  function setContent(content: UiSettings['content'], preserveSize = false): void {
    if (selectedMedia) {
      const nextManual = new Map(manualContentByMediaId);
      nextManual.set(selectedMedia.id, content);
      manualContentByMediaId = nextManual;
      saveManualContent(nextManual);
    }
    if (settings.content === content) return;
    // The upscaler pick was for the other content's slot.
    sessionPicks = clearedOn(sessionPicks, { type: 'content' });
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
    updateSettings({
      fix_stages,
      fixes: fix_stages.map((selection) => selection.fix),
      ...(restoring && final.fix !== settings.fix_stages.at(-1)?.fix
        ? { selected_model_id: final.model_id, ...(model ? { halo: model.recommended_halo } : {}) }
        : {}),
    });
    // Keep the keyboard on the fix that moved: the same way if it can go on, else back.
    await tick();
    const ways = offset < 0 ? ['earlier', 'later'] : ['later', 'earlier'];
    for (const way of ways) {
      const button = document.querySelector<HTMLButtonElement>(
        `button[aria-label="Move the ${FIX_NAMES[fix]} fix ${way}"]`,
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
      updateSettings({
        fix_stages,
        ...(restoring && fix_stages.at(-1)?.fix === fix
          ? { selected_model_id: model.model_id, output_scale: 1, halo: model.recommended_halo }
          : {}),
      });
      return;
    }
    const preset = chooseFixModel(snapshot, fix, quality, settings.preset_pins, presetDevice);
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

  /**
   * The models of a recipe that differ from what its quality chooses here, with the saved
   * pins, become picks: they hold through later ticks, are counted and Reset removes them.
   */
  function picksOfRecipe(applied: UiSettings): SessionPicks {
    const quality = applied.quality;
    if ((quality !== 'quick' && quality !== 'best') || !applied.task || applied.task === 'edit') {
      return NO_PICKS;
    }
    let picks = NO_PICKS;
    for (const stage of applied.fix_stages) {
      const preset = chooseFixModel(
        snapshot,
        stage.fix,
        quality,
        applied.preset_pins,
        presetDevice,
      );
      if (stage.model_id && preset?.model_id !== stage.model_id) {
        picks = withPick(picks, stage.fix, stage.model_id);
      }
    }
    if (!isRestoreTask(applied) && applied.selected_model_id) {
      const preset = choosePresetModel(
        snapshot,
        applied.task,
        quality,
        applied.content,
        applied.preset_pins,
        applied.video_task === 'denoise' ? 'denoise' : 'upscale',
        presetDevice,
      );
      if (preset && preset.model_id !== applied.selected_model_id) {
        picks = withPick(picks, 'upscaler', applied.selected_model_id);
      }
    }
    return picks;
  }

  function pinPreset(model: CatalogModel, quality: 'quick' | 'best'): void {
    if (!settings.task) return;
    const preset_pins = {
      ...settings.preset_pins,
      [presetSlot(settings.task, settings.content, quality)]: model.model_id,
    };
    updateSettings({ preset_pins });
    resolveRecipe({ quality });
    libraryOpen = false;
  }

  function openLibrary(
    slot: 'primary' | 'fix' | 'face' | 'browse' | 'edit' | 'try',
    fix = settings.fix_stages.at(-1)?.fix,
    select?: string,
  ): void {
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
  }

  let trialBase: StartBatchInput | undefined;
  let trialMedia: { id: string; name: string } | undefined;

  function closeLibrary(): void {
    const returnToTry = libraryContext.slot === 'try';
    libraryOpen = false;
    // Focus goes back to where the sheet was opened, as for Change….
    if (returnToTry)
      void tick().then(() =>
        document.querySelector<HTMLButtonElement>('.try-others button')?.focus(),
      );
  }

  /** One ordinary job per model for the image, admitted together by the host. */
  async function runTrials(modelIds: string[]): Promise<void> {
    if (!trialBase || !trialMedia) return;
    const media = trialMedia;
    clearSavedCopyNote();
    startingJob = true;
    try {
      measurementAnnouncement.set('');
      await api.startModelTrials(media.id, modelIds, trialBase);
      keepBenchmarkModelsUsed(modelIds);
      unpinResults([media.id]);
      closeLibrary();
      await refresh();
    } catch (error) {
      showModal('Could not run these models', String(error));
    } finally {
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
    updateSettings({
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
    updateSettings({
      fix_stages: settings.fix_stages.map((selection) =>
        selection.fix === fix ? { ...selection, model_id: '' } : selection,
      ),
      preset_pins: Object.fromEntries(
        Object.entries(settings.preset_pins).filter(([key]) => key !== slot),
      ),
    });
    // In Restore the model is the fix itself, so the default replaces a hand-picked one too.
    resolveRecipe({
      quality: restoring ? fixQuality(activeQuality) : activeQuality,
    });
    libraryOpen = false;
  }

  async function removeModel(model: CatalogModel | CatalogVideoModel | EditModel): Promise<void> {
    try {
      await api.removeModel(model.model_id);
      if (benchmarkAddedIds.includes(model.model_id))
        setBenchmarkAdded(benchmarkAddedIds.filter((id) => id !== model.model_id));
      await refresh();
    } catch (error) {
      showModal('Could not remove the model', String(error));
    }
  }

  const FAILURE_REASONS = new Set<DownloadFailure['reason']>([
    'offline',
    'server',
    'damaged',
    'disk_full',
    'folder',
    'other',
  ]);

  function parseFailureReason(raw: unknown): DownloadFailure['reason'] {
    return typeof raw === 'string' && FAILURE_REASONS.has(raw as DownloadFailure['reason'])
      ? (raw as DownloadFailure['reason'])
      : 'other';
  }

  function errorMessageText(error: unknown): string {
    return error instanceof Error ? error.message : String(error);
  }

  function recordDownloadFailure(modelId: string, error: unknown): void {
    const message = errorMessageText(error);
    if (!(modelId in downloadFailures)) {
      downloadFailures = {
        ...downloadFailures,
        [modelId]: {
          modelId,
          name: modelDisplayName(snapshot, modelId),
          reason: 'other',
          done: 0,
          total: modelDownloadSize(snapshot, modelId),
          message,
        },
      };
    }
    if (!rememberedFailureIds.includes(modelId)) {
      rememberedFailureIds = [...rememberedFailureIds, modelId];
    }
  }

  async function downloadModels(
    models: (CatalogModel | CatalogVideoModel | EditModel | undefined)[],
    thenText = startVerb,
  ): Promise<boolean> {
    const uniqueTargets = new Map<string, CatalogModel | CatalogVideoModel | EditModel>();
    for (const model of models) {
      if (model && !model.installed && model.automated_download_allowed) {
        uniqueTargets.set(model.model_id, model);
      }
    }
    const targets = [...uniqueTargets.values()];
    if (!targets.length) return true;
    preparing = true;
    preparingCancelled = false;
    preparingThen = thenText;
    preparingTotalBytes = targets.reduce((sum, model) => {
      const size = 'size_bytes' in model ? model.size_bytes : model.total_size_bytes;
      return sum + (size || 0);
    }, 0);
    preparingIds = targets.map((model) => model.model_id);
    preparingPendingIds = [...preparingIds];
    rememberedFailureIds = [];
    let results: PromiseSettledResult<void>[] = [];
    try {
      results = await Promise.allSettled(
        targets.map(async (model) => {
          const existing = inflightDownloads.get(model.model_id);
          if (existing) {
            try {
              await existing;
              return;
            } finally {
              preparingPendingIds = preparingPendingIds.filter((id) => id !== model.model_id);
            }
          }
          if (downloadMap.has(model.model_id)) {
            try {
              await waitForExternalDownload(model.model_id);
              if (downloadErrors[model.model_id]) {
                throw new Error(downloadErrors[model.model_id]);
              }
              return;
            } finally {
              preparingPendingIds = preparingPendingIds.filter((id) => id !== model.model_id);
            }
          }
          dismissDownloadError(model.model_id);
          cancelledDownloads.delete(model.model_id);
          let requestPromise: Promise<void> | undefined;
          try {
            const accepted = Boolean(termsAccepted[model.model_id]);
            downloadAcceptedTerms[model.model_id] = accepted;
            requestPromise = (async () => {
              await api.downloadModel(model.model_id, accepted);
              await refresh();
              await tick();
            })();
            inflightDownloads.set(model.model_id, requestPromise);
            await requestPromise;
          } catch (error) {
            const message = errorMessageText(error);
            const modelCancelled = cancelledDownloads.delete(model.model_id);
            const wasCancelled =
              preparingCancelled || modelCancelled || message.includes('download cancelled');
            if (!wasCancelled) {
              downloadErrors = { ...downloadErrors, [model.model_id]: message };
              recordDownloadFailure(model.model_id, error);
            }
            throw error;
          } finally {
            if (requestPromise && inflightDownloads.get(model.model_id) === requestPromise) {
              inflightDownloads.delete(model.model_id);
            }
            preparingPendingIds = preparingPendingIds.filter((id) => id !== model.model_id);
          }
        }),
      );
    } finally {
      preparing = false;
      preparingThen = '';
      preparingTotalBytes = 0;
      preparingIds = [];
      preparingPendingIds = [];
    }
    const ok = !preparingCancelled && results.every((result) => result.status === 'fulfilled');
    await refresh();
    return ok;
  }

  /** Stop the downloads Start began; nothing starts afterwards. */
  async function cancelPreparation(): Promise<void> {
    preparingCancelled = true;
    const remaining = new Set(
      preparingIds.length ? preparingIds : activeDownloads.map((item) => item.model_id),
    );
    for (const id of remaining) {
      inflightDownloads.delete(id);
      cancelledDownloads.add(id);
    }
    // The host registers a download a moment after Start asks for it.
    for (let attempt = 0; attempt < 30 && preparing && remaining.size > 0; attempt += 1) {
      await Promise.all(
        [...remaining].map(async (modelId) => {
          if (!preparingPendingIds.includes(modelId) && !downloadMap.has(modelId)) {
            remaining.delete(modelId);
            return;
          }
          try {
            await api.cancelDownload(modelId);
            remaining.delete(modelId);
          } catch {
            // Not registered yet; try again shortly.
          }
        }),
      );
      if (remaining.size === 0 || !preparing) return;
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
  }

  async function prepareAndStart(thenText?: string): Promise<void> {
    if (!flushTargetSizeDraft()) return;
    await tick();
    const settled = await planClient.settled();
    if (settled.status === 'error') return;
    await tick();
    if (!canPrepare) return;
    const chosen = await pickStartFolder();
    if (chosen === null) return;
    const targets = downloads.stages.flatMap((stage) => stageTargets(stage));
    const label = thenText ?? (scopeChoice && settings.batch_mode ? allPhrase : startVerb);
    // What the click was for. The panel stays open during the download (another model may be
    // chosen), so the start afterwards runs only if the task, the scope and the pictures are
    // still these; otherwise the status line asks for Start.
    const pressedFor = startIntent();
    if (!(await downloadModels(targets, label))) return;
    // The plan the downloads changed (an installed add-on or step model is a stage of it)
    // must be the one `canStart` reads, or the job that was waiting for the last file never
    // starts.
    await tick();
    await planClient.settled();
    await tick();
    if (startIntent() !== pressedFor) {
      downloadedNote = 'Downloaded. Press Start.';
      return;
    }
    if (canStart) await start(undefined, [], undefined, undefined, false, chosen);
  }

  /** The task, scope and pictures a start would take now, as one comparable key. */
  function startIntent(): string {
    return JSON.stringify([
      settings.task,
      settings.batch_mode,
      queueSelection.map((media) => media.id).sort(),
    ]);
  }

  /** `Edit the other 3`: the photos of the last Edit batch that have no result yet. */
  async function startEditRest(): Promise<void> {
    const settled = await planClient.settled();
    if (settled.status === 'error') return;
    await tick();
    const ids = editBatchLeft.map((media) => media.id);
    if (!canStartRest || !ids.length) return;
    const chosen = await pickStartFolder();
    if (chosen !== null) await startEdit(ids, true, [], undefined, false, chosen);
  }

  /** The status bar's two start buttons. The scope used is kept in the settings, so File > Start
   *  and automatic starts repeat it. */
  async function startScope(batch: boolean): Promise<void> {
    if (!flushTargetSizeDraft()) return;
    await tick();
    const settled = await planClient.settled();
    if (settled.status === 'error') return;
    if (settings.batch_mode !== batch) updateSettings({ batch_mode: batch });
    await tick();
    if (settings.batch_mode !== batch) return;
    const settledAfter = await planClient.settled();
    if (settledAfter.status === 'error') return;
    await tick();
    if (canPrepare) await prepareAndStart(batch ? allPhrase : startVerb);
    else await start();
  }

  /** Re-queue only the failed job on CPU, leaving the saved device preference unchanged. */
  async function retryOnCpu(): Promise<void> {
    const jobId = failedJobIdForRetry;
    if (!jobId) return;
    await attempt('Could not retry on CPU', async () => {
      await api.retryJobOnCpu(jobId);
      lastFailureRaw = '';
      lastFailureJobId = '';
      lastFailureMediaId = '';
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

  function updateSettings(patch: Partial<UiSettings>): void {
    if (settingsLocked) return;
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
    if (api.isTauri()) {
      const saved = api
        .saveSettings(snapshot.settings)
        // The host computes the suggestion from the saved settings: ask again for it.
        .then(() => {
          if (snapshot.settings.suggestions) scheduleRefresh();
        })
        .catch((error) => showModal('Could not save settings', String(error)));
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
      if (patch[key] === snapshot.settings[key]) {
        const { [key]: _dropped, ...kept } = next;
        next = kept;
      } else {
        next = { ...next, [key]: patch[key] };
      }
    }
    if ('low_priority' in patch) {
      void api
        .setRunLowPriority(Boolean(patch.low_priority))
        .catch((error) => showModal('Could not change the priority', String(error)));
    }
    sessionChoice = next;
    if (Object.keys(rest).length) updateSettings(rest);
  }

  function useDefaultsForSession(): void {
    if ('low_priority' in sessionChoice) {
      void api
        .setRunLowPriority(Boolean(snapshot.settings.low_priority))
        .catch((error) => showModal('Could not change the priority', String(error)));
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
      | NonNullable<UiSettings['accent']>
      | NonNullable<UiSettings['stopped_job_result']>,
  ): Promise<void> {
    if (!api.isTauri()) {
      snapshot = { ...snapshot, settings: { ...snapshot.settings, [name]: value } };
      if (
        name === 'appearance' ||
        name === 'colour_blind_palette' ||
        name === 'contrast' ||
        name === 'viewer_background' ||
        name === 'accent'
      ) {
        themeForRefresh(snapshot.settings);
      }
      return;
    }
    try {
      await api.setPreference(name, value);
      if (name === 'low_priority') {
        const { low_priority: _ended, ...kept } = sessionChoice;
        sessionChoice = kept;
      }
      snapshot = { ...snapshot, settings: { ...snapshot.settings, [name]: value } };
      settingsWrites += 1;
      if (
        name === 'appearance' ||
        name === 'colour_blind_palette' ||
        name === 'contrast' ||
        name === 'viewer_background' ||
        name === 'accent'
      ) {
        themeForRefresh(snapshot.settings);
      }
    } catch (error) {
      showModal('Could not save settings', String(error));
    } finally {
      scheduleRefresh();
      if (name === 'crash_reports') void refreshCrashReports();
    }
  }

  function setSize(scale: 1 | 2 | 3 | 4): void {
    // A factor replaces a size asked for by its pixels; the scale itself stays as it was.
    if (settings.target_size) updateSettings({ target_size: null });
    if (chosenPhotoModel && photoModelRunsAt1x(chosenPhotoModel)) {
      // Kandinsky ImageSR enhances at the same size itself: Same is another scale, not Restore.
      if (settings.output_scale !== scale) updateSettings({ output_scale: scale });
      return;
    }
    if (scale === 1) {
      if (restoring) return;
      const remembered = activeQuality === 'custom' ? settings.selected_model_id : '';
      setTask(settings.task === 'video' ? 'video' : 'denoise', 'denoise');
      upscalerBeforeSameSize = remembered;
      return;
    }
    if (restoring) {
      setTask(settings.task === 'video' ? 'video' : 'upscale', 'upscale', {
        scale,
        modelId: upscalerBeforeSameSize,
      });
      return;
    }
    if (settings.output_scale !== scale) updateSettings({ output_scale: scale });
  }

  function radioGroupKeydown(event: KeyboardEvent): void {
    const step =
      event.key === 'ArrowRight' || event.key === 'ArrowDown'
        ? 1
        : event.key === 'ArrowLeft' || event.key === 'ArrowUp'
          ? -1
          : 0;
    if (!step && event.key !== 'Home' && event.key !== 'End') return;
    const button = event.currentTarget as HTMLButtonElement;
    const group = button.closest('[role="radiogroup"]');
    if (!group) return;
    const buttons = Array.from(
      group.querySelectorAll<HTMLButtonElement>('button[role="radio"]:not(:disabled)'),
    );
    if (!buttons.length) return;
    event.preventDefault();
    const current = buttons.indexOf(button);
    const nextIndex =
      event.key === 'Home'
        ? 0
        : event.key === 'End'
          ? buttons.length - 1
          : ((current < 0 ? 0 : current) + step + buttons.length) % buttons.length;
    buttons[nextIndex].focus();
    buttons[nextIndex].click();
  }

  function setTask(
    task: TaskKind,
    nextVideoTask?: 'upscale' | 'denoise',
    enlarge?: { scale: number; modelId: string },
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
    const prevQuality = activeQuality;
    const targetVideoTask = task === 'video' ? (nextVideoTask ?? videoTask) : undefined;
    const targetRestoring =
      task === 'denoise' || (task === 'video' && targetVideoTask === 'denoise');
    // Colour picked for photos is not carried to a video: on a colour video it would
    // replace the real colours, so a video gets Colour only when it is chosen there.
    const enteringVideo = task === 'video' && settings.task !== 'video';
    const videoFixes = enteringVideo
      ? settings.fix_stages.filter((selection) => selection.fix !== 'colour')
      : settings.fix_stages;
    const models = modelsForTask(snapshot, task, targetVideoTask);
    const enlargeCustom =
      !targetRestoring && enlarge?.modelId === '__custom__' && Boolean(settings.custom_model_path);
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
          ? models.find((model) => model.model_id === settings.selected_model_id)
          : undefined;
    // A photo bundle chosen by hand (Kandinsky ImageSR) comes back with Upscale: its size is kept.
    const keptBundle =
      task === 'upscale' && !enlarge && prevQuality === 'custom'
        ? photoModel(snapshot, settings.selected_model_id)
        : undefined;
    const keptId = enlargeCustom ? '__custom__' : (kept?.model_id ?? keptBundle?.model_id ?? '');
    const targetScale = enlarge
      ? enlarge.scale
      : settings.output_scale >= 2
        ? settings.output_scale
        : 4;
    updateSettings({
      task,
      ...(task === 'video' ? { video_task: targetVideoTask } : {}),
      ...(videoFixes !== settings.fix_stages
        ? { fix_stages: videoFixes, fixes: videoFixes.map((selection) => selection.fix) }
        : {}),
      ...(targetRestoring ? { selected_video_model_id: 'frame_by_frame' } : {}),
      ...(enlargeCustom || enlargeCatalog ? { quality: 'custom' } : {}),
      ...(enlargeCatalog ? { halo: enlargeCatalog.recommended_halo } : {}),
      selected_model_id: keptId,
      output_scale: targetRestoring
        ? 1
        : keptBundle
          ? Math.min(4, Math.max(1, settings.output_scale))
          : Math.min(kept?.native_scale ?? 4, Math.max(2, targetScale)),
    });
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
        { keepVideoEngine: !targetRestoring, keepScale: true },
      );
    }
  }

  function ensureTaskMatchesSelection(): void {
    if (!selectedMedia) return;
    if (selectedMedia.kind === 'video' && settings.task !== 'video') {
      if (settings.task) lastImageTask = settings.task;
      setTask('video');
    } else if (selectedMedia.kind === 'image' && (settings.task === 'video' || !settings.task)) {
      setTask(lastImageTask);
    }
  }

  let scanMediaId: string | undefined;
  $: if (!booting && selectedMedia?.id) {
    if (scanMediaId && scanMediaId !== selectedMedia.id && scanChoice(settings) !== 'auto') {
      if (!settingsLocked) {
        updateSettings({
          step_stages: withStepStage(settings.step_stages, SCAN_STEP, null),
        });
        scanMediaId = selectedMedia.id;
      }
    } else if (!settingsLocked || !scanMediaId) {
      scanMediaId = selectedMedia.id;
    }
  }

  /** The item clicked, and the last refresh started before the host took the click (all of
   *  them while it has not answered): their answers may still show the old selection. */
  let selecting: { id: string; before: number } | undefined;

  /** `media` with `id` (none when undefined) as the selected item; the same array if it is. */
  function withSelected(media: MediaItem[], id: string | undefined): MediaItem[] {
    let changed = false;
    const next = media.map((item) => {
      if (item.selected === (item.id === id)) return item;
      changed = true;
      return { ...item, selected: item.id === id };
    });
    return changed ? next : media;
  }

  function showSelected(id: string | undefined): void {
    const media = withSelected(snapshot.media, id);
    if (media !== snapshot.media) snapshot = { ...snapshot, media };
  }

  async function selectQueueMedia(id: string, restoreLive = true): Promise<void> {
    if (restoreLive && id === activeJobMediaId && pairChoices[id]?.pinned)
      pairChoices = without(pairChoices, id);
    if (settings.task && settings.task !== 'video') lastImageTask = settings.task;
    // The row and its preview answer the click in the next frame; the host's state follows.
    const before = snapshot.media.find((media) => media.selected)?.id;
    if (snapshot.media.some((media) => media.id === id)) {
      selecting = { id, before: Infinity };
      showSelected(id);
    }
    try {
      await api.selectMedia(id);
    } catch (error) {
      if (selecting?.id === id) selecting = undefined;
      if (snapshot.media.find((media) => media.selected)?.id === id) showSelected(before);
      showModal('Could not select the item', String(error));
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
    if (restoreLive) mainTab = 'preview';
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
    pairError = '';
    if (!key || !api.isTauri()) return;
    const [mediaId, showing, against] = key.split('|');
    try {
      await api.requestImageComparison(mediaId, { showing, against });
      if (key === pairKey) await refresh();
    } catch (error) {
      if (key === pairKey) pairError = String(error);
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
    try {
      await api.chooseEditReferences();
    } catch (error) {
      showModal('Could not add reference images', errorMessageText(error));
      return;
    }
    await refresh();
  }

  async function removeEditReferences(ids: string[]): Promise<void> {
    try {
      await api.removeEditReferences(ids);
    } catch (error) {
      showModal('Could not remove reference images', errorMessageText(error));
      return;
    }
    await refresh();
  }

  async function addDroppedMedia(paths: string[], position?: api.FileDropPosition): Promise<void> {
    if (canDropEditReference && pointOverComposer(position)) {
      try {
        await api.addEditReferences(paths);
      } catch (error) {
        showModal('Could not add reference images', errorMessageText(error));
        return;
      }
      await refresh();
      return;
    }
    try {
      await api.addMedia(paths, false);
    } catch (error) {
      showModal('Could not add dropped files', errorMessageText(error));
      return;
    }
    mainTab = 'preview';
    page = 'preview';
    await refresh();
    ensureTaskMatchesSelection();
  }

  async function addFiles(replace = false): Promise<void> {
    if (!api.isTauri()) {
      showModal('Desktop runtime required', 'Run “npm run tauri dev” to choose local media.');
      return;
    }
    try {
      const paths = await api.chooseMediaFiles();
      if (!paths.length) return;
      await api.addMedia(paths, replace);
    } catch (error) {
      showModal('Could not add files', errorMessageText(error));
      return;
    }
    mainTab = 'preview';
    page = 'preview';
    await refresh();
    ensureTaskMatchesSelection();
  }

  let folderScanNote = '';
  async function addFolder(): Promise<void> {
    try {
      await settleSettingsForDestination();
      const folder = await api.chooseMediaFolder();
      if (!folder) return;
      folderScanNote = folder.resultsLeftOut
        ? `${folder.resultsLeftOut} LocalSR results in this folder were left out.`
        : '';
      if (!folder.paths.length) return;
      await api.addMedia(folder.paths, false);
      await api.saveSettings({
        ...snapshot.settings,
        batch_mode: true,
        ...(!runBusy &&
        (settings.output_location ?? 'folder') === 'folder' &&
        folder.outputDirectory
          ? { output_directory: folder.outputDirectory }
          : {}),
      });
    } catch (error) {
      showModal('Could not add the folder', errorMessageText(error));
      return;
    }
    mainTab = 'preview';
    page = 'preview';
    await refresh();
    ensureTaskMatchesSelection();
  }

  /** Opens a numbered PNG or TIFF sequence as one video: the host asks for the folder or frame. */
  async function openImageSequence(firstFrame: boolean): Promise<void> {
    if (!snapshot.engine?.features.includes(SEQUENCE_INPUT_FEATURE)) {
      showModal(
        'Could not open the image sequence',
        'This engine cannot open image sequences. Update LocalSR.',
      );
      return;
    }
    try {
      await api.importImageSequence(firstFrame);
    } catch (error) {
      showModal('Could not open the image sequence', String(error));
      return;
    }
    mainTab = 'preview';
    page = 'preview';
    await refresh();
    ensureTaskMatchesSelection();
  }

  /** Sets the rate an image sequence is read at; the host probes it again. */
  async function setSequenceRate(mediaId: string, fps: number | null): Promise<void> {
    try {
      await api.setImageSequenceFps(mediaId, fps);
    } catch (error) {
      showModal('Could not set the rate', String(error));
    }
    await refresh();
  }

  async function chooseOutput(): Promise<void> {
    try {
      const path = await api.chooseOutputDirectory(settings.output_directory);
      if (path) updateSettings({ output_directory: path });
    } catch (error) {
      showModal('Could not choose the folder', String(error));
    }
  }

  async function chooseModelFolder(): Promise<void> {
    if (movingModels || workLocked || Boolean(activeDownload)) return;
    try {
      const path = await api.chooseModelDirectory(settings.model_directory ?? '');
      if (!path) return;
      movingModels = true;
      modelMoveProgress = null;
      await api.setModelDirectory(path);
      await refresh();
    } catch (error) {
      showModal('Could not move the model folder', String(error));
    } finally {
      movingModels = false;
      modelMoveProgress = null;
      await maybeAutoStart();
    }
  }

  async function resetModelFolder(): Promise<void> {
    if (movingModels || workLocked || Boolean(activeDownload)) return;
    try {
      movingModels = true;
      modelMoveProgress = null;
      await api.resetModelDirectory();
      await refresh();
    } catch (error) {
      showModal('Could not reset the model folder', String(error));
    } finally {
      movingModels = false;
      modelMoveProgress = null;
      await maybeAutoStart();
    }
  }

  let updateNoticeVisible = false;
  let engineDialogOpen = false;
  let engineActionBusy = false;
  let engineRefreshingCatalog = false;
  let engineError = '';
  let engineErrorBackend = '';
  let engineErrorAction: 'download' | 'use' | 'remove' | 'verify' | '' = '';
  let engineVerifiedBackend = '';
  $: engineOffer = recommendedEngineOffer(snapshot.engines, settings);

  function handleEngineStatus(status: EngineDownloadStatus): void {
    if (!snapshot.engines) return;
    snapshot = {
      ...snapshot,
      engines: {
        ...snapshot.engines,
        download: status,
      },
    };
    if (status.stage === 'error') {
      engineError = status.error ? plainEngineError(status.error) : 'Engine installation failed.';
      engineErrorBackend = status.backend;
      engineErrorAction = 'download';
    } else if (status.stage === 'cancelled' || status.stage === 'downloading') {
      engineError = '';
      engineErrorBackend = '';
      engineErrorAction = '';
    } else if (status.stage === 'installed') {
      engineError = '';
      engineErrorBackend = '';
      engineErrorAction = '';
      void refresh();
    }
  }

  async function refreshEngineCatalogList(): Promise<void> {
    if (engineRefreshingCatalog) return;
    engineRefreshingCatalog = true;
    engineError = '';
    engineErrorBackend = '';
    engineErrorAction = '';
    try {
      const catalog = await api.refreshEngineCatalog();
      if (snapshot.engines) {
        snapshot = {
          ...snapshot,
          engines: {
            ...snapshot.engines,
            catalog,
            catalog_error: null,
          },
        };
      }
      await refresh();
    } catch (error) {
      engineError = plainEngineError(error);
    } finally {
      engineRefreshingCatalog = false;
    }
  }

  async function openEngineManager(): Promise<void> {
    engineError = '';
    engineErrorBackend = '';
    engineErrorAction = '';
    engineVerifiedBackend = '';
    engineDialogOpen = true;
    if (
      snapshot.engines?.supported &&
      snapshot.engines.configured &&
      !snapshot.engines.catalog.length
    ) {
      await refreshEngineCatalogList();
    }
  }

  async function downloadEngine(backend: string): Promise<void> {
    engineError = '';
    engineErrorBackend = '';
    engineErrorAction = '';
    try {
      await api.installEngine(backend);
      await refresh();
    } catch (error) {
      if (snapshot.engines?.download.stage !== 'cancelled' && !/cancelled/i.test(String(error))) {
        engineError = plainEngineError(error);
        engineErrorBackend = backend;
        engineErrorAction = 'download';
      }
      await refresh().catch(() => undefined);
    }
  }

  async function cancelEngineDownload(): Promise<void> {
    try {
      await api.cancelEngineInstall();
    } catch (error) {
      engineError = plainEngineError(error);
    }
  }

  async function activateEngine(backend: string): Promise<void> {
    if (engineActionBusy) return;
    engineActionBusy = true;
    engineError = '';
    engineErrorBackend = '';
    engineErrorAction = '';
    engineVerifiedBackend = '';
    try {
      await api.useEngine(backend);
      await refresh();
    } catch (error) {
      engineError = plainEngineError(error);
      engineErrorBackend = backend;
      engineErrorAction = 'use';
    } finally {
      engineActionBusy = false;
    }
  }

  async function verifyInstalledEngine(id: string): Promise<void> {
    if (engineActionBusy) return;
    const targetBackend = snapshot.engines?.installed.find((item) => item.id === id)?.backend ?? '';
    engineActionBusy = true;
    engineError = '';
    engineErrorBackend = '';
    engineErrorAction = '';
    engineVerifiedBackend = '';
    try {
      await api.verifyEngine(id);
      engineVerifiedBackend = targetBackend;
      await refresh();
    } catch (error) {
      engineError = plainEngineError(error);
      engineErrorBackend = targetBackend;
      engineErrorAction = 'verify';
      await refresh().catch(() => undefined);
    } finally {
      engineActionBusy = false;
    }
  }

  async function deleteEngine(id: string): Promise<void> {
    if (engineActionBusy) return;
    const targetBackend = snapshot.engines?.installed.find((item) => item.id === id)?.backend ?? '';
    engineActionBusy = true;
    engineError = '';
    engineErrorBackend = '';
    engineErrorAction = '';
    engineVerifiedBackend = '';
    try {
      await api.removeEngine(id);
      await refresh();
    } catch (error) {
      engineError = plainEngineError(error);
      engineErrorBackend = targetBackend;
      engineErrorAction = 'remove';
    } finally {
      engineActionBusy = false;
    }
  }

  async function importEngineFromFile(): Promise<void> {
    if (engineActionBusy) return;
    engineError = '';
    engineErrorBackend = '';
    engineErrorAction = '';
    let path: string | null = null;
    try {
      path = await api.chooseEngineManifest();
    } catch (error) {
      engineError = plainEngineError(error);
      return;
    }
    if (!path) return;
    engineActionBusy = true;
    try {
      await api.importEngine(path);
      await refresh();
    } catch (error) {
      engineError = plainEngineError(error);
    } finally {
      engineActionBusy = false;
    }
  }

  let linuxMenuBusy = false;

  async function acceptLinuxMenu(): Promise<void> {
    if (linuxMenuBusy) return;
    linuxMenuBusy = true;
    try {
      await api.installLinuxMenu();
      snapshot = {
        ...snapshot,
        linux_menu_offer: false,
        linux_menu_installed: true,
        settings: { ...snapshot.settings, linux_menu_prompt_dismissed: true },
      };
    } catch (error) {
      showModal('Could not add to applications menu', String(error));
    } finally {
      linuxMenuBusy = false;
    }
  }

  async function removeLinuxMenu(): Promise<void> {
    if (linuxMenuBusy) return;
    linuxMenuBusy = true;
    try {
      await api.uninstallLinuxMenu();
      snapshot = {
        ...snapshot,
        linux_menu_installed: false,
        settings: { ...snapshot.settings, linux_menu_prompt_dismissed: true },
      };
    } catch (error) {
      showModal('Could not remove from applications menu', String(error));
    } finally {
      linuxMenuBusy = false;
    }
  }

  async function dismissLinuxMenu(): Promise<void> {
    snapshot = {
      ...snapshot,
      linux_menu_offer: false,
      settings: { ...snapshot.settings, linux_menu_prompt_dismissed: true },
    };
    if (api.isTauri()) {
      await api
        .dismissLinuxMenuPrompt()
        .catch((error) => showModal('Could not save settings', String(error)));
    }
  }

  async function dismissGpuDownloadNotice(): Promise<void> {
    snapshot = {
      ...snapshot,
      settings: { ...snapshot.settings, gpu_download_notice_dismissed: true },
      gpu_download_notice: null,
      // Not now also turns down the engine a moved portable folder is offered.
      engines: snapshot.engines && { ...snapshot.engines, offer_after_move: null },
    };
    if (api.isTauri()) {
      await api
        .dismissGpuDownloadNotice()
        .catch((error) => showModal('Could not save settings', String(error)));
    }
  }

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
        showModal('Could not save checkpoint confirmation', String(error));
      }
    }
  }

  function selectCustomModel(path: string): void {
    const models = customModels(settings);
    if (!models.some((model) => model.path === path)) {
      models.push({ path, name: defaultCustomModelName(path) });
    }
    updateSettings({
      selected_model_id: '__custom__',
      ...(settings.task === 'video' && settings.selected_video_model_id !== 'frame_by_frame'
        ? { selected_video_model_id: 'frame_by_frame' }
        : {}),
      custom_model_path: path,
      custom_models: models,
      allow_unsafe_pickle_model: false,
      quality: 'custom',
      ...(restoring ? { fix_stages: [], fixes: [] } : {}),
    });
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
    const path = await api.chooseCustomModel().catch((error) => {
      showModal('Could not choose the model', errorMessageText(error));
      return null;
    });
    if (path) selectCustomModel(path);
  }

  function availablePhotoBundlesForDevice(): CatalogVideoModel[] {
    return listedPhotoModels(snapshot.catalog, 'upscale', snapshot.engine?.features ?? []).filter(
      (bundle) =>
        !photoModelUnavailable(bundle, snapshot.engine, snapshot.capabilities, settings.device_id),
    );
  }

  function availableVideoBundlesForDevice(): CatalogVideoModel[] {
    return videoModelsForJob(snapshot.catalog, 'video', 'upscale').filter(
      (bundle) => !videoAvailable[bundle.model_id],
    );
  }

  function useVideoModelForJob(model: CatalogVideoModel | undefined): void {
    if (!model) return;
    const presetKind: 'quick' | 'best' =
      activeQuality === 'quick' || activeQuality === 'best' ? activeQuality : 'best';
    const presetBundle = chooseVideoBundleForPreset(
      availableVideoBundlesForDevice(),
      presetKind,
      presetDevice,
    );
    updateSettings({
      selected_video_model_id: model.model_id,
      quality: presetBundle?.model_id === model.model_id ? presetKind : 'custom',
      output_scale: Math.min(4, Math.max(2, settings.output_scale)),
    });
    termsAccepted = {};
    libraryOpen = false;
  }

  /** Kandinsky ImageSR for this job: an upscale model of a photo, Same size included. */
  function usePhotoModelForJob(model: CatalogVideoModel | undefined): void {
    if (!model) return;
    const presetKind: 'quick' | 'best' =
      activeQuality === 'quick' || activeQuality === 'best' ? activeQuality : 'best';
    const presetBundle = choosePhotoBundleForPreset(
      availablePhotoBundlesForDevice(),
      presetKind,
      presetDevice,
    );
    updateSettings({
      selected_model_id: model.model_id,
      task: 'upscale',
      quality: presetBundle?.model_id === model.model_id ? presetKind : 'custom',
      allow_unsafe_pickle_model: false,
      output_scale: restoring ? 1 : Math.min(4, Math.max(1, settings.output_scale)),
    });
    upscalerBeforeSameSize = '';
    termsAccepted = {};
    libraryOpen = false;
  }

  /** Switch Upscale Method between classical faithful/frame-by-frame and Redraw · AI / Video AI. */
  function setUpscaleMethod(method: 'faithful' | 'generative', preserveSize = false): void {
    if (refusedWhileLocked() || !settings.task || settings.task === 'edit') return;
    const targetQuality: 'quick' | 'best' =
      activeQuality === 'quick' || activeQuality === 'best' ? activeQuality : 'best';
    if (method === 'generative') {
      if (settings.task === 'video') {
        const bundle = chooseVideoBundleForPreset(
          availableVideoBundlesForDevice(),
          targetQuality,
          presetDevice,
        );
        if (!bundle) return;
        updateSettings({
          video_task: 'upscale',
          selected_video_model_id: bundle.model_id,
          quality: targetQuality,
          output_scale: Math.min(4, Math.max(2, settings.output_scale)),
        });
        termsAccepted = {};
        return;
      }
      const bundle = choosePhotoBundleForPreset(
        availablePhotoBundlesForDevice(),
        targetQuality,
        presetDevice,
      );
      if (!bundle) return;
      updateSettings({
        selected_model_id: bundle.model_id,
        task: 'upscale',
        quality: targetQuality,
        allow_unsafe_pickle_model: false,
        output_scale: restoring ? 1 : Math.min(4, Math.max(1, settings.output_scale)),
      });
      upscalerBeforeSameSize = '';
      termsAccepted = {};
      return;
    }
    // Switching back to Faithful (photo) or Per frame (video): restore the active Preset's classical model.
    if (chosenPhotoModel && settings.output_scale === 1) {
      setTask('denoise');
    }
    sessionPicks = clearedOn(sessionPicks, { type: 'quality' });
    resolveRecipe({ quality: targetQuality }, { keepScale: true, preserveSize });
  }

  function selectPrimaryModel(modelId: string): void {
    const model = snapshot.catalog.models.find((candidate) => candidate.model_id === modelId);
    if (restoring && model) {
      const fix = fixesOf(model).find(
        (entry): entry is Exclude<FixKind, 'faces'> => entry !== 'faces',
      );
      if (fix) {
        updateSettings({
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
        });
        termsAccepted = {};
        return;
      }
    }
    updateSettings({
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
    });
    termsAccepted = {};
  }

  /** A preset, recipe or workflow changes the settings, which a run locks: nothing of it is
   *  applied then (not even which recipe Update would save to), and the lock says why. */
  function refusedWhileLocked(): boolean {
    if (settingsLocked) showModal('Settings are locked', lockReason);
    return settingsLocked;
  }

  function applyPreset(kind: 'quick' | 'best', preserveSize = false): void {
    if (refusedWhileLocked()) return;
    if (settings.task === 'edit') {
      showModal(
        'No Quick or Best here',
        'Edit has no Quick or Best presets. Use Lightning under the prompt when the model offers it.',
      );
      return;
    }
    if (!settings.task) {
      showModal('Choose a task', 'Choose a task before applying a preset.');
      return;
    }
    upscalerBeforeSameSize = '';
    lastAppliedRecipeId = '';
    // Every press, also on the pressed segment, forgets the picks.
    sessionPicks = clearedOn(sessionPicks, { type: 'quality' });
    // In Video AI mode, Quick picks FlashVSR v1.1 and Best picks hardware-sized SeedVR2.
    if (usingTemporalVideo) {
      const bundle = chooseVideoBundleForPreset(
        availableVideoBundlesForDevice(),
        kind,
        presetDevice,
      );
      updateSettings({
        quality: kind,
        ...(bundle ? { selected_video_model_id: bundle.model_id } : {}),
      });
      termsAccepted = {};
      return;
    }
    // In Redraw · AI (Kandinsky) mode, keep Kandinsky (Q8 vs BF16 by hardware) and update all fix models.
    if (chosenPhotoModel) {
      const bundle = choosePhotoBundleForPreset(
        availablePhotoBundlesForDevice(),
        kind,
        presetDevice,
      );
      const fix_stages = settings.fix_stages.map((selection) => {
        if (suggestionHolds(selection)) return selection;
        return {
          ...selection,
          model_id:
            chooseFixModel(snapshot, selection.fix, kind, settings.preset_pins, presetDevice)
              ?.model_id ?? '',
        };
      });
      updateSettings({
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

  function dismissDownloadError(modelId: string): void {
    if (modelId in downloadErrors) {
      const nextErrors = { ...downloadErrors };
      delete nextErrors[modelId];
      downloadErrors = nextErrors;
    }
    if (modelId in downloadFailures) {
      const nextFailures = { ...downloadFailures };
      delete nextFailures[modelId];
      downloadFailures = nextFailures;
    }
    if (rememberedFailureIds.includes(modelId)) {
      rememberedFailureIds = rememberedFailureIds.filter((id) => id !== modelId);
    }
  }

  function settleDownloadWaiters(modelId: string): void {
    const waiters = downloadWaiters.get(modelId);
    if (!waiters) return;
    downloadWaiters.delete(modelId);
    for (const wake of waiters) wake();
  }

  function waitForExternalDownload(modelId: string): Promise<void> {
    if (!downloadMap.has(modelId)) return Promise.resolve();
    return new Promise<void>((resolve) => {
      const list = downloadWaiters.get(modelId) ?? [];
      list.push(resolve);
      downloadWaiters.set(modelId, list);
    });
  }

  async function cancelDownloadById(modelId: string): Promise<void> {
    if (startAfterDownload && startAfterIds.includes(modelId)) {
      startAfterDownload = '';
      startAfterIds = [];
    }
    inflightDownloads.delete(modelId);
    cancelledDownloads.add(modelId);
    await attempt('Could not cancel the download', () => api.cancelDownload(modelId));
  }

  async function cancelAllDownloads(): Promise<void> {
    const ids = activeDownloads.map((item) => item.model_id);
    if (!ids.length) return;
    startAfterDownload = '';
    startAfterIds = [];
    cancellingDownloads = true;
    for (const id of ids) {
      inflightDownloads.delete(id);
      cancelledDownloads.add(id);
    }
    await Promise.allSettled(ids.map((id) => api.cancelDownload(id)));
    cancellingDownloads = false;
  }

  async function runDownload(
    target: CatalogModel | CatalogVideoModel | EditModel | undefined = currentDownloadTarget,
    accepted?: boolean,
  ): Promise<void> {
    if (!target) return;
    const existing = inflightDownloads.get(target.model_id);
    if (existing) {
      try {
        await existing;
      } catch {
        /* handled by the request that started it */
      }
      return;
    }
    if (downloadMap.has(target.model_id)) {
      await waitForExternalDownload(target.model_id);
      return;
    }
    accepted ??= Boolean(termsAccepted[target.model_id]);
    if (target.terms_acceptance_required && !accepted) {
      showModal('Review the model terms', 'Confirm the model-specific license before downloading.');
      return;
    }
    if (target.automated_download_allowed) {
      downloadAcceptedTerms[target.model_id] = accepted;
    }
    dismissDownloadError(target.model_id);
    if (!activeDownload) {
      rememberedFailureIds = [];
    }
    cancelledDownloads.delete(target.model_id);
    let requestPromise: Promise<void> | undefined;
    try {
      if (!target.automated_download_allowed) {
        const sourcePath = await api.chooseCustomModel();
        if (!sourcePath) return;
        await api.importCatalogModel(target.model_id, sourcePath, accepted);
        await refresh();
      } else {
        requestPromise = (async () => {
          await api.downloadModel(target.model_id, accepted);
          await refresh();
          await tick();
        })();
        inflightDownloads.set(target.model_id, requestPromise);
        await requestPromise;
      }
    } catch (error) {
      const message = errorMessageText(error);
      const wasCancelled =
        cancelledDownloads.delete(target.model_id) || message.includes('download cancelled');
      if (wasCancelled) {
        await refresh();
        return;
      }
      downloadErrors = { ...downloadErrors, [target.model_id]: message };
      if (!target.automated_download_allowed) {
        showModal('Import failed', message);
        return;
      }
      recordDownloadFailure(target.model_id, error);
    } finally {
      if (requestPromise && inflightDownloads.get(target.model_id) === requestPromise) {
        inflightDownloads.delete(target.model_id);
      }
    }
  }

  function findDownloadModel(
    modelId: string,
  ): CatalogModel | CatalogVideoModel | EditModel | undefined {
    return (
      snapshot.catalog.models.find((item) => item.model_id === modelId) ??
      snapshot.catalog.video_models.find((item) => item.model_id === modelId) ??
      snapshot.catalog.photo_models?.find((item) => item.model_id === modelId) ??
      snapshot.catalog.interpolation_models?.find((item) => item.model_id === modelId) ??
      snapshot.catalog.audio_models?.find((item) => item.model_id === modelId) ??
      snapshot.edit.models.find((item) => item.model_id === modelId) ??
      snapshot.edit.addons?.find((item) => item.model_id === modelId) ??
      snapshot.edit.step_models?.find((item) => item.model_id === modelId)
    );
  }

  async function retryDownload(modelId: string): Promise<void> {
    const target = findDownloadModel(modelId);
    if (!target || !target.automated_download_allowed) return;
    await runDownload(target, downloadAcceptedTerms[modelId] ?? Boolean(termsAccepted[modelId]));
  }

  function makeStartInput(
    ids: string[],
    task: TaskKind,
    batchMode: boolean,
    videoRange: FrameRange | null = null,
    current: UiSettings = settings,
  ): StartBatchInput {
    return buildStartInput(current, {
      mediaIds: ids,
      task,
      batchMode,
      videoRange,
      hasAudio: audioHasSource,
      recipeName: snapshot.recipes.find((recipe) => activeRecipeIds.has(recipe.id))?.name ?? '',
    });
  }

  // The preview patch (spec section 3). The pane owns where the frame is and reports moves;
  // here the plan and the settings turn into requests for the host, which decides whether to run.
  let patchRegions: Record<string, PatchRegion> = {};
  let patchFrames: Record<string, number> = {};
  // Per slot: the last request's key and place, its pending timer, and the request itself.
  const patchKeys: Record<PatchSlot, string> = { a: '', b: '' };
  const patchPlaces: Record<PatchSlot, string> = { a: '', b: '' };
  const patchTimers: Record<PatchSlot, ReturnType<typeof setTimeout> | undefined> = {
    a: undefined,
    b: undefined,
  };
  const patchLatest: Record<PatchSlot, PatchWanted | null> = { a: null, b: null };
  // Set by Download and preview: the request that follows the install must run, not wait.
  let patchForceNext = false;
  // A request the host refused: shown as that slot's failed state until the next request.
  let patchErrors: Record<PatchSlot, string> = { a: '', b: '' };
  const patchSentCount: Record<PatchSlot, number> = { a: 0, b: 0 };
  // The request of a slot that the host has not answered yet, and the force flag a request has to
  // go out with again once its answer was dropped (the plan was worked out again meanwhile).
  const patchInFlight: Record<PatchSlot, { force: boolean } | null> = { a: null, b: null };
  const patchRedo: Record<PatchSlot, { force: boolean } | null> = { a: null, b: null };
  // The picture on a slot is of earlier settings from the moment the wanted request differs from
  // the last one the host answered, until the host has had time to report the new run.
  const patchWantedKey: Record<PatchSlot, string> = { a: '', b: '' };
  const patchAnsweredKey: Record<PatchSlot, string> = { a: '', b: '' };
  const patchSettleTimers: Record<PatchSlot, ReturnType<typeof setTimeout> | undefined> = {
    a: undefined,
    b: undefined,
  };
  const PATCH_REPORT_DELAY = 300;
  let patchPending: Record<PatchSlot, boolean> = { a: false, b: false };
  function setPatchPending(slot: PatchSlot, pending: boolean): void {
    if (patchPending[slot] !== pending) patchPending = { ...patchPending, [slot]: pending };
  }
  function markPatchPending(slot: PatchSlot): void {
    const differs = patchWantedKey[slot] !== '' && patchWantedKey[slot] !== patchAnsweredKey[slot];
    if (differs || !patchSettleTimers[slot]) setPatchPending(slot, differs);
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
  type PatchSlot = 'a' | 'b';
  type PatchWanted = {
    mediaId: string;
    slot: PatchSlot;
    region: PatchRegion;
    frameIndex?: number;
    input: StartBatchInput;
    replace?: PatchReplace;
    alternative?: string;
    repairRev?: number;
    removeRev?: number;
    /** A slider is moving: only the stages up to and including this many are mixed again. */
    stageLimit?: number | null;
  };
  // Two models: the library's candidate for one slot of the plan, shown as variant B. `fix` is
  // the fix it replaces, or `upscale` for the size step. It outlives a running job, which only
  // hides the patch, and ends with Done, Use B, or when the plan no longer has that slot.
  let patchBPick: PatchReplace | null = null;
  type SuggestionPick = { planId: string; mediaId: string; change: AutopilotChange };
  let suggestionPick: SuggestionPick | null = null;
  let patchSide: PatchSlot = 'a';
  const patchSeen = { pick: '', shown: false };
  // The preview is a tool that is opened and left: it is window state, never saved. Offered for
  // photos and for frame-by-frame videos (temporal video models use section clip preview instead).
  let patchOn = false;
  $: patchShown = patchOn;
  let patchSettling = false;
  $: patchAvailable =
    Boolean(snapshot.engine?.features.includes('patch_preview')) &&
    (settings.task === 'upscale' || settings.task === 'denoise' || settings.task === 'video') &&
    !patchSettling;
  // The host cuts a square from one file; an image sequence is a folder of frames it cannot
  // cut from, so no square is offered for it.
  $: patchSequence = Boolean(
    patchAvailable &&
    selectedMedia?.kind === 'video' &&
    selectedMedia.image_sequence &&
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
  // A job that starts or waits, a task without the preview, painting and the Compare tab end
  // it. It does not come back when the job is done.
  $: if (patchOn && (patchJobBusy || !patchAvailable || paintingRepair || mainTab === 'compare')) {
    closePatch();
  }
  // The section preview of a video: window state like the preview on a photo, never saved. It
  // is offered for a video of a known frame count and rate (the host runs a range of frames), in
  // Upscale or Restore with a video model; a job that runs or waits, another file, another task
  // and the Compare tab end it.
  let sectionOn = false;
  let sectionRanges: Record<string, SectionRange> = {};
  $: sectionOffered =
    settings.task === 'video' &&
    selectedMedia?.kind === 'video' &&
    selectedMedia.probe_status === 'ready' &&
    (selectedMedia.frame_count ?? 0) > 0 &&
    (selectedMedia.fps ?? 0) > 0;
  // The run of the preview: one job of this video with a frame range. While it runs or waits the
  // bar stays; any other job ends the preview.
  type SectionRun = {
    mediaId: string;
    jobId: string;
    frames: FrameRange;
    key: string;
    failure: string;
    /** The ids of the jobs there were before it started: its own is the first new one of its video. */
    before: string[];
    /** Stop was pressed: the job winds down and nothing of it shows. */
    stopped?: boolean;
  };
  let sectionRun: SectionRun | null = null;
  /** The clip on show: made by `jobId` from the settings and range of `key`, starting `offset` seconds into the video. */
  let sectionClip: { mediaId: string; jobId: string; key: string; offset: number } | null = null;
  $: sectionJob = sectionRun?.jobId
    ? snapshot.jobs.find((job) => job.id === sectionRun?.jobId)
    : undefined;
  $: sectionClipRow =
    sectionRun && sectionJob?.status === 'completed'
      ? (sectionClips[sectionRun.mediaId] ?? []).find(
          (row) => row.job_id === sectionRun?.jobId && row.available,
        )
      : undefined;
  // The clips are listed once the job is done: until they are, the run is still finishing.
  $: sectionAwaitsClip = Boolean(
    sectionRun &&
    sectionJob?.status === 'completed' &&
    !sectionClipRow &&
    bulkLoadedKey !== desiredBulkKey,
  );
  $: sectionRunning = Boolean(
    sectionRun &&
    !sectionRun.stopped &&
    !sectionRun.failure &&
    !sectionClipRow &&
    (sectionAwaitsClip ||
      !sectionJob ||
      ['queued', 'starting', 'running', 'cancelling'].includes(sectionJob.status)),
  );
  // Another job than the preview's own: it runs, waits, or is being started.
  $: otherJobBusy = (() => {
    const own = (job: { id: string; media_id: string }): boolean =>
      Boolean(
        sectionRun &&
        sectionRun.mediaId === job.media_id &&
        (!sectionRun.jobId || sectionRun.jobId === job.id),
      );
    const active = snapshot.runtime.active_job_id;
    const activeJob = active ? snapshot.jobs.find((job) => job.id === active) : undefined;
    // The host reports the running job before the list of jobs has its row: while the preview is
    // still being started, that job is its own.
    const startingOwn = Boolean(sectionRun && !sectionRun.jobId);
    return Boolean(
      (active && !(activeJob ? own(activeJob) : startingOwn)) ||
      snapshot.jobs.some(
        (job) => (job.status === 'queued' || job.status === 'starting') && !own(job),
      ) ||
      (startingJob && !sectionRun),
    );
  })();
  // The row of the preview's own job may reach the list after the start has answered.
  $: if (sectionRun && !sectionRun.jobId && !startingJob) {
    const run = sectionRun;
    const own = snapshot.jobs.find(
      (job) => job.media_id === run.mediaId && !run.before.includes(job.id),
    );
    if (own) sectionRun = { ...run, jobId: own.id };
  }
  $: if (sectionRun && sectionClipRow && sectionClip?.jobId !== sectionClipRow.job_id) {
    sectionClip = {
      mediaId: sectionRun.mediaId,
      jobId: sectionClipRow.job_id,
      key: sectionRun.key,
      offset: sectionRun.frames.start_frame / Math.max(1, selectedMedia?.fps ?? 1),
    };
  }
  $: sectionFailure = sectionRun?.stopped
    ? ''
    : sectionRun?.failure ||
      (sectionJob && ['failed', 'cancelled', 'interrupted'].includes(sectionJob.status)
        ? sectionJob.error || 'The preview did not finish.'
        : '');
  /** What the plan and the range say now: a clip made from anything else is out of date. */
  function sectionKeyFor(media: MediaItem, range: SectionRange, current: UiSettings): string {
    return JSON.stringify([
      makeStartInput([media.id], current.task as TaskKind, false, null, current),
      range,
    ]);
  }
  $: sectionKeyNow =
    sectionOn &&
    sectionClip &&
    selectedMedia?.id === sectionClip.mediaId &&
    settings.task &&
    sectionRanges[selectedMedia.id]
      ? sectionKeyFor(selectedMedia, sectionRanges[selectedMedia.id], settings)
      : '';
  $: sectionOpenClip =
    sectionClip && selectedMedia?.id === sectionClip.mediaId ? sectionClip : null;
  $: sectionRangeNow = selectedMedia ? sectionRanges[selectedMedia.id] : undefined;
  $: sectionState = sectionPhase({
    emptyReason: hasNothingToRun ? nothingToRunReason : '',
    running: sectionRunning,
    frame:
      snapshot.runtime.active_job_id === sectionRun?.jobId
        ? (snapshot.runtime.frames_processed ?? 0)
        : 0,
    frames:
      (snapshot.runtime.active_job_id === sectionRun?.jobId ? snapshot.runtime.total_frames : 0) ||
      (sectionRun ? sectionRun.frames.end_frame - sectionRun.frames.start_frame : 0),
    secondsLeft:
      snapshot.runtime.active_job_id === sectionRun?.jobId
        ? snapshot.runtime.estimated_remaining_seconds
        : null,
    failure: sectionFailure,
    clip: Boolean(sectionOpenClip),
    stale: Boolean(sectionOpenClip && sectionKeyNow && sectionKeyNow !== sectionOpenClip.key),
    download: canPrepare && downloads.bytes > 0 ? formatBytes(downloads.bytes) : '',
    estimate:
      sectionRangeNow && selectedMedia
        ? sectionEstimate($startSeconds, sectionRangeNow, selectedMedia.duration_seconds)
        : null,
  });

  async function startSection(): Promise<void> {
    const media = selectedMedia;
    if (
      !media ||
      media.kind !== 'video' ||
      !settings.task ||
      startingJob ||
      sectionRunning ||
      preparing
    )
      return;
    const range = sectionRanges[media.id];
    const frames = range ? frameRange(range, media.fps, media.frame_count) : null;
    if (!range || !frames) return;
    const task = settings.task;
    // Models that are not downloaded yet come first, as they do for Start.
    if (canPrepare) {
      const targets = downloads.stages.flatMap((stage) => stageTargets(stage));
      if (!(await downloadModels(targets, 'preview'))) return;
      await tick();
      await planClient.settled();
      await tick();
      // Another file, task or job meanwhile: the click is not for this any more.
      if (!sectionOn || selectedMedia?.id !== media.id || settings.task !== task) return;
    }
    const before = new Set(snapshot.jobs.map((job) => job.id));
    sectionRun = {
      mediaId: media.id,
      jobId: '',
      frames,
      key: sectionKeyFor(media, range, settings),
      failure: '',
      before: [...before],
    };
    startingJob = true;
    try {
      measurementAnnouncement.set('');
      const input = makeStartInput([media.id], task, false, frames);
      await api.startJobs(input);
      keepBenchmarkModelsUsed([
        input.model_id,
        input.video_model_id,
        ...input.fix_stages.map((stage) => stage.model_id),
        ...(input.step_stages ?? []).map((stage) => stage.model_id),
      ]);
      await refresh();
      const job = snapshot.jobs.find(
        (entry) => entry.media_id === media.id && !before.has(entry.id),
      );
      if (sectionRun && job) sectionRun = { ...sectionRun, jobId: job.id };
    } catch (error) {
      // The host's own sentence, as it is.
      if (sectionRun)
        sectionRun = { ...sectionRun, failure: String(error).replace(/^Error: /, '') };
    } finally {
      startingJob = false;
    }
  }

  async function stopSection(): Promise<void> {
    const media = sectionRun?.mediaId;
    // The job winds down; until it has, it is still the preview's own.
    if (sectionRun) sectionRun = { ...sectionRun, stopped: true };
    if (!media) return;
    try {
      await api.cancelJobsForMedia(media);
    } catch (error) {
      showModal('Could not stop the preview', String(error));
    }
  }

  // The preview ends: a run that still goes on stops with it, a clip is forgotten.
  function endSection(): void {
    if (!sectionRun && !sectionClip) return;
    if (sectionRunning) void stopSection();
    sectionRun = null;
    sectionClip = null;
  }
  $: if (!sectionOn) endSection();
  $: if (sectionOn && (!sectionOffered || otherJobBusy || mainTab === 'compare')) {
    sectionOn = false;
  }
  $: patchPlan = patchPlanEntries(plan, settings);
  // A step's own bundle (Reflections' size) is the missing model of its chip too.
  $: patchMissingStage = plan.find(
    (stage) =>
      (stage.model || stage.photoModel || (stage.role === 'step' && stage.editModel)) &&
      !stage.installed &&
      stage.canDownload,
  );
  $: patchActiveAnswer =
    (patchBPick || suggestionPick) && patchSide === 'b' ? patchAnswerB : patchAnswerA;
  $: patchMissingStepId =
    patchActiveAnswer?.steps.find((step) => step.state === 'missing')?.model_id ?? '';
  $: patchMissingModel =
    patchMissingStepId && snapshot ? findDownloadModel(patchMissingStepId) : undefined;
  $: patchMissingTarget =
    (patchMissingModel &&
    !patchMissingModel.installed &&
    patchMissingModel.automated_download_allowed
      ? patchMissingModel
      : undefined) ??
    patchMissingStage?.model ??
    patchMissingStage?.photoModel ??
    patchMissingStage?.editModel;
  $: patchDownloadSize = (() => {
    if (
      patchMissingModel &&
      !patchMissingModel.installed &&
      patchMissingModel.automated_download_allowed
    ) {
      const bytes =
        'size_bytes' in patchMissingModel
          ? patchMissingModel.size_bytes
          : patchMissingModel.total_size_bytes;
      return bytes > 0 ? formatBytes(bytes) : '';
    }
    return patchMissingStage && patchMissingStage.sizeBytes > 0
      ? formatBytes(patchMissingStage.sizeBytes)
      : '';
  })();
  $: patchRegion = patchMedia ? (patchRegions[patchMedia.id] ?? null) : null;
  $: patchFrame = patchMedia?.kind === 'video' ? (patchFrames[patchMedia.id] ?? 0) : -1;
  $: patchActive =
    patchAvailable &&
    patchOn &&
    !patchJobBusy &&
    snapshot.runtime.speed_probe?.state !== 'running' &&
    patchMedia?.probe_status === 'ready' &&
    (patchPlan.length > 0 || Boolean(suggestionPick)) &&
    patchRegion !== null &&
    !paintingRepair &&
    $planState.status === 'ready';
  $: patchEstimateSeconds = (() => {
    if (!patchActive || !patchMedia || !patchRegion) return 0;
    const full = $startSeconds;
    if (full === null || !(full > 0)) return 0;
    const areaRatio = Math.min(
      1,
      ((patchRegion.width + 64) * (patchRegion.height + 64)) /
        Math.max(1, patchMedia.width * patchMedia.height),
    );
    if (patchMedia.kind === 'video') {
      if (usingTemporalVideo) {
        const totalFrames = Math.max(1, patchMedia.frame_count || 37);
        const previewFrames = Math.min(totalFrames, 5);
        return Math.max(1, full * (previewFrames / totalFrames) * Math.max(0.18, areaRatio));
      }
      const perFrame = full / Math.max(1, patchMedia.frame_count || 1);
      return perFrame * Math.max(0.15, areaRatio);
    }
    return full * Math.max(0.15, areaRatio);
  })();
  // A step's parameters while its slider moves (Low light): the patch follows them, nothing
  // is saved. A job that starts ends the draft.
  let stepDraft: { step: string; params: Record<string, unknown> } | null = null;
  function previewStepParams(step: string, params: Record<string, unknown> | null): void {
    stepDraft = params ? { step, params } : null;
  }
  $: if (patchJobBusy) stepDraft = null;
  $: draftSettings = stepDraft
    ? {
        ...settings,
        step_stages: (settings.step_stages ?? []).map((entry) =>
          entry.step === stepDraft?.step
            ? { ...entry, params: { ...entry.params, ...stepDraft.params } }
            : entry,
        ),
      }
    : settings;
  $: patchStageLimit = (() => {
    if (!stepDraft) return null;
    const at = plan.findIndex((stage) => stage.kind === stepDraft?.step);
    return at < 0 ? null : at + 1;
  })();
  // A moving slider asks only once the stage it moves is finished for this photo and position
  // (the photo is analysed) and the request before it is answered: the host takes a stage that
  // is still running for a stage to run again. The answer lets the latest request go out.
  $: patchDragReady = {
    a: Boolean(
      patchStageLimit !== null &&
      patchMedia &&
      patchRegion &&
      patchStepDone(snapshot.runtime.patches?.a, patchMedia.id, patchRegion, patchStageLimit),
    ),
    b: Boolean(
      patchStageLimit !== null &&
      patchMedia &&
      patchRegion &&
      patchStepDone(snapshot.runtime.patches?.b, patchMedia.id, patchRegion, patchStageLimit),
    ),
  };
  $: patchInput =
    patchActive && patchMedia
      ? buildStartInput(draftSettings, {
          mediaIds: [patchMedia.id],
          task: settings.task as TaskKind,
          batchMode: false,
          hasAudio: audioHasSource,
        })
      : null;
  // While the plan is worked out again nothing changes: the picture on screen stays and no
  // request goes out for a plan that is about to be replaced.
  $: if ($planState.status !== 'loading') {
    const installed = plan.map((stage) => (stage.installed ? '1' : '0')).join('');
    const pickKey = patchBPick
      ? `replace:${patchBPick.fix}|${patchBPick.model_id}`
      : suggestionPick
        ? `alt:${suggestionPick.planId}`
        : '';
    const renewed = Boolean(pickKey) && pickKey !== patchSeen.pick;
    patchSeen.pick = pickKey;
    const bInstalled = suggestionPick
      ? [
          suggestionPick.change.model_id,
          suggestionPick.change.upscaler_model_id,
          ...(suggestionPick.change.fixes ?? []).map((entry) => entry.model_id),
          ...(suggestionPick.change.steps ?? []).map((entry) => entry.model_id ?? ''),
        ]
          .filter(Boolean)
          .every(
            (id) =>
              snapshot.catalog.models.some((model) => model.model_id === id && model.installed) ||
              (snapshot.catalog.photo_models ?? []).some(
                (model) => model.model_id === id && model.installed,
              ),
          )
        ? '1'
        : '0'
      : '';
    syncPatch(
      'a',
      patchInput && patchMedia && patchRegion && patchPlan.length > 0
        ? {
            mediaId: patchMedia.id,
            slot: 'a',
            region: patchRegion,
            frameIndex: patchFrame,
            input: patchInput,
            repairRev: patchMedia.repair_rev ?? 0,
            removeRev: patchMedia.remove_rev ?? 0,
            stageLimit: patchStageLimit,
          }
        : null,
      installed,
      false,
      patchDragReady.a,
    );
    syncPatch(
      'b',
      patchInput && patchMedia && patchRegion && (patchBPick || suggestionPick)
        ? {
            mediaId: patchMedia.id,
            slot: 'b',
            region: patchRegion,
            frameIndex: patchFrame,
            input: patchInput,
            ...(patchBPick ? { replace: patchBPick } : { alternative: suggestionPick!.planId }),
            repairRev: patchMedia.repair_rev ?? 0,
            removeRev: patchMedia.remove_rev ?? 0,
            stageLimit: patchStageLimit,
          }
        : null,
      `${installed}|${bInstalled}`,
      renewed,
      patchDragReady.b,
    );
  } else {
    // The plan of a newer change is being worked out: what waits for its delay, and what was
    // sent before, belongs to the settings that are going away.
    holdPatch('a');
    holdPatch('b');
  }
  function holdPatch(slot: PatchSlot): void {
    patchLatest[slot] = null;
    patchSentCount[slot]++;
    // The answer of a request still on its way is dropped now: the plan that follows asks again.
    const flying = patchInFlight[slot];
    if (flying) {
      patchInFlight[slot] = null;
      patchRedo[slot] = flying;
      patchKeys[slot] = '';
    }
    // What is on the square is about to be of earlier settings.
    if (patchWantedKey[slot]) setPatchPending(slot, true);
    if (patchTimers[slot]) {
      clearTimeout(patchTimers[slot]);
      patchTimers[slot] = undefined;
      // Never sent: the request is made again from the plan that follows.
      patchKeys[slot] = '';
    }
  }
  function patchSlotStage(fix: string): PlanStage | undefined {
    return plan.find((stage) =>
      fix === 'upscale' ? stage.kind === 'upscale' && stage.role === 'primary' : stage.fix === fix,
    );
  }
  $: patchBModel = patchBPick
    ? snapshot.catalog.models.find((model) => model.model_id === patchBPick?.model_id)
    : undefined;
  // A photo bundle (Kandinsky ImageSR) can be B for the size step too.
  $: patchBBundle =
    patchBPick && patchBPick.fix === 'upscale'
      ? (snapshot.catalog.photo_models ?? []).find(
          (model) => model.model_id === patchBPick?.model_id,
        )
      : undefined;
  $: patchBName = patchBModel
    ? displayName(patchBModel)
    : patchBBundle
      ? patchBBundle.name.split(' — ')[0]
      : '';
  // The candidate ends with the plan slot it replaces, its download, or the patch being off.
  $: if (
    patchBPick &&
    (!patchAvailable ||
      !(
        snapshot.catalog.models.some(
          (model) => model.model_id === patchBPick?.model_id && model.installed,
        ) ||
        (patchBPick.fix === 'upscale' &&
          (snapshot.catalog.photo_models ?? []).some(
            (model) => model.model_id === patchBPick?.model_id && model.installed,
          ))
      ) ||
      ($planState.status !== 'loading' && !patchSlotStage(patchBPick.fix)))
  ) {
    patchBPick = null;
  }
  $: if (patchShown !== patchSeen.shown) {
    // Turning the patch off ends a comparison; a candidate chosen while it was off waits for it.
    if (!patchShown && patchSeen.shown) {
      patchBPick = null;
      suggestionPick = null;
    }
    patchSeen.shown = patchShown;
  }
  $: if (
    suggestionPick &&
    (!patchAvailable ||
      patchMedia?.id !== suggestionPick.mediaId ||
      !carriesOn(suggestionPick, snapshot.runtime.autopilot))
  ) {
    suggestionPick = null;
  } else if (
    suggestionPick &&
    snapshot.runtime.autopilot &&
    snapshot.runtime.autopilot.plan_id !== suggestionPick.planId &&
    !snapshot.runtime.autopilot.alternatives?.some(
      (alternative) => alternative.plan_id === suggestionPick?.planId,
    ) &&
    snapshot.runtime.autopilot.change
  ) {
    suggestionPick = {
      ...suggestionPick,
      planId: snapshot.runtime.autopilot.plan_id,
      change: { ...snapshot.runtime.autopilot.change },
    };
  }
  $: if (!patchBPick && !suggestionPick) patchSide = 'a';
  $: suggestionModelName = suggestionPick
    ? (() => {
        const id = suggestionPick.change.model_id || suggestionPick.change.upscaler_model_id || '';
        if (!id) return '';
        const name = modelDisplayName(snapshot, id, true);
        return name === 'a model' ? id : name;
      })()
    : '';
  $: patchCompare =
    patchBPick && (patchBModel || patchBBundle)
      ? {
          kind: 'model' as const,
          label:
            patchBPick.fix === 'upscale'
              ? 'Upscaler'
              : `${FIX_LABELS[patchBPick.fix as FixKind]} model`,
          aName: patchSlotStage(patchBPick.fix)?.model
            ? displayName(patchSlotStage(patchBPick.fix)!.model!)
            : patchSlotStage(patchBPick.fix)?.photoModel
              ? patchSlotStage(patchBPick.fix)!.photoModel!.name.split(' — ')[0]
              : 'Current',
          bName: patchBName,
          fix: patchBPick.fix,
          modelId: patchBPick.model_id,
        }
      : suggestionPick
        ? {
            kind: 'plan' as const,
            label: 'Plan',
            groupLabel: 'Compare plans',
            aName: 'As set',
            bName: 'Suggested',
            bEntries: suggestedEntries(
              patchPlan,
              patchAnswerB?.steps,
              suggestionPick.change,
              suggestionModelName,
              (id) => {
                const name = modelDisplayName(snapshot, id, true);
                return name === 'a model' ? id : name;
              },
            ),
          }
        : null;

  // Below 1280 px each pane is a page of its own. The preview then offers a way back to the
  // row that opened it, and to the panel for a step that needs a file.
  let compactLayout = false;
  // The key of the row that opened the preview (`noise`, `upscale`), until it closes.
  let patchOpener = '';
  const PATCH_ROW_LABELS: Record<string, string> = {
    lowlight: 'Low light',
    dereflect: 'Reflections',
    upscale: 'Upscaler',
    dehalo: 'Dehalo',
    sharpen: 'Natural sharpen',
    grain: 'Film grain',
    faces: 'Faces',
    text: 'Text',
  };
  function patchRowLabel(key: string): string {
    return PATCH_ROW_LABELS[key] ?? FIX_LABELS[key as FixKind] ?? '';
  }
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
        measurementAnnouncement.set('Could not stop measuring.');
      });
    }
    if (patchOn) return;
    if (sectionOn) sectionOn = false;
    patchOn = true;
    void queuePatchShown(true);
  }

  let previewMenuOpen = false;
  let previewMenuAnchor: HTMLElement | undefined;
  let previewMenuBtn: HTMLButtonElement | undefined;
  let previewVideoReady = false;
  let previewVideoWaiting = false;
  $: previewMediaReason =
    selectedMedia && selectedMedia.probe_status !== 'ready' ? preparingNote(selectedMedia) : '';
  $: squareOffered = Boolean(
    settings.task !== 'edit' &&
    !shownView.singleFrame &&
    patchAvailable &&
    (patchMedia || patchSequence),
  );
  $: sectionOffer = Boolean(
    (sectionOffered ||
      (settings.task === 'video' &&
        selectedMedia?.kind === 'video' &&
        selectedMedia.probe_status !== 'ready')) &&
    settings.task !== 'edit' &&
    selectedMedia?.kind === 'video',
  );
  $: sectionOfferInMenu = sectionOffer && !previewVideoWaiting;
  $: anyPreviewOn = patchOn || sectionOn;
  $: bothPreviewsOffered = squareOffered && sectionOfferInMenu;
  $: squareDisabled =
    patchJobBusy ||
    Boolean(previewMediaReason) ||
    patchSequence ||
    (patchPlan.length === 0 && !suggestionPick);
  $: squareDisabledReason = patchJobBusy
    ? 'Available when the job finishes.'
    : previewMediaReason
      ? previewMediaReason
      : patchSequence
        ? 'Not available for an image sequence.'
        : patchPlan.length === 0 && !suggestionPick
          ? 'Tick a tool or choose a larger size first.'
          : '';
  // A section is chosen in the player, and a folder of frames does not play (yet).
  $: sectionSequence = Boolean(selectedMedia?.kind === 'video' && selectedMedia.image_sequence);
  $: sectionDisabled =
    otherJobBusy ||
    Boolean(previewMediaReason) ||
    sectionSequence ||
    previewVideoWaiting ||
    !previewVideoReady ||
    hasNothingToRun;
  $: sectionDisabledReason =
    otherJobBusy || previewVideoWaiting
      ? 'Available when the job finishes.'
      : previewMediaReason
        ? previewMediaReason
        : sectionSequence
          ? 'Not available for an image sequence.'
          : !previewVideoReady
            ? 'Available once video playback loads.'
            : hasNothingToRun
              ? 'Tick a fix or choose a larger size first.'
              : '';
  $: footPreviewDisabled = anyPreviewOn
    ? false
    : bothPreviewsOffered
      ? (patchJobBusy && otherJobBusy) || Boolean(previewMediaReason)
      : squareOffered
        ? squareDisabled
        : sectionDisabled;
  $: footPreviewTitle = anyPreviewOn
    ? patchOn
      ? 'Close the one-square preview (P or Esc)'
      : 'Close the preview (P or Esc)'
    : bothPreviewsOffered
      ? patchJobBusy && otherJobBusy
        ? 'Available when the job finishes.'
        : previewMediaReason || 'Preview a square or a few seconds (P, ⇧P)'
      : squareOffered
        ? squareDisabled
          ? patchJobBusy
            ? 'Available when the job finishes.'
            : previewMediaReason
              ? previewMediaReason
              : patchSequence
                ? 'Not available for an image sequence.'
                : 'Choose a larger size or tick a tool first.'
          : selectedMedia?.kind === 'video'
            ? 'Drag or place one square on this video frame to preview the final output (P)'
            : 'Drag or place one square on this photo to preview the final output (P)'
        : sectionOffer
          ? sectionDisabled
            ? sectionDisabledReason
            : 'Runs the plan on a few seconds of this video (P)'
          : '';
  $: if (previewMenuOpen && (!bothPreviewsOffered || anyPreviewOn)) previewMenuOpen = false;

  async function ensurePreviewVisible(): Promise<void> {
    if (compactLayout || mainTab === 'compare') {
      mainTab = 'preview';
      page = 'preview';
      await tick();
    }
  }

  async function openSquarePreview(): Promise<void> {
    if (!squareOffered || squareDisabled) return;
    await ensurePreviewVisible();
    previewPane?.showPatch();
  }

  async function openSectionPreview(): Promise<void> {
    if (!sectionOffer || sectionDisabled) return;
    await ensurePreviewVisible();
    previewPane?.showSection();
  }

  async function clickFootPreview(): Promise<void> {
    if (anyPreviewOn) {
      if (patchOn) closePatch();
      if (sectionOn) sectionOn = false;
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
    if (!previewMenuOpen) return;
    if (event.key === 'Escape') {
      previewMenuOpen = false;
      event.preventDefault();
      previewMenuBtn?.focus();
    }
  }

  function closePatch(): void {
    const wasOn = patchOn;
    patchOn = false;
    patchOpener = '';
    patchBPick = null;
    suggestionPick = null;
    patchForceNext = false;
    for (const slot of ['a', 'b'] as const) syncPatch(slot, null, '');
    if (wasOn) void queuePatchShown(false);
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
  async function tryOnPhoto(model: { model_id: string }, fix: string): Promise<void> {
    if (!patchMedia || !patchAvailable) return;
    suggestionPick = null;
    patchBPick = { slot: 'b', fix, model_id: model.model_id };
    patchSide = 'b';
    libraryOpen = false;
    page = 'preview';
    await tick();
    previewPane?.showPatch();
    if (patchOn) patchOpener = fix;
  }

  /** Suggestions' `Preview`: opens slot b with the suggested plan on the strongest place. */
  async function previewSuggestion(plan: AutopilotPlan): Promise<void> {
    if (!patchMedia || !patchAvailable || patchJobBusy) return;
    if (plan.state !== 'suggest' || !plan.change) return;
    const place = strongestPlace(plan.regions, plan.change.fix);
    if (suggestionPick && suggestionPick.planId === plan.plan_id) {
      page = 'preview';
      await tick();
      previewPane?.showPatch(place);
      return;
    }
    patchBPick = null;
    suggestionPick = {
      planId: plan.plan_id,
      mediaId: plan.media_id,
      change: { ...plan.change },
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

  /** The host's answer for a slot, or a failed state when the host refused the request. */
  function patchAnswer(
    answer: PatchState | undefined,
    error: string,
    mediaId: string | undefined,
    region: PatchRegion | null,
  ): PatchState | null {
    if (error && mediaId) {
      return {
        state: 'failed',
        media_id: mediaId,
        region,
        estimate_seconds: 0,
        error,
        steps: [],
      };
    }
    return answer ?? null;
  }
  $: patchAnswerA = patchAnswer(
    snapshot.runtime.patches?.a,
    patchErrors.a,
    patchMedia?.id,
    patchRegion,
  );
  $: patchAnswerB = patchAnswer(
    snapshot.runtime.patches?.b,
    patchErrors.b,
    patchMedia?.id,
    patchRegion,
  );

  function sendPatch(request: PatchWanted, force: boolean): void {
    const { slot } = request;
    if (patchTimers[slot]) clearTimeout(patchTimers[slot]);
    patchTimers[slot] = undefined;
    if (!api.isTauri()) return;
    const forced = force || patchForceNext;
    patchForceNext = false;
    const sentAt = ++patchSentCount[slot];
    patchInFlight[slot] = { force: forced };
    patchRedo[slot] = null;
    const sentKey = patchRequestKey(request);
    if (patchErrors[slot]) patchErrors = { ...patchErrors, [slot]: '' };
    const before = snapshot.runtime.patches?.[slot];
    const hadPicture = Boolean(
      before &&
      before.media_id === request.mediaId &&
      before.region?.x === request.region.x &&
      before.region?.y === request.region.y &&
      before.steps.some((step) => step.url !== ''),
    );
    api
      .requestPatchPreview({
        mediaId: request.mediaId,
        slot,
        region: request.region,
        frameIndex: request.frameIndex ?? null,
        input: request.input,
        replace: request.replace ?? null,
        alternative: request.alternative ?? null,
        stageLimit: request.stageLimit ?? null,
        force: forced,
      })
      .then(() => {
        if (sentAt !== patchSentCount[slot]) return;
        patchInFlight[slot] = null;
        patchAnsweredKey[slot] = sentKey;
        // The host reports the run a moment after it has answered; only an older picture at this
        // place needs to stay marked while waiting for that report.
        clearTimeout(patchSettleTimers[slot]);
        if (!hadPicture) {
          patchSettleTimers[slot] = undefined;
          markPatchPending(slot);
          return;
        }
        patchSettleTimers[slot] = setTimeout(() => {
          patchSettleTimers[slot] = undefined;
          markPatchPending(slot);
        }, PATCH_REPORT_DELAY);
      })
      .catch((error) => {
        console.error('Could not ask for the preview patch', error);
        // Only the newest request of a slot says what is on screen.
        if (sentAt === patchSentCount[slot]) patchInFlight[slot] = null;
        if (patchOn && sentAt === patchSentCount[slot]) {
          patchErrors = { ...patchErrors, [slot]: String(error) };
        }
      });
  }

  const PATCH_DRAG_INTERVAL = 100;
  const patchDragSent: Record<PatchSlot, number> = { a: 0, b: 0 };

  /** The slot shows the stage a slider moves for this photo and position, finished. */
  function patchStepDone(
    state: PatchState | undefined,
    mediaId: string,
    region: PatchRegion,
    stageLimit: number,
  ): boolean {
    if (!state || state.media_id !== mediaId || !state.region) return false;
    if (state.region.x !== region.x || state.region.y !== region.y) return false;
    return state.steps[stageLimit - 1]?.state === 'done';
  }

  function syncPatch(
    slot: PatchSlot,
    request: PatchWanted | null,
    installed: string,
    renewed = false,
    dragReady = false,
  ): void {
    patchLatest[slot] = request;
    if (!request) {
      patchInFlight[slot] = null;
      patchRedo[slot] = null;
      patchWantedKey[slot] = '';
      patchAnsweredKey[slot] = '';
      clearTimeout(patchSettleTimers[slot]);
      patchSettleTimers[slot] = undefined;
      setPatchPending(slot, false);
      if (patchErrors[slot]) patchErrors = { ...patchErrors, [slot]: '' };
      if (patchTimers[slot]) clearTimeout(patchTimers[slot]);
      patchTimers[slot] = undefined;
      if (patchKeys[slot] && api.isTauri()) {
        void api.cancelPatchPreview(slot).catch(() => undefined);
      }
      patchKeys[slot] = '';
      patchPlaces[slot] = '';
      return;
    }
    patchWantedKey[slot] = patchRequestKey(request);
    markPatchPending(slot);
    const key = `${patchRequestKey(request)}|${installed}`;
    if (key === patchKeys[slot]) return;
    if (request.stageLimit != null) {
      // The slider moves: at most one request every 100 ms, the last one always, and only
      // once the photo has been analysed (the step is done), so the model runs no more.
      if (!dragReady) return;
      patchKeys[slot] = key;
      patchPlaces[slot] = `${request.mediaId}|${request.region.x}|${request.region.y}`;
      if (patchTimers[slot]) clearTimeout(patchTimers[slot]);
      const wait = Math.max(0, PATCH_DRAG_INTERVAL - (Date.now() - patchDragSent[slot]));
      const fire = (): void => {
        patchTimers[slot] = undefined;
        const latest = patchLatest[slot];
        if (!latest || latest.stageLimit == null) return;
        patchDragSent[slot] = Date.now();
        sendPatch(latest, false);
      };
      if (wait === 0) fire();
      else patchTimers[slot] = setTimeout(fire, wait);
      return;
    }
    patchKeys[slot] = key;
    const place = `${request.mediaId}|${request.frameIndex ?? -1}|${request.region.x}|${request.region.y}`;
    if (patchTimers[slot]) clearTimeout(patchTimers[slot]);
    const redo = patchRedo[slot];
    if (place !== patchPlaces[slot] || renewed) {
      // Opening, deliberately moving the square, or seeking to a new video frame auto-updates immediately.
      patchPlaces[slot] = place;
      sendPatch(request, true);
    } else if (redo) {
      // The answer of the request before was dropped: it goes out again as it was.
      sendPatch(request, redo.force);
    } else {
      patchTimers[slot] = setTimeout(() => sendPatch(request, false), 400);
    }
  }

  function updatePatch(): void {
    // A move the bar has just reported reaches the requests on the next update of the window.
    void tick().then(() => {
      for (const slot of ['a', 'b'] as const) {
        const request = patchLatest[slot];
        if (request) sendPatch(request, true);
      }
    });
  }

  async function downloadPatchModel(): Promise<void> {
    const target = patchMissingTarget;
    if (!target) return;
    patchForceNext = true;
    await runDownload(target);
    if (!findDownloadModel(target.model_id)?.installed) patchForceNext = false;
  }

  // What is painted: Dust & scratches, Remove objects, or the area of a step. Painting is a state
  // of the window, not a setting. Each photo keeps its strokes and undo history for every target
  // here for the session; the host keeps the strokes, sent 300 ms after each change and on Done.
  const PAINT_SAVE_DELAY = 300;
  const NO_PAINT = emptyHistory();
  /** The target being painted; null when nothing is. One target is painted at a time. */
  let paintTarget: PaintTarget | null = null;
  $: paintingRepair = paintTarget !== null;
  let paintingId = '';
  let paintHistories: Record<string, PaintHistory> = {};
  let paintBrush = 0;
  let paintBrushes: Record<string, number> = {};
  const paintSaves = new Map<string, ReturnType<typeof setTimeout>>();
  $: repairTicked = (settings.step_stages ?? []).some(
    (selection) => selection.step === REPAIR_STEP,
  );
  $: photosInQueue = snapshot.media.filter((media) => media.kind === 'image');
  let repairFacts: MediaFacts;
  $: repairFacts = {
    marks: selectedImage?.repair_marks ?? 0,
    marked: photosInQueue.filter((media) => (media.repair_marks ?? 0) > 0).length,
    photos: photosInQueue.length,
    open: Boolean(selectedImage) && (settings.task === 'upscale' || settings.task === 'denoise'),
  };
  const editMaskTarget: PaintTarget = { kind: 'area', step: EDIT_MASK_STEP, label: 'Edit' };
  $: editMaskOpen = Boolean(
    selectedImage && settings.task === 'edit' && snapshot.engine?.features.includes('edit_mask'),
  );
  $: editMaskHistory = selectedImage
    ? paintHistories[paintKey(editMaskTarget, selectedImage.id)]
    : undefined;
  $: editMaskStrokes = editMaskHistory ? editMaskHistory.strokes : [];
  $: editMasked = Boolean(
    selectedImage &&
    settings.task === 'edit' &&
    (editMaskHistory
      ? stepMarks(EDIT_MASK_STEP, editMaskHistory.strokes) > 0
      : (selectedImage.step_areas?.edit ?? 0) > 0),
  );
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
  let editMaskHover = false;
  let editMaskLinger = false;
  let editMaskLingerTimer: ReturnType<typeof setTimeout> | undefined;
  let suppressEditMaskFocus = false;
  let lastEditMaskMediaId = '';
  $: if (
    (selectedImage?.id ?? '') !== lastEditMaskMediaId ||
    settings.task !== 'edit' ||
    !editMasked
  ) {
    lastEditMaskMediaId = selectedImage?.id ?? '';
    editMaskHover = false;
    if (settings.task !== 'edit' || !editMasked) {
      editMaskLinger = false;
      clearTimeout(editMaskLingerTimer);
    }
  }
  function flashEditMask(): void {
    clearTimeout(editMaskLingerTimer);
    editMaskLinger = true;
    editMaskLingerTimer = setTimeout(() => {
      editMaskLinger = false;
    }, 900);
  }
  function showEditMask(on: boolean): void {
    if (on) {
      if (suppressEditMaskFocus) return;
      editMaskHover = true;
      if (selectedImage?.step_areas?.edit) void loadPaint(editMaskTarget, selectedImage.id);
    } else {
      editMaskHover = false;
    }
  }
  $: peekEditMask = Boolean(
    settings.task === 'edit' && !paintingRepair && editMasked && (editMaskHover || editMaskLinger),
  );
  $: openPaint =
    selectedImage && paintTarget
      ? (paintHistories[paintKey(paintTarget, selectedImage.id)] ?? NO_PAINT)
      : NO_PAINT;
  // The row of the target is ticked: unticking it, a job and a task that paints nothing end it.
  $: paintTicked =
    paintTarget !== null &&
    ((targetStep(paintTarget) === EDIT_MASK_STEP && editMaskOpen) ||
      (settings.step_stages ?? []).some(
        (selection) => selection.step === targetStep(paintTarget!),
      ) ||
      settings.fix_stages.some((selection) => selection.fix === targetStep(paintTarget!)));
  // The area of a step: the host feature, an open photo and the strokes of each painted area.
  let areaFacts: AreaFacts;
  $: areaFacts = {
    offered: Boolean(snapshot.engine?.features.includes('step_areas')),
    open: repairFacts.open,
    painted: selectedImage?.step_areas ?? {},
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
  function removeFillBlocked(method: RemoveMethod): string {
    return fillBlock(method, {
      features: snapshot.engine?.features ?? [],
      ganModel: removeGan,
      generativeInstalled: removeGenerativeInstalled,
    });
  }
  function chooseRemoveMethod(method: RemoveMethod): void {
    updateSettings({
      step_stages: withStepStage(settings.step_stages, REMOVE_STEP, {
        step: REMOVE_STEP,
        params: { ...removeEntry?.params, remove_method: method },
      }),
    });
  }
  $: removePreviewOffered = Boolean(
    snapshot.engine?.features.includes('patch_preview') &&
    snapshot.engine?.features.includes('patch_remove'),
  );
  $: removePreviewBlocked = patchJobBusy
    ? 'Available when the job finishes.'
    : paintMarks(openPaint.strokes) === 0
      ? 'Paint over something first.'
      : '';

  async function previewRemoval(): Promise<void> {
    const photo = selectedImage;
    const centre = lastPaintCentre(openPaint.strokes);
    if (!photo || !centre || removePreviewBlocked) return;
    await savePaint({ kind: 'remove' }, photo.id);
    await endPainting(false);
    await tick();
    previewPane?.showPatchStep(REMOVE_STEP, centre);
  }
  // The viewer shows the running job's result as it arrives: its photo takes no paint until the
  // job is done. Every other photo does (EQ-1).
  $: paintClosedHere = Boolean(
    snapshot.runtime.active_job_id && selectedImage && selectedImage.id === activeJobMediaId,
  );
  $: if (
    paintTarget &&
    (!paintTicked ||
      settingsLocked ||
      paintClosedHere ||
      (targetStep(paintTarget) === EDIT_MASK_STEP ? !editMaskOpen : !repairFacts.open))
  ) {
    void endPainting(false);
  }
  $: if (paintTarget) followPaintedPhoto(selectedImage?.id ?? '', snapshot.media);

  /**
   * Opens painting a target on the open photo, with its strokes from the host. Choosing another
   * target while one is open keeps the first one's paint and ends it.
   */
  async function paint(target: PaintTarget): Promise<void> {
    const photo = selectedImage;
    const allowed = targetStep(target) === EDIT_MASK_STEP ? editMaskOpen : repairFacts.open;
    if (!photo || settingsLocked || paintClosedHere || !allowed) return;
    if (paintTarget && targetStep(paintTarget) !== targetStep(target)) await endPainting(false);
    const step = targetStep(target);
    if (!paintBrushes[step]) {
      paintBrushes = { ...paintBrushes, [step]: defaultBrushSize(target, photo) };
    }
    paintBrush = paintBrushes[step];
    paintingId = photo.id;
    paintTarget = target;
    page = 'preview';
    await loadPaint(target, photo.id);
    if (target.kind === 'text') void ensureTextLines(photo.id, textSensitivity);
  }

  async function paintRepair(): Promise<void> {
    await paint({ kind: 'repair' });
  }

  async function paintRemove(): Promise<void> {
    await paint({ kind: 'remove' });
  }

  async function paintText(): Promise<void> {
    await paint({ kind: 'text' });
  }

  async function paintArea(step: string, label: string): Promise<void> {
    await paint({ kind: 'area', step, label });
  }

  /** The open photo's area of a step goes: its strokes are an empty list, which undo can bring back. */
  async function clearArea(step: string): Promise<void> {
    const photo = selectedImage;
    if (!photo || settingsLocked) return;
    const target: PaintTarget = { kind: 'area', step, label: '' };
    const key = paintKey(target, photo.id);
    const history = paintHistories[key];
    if (history) {
      paintHistories = { ...paintHistories, [key]: commit(history, []) };
      paintTargets.set(key, { target, id: photo.id });
      await savePaint(target, photo.id);
      return;
    }
    try {
      await api.setStepStrokes(photo.id, step, []);
      await refresh();
    } catch (error) {
      showModal('Could not keep the marks', String(error));
    }
  }

  async function loadPaint(target: PaintTarget, id: string): Promise<void> {
    const key = paintKey(target, id);
    if (paintHistories[key]) return;
    try {
      const strokes = await api.getStepStrokes(id, targetStep(target));
      if (!paintHistories[key])
        paintHistories = { ...paintHistories, [key]: emptyHistory(strokes) };
    } catch (error) {
      void endPainting(false);
      showModal('Could not open the marks', String(error));
    }
  }

  /** Another photo keeps painting on with its own paint; a removed photo or a video ends it. */
  function followPaintedPhoto(id: string, media: readonly MediaItem[]): void {
    if (id === paintingId) return;
    const previous = paintingId;
    if (!id || !media.some((item) => item.id === previous)) {
      void endPainting(false);
      return;
    }
    if (paintTarget && paintSaves.has(paintKey(paintTarget, previous))) {
      void savePaint(paintTarget, previous);
    }
    paintingId = id;
    if (paintTarget) void loadPaint(paintTarget, id);
    if (paintTarget?.kind === 'text') void ensureTextLines(id, textSensitivity);
  }

  function paintChanged(history: PaintHistory): void {
    const id = selectedImage?.id;
    if (!id || !paintTarget) return;
    const key = paintKey(paintTarget, id);
    // Until the host's strokes are in, a change would replace them.
    if (!paintHistories[key]) return;
    const target = paintTarget;
    paintHistories = { ...paintHistories, [key]: history };
    clearTimeout(paintSaves.get(key));
    paintSaves.set(
      key,
      setTimeout(() => void savePaint(target, id), PAINT_SAVE_DELAY),
    );
    paintTargets.set(key, { target, id });
  }

  // Find marks (`dust_find`). The search of a photo is the window's state per photo for the
  // session; paint made while it runs is sent after its answer.
  let searches = idleSearches();
  let findSensitivity = DEFAULT_SENSITIVITY;
  let answeredSearches = new Set<string>();
  const heldSaves = new Set<string>();
  $: findOffered = Boolean(snapshot.engine?.features.includes('dust_find'));
  $: openSearch = selectedImage ? searchOf(searches, selectedImage.id) : searchOf(searches, '');

  // Found lines of text (`text_detect`): kept in memory per photo and sensitivity for the session.
  let textLines = emptyTextLines();
  $: textEntry = (settings.step_stages ?? []).find((selection) => selection.step === TEXT_STEP);
  $: textSensitivity = textSensitivityOf(textEntry);
  $: textOffered = Boolean(
    snapshot.engine?.features.includes(TEXT_MASK_FEATURE) &&
    snapshot.engine?.features.includes(TEXT_DETECT_FEATURE),
  );
  $: openTextSearch = selectedImage
    ? textSearchState(textLines, selectedImage.id, textSensitivity)
    : ({ status: 'idle' } as const);
  $: openTextLines = openTextSearch.status === 'found' ? openTextSearch.result.lines : [];

  async function ensureTextLines(id: string, sensitivity: number, force = false): Promise<void> {
    if (!id || !textOffered) return;
    if (!force && keptTextLines(textLines, id, sensitivity)) return;
    if (textSearchState(textLines, id, sensitivity).status === 'searching') return;
    textLines = startTextSearch(textLines, id, sensitivity);
    try {
      const answer = await api.textDetect(id, sensitivity);
      textLines = answerTextSearch(textLines, id, sensitivity, answer);
    } catch (error) {
      textLines = failTextSearch(textLines, id, sensitivity, String(error));
    }
  }

  function setTextSensitivity(value: number): void {
    const entry = textEntry ?? { step: TEXT_STEP };
    const params = { ...entry.params };
    if (Math.abs(value - DEFAULT_TEXT_SENSITIVITY) <= 0.005) {
      delete params.text_sensitivity;
    } else {
      params.text_sensitivity = value;
    }
    updateSettings({
      step_stages: withStepStage(settings.step_stages, TEXT_STEP, {
        step: TEXT_STEP,
        ...(Object.keys(params).length > 0 ? { params } : {}),
      }),
    });
    if (paintTarget?.kind === 'text' && selectedImage) {
      void ensureTextLines(selectedImage.id, value);
    }
  }

  async function findMarksOpen(): Promise<void> {
    const photo = selectedImage;
    if (!photo || searchOf(searches, photo.id).status === 'searching') return;
    const id = photo.id;
    searches = startSearch(searches, id);
    try {
      const answer = await api.findMarks(id, findSensitivity);
      searches = answerSearch(searches, id, answer);
      answeredSearches = new Set(answeredSearches).add(id);
      await refresh();
    } catch (error) {
      searches = failSearch(searches, id, String(error).replace(/^Error: /, ''));
    }
    // What was painted while it looked goes to the host now.
    const waiting = [...heldSaves].filter((key) => key.endsWith(`|${id}`));
    for (const key of waiting) {
      heldSaves.delete(key);
      const entry = paintTargets.get(key);
      if (entry) void savePaint(entry.target, entry.id);
    }
  }

  // The found marks as a picture, drawn over the photo while painting Dust & scratches. They are
  // fetched when the photo's paint revision changes (a search, Remove found marks) and not again.
  let foundMask = '';
  let foundBoxes: FoundMark[] = [];
  let foundMaskKey = '';
  $: foundKey =
    paintTarget?.kind === 'repair' && selectedImage && (selectedImage.repair_found ?? 0) > 0
      ? `${selectedImage.id}:${selectedImage.repair_rev ?? 0}`
      : '';
  $: if (foundKey !== foundMaskKey) void loadFoundMask(foundKey);

  async function loadFoundMask(key: string): Promise<void> {
    foundMaskKey = key;
    if (!key) {
      foundMask = '';
      foundBoxes = [];
      return;
    }
    try {
      const id = key.slice(0, key.lastIndexOf(':'));
      const [picture, boxes] = await Promise.all([api.getFoundMask(id), api.getFoundMarks(id)]);
      // A late answer for another photo or revision is dropped.
      if (key === foundMaskKey) {
        foundMask = picture ?? '';
        foundBoxes = boxes;
      }
    } catch (error) {
      if (key === foundMaskKey) {
        foundMask = '';
        foundBoxes = [];
      }
      showModal('Could not show the found marks', String(error));
    }
  }

  async function stopFind(): Promise<void> {
    try {
      await api.cancelFindMarks();
    } catch (error) {
      showModal('Could not stop the search', String(error));
    }
  }

  async function clearFound(): Promise<void> {
    const photo = selectedImage;
    if (!photo) return;
    try {
      await api.clearFoundMarks(photo.id);
      await refresh();
    } catch (error) {
      showModal('Could not take the marks off', String(error));
    }
  }

  async function savePaint(target: PaintTarget, id: string): Promise<void> {
    const key = paintKey(target, id);
    // The host takes no paint while it looks for marks on this photo: the strokes wait for it.
    if (searchOf(searches, id).status === 'searching') {
      clearTimeout(paintSaves.get(key));
      paintSaves.delete(key);
      heldSaves.add(key);
      paintTargets.set(key, { target, id });
      return;
    }
    clearTimeout(paintSaves.get(key));
    paintSaves.delete(key);
    paintTargets.delete(key);
    const history = paintHistories[key];
    // A photo taken out of the queue took its paint with it.
    if (!history || !snapshot.media.some((media) => media.id === id)) return;
    try {
      await api.setStepStrokes(id, targetStep(target), history.strokes);
      await refresh();
    } catch (error) {
      showModal('Could not keep the marks', String(error));
    }
  }

  /** Every paint waiting to be sent, whichever target it belongs to. */
  const paintTargets = new Map<string, { target: PaintTarget; id: string }>();

  async function savePaints(): Promise<void> {
    await Promise.all(
      [...paintSaves.keys()].map((key) => {
        const waiting = paintTargets.get(key);
        return waiting ? savePaint(waiting.target, waiting.id) : undefined;
      }),
    );
  }

  async function endPainting(focusValue: boolean): Promise<void> {
    if (!paintTarget) return;
    const ended = targetStep(paintTarget);
    paintTarget = null;
    paintingId = '';
    const saved = savePaints();
    if (ended === EDIT_MASK_STEP && editMasked) {
      flashEditMask();
    }
    if (focusValue) {
      await tick();
      const focusTarget =
        document.querySelector<HTMLElement>(`.composer-tool[data-paints="${ended}"]`) ??
        document.querySelector<HTMLElement>(`.fix-value[data-paints="${ended}"]`) ??
        document.querySelector<HTMLElement>(`.fix-row[data-step="${ended}"] .fix-value`);
      if (ended === EDIT_MASK_STEP) {
        suppressEditMaskFocus = true;
        focusTarget?.focus();
        suppressEditMaskFocus = false;
      } else {
        focusTarget?.focus();
      }
    }
    await saved;
  }

  let cropGuide: number | null = null;

  function showCropGuide(fraction: number | null): void {
    cropGuide = fraction;
  }

  async function seeFixOnPhoto(fix: PatchStepId): Promise<void> {
    if (mainTab === 'compare') {
      mainTab = 'preview';
      await tick();
    }
    page = 'preview';
    previewPane?.showPatchStep(fix);
    // Only a preview that opened remembers the row (a refused one leaves nothing behind).
    if (patchOn) patchOpener = fix;
  }

  let pickingStartFolder = false;
  /** Undefined means no picker is needed; null means the action was cancelled. */
  async function pickStartFolder(): Promise<string | undefined | null> {
    if (settings.output_location !== 'ask' || runBusy) return undefined;
    if (pickingStartFolder) return null;
    pickingStartFolder = true;
    try {
      const sourceFolder = inputFolder(selectedMedia?.path ?? '') || settings.output_directory;
      const intent = startIntent();
      let lastAskFolder = '';
      try {
        lastAskFolder = localStorage.getItem('localsr.lastAskFolder') ?? '';
      } catch {
        /* Storage may be unavailable. */
      }
      const picked = await api.chooseOutputDirectory(lastAskFolder || sourceFolder, true);
      if (settings.output_location !== 'ask' || runBusy || startIntent() !== intent) return null;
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
      showModal('Could not choose the folder', String(error));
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
  ): Promise<boolean> {
    if (!mediaIds && !flushTargetSizeDraft()) return false;
    const settled = await planClient.settled();
    if (settled.status === 'error') return false;
    await tick();
    if (
      expectedSettings &&
      JSON.stringify(snapshot.settings) !== JSON.stringify(expectedSettings)
    ) {
      return false;
    }
    if (movingModels || (!mediaIds && !canQueue) || !selectedMedia || !settings.task) return false;
    const ids = mediaIds ?? queueSelection.map((media) => media.id);
    if (!ids.length) return false;
    if (!mediaIds && !adding && chosenFolder === undefined) {
      const chosen = await pickStartFolder();
      if (chosen === null) return false;
      chosenFolder = chosen;
    }
    downloadedNote = '';
    resumedQueueNote = '';
    clearSavedCopyNote();
    if (settings.task === 'edit') {
      return startEdit(ids, false, launchIds, editPromptOverride, adding, chosenFolder);
    }
    if (exportNeedsExternalFFmpeg(settings, snapshot.capabilities)) {
      ffmpegNotice = { context: 'export', paths: [] };
      return false;
    }
    const input = makeStartInput(
      ids,
      settings.task,
      mediaIds ? ids.length > 1 : settings.batch_mode,
    );
    if (launchIds.length) input.launch_ids = launchIds;
    if (chosenFolder) input.ask_output_directory = chosenFolder;
    rememberedFailureIds = [];
    // Start runs the whole video: the section preview ends.
    sectionOn = false;
    // The host takes no paint once a job waits: what was painted is sent first.
    await savePaints();
    startingJob = true;
    const key = currentKey;
    try {
      measurementAnnouncement.set('');
      await settleSettingsForDestination();
      await api.startJobs(input);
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
        mainTab = 'preview';
        page = 'preview';
      }
      rememberQueued(ids, key);
      await refresh();
      return true;
    } catch (error) {
      if (adding) noteAdd(String(error));
      else showModal('Could not start', String(error));
      return false;
    } finally {
      startingJob = false;
    }
  }

  /** What Start sends for an edit, and what the time estimate asks about. */
  function makeEditInput(
    mediaId: string,
    model: EditModel,
    deviceId: string,
    promptOverride?: string,
  ): StartEditInput {
    const promptText = promptOverride !== undefined ? promptOverride : editPrompt;
    return {
      media_id: mediaId,
      model_id: model.model_id,
      prompt: promptText.trim(),
      runtime_path: editRuntime,
      device: deviceId,
      max_dimension: editSizeFor(settings.edit_max_dimension, editSizeAllowed, editExpertState),
      steps: editStepsFor(settings, model, editSpeedNow, editAddon),
      speed: editSpeedNow ?? 'full',
      seed: settings.edit_seed,
      accepted_terms: Boolean(termsAccepted[model.model_id]),
      output_directory: settings.output_directory,
      edit_text_encoder: editExpertState.textEncoder,
      edit_vae: editExpertState.vae,
      edit_vram_limit_mb: editExpertState.vramLimitMb,
      edit_allow_any_size: editExpertState.allowAnySize,
      edit_allow_over_minimum: editExpertState.allowOverMinimum,
      ...(editReferences.length ? { reference_ids: editReferences.map((ref) => ref.id) } : {}),
    };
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
  ): Promise<boolean> {
    if (!editModel || !editingDevice || !ids.length) return false;
    rememberedFailureIds = [];
    resumedQueueNote = '';
    clearSavedCopyNote();
    startingJob = true;
    const key = currentKey;
    const before = new Set(snapshot.jobs.map((job) => job.id));
    try {
      await savePaints();
      measurementAnnouncement.set('');
      await settleSettingsForDestination();
      await api.startEdit({
        ...makeEditInput(ids[0], editModel, editingDevice.id, promptOverride),
        media_ids: ids,
        ...(chosenFolder ? { ask_output_directory: chosenFolder } : {}),
        ...(launchIds.length ? { launch_ids: launchIds } : {}),
      });
      if (!(rest && editBatch)) {
        editBatch =
          ids.length > 1
            ? {
                key: editBatchKey,
                list: mediaListKey,
                modelId: editModel.model_id,
                mediaIds: ids,
                before,
              }
            : null;
      }
      unpinResults(ids);
      if (!adding) {
        mainTab = 'preview';
        page = 'preview';
      }
      rememberQueued(ids, key);
      await refresh();
      return true;
    } catch (error) {
      if (adding) noteAdd(String(error));
      else showModal('Could not start the edit', String(error));
      return false;
    } finally {
      startingJob = false;
    }
  }

  async function chooseEditRuntime(): Promise<void> {
    const path = await api.chooseEditRuntime().catch((error) => {
      showModal('Could not choose the editing runtime', String(error));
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

  function isEditModelId(modelId: string): boolean {
    return [
      ...snapshot.edit.models,
      ...(snapshot.edit.addons ?? []),
      ...(snapshot.edit.step_models ?? []),
    ].some((model) => model.model_id === modelId);
  }

  function openAnyLicense(modelId: string, part?: string): Promise<void> {
    return attempt('Could not open the link', () =>
      isEditModelId(modelId)
        ? api.openEditLink(modelId, 'license')
        : part === undefined
          ? api.openModelLicense(modelId)
          : api.openModelLicense(modelId, part),
    );
  }

  function openAnySource(modelId: string): Promise<void> {
    return attempt('Could not open the link', () =>
      isEditModelId(modelId) ? api.openEditLink(modelId, 'source') : api.openModelSource(modelId),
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
      ? { jobId: cannotKeepJobId, text: 'Nothing can be kept before the main model starts.' }
      : null;
    try {
      await api.cancelJobsForMedia(mediaId, keepPartial);
      await refresh();
    } catch (error) {
      showModal('Could not cancel', String(error));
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
    requestingCancel = true;
    keepingStoppedPart = keepPartial;
    stoppedNote = '';
    stoppedJobIds = new Set();
    stopCannotKeep = cannotKeepJobId
      ? { jobId: cannotKeepJobId, text: 'Nothing can be kept before the main model starts.' }
      : null;
    discardRuntimePulse();
    try {
      await api.cancelJobs(keepPartial);
      await refresh();
    } catch (error) {
      showModal('Could not cancel', String(error));
    } finally {
      requestingCancel = false;
    }
  }

  async function cancelWork(): Promise<void> {
    if (cancelling || stopPrompt) return;
    // A tile finished since the last pulse counts: it can be kept.
    flushRuntimePulse();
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
          (activeJob?.media_kind === 'image' ? 'this photo' : 'this video'),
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

  async function confirmStopModal(keepPartial: boolean): Promise<void> {
    const prompt = stopPrompt;
    const remember = stopDontAskAgain;
    if (!prompt) return;
    stopPrompt = null;
    stopDontAskAgain = false;
    if (remember) {
      await setPreference('stopped_job_result', keepPartial ? 'keep' : 'discard');
    }
    if (prompt.scope === 'media') {
      await performCancelSelectedImage(prompt.mediaId, keepPartial);
    } else {
      await performCancelWork(keepPartial);
    }
  }

  /** A recipe stage keeps a fix's strength only when it is under Full. */
  function strengthParams(selection: FixStageSelection): { params?: { strength: number } } {
    const strength = strengthOf(selection);
    return strength < 1 ? { params: { strength } } : {};
  }

  /** An Edit recipe: the six settings that decide the picture, never Expert, Save to or hardware. */
  function buildEditRecipe(id: string, name: string): Recipe {
    return {
      id,
      name,
      task: 'edit',
      // Read only by LocalSR 0.6 and earlier, which apply and save them when the recipe is
      // chosen there: a new install's values, with FP32 as they know no `auto`. The host stores
      // these whatever is sent.
      model_id: '',
      output_scale: 4,
      tile_size: 256,
      halo: 32,
      precision: 'fp32',
      safe_memory: false,
      output_format: 'png',
      edit_prompt: editPrompt.trim(),
      edit_model_id: settings.edit_model_id,
      ...(editSpeedNow ? { edit_speed: editSpeedNow } : {}),
      edit_steps: settings.edit_steps,
      edit_max_dimension: settings.edit_max_dimension,
      edit_seed: settings.edit_seed,
    };
  }

  function buildRecipe(id: string, name: string): Recipe | undefined {
    if (!settings.task) return undefined;
    if (settings.task === 'edit') return buildEditRecipe(id, name);
    // The fixes that run before the model; a fix without a model has nothing to keep.
    const recipeFixPrefix = (
      usingTemporalVideo ? [] : restoring ? imageFixes.slice(0, -1) : imageFixes
    ).filter((selection) => selection.model_id);
    const recipeStepStages = activeStepStages(settings, usingTemporalVideo).map(
      ({ selection }) => ({
        step: selection.step,
        ...(selection.model_id ? { model_id: selection.model_id } : {}),
        ...(selection.params && Object.keys(selection.params).length > 0
          ? { params: structuredClone(selection.params) }
          : {}),
      }),
    );
    return {
      id,
      name,
      task: settings.task,
      ...(settings.task === 'video' ? { video_task: videoTask } : {}),
      model_id: settings.selected_model_id,
      output_scale: restoring ? 1 : settings.output_scale,
      ...(settings.task === 'upscale' && !restoring && settings.target_size
        ? { target_size: settings.target_size }
        : {}),
      tile_size: settings.tile_size,
      halo: settings.halo,
      precision: settings.precision,
      safe_memory: settings.safe_memory,
      video_model_id: settings.selected_video_model_id,
      custom_model_path:
        settings.selected_model_id === '__custom__' &&
        settings.custom_model_path.toLowerCase().endsWith('.safetensors')
          ? settings.custom_model_path
          : '',
      output_format: settings.output_format,
      output_bit_depth: settings.output_bit_depth ?? 8,
      preserve_metadata: settings.preserve_metadata,
      jpeg_quality: settings.jpeg_quality,
      deflicker: settings.deflicker,
      deflicker_window: settings.deflicker_window,
      video_container: settings.video_container,
      video_codec: settings.video_codec ?? 'auto',
      video_hdr_mode: settings.video_hdr_mode ?? 'tone_map',
      video_target_resolution: settings.video_target_resolution ?? 0,
      video_low_memory: settings.video_low_memory ?? true,
      video_crf: settings.video_crf,
      video_interpolation: settings.video_interpolation ?? 'off',
      video_interpolation_order: settings.video_interpolation_order ?? 'after_upscale',
      video_slow_motion: slowMotionApplies(settings, usingTemporalVideo),
      video_clean_audio: Boolean(settings.video_clean_audio),
      video_audio_model: settings.video_audio_model ?? '',
      quality: activeQuality,
      content: settings.content,
      fixes: settings.fixes.filter((fix) => fix !== 'faces'),
      ...(recipeStepStages.length > 0 ? { step_stages: recipeStepStages } : {}),
      stages: noRestoreModel
        ? []
        : [
            ...recipeFixPrefix.map((selection) => ({
              kind: fixStageKind(
                snapshot.catalog.models.find((model) => model.model_id === selection.model_id),
                selection.fix,
              ),
              model_id: selection.model_id,
              fix: selection.fix,
              ...strengthParams(selection),
            })),
            {
              kind: restoring
                ? ('restore' as const)
                : settings.task === 'video'
                  ? ('video' as const)
                  : ('upscale' as const),
              model_id:
                settings.task === 'video' && usingTemporalVideo
                  ? settings.selected_video_model_id
                  : settings.selected_model_id,
              // Kandinsky ImageSR's creativity is saved with the model, at every level.
              ...(chosenPhotoModel
                ? { params: { [CREATIVITY_PARAM]: creativityOf(settings.primary_params) } }
                : {}),
              // Restore's model is its last fix.
              ...(restoring && imageFixes.length
                ? {
                    fix: imageFixes[imageFixes.length - 1].fix,
                    ...strengthParams(imageFixes[imageFixes.length - 1]),
                  }
                : {}),
            },
          ],
    };
  }

  async function addRecipe(): Promise<void> {
    const name = recipeName.trim() || `My Recipe ${snapshot.recipes.length + 1}`;
    const recipe = buildRecipe(crypto.randomUUID(), name);
    if (!recipe) return;
    try {
      await api.saveRecipe(recipe);
    } catch (error) {
      showModal('Could not save the recipe', String(error));
      return;
    }
    recipeName = '';
    recipeEditorOpen = false;
    lastAppliedRecipeId = recipe.id;
    await refresh();
  }

  // The recipe applied last in this session; Update offers to save the changes back to it.
  let lastAppliedRecipeId = '';
  $: updatableRecipe = snapshot.recipes.find(
    (recipe) => recipe.id === lastAppliedRecipeId && !activeRecipeIds.has(recipe.id),
  );

  async function updateRecipe(): Promise<void> {
    const target = updatableRecipe;
    if (!target) return;
    const recipe = buildRecipe(target.id, target.name);
    if (!recipe || (target.task === 'video') !== (recipe.task === 'video')) return;
    try {
      await api.saveRecipe(recipe);
    } catch (error) {
      showModal('Could not save the recipe', String(error));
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
    recipeEditorOpen = true;
    await tick();
    document.querySelector<HTMLInputElement>('.enhance-pane .recipe-input input')?.focus();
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
        ),
      )
      .map((recipe) => recipe.id),
  );

  function applyRecipe(recipe: Recipe): void {
    if (refusedWhileLocked()) return;
    if (selectedMedia && (recipe.task === 'video') !== (selectedMedia.kind === 'video')) {
      showModal(
        'Recipe does not match this media',
        `Select a ${recipe.task === 'video' ? 'video' : 'photo'} before applying “${recipe.name}”.`,
      );
      return;
    }
    upscalerBeforeSameSize = '';
    lastAppliedRecipeId = recipe.id;
    const patch = recipeSettingsPatch(recipe, snapshot, settings);
    if (patch.task && patch.task !== 'video') lastImageTask = patch.task;
    sessionPicks = picksOfRecipe({ ...settings, ...patch });
    updateSettings({
      ...patch,
      recipe_recent: recordUse(snapshot.settings.recipe_recent, recipe.id),
    });
    termsAccepted = {};
    if (recipe.task === 'edit' && !settingsLocked) setEditPrompt(recipe.edit_prompt ?? '');
  }

  /**
   * Replace the instruction. While the field is on screen this goes through its own editing,
   * so ⌘Z brings the old text back, as with a prompt example; before the task was Edit there
   * is no field yet and the value is set directly.
   */
  function setEditPrompt(text: string): void {
    const field = document.querySelector<HTMLTextAreaElement>('textarea.edit-prompt');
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

  function applyWorkflow(workflow: Workflow): void {
    if (refusedWhileLocked()) return;
    if (selectedMedia && (workflow.media === 'video') !== (selectedMedia.kind === 'video')) {
      showModal(
        'Workflow does not match this media',
        `Select a ${workflow.media === 'video' ? 'video' : 'photo'} before using “${workflow.name}”.`,
      );
      return;
    }
    upscalerBeforeSameSize = '';
    // A workflow is not a stored recipe, so Update has nothing to save it back to.
    lastAppliedRecipeId = '';
    const patch = workflowSettings(workflow, snapshot, settings);
    if (patch.task && patch.task !== 'video') lastImageTask = patch.task;
    sessionPicks = NO_PICKS;
    updateSettings({
      ...patch,
      recipe_recent: recordUse(snapshot.settings.recipe_recent, workflow.id),
    });
    termsAccepted = {};
  }

  async function duplicateWorkflow(workflow: Workflow): Promise<string | undefined> {
    if (snapshot.recipes.length >= 100) return undefined;
    const taken = snapshot.recipes.some(
      (recipe) => recipe.name.trim().toLowerCase() === workflow.name.toLowerCase(),
    );
    const name = taken ? duplicateName(workflow.name, snapshot.recipes) : workflow.name;
    const recipe = workflowRecipe(workflow, snapshot, settings, crypto.randomUUID(), name);
    try {
      await api.saveRecipe(recipe);
      if (api.isTauri()) await refresh();
      else snapshot = { ...snapshot, recipes: [...snapshot.recipes, recipe] };
      return recipe.id;
    } catch (error) {
      showModal('Could not save the recipe', String(error));
      return undefined;
    }
  }

  async function consumeLaunchIntents(): Promise<void> {
    if (!api.isTauri()) return;
    if (handlingLaunchIntents || startingRequest) {
      queuedLaunchIntake = true;
      return;
    }
    handlingLaunchIntents = true;
    try {
      while (!startingRequest) {
        queuedLaunchIntake = false;
        const intents = await api.takeLaunchIntents();
        if (!intents.length) break;
        // Each request on its own: one that fails does not drop the others.
        for (const intent of intents) {
          try {
            await applyLaunchIntent(intent);
          } catch (error) {
            showModal('Could not open requested media', errorMessageText(error));
          }
        }
      }
    } catch (error) {
      showModal('Could not open requested media', errorMessageText(error));
    } finally {
      handlingLaunchIntents = false;
      if (queuedLaunchIntake && !startingRequest) {
        queuedLaunchIntake = false;
        void consumeLaunchIntents();
      } else if (pendingRequests.length || pendingAutoStartIds.length) {
        void maybeAutoStart();
      }
    }
  }

  async function applyLaunchIntent(intent: LaunchIntent): Promise<void> {
    if (intent.refused) {
      showModal('Request not taken', intent.refused);
      return;
    }
    if (intent.untrusted_run_file) {
      const requestId = intent.untrusted_request_id;
      if (!requestId || !intent.files.length) {
        showModal(
          'Request file opened',
          'This request file does not carry LocalSR’s plugin token, and lists no eligible local photos. Nothing was added or started.',
        );
        return;
      }
      showModal(
        'Add photos from external request file?',
        `This request file does not carry LocalSR’s plugin token. Nothing has been opened or started, and any output folder or progress file in it was ignored.\n\nOnly approve if you expect LocalSR to read all ${intent.files.length} path${intent.files.length === 1 ? '' : 's'} listed below:`,
      );
      modalDetails = [...intent.files];
      modalConfirm = {
        label: intent.files.length === 1 ? 'Add photo' : 'Add photos',
        primary: true,
        cancel: () => {
          void api.dismissUntrustedLaunchRequest(requestId).catch(() => {});
        },
        run: async () => {
          try {
            const approvedIds = await api.approveUntrustedLaunchRequest(requestId);
            mainTab = 'preview';
            page = 'preview';
            await refresh();
            if (approvedIds.length) {
              try {
                // The square keeps the photo it shows.
                if (!patchOn) {
                  await api.selectMedia(approvedIds[0]);
                  await refresh();
                }
              } catch {
                // The photos were added; the list shows them.
              }
              if (!workLocked) ensureTaskMatchesSelection();
            } else {
              showModal(
                'No photos were added',
                'None of the paths in this request file were eligible local photo files.',
              );
            }
          } catch (error) {
            showModal('Could not add photos from request file', String(error));
          }
        },
      };
      return;
    }
    const previousIds = new Set(snapshot.media.map((media) => media.id));
    // The host names the items it added or found for the request's files: their paths in the
    // list are canonical and need not be spelled as the request spelled them.
    let addedIds: string[] = [];
    if (intent.files.length) {
      // A signed request file's files go through the host's photos-only, launch-bound path.
      addedIds = intent.from_request_file
        ? await api.addRequestMedia(intent.files, intent.launch_id ?? undefined)
        : await api.addMedia(intent.files, false);
      mainTab = 'preview';
      page = 'preview';
      await refresh();
    }
    const added = snapshot.media.filter((media) => !previousIds.has(media.id));
    const requested = intent.files.length
      ? snapshot.media.filter((media) => addedIds.includes(media.id))
      : added;
    // A photo that is only opened stays in the list while a square is open: the square keeps the
    // photo it shows. A launch that starts its files has them run, which ends the square anyway.
    if (requested.length && !(patchOn && !intent.auto_start)) {
      await api.selectMedia(requested[0].id);
      await refresh();
    }

    // Native/file-manager launches must reconcile persisted task state even
    // when the caller did not provide a preset. Otherwise a newly opened
    // photo could leave the disabled Video card selected (and vice versa).
    if (!workLocked || intent.preset || intent.recipe) {
      ensureTaskMatchesSelection();
      await tick();
      if (intent.preset) applyPreset(intent.preset);
      if (intent.recipe) {
        const requested = snapshot.recipes.find(
          (recipe) => recipe.name.toLocaleLowerCase() === intent.recipe?.toLocaleLowerCase(),
        );
        if (!requested) {
          showModal('Recipe not found', `No saved recipe named “${intent.recipe}” exists.`);
          // A request file's own start is dropped; other requests keep theirs.
          if (!intent.launch_id) continueWithoutAutoStart();
          return;
        }
        applyRecipe(requested);
      }
      await api.saveSettings(snapshot.settings);
    }

    if (!intent.auto_start) return;
    // A request whose files could not be added starts nothing, never what is selected now.
    const candidates = intent.files.length
      ? requested
      : settings.batch_mode
        ? runnableMedia
        : selectedMedia
          ? [selectedMedia]
          : [];
    if (!candidates.length) {
      showModal('Nothing to start', 'The launch request did not contain compatible media.');
      return;
    }
    if (new Set(candidates.map((media) => media.kind)).size > 1) {
      showModal(
        'Mixed media needs two runs',
        'Images and videos use different tasks. They were added safely; choose one media type and start it from LocalSR.',
      );
      return;
    }
    if (candidates.length > 1 && !workLocked) {
      updateSettings({ batch_mode: true });
      await tick();
      await api.saveSettings(snapshot.settings);
    }
    if (intent.launch_id) {
      pendingRequests = [
        ...pendingRequests,
        {
          mediaIds: candidates.map((media) => media.id),
          launchId: intent.launch_id,
          settings: structuredClone(snapshot.settings),
          editPrompt,
        },
      ];
      void maybeAutoStart();
      return;
    }
    stagedAutoStartIds = Array.from(
      new Set([...stagedAutoStartIds, ...candidates.map((media) => media.id)]),
    );
    if (stagedAutoStartIds.length > 1 && !settings.batch_mode) {
      updateSettings({ batch_mode: true });
    }
    if (autoStartTimer) clearTimeout(autoStartTimer);
    // File managers may forward a multi-selection as several rapid launches.
    // Debouncing collects them into one native queue transaction.
    autoStartTimer = setTimeout(() => {
      autoStartTimer = undefined;
      pendingAutoStartIds = [...new Set([...pendingAutoStartIds, ...stagedAutoStartIds])];
      stagedAutoStartIds = [];
      void maybeAutoStart();
    }, 300);
  }

  /**
   * Whether `ids` can start now: `wait` (not yet), `missing` (not all in the list), `drop` (they
   * cannot start; the reason is shown) or `ready`.
   */
  function autoStartVerdict(ids: string[]): 'wait' | 'missing' | 'drop' | 'ready' {
    if (
      snapshot.capabilities.system_ram_total === 0 &&
      !snapshot.capabilities.devices.some((device) => device.id === snapshot.settings.device_id)
    )
      return 'wait';
    const media = snapshot.media.filter((item) => ids.includes(item.id));
    if (media.length !== ids.length) return 'missing';
    if (media.some((item) => item.probe_status === 'pending')) return 'wait';
    if (media.some((item) => item.probe_status === 'failed')) {
      if (!ffmpegNotice) {
        showModal(
          'Could not inspect requested media',
          'At least one file could not be read, so automatic processing was cancelled.',
        );
      }
      return 'drop';
    }
    if (new Set(media.map((item) => item.kind)).size > 1) {
      showModal(
        'Mixed media needs two runs',
        'Images and videos use different tasks. They remain in the media list; choose one type and start it from LocalSR.',
      );
      return 'drop';
    }
    if (media.some((item) => (settings.task === 'video') !== (item.kind === 'video'))) {
      showModal(
        'Task does not match the requested media',
        'The files remain in LocalSR. Choose a compatible task or recipe, then start them manually.',
      );
      return 'drop';
    }
    const ready =
      media.every((item) => item.probe_status === 'ready') &&
      snapshot.runtime.worker === 'ready' &&
      !snapshot.runtime.active_job_id &&
      Boolean(settings.task) &&
      modelReady &&
      hdrModelCompatible &&
      fixesReady &&
      interpolationReady &&
      stepsReady;
    return ready ? 'ready' : 'wait';
  }

  async function maybeAutoStart(): Promise<void> {
    await tick();
    if (movingModels || handlingLaunchIntents || startingRequest) return;
    if (pendingAutoStartIds.length) {
      const verdict = autoStartVerdict(pendingAutoStartIds);
      if (verdict === 'drop') pendingAutoStartIds = [];
      if (verdict !== 'ready') return;
      const mediaIds = [...pendingAutoStartIds];
      pendingAutoStartIds = [];
      await start(mediaIds);
      return;
    }
    if (!pendingRequests.length) return;
    // Lock settings and incoming launch intake for the entire restore -> verdict -> start
    // transition so no concurrent launch or UI edit can swap settings mid-start.
    const request = pendingRequests[0];
    const busyWithOtherWork =
      startingJob ||
      movingModels ||
      Boolean(snapshot.runtime.active_job_id) ||
      snapshot.jobs.some((job) => job.status === 'queued' || job.status === 'starting');
    if (
      JSON.stringify(snapshot.settings) !== JSON.stringify(request.settings) &&
      busyWithOtherWork
    ) {
      return;
    }
    startingRequest = true;
    let shouldReenterAutoStart = false;
    try {
      let restored = false;
      if (JSON.stringify(snapshot.settings) !== JSON.stringify(request.settings)) {
        updateSettings(request.settings);
        restored = true;
      }
      if (request.settings.task === 'edit' && editPrompt !== request.editPrompt) {
        editPrompt = request.editPrompt;
        restored = true;
      }
      if (restored) await tick();
      const verdict = autoStartVerdict(request.mediaIds);
      if (verdict === 'wait') return;
      pendingRequests = pendingRequests.slice(1);
      shouldReenterAutoStart = true;
      if (verdict === 'ready') {
        await start(
          request.mediaIds,
          [request.launchId],
          request.settings.task === 'edit' ? request.editPrompt : undefined,
          request.settings,
        );
      }
    } finally {
      startingRequest = false;
      if (queuedLaunchIntake) {
        queuedLaunchIntake = false;
        void consumeLaunchIntents();
      } else if (shouldReenterAutoStart) {
        void maybeAutoStart();
        void consumeLaunchIntents();
      }
    }
  }

  function continueWithoutAutoStart(): void {
    pendingAutoStartIds = [];
    stagedAutoStartIds = [];
    if (autoStartTimer) clearTimeout(autoStartTimer);
  }

  async function handleNativeMenuAction(action: string): Promise<void> {
    // A dialog takes the input until it is answered; only Cancel, which ends work, still acts.
    if (
      (modalTitle ||
        stopPrompt ||
        reportOpen ||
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
          await api.openOutputDirectory();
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
            showModal('Cannot start yet', startBlockReason);
            break;
          }
          if (settingsWrites !== writesBefore) await tick();
          if (canStart) await start();
          else if (canPrepare) await prepareAndStart();
          else showModal('Cannot start yet', startBlockReason);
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
          previewPane?.fitView();
          break;
        case 'view.actual':
          previewPane?.actualSize();
          break;
        case 'view.compare-original':
          previewPane?.setComparisonView('original');
          break;
        case 'view.compare-split':
          previewPane?.setComparisonView('split');
          break;
        case 'view.compare-enhanced':
          previewPane?.setComparisonView('enhanced');
          break;
        case 'view.previous-result':
          stepResult('older');
          break;
        case 'view.next-result':
          stepResult('newer');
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
        case 'help.report-problem':
          await showReport();
          break;
        case 'app.settings':
          openSettings('general');
          break;
        case 'app.updates':
          updateDialogOpen.set(true);
          break;
      }
    } catch (error) {
      showModal('Native action failed', String(error));
    }
  }

  function showPerformance(): void {
    void refreshCrashReports();
    showModal(
      'Performance & Diagnostics',
      'Live values come from the isolated inference worker. Temperature is shown only when a supported backend reports it.',
      'performance',
    );
  }

  async function showIntegrations(): Promise<void> {
    try {
      integration = await api.integrationStatus();
      showModal('System Integrations', integration.summary, 'integrations');
    } catch (error) {
      showModal('System Integrations', String(error));
    }
  }

  async function changeIntegrations(install: boolean): Promise<void> {
    try {
      integration = install ? await api.installIntegrations() : await api.uninstallIntegrations();
      modalMessage = integration.summary;
    } catch (error) {
      modalMessage = String(error);
    }
  }

  async function copyDiagnostics(): Promise<void> {
    try {
      diagnostics = await api.diagnosticSummary();
      await navigator.clipboard.writeText(diagnostics);
      showModal(
        'Diagnostics copied',
        'Private file paths and media names were intentionally omitted.',
      );
    } catch (error) {
      showModal('Diagnostics', diagnostics || String(error));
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
          activeDownload ||
          inflightDownloads.has(model.model_id)
        )
          return;
        benchmarkDownloadId = model.model_id;
        let request: Promise<void> | undefined;
        try {
          request = api.downloadModel(model.model_id, false);
          inflightDownloads.set(model.model_id, request);
          await request;
          setBenchmarkAdded([...new Set([...benchmarkAddedIds, model.model_id])]);
          await refresh();
          await tick();
        } catch (error) {
          if (!benchmarkCancelled && !String(error).includes('download cancelled')) {
            benchmarkError =
              downloadFailures[model.model_id]?.reason === 'offline'
                ? 'Could not reach the model server. Check your connection, or a firewall or antivirus that blocks it.'
                : `Could not download ${model.name}. Check your connection.`;
          }
          return;
        } finally {
          if (request && inflightDownloads.get(model.model_id) === request)
            inflightDownloads.delete(model.model_id);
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
      let modelSpeeds = true;
      let kandinsky = false;
      try {
        modelSpeeds = localStorage.getItem('localsr.benchmark.model-speeds') !== 'false';
        kandinsky = localStorage.getItem('localsr.benchmark.kandinsky') === 'true';
      } catch {
        /* Use the defaults when storage is unavailable. */
      }
      await api.startBenchmark(undefined, {
        model_speeds: modelSpeeds,
        kandinsky: modelSpeeds && kandinsky,
      });
      await refresh();
    } catch (error) {
      benchmarkError = `Benchmark could not start: ${String(error)}`;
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
      activeDownload ||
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
          activeDownload ||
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
          benchmarkRemovalMessage = `Could not remove ${model.name}. Try again.`;
          return;
        }
      }
      if (freed) {
        benchmarkRemovalMessage = `Removed. ${formatBytes(freed)} freed.`;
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
    try {
      await navigator.clipboard.writeText(JSON.stringify(snapshot.latest_benchmark, null, 2));
      modalMessage =
        'Benchmark JSON copied. The result stays on this computer unless you share it.';
    } catch (error) {
      modalMessage = `Could not copy benchmark JSON: ${String(error)}`;
    }
  }

  async function exportBenchmark(): Promise<void> {
    try {
      if (await api.exportBenchmark()) {
        modalMessage =
          'Benchmark JSON exported. Results stay on this computer unless you share them.';
      }
    } catch (error) {
      modalMessage = `Could not export benchmark JSON: ${String(error)}`;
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
      showModal(
        'Settings are locked',
        'Wait for the running job to finish, then select FFmpeg under Settings → Storage.',
      );
      return;
    }
    snapshot = { ...snapshot, settings: { ...snapshot.settings, external_ffmpeg_path: path } };
    settingsWrites += 1;
    try {
      if (api.isTauri()) await api.saveSettings(snapshot.settings);
    } catch (error) {
      showModal('Could not save settings', String(error));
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

  function showModal(
    title: string,
    message: string,
    kind: 'message' | 'performance' | 'integrations' = 'message',
  ): void {
    const replacedCancel = modalConfirm?.cancel;
    modalTitle = title;
    modalMessage = message;
    modalDetails = [];
    modalKind = kind;
    // A new dialog replaces a question that was open, answers included.
    modalConfirm = null;
    replacedCancel?.();
    // The button that had the keyboard may go with the dialog it replaces.
    void tick().then(() => {
      if (modalElement && !modalElement.contains(document.activeElement))
        (modalElement.querySelector<HTMLElement>('[data-autofocus]') ?? modalElement).focus();
    });
  }

  /** Runs a host call the user asked for; a refusal opens the dialog the drop and menu paths use. */
  async function attempt(title: string, run: () => Promise<unknown>): Promise<void> {
    try {
      await run();
    } catch (error) {
      showModal(title, String(error));
    }
  }

  /** Saves a copy of the shown result under a chosen name and folder via the native save panel. */
  async function saveResultAs(): Promise<void> {
    if (!canSaveResultAs || savingResultCopy) return;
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
      showModal('Could not save the copy', String(error));
    } finally {
      savingResultCopy = false;
    }
  }

  /** The result on screen becomes an input: it is added (or found) on the host and selected here. */
  async function useResultAsInput(): Promise<void> {
    let id: string;
    try {
      id = await api.useResultAsInput(selectedOutputPath);
    } catch (error) {
      showModal('Could not use the result as input', String(error));
      return;
    }
    await refresh();
    ensureTaskMatchesSelection();
    mainTab = 'preview';
    await mediaQueue?.showInput(id);
  }

  async function retryEngine(): Promise<void> {
    retryingEngine = true;
    try {
      await attempt('Could not restart the engine', () => api.retryEngine());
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
    modalKind = 'message';
    diagnostics = '';
    integration = null;
    onCancel?.();
  }

  /** Clear removes the list entries only, so it asks first and says what stays. */
  function askClearMedia(): void {
    const count = snapshot.media.length;
    if (count === 0 || snapshot.runtime.active_job_id) return;
    const titleFor = (n: number) => `Clear all ${n} ${n === 1 ? 'item' : 'items'} from the list?`;
    showModal(
      titleFor(count),
      'This removes them from the Inputs and Outputs lists and clears the current preview. The files on disk, including saved outputs, are not deleted.',
    );
    modalConfirm = {
      label: 'Clear',
      titleFor,
      run: () =>
        attempt('Could not clear the list', async () => {
          await api.clearMedia();
          await refresh();
        }),
    };
  }

  const outputTotal = () => compareGroups.reduce((n, group) => n + group.outputs.length, 0);

  /** Clear in Outputs empties the list of results only; the files stay where they are. */
  function askClearOutputs(): void {
    const count = outputTotal();
    if (count === 0 || snapshot.runtime.active_job_id) return;
    const titleFor = (n: number) =>
      `Clear all ${n} ${n === 1 ? 'output' : 'outputs'} from the list?`;
    showModal(titleFor(count), 'The files stay in their folders; only the list is emptied.');
    modalConfirm = {
      label: 'Clear',
      titleFor,
      countOf: outputTotal,
      run: () =>
        attempt('Could not clear the outputs', async () => {
          await api.clearResults();
          setComparePicks([]);
          unpinResults(snapshot.media.map((media) => media.id));
          await refresh();
          await loadBulkHistories(bulkKey);
        }),
    };
  }

  async function confirmModal(): Promise<void> {
    const confirm = modalConfirm;
    resetModal(false);
    await confirm?.run();
  }

  function closeFromBackdrop(event: MouseEvent): void {
    if (event.target === event.currentTarget) closeModal();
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
  }

  function openWorkflows(): void {
    recipesLibraryGroup = 'recommended';
    recipesLibraryOpen = true;
  }

  function closeRecipesLibrary(): void {
    recipesLibraryOpen = false;
    void tick().then(() => document.querySelector<HTMLButtonElement>('.recipes-trigger')?.focus());
  }

  function togglePinRecipe(id: string): void {
    updateSettings({ recipe_pins: togglePin(snapshot.settings.recipe_pins, id) });
  }

  async function duplicateRecipe(recipe: Recipe): Promise<string | undefined> {
    if (snapshot.recipes.length >= 100) return undefined;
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
      showModal('Could not save the recipe', String(error));
      return undefined;
    }
  }

  async function renameRecipe(recipe: Recipe, name: string): Promise<boolean> {
    const trimmed = name.trim().slice(0, 60);
    if (!trimmed) return false;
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
      showModal('Could not save the recipe', String(error));
      return false;
    }
  }

  async function deleteRecipe(recipeId: string): Promise<boolean> {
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
      showModal('Could not delete the recipe', String(error));
      return false;
    }
  }

  const enhanceActions: EnhancePanelActions = {
    setTask,
    updateSettings,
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
    useSuggestion: async (planId) => {
      try {
        await api.useSuggestion(planId);
      } catch (error) {
        if (
          (error instanceof Error ? error.message : String(error)) ===
          'The photo or the settings changed.'
        )
          await refresh();
        throw error;
      }
    },
    undoSuggestion: api.undoSuggestion,
    previewSuggestion: (plan) => void previewSuggestion(plan),
    dismissSuggestion: () => {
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
    paintText: () => void paintText(),
    paintArea: (step, label) => void paintArea(step, label),
    clearArea: (step) => void clearArea(step),
    paintEditMask: () => {
      if (paintTarget && targetStep(paintTarget) === EDIT_MASK_STEP) {
        void endPainting(true);
      } else {
        void paintArea(EDIT_MASK_STEP, 'Edit');
      }
    },
    clearEditMask: () => void clearArea(EDIT_MASK_STEP),
    showEditMask,
    addEditReferences: () => void addEditReferences(),
    removeEditReferences: (ids) => void removeEditReferences(ids),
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
    chooseEditRuntime,
    retryOnCpu,
    chooseModelFolder,
    resetModelFolder,
    chooseInAdvanced,
    useDefaultsForSession,
    chooseOutput,
    openSettings,
    refreshCapabilities: async () => {
      try {
        await api.refreshCapabilities();
        return true;
      } catch (error) {
        showModal('Could not refresh the hardware', String(error));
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
    editBlockReason,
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
    downloadFailures,
    canOpenTrials,
    canTryOthers,
    customModelNeedsOptIn,
    licenseReviewModel,
    preparing,
    hasNothingToRun,
    nothingToRunReason,
    temporalUnavailableReason,
    chosenPhotoModel,
    photoModelReason,
    fixPlanSupported,
    downloads,
    flashVideo,
    videoMemoryEngine,
    selectedMemory,
    outputDimensions,
    lastFailure: failureBelongsElsewhere ? '' : lastFailure,
    acceleratorFailure: !failureBelongsElsewhere && acceleratorFailure,
    interpolationSupported,
    patchLink: patchLinkOffer,
    suggestionPreviewing: Boolean(suggestionPick && patchOn),
    startSeconds: settings.task === 'edit' ? $editSeconds : $startSeconds,
    startAnswer: settings.task === 'edit' ? $editAnswer : $startAnswer,
    estimateScope:
      settings.task === 'edit' && editWanted
        ? { kind: 'edit', input: { ...editWanted.input, media_ids: editWanted.mediaIds } }
        : startWanted
          ? { kind: 'start', media_ids: startWanted.mediaIds, input: startWanted.input }
          : null,
    costCount: estimateSelection.length,
    repairFacts,
    removeFacts,
    textFacts,
    areaFacts,
    editMasked,
    editMaskPainting: Boolean(paintTarget && targetStep(paintTarget) === EDIT_MASK_STEP),
    editMaskBounds,
    editSeveral: queueSelection.length > 1,
    editReferences,
    editDropCount: canDropEditReference ? dropPathsCount : 0,
    editDropping: canDropEditReference && droppingOverComposer,
    patchOffered: Boolean(
      settings.task !== 'edit' && !shownView.singleFrame && patchAvailable && patchMedia,
    ),
    patchShown: patchOn,
    patchBlocked: patchJobBusy,
    patchEmpty: patchPlan.length === 0 && !suggestionPick,
    contentAuto,
    contentAutoReason,
    compactLayout,
  };
</script>

<svelte:window on:pointerdown={previewMenuPointerDown} on:keydown={previewMenuKeyDown} />

<svelte:head
  ><title>{selectedMedia ? `${selectedMedia.name} — LocalSR` : 'LocalSR'}</title></svelte:head
>

<div
  class="app-shell"
  class:booting
  class:mac={isMac}
  class:queue-timing-visible={Boolean(queueEta)}
  class:status-extra={Boolean(hardwareNote || hardwareHint || allBlockedNote || savedCopyNote)}
  style={`--ui-scale:${settings.interface_scale / 100}`}
>
  <span class="visually-hidden" role="status" aria-label="Estimate measurement" aria-live="polite"
    >{$measurementAnnouncement}</span
  >
  {#if settings.appearance === 'christmas' && (settings.festive_snow ?? true)}
    <div class="festive-snow" aria-hidden="true"></div>
  {/if}
  <!-- Only narrow windows need a bar: it switches between the panes that no longer fit side by side. -->
  <header class="toolbar" data-tauri-drag-region>
    <nav class="compact-nav view-switch pane-tabs" aria-label="Workspace">
      <button class:active={page === 'media'} on:click={() => (page = 'media')}
        >Media <span>{snapshot.media.length}</span></button
      >
      <button class:active={page === 'preview'} on:click={() => (page = 'preview')}>Viewer</button>
      <button class:active={page === 'enhance'} on:click={() => (page = 'enhance')}>Enhance</button>
    </nav>
    {#if compactLayout}
      <button
        type="button"
        class="button icon-only top-settings-btn toolbar-settings-btn"
        aria-label="Settings"
        aria-keyshortcuts={detectPlatform() === 'macos' ? 'Meta+,' : 'Control+,'}
        title={detectPlatform() === 'macos' ? 'Settings (⌘,)' : 'Settings (Ctrl+,)'}
        on:click={() => openSettings('general')}
      >
        <svg
          aria-hidden="true"
          xmlns="http://www.w3.org/2000/svg"
          width="15"
          height="15"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="1.8"
          stroke-linecap="round"
          stroke-linejoin="round"
          ><circle cx="12" cy="12" r="3" /><path
            d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33h.08a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82v.08a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1Z"
          /></svg
        >
      </button>
    {/if}
  </header>

  <UpdatePanel
    processing={workLocked || inflightMediaIds.size > 0 || Boolean(activeDownload)}
    portableFolder={snapshot.portable?.folder_name ?? ''}
  />
  <WelcomeNotice
    anonymousUpdateCount={settings.anonymous_update_count ?? false}
    checkAtLaunch={settings.check_updates_at_launch ?? true}
  />

  <div class="top-notices">
    <UpdateNotice
      bind:visible={updateNoticeVisible}
      processing={workLocked || inflightMediaIds.size > 0 || Boolean(activeDownload)}
      portableFolder={snapshot.portable?.folder_name ?? ''}
    />
    {#if !updateNoticeVisible}
      {#if engineOffer}
        <EngineRecommendationCard
          offer={engineOffer}
          download={snapshot.engines?.download ?? {
            stage: 'idle',
            backend: '',
            engine_id: '',
            downloaded: 0,
            total: 0,
          }}
          processing={workLocked || inflightMediaIds.size > 0 || Boolean(activeDownload)}
          error={engineError}
          onDownload={() => void downloadEngine(engineOffer.backend)}
          onCancel={() => void cancelEngineDownload()}
          onDismiss={() => void dismissGpuDownloadNotice()}
        />
      {:else if settings.privacy_choice_made !== false && snapshot.gpu_download_notice && !settings.gpu_download_notice_dismissed}
        <GpuDownloadNotice
          message={snapshot.gpu_download_notice}
          onOpenDownloadPage={() =>
            attempt('Could not open the download page', () => api.openDownloadPage())}
          onDismiss={() => void dismissGpuDownloadNotice()}
        />
      {/if}
      {#if settings.privacy_choice_made !== false && snapshot.linux_menu_offer && !settings.linux_menu_prompt_dismissed}
        <LinuxMenuNotice
          busy={linuxMenuBusy}
          onAdd={() => void acceptLinuxMenu()}
          onDismiss={() => void dismissLinuxMenu()}
        />
      {/if}
    {/if}
  </div>
  <main class="workspace">
    <MediaQueue
      bind:this={mediaQueue}
      groups={compareGroups}
      thumbnailsActive={!booting &&
        snapshot.runtime.worker === 'ready' &&
        !snapshot.runtime.active_job_id}
      {requestThumbnail}
      picks={comparePicks}
      togglePick={(pick) => setComparePicks(toggleSlot(comparePicks, pick, snapshot.media))}
      clearPicks={() => setComparePicks([])}
      clearOutputs={askClearOutputs}
      shown={shownPick}
      {showResult}
      openCompare={() => {
        if (comparePicks.length < 2) return;
        mainTab = 'compare';
        page = 'preview';
        // The panel, the header and Start describe the selected file, so it must be the
        // one being compared.
        const first = comparePicks[0].media_id;
        if (selectedMedia?.id !== first) void selectQueueMedia(first, false);
      }}
      compareActive={mainTab === 'compare'}
      historyError={bulkHistoryError}
      items={snapshot.media}
      jobs={snapshot.jobs}
      activeJobId={snapshot.runtime.active_job_id}
      activeProgress={snapshot.runtime.progress}
      {activeJobSteps}
      {stepNameSettings}
      engineJobIds={snapshot.runtime.active_batch_job_ids ?? emptyBatchJobIds}
      compactHidden={page !== 'media'}
      scopeWarning={Boolean(selectedMedia) && !mediaMatchesTask}
      {scopeHint}
      {benchmarkRunning}
      {inflightMediaIds}
      {selectQueueMedia}
      {addFiles}
      {addFolder}
      locked={workLocked}
      removeMedia={async (id) => {
        if (
          beingWorkedOn(
            snapshot.jobs,
            id,
            snapshot.runtime.active_batch_job_ids ?? emptyBatchJobIds,
          )
        ) {
          showModal('Could not remove the item', CANNOT_REMOVE);
          return;
        }
        await attempt('Could not remove the item', async () => {
          if (settings.task && settings.task !== 'video') lastImageTask = settings.task;
          await api.removeMedia(id);
          histories = without(histories, id);
          historyFailures = without(historyFailures, id);
          pairChoices = without(pairChoices, id);
          await refresh();
          ensureTaskMatchesSelection();
        });
      }}
      clearMedia={askClearMedia}
    />

    <div class="main-area" class:compact-hidden={page !== 'preview'}>
      {#snippet paneTabs()}
        <div
          bind:this={mainTabs}
          class="view-switch pane-tabs"
          role="tablist"
          tabindex="-1"
          aria-label="Main pane"
          on:keydown={mainTabKey}
        >
          <button
            role="tab"
            aria-selected={mainTab === 'preview'}
            tabindex={mainTab === 'preview' ? 0 : -1}
            class:active={mainTab === 'preview'}
            on:click={() => (mainTab = 'preview')}>Preview</button
          >
          <button
            role="tab"
            aria-selected={mainTab === 'compare'}
            tabindex={mainTab === 'compare' ? 0 : -1}
            class:active={mainTab === 'compare'}
            disabled={mainTab === 'preview' && comparePicks.length < 2}
            title={mainTab === 'preview' && comparePicks.length < 2
              ? 'Tick two outputs to compare'
              : undefined}
            on:click={() => (mainTab = 'compare')}>Compare</button
          >
        </div>
      {/snippet}
      {#if mainTab === 'compare'}
        {#if compareRequestError}<div class="compare-request-error" role="alert">
            {compareRequestError}
          </div>{/if}
        <ComparePane
          items={compareItems}
          engineBusy={videoEngineBusy}
          generation={snapshot.runtime.compare?.generation ?? 0}
          requestRegions={(generation, regions) =>
            api.isTauri() ? api.requestCompareRegions(generation, regions) : Promise.resolve()}
          clearRegions={() => (api.isTauri() ? api.clearCompareRegions() : Promise.resolve())}
          layout={compareLayout}
          setLayout={(layout) => (compareLayout = layout)}
          swapItems={(first, second) => setComparePicks(swapSlots(comparePicks, first, second))}
          removeItem={(key) =>
            setComparePicks(comparePicks.filter((pick) => pickKey(pick) !== key))}
          close={() => (mainTab = 'preview')}
          viewerBackground={snapshot.settings.viewer_background ?? 'checker'}
          setViewerBackground={(value) => void setPreference('viewer_background', value)}
          useWebgl={snapshot.settings.video_compare_webgl ?? true}
          asTab
        >
          <svelte:fragment slot="tabs">{@render paneTabs()}</svelte:fragment>
        </ComparePane>
      {:else}
        <PreviewPane
          bind:this={previewPane}
          bind:liveFrame
          viewerBackground={snapshot.settings.viewer_background ?? 'checker'}
          setViewerBackground={(value) => void setPreference('viewer_background', value)}
          useWebgl={snapshot.settings.video_compare_webgl ?? true}
          editing={settings.task === 'edit'}
          processing={Boolean(
            activeJobMediaId &&
            selectedMedia?.id === activeJobMediaId &&
            !(selectedMedia.kind === 'video' && videoChoice.pinned),
          )}
          {videoEngineBusy}
          {cropGuide}
          painting={paintingRepair}
          paintTarget={paintTarget ?? { kind: 'repair' }}
          paintHistory={openPaint}
          peekMask={peekEditMask}
          peekStrokes={editMaskStrokes}
          editMaskStrokes={editMasked ? editMaskStrokes : []}
          paintSize={paintBrush}
          onPaint={paintChanged}
          onPaintSize={(size) => {
            paintBrush = size;
            if (paintTarget) paintBrushes = { ...paintBrushes, [targetStep(paintTarget)]: size };
          }}
          onPaintDone={() => void endPainting(true)}
          {findOffered}
          found={foundMask}
          foundMarks={foundBoxes}
          findFound={selectedImage?.repair_found ?? 0}
          findStatus={openSearch.status}
          findMany={openSearch.many}
          findMessage={openSearch.message}
          findSearched={selectedImage ? answeredSearches.has(selectedImage.id) : false}
          {findSensitivity}
          onFindSensitivity={(value) => (findSensitivity = value)}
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
          {removeMethod}
          removeBlocked={removeFillBlocked}
          onRemoveMethod={chooseRemoveMethod}
          removeModelMissing={removeGan && !removeGan.installed
            ? formatBytes(removeGan.size_bytes)
            : ''}
          onRemovePreview={removePreviewOffered ? () => void previewRemoval() : undefined}
          {removePreviewBlocked}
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
          videoFps={(completedVideoOutput && videoResult?.output_fps) || selectedMedia?.fps || 0}
          loadingLabel={pairLoadingLabel}
          comparisonNote={comparisonNote || sequenceNote || videoPatchMotionNote}
          showLiveTiles={selectedMedia?.kind === 'video' ? !videoChoice.pinned : !choice.pinned}
          comparisonError={selectedComparisonError}
          {completedVideoOutput}
          slowResult={Boolean(completedVideoOutput) &&
            isSlowMotionResult(videoResult, selectedMedia)}
          {stabilisedVideoResult}
          {videoResultId}
          compactHidden={page !== 'preview'}
          addFiles={() => void addFiles()}
          {openWorkflows}
          dropping={filesDragging && !(canDropEditReference && droppingOverComposer)}
          {sectionOffered}
          sectionBlocked={otherJobBusy}
          {sectionState}
          sectionClip={sectionOpenClip}
          onSectionRun={() => void startSection()}
          onSectionStop={() => void stopSection()}
          sectionEmpty={hasNothingToRun}
          sectionShown={sectionOn}
          setSectionShown={(shown) => {
            if (shown && patchOn) closePatch();
            sectionOn = shown;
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
          patch={patchAnswerA}
          patchB={patchCompare ? patchAnswerB : null}
          {patchPending}
          {patchCompare}
          bind:patchSide
          {useCandidate}
          {patchPlan}
          {patchDownloadSize}
          {patchEstimateSeconds}
          patchEmptyReason={nothingToRunReason}
          {patchBackTo}
          patchBack={() => void backToPatchRow()}
          patchOpenEnhanceOffered={compactLayout}
          patchOpenEnhance={() => (page = 'enhance')}
          patchMoved={(mediaId, region) => (patchRegions = { ...patchRegions, [mediaId]: region })}
          {patchFrame}
          patchFrameChanged={(mediaId, frame) =>
            (patchFrames = { ...patchFrames, [mediaId]: frame })}
          {updatePatch}
          downloadPatchModel={() => void downloadPatchModel()}
          hidePatchToggle={!compactLayout}
          hideSectionToggle={!compactLayout}
          tabs={paneTabs}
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
      bind:inspectorScroll
      bind:failureNote
    />
  </main>

  <footer class="status-bar">
    <div class="status-copy">
      <i class:working={Boolean(snapshot.runtime.active_job_id)}></i>
      <div>
        <strong
          >{booting
            ? 'Starting'
            : cancelling && snapshot.runtime.active_job_id
              ? 'Stopping…'
              : saving
                ? 'Saving the result'
                : snapshot.runtime.active_job_id
                  ? activeStepTitle || snapshot.runtime.status_title
                  : downloadStatus
                    ? `${downloadStatus.title} · ${Math.round(downloadStatus.percent)}%`
                    : !preparing && downloadFailureLine
                      ? downloadFailureLine.title
                      : effectiveStatusTitle}{snapshot.runtime.active_job_id &&
          snapshot.runtime.progress > 0 &&
          !saving &&
          !cancelling
            ? ` · ${Math.round(snapshot.runtime.progress)}%`
            : ''}{queuedCount ? ` · ${queuedCount} queued` : ''}</strong
        ><span
          class="status-detail"
          role={activityDetail
            ? 'status'
            : !snapshot.runtime.active_job_id &&
                !downloadStatus &&
                !preparing &&
                downloadFailureLine
              ? 'alert'
              : downloadedNote
                ? 'status'
                : undefined}
          title={booting
            ? undefined
            : snapshot.runtime.active_job_id
              ? activityDetail ||
                visibleStoppedNote ||
                idleSummary ||
                runningStatusDetail ||
                undefined
              : downloadStatus || preparing
                ? downloadStatus?.names || undefined
                : downloadFailureLine
                  ? downloadFailureLine.tooltip || undefined
                  : downloadedNote ||
                    visibleStoppedNote ||
                    idleSummary ||
                    effectiveStatusDetail ||
                    undefined}
          >{#if booting}Starting the engine…{:else if snapshot.runtime.active_job_id}{activityDetail ||
              visibleStoppedNote ||
              idleSummary ||
              runningStatusDetail}{:else if downloadStatus || preparing}{downloadDetailText}{:else if downloadFailureLine}{downloadFailureLine.detail}{#if !downloadFailureLine.inPlan}{' '}<button
                class="link-button"
                type="button"
                on:click={() => openLibrary('browse', undefined, downloadFailureLine.modelId)}
                >Open library</button
              >{/if}{:else}{downloadedNote ||
              visibleStoppedNote ||
              idleSummary ||
              effectiveStatusDetail}{/if}</span
        >
        {#if snapshot.runtime.active_job_id && downloadStatus}<span
            class="status-note"
            title={downloadStatus.detail || undefined}
            >{downloadStatus.count === 1
              ? `Also downloading ${downloadStatus.title.slice('Downloading '.length)}`
              : `Also downloading ${downloadStatus.count} models`} · {Math.round(
              downloadStatus.percent,
            )}%</span
          >{/if}
        {#each snapshot.runtime.output_fallbacks ?? [] as fallback}<span
            class="status-note"
            role="status">{fallback.message}</span
          >{/each}
        {#if folderScanNote}<span class="status-note" role="status">{folderScanNote}</span>{/if}
        {#if resumedQueueNote}<span class="status-note" role="status">{resumedQueueNote}</span>{/if}
        {#if addNote}<span class="status-note" role="status">{addNote}</span>{/if}
        {#if skippedUnreadableNote}<span class="status-note">{skippedUnreadableNote}</span>{/if}
        {#if allBlockedNote}<span class="status-note" role="status" title={allBlockedNote}
            >{allBlockedNote}</span
          >{/if}
        {#if savedCopyNote}<span
            class="status-note"
            role="status"
            title={`Saved a copy as ${savedCopyNote}`}
            >Saved a copy as {savedCopyNote}{' '}<button
              class="link-button"
              type="button"
              title={`Show it in ${fileManagerName(systemPlatform())}`}
              on:click={() => attempt('Could not show the saved copy', () => api.revealSavedCopy())}
              >Show</button
            ></span
          >{/if}
        {#if settings.low_priority}<span class="status-note">Low priority</span>{/if}
        {#if hardwareNote}<span class="status-note" title={hardwareNote}>{hardwareNote}</span>{/if}
        {#if hardwareHint}<span class="status-note" title={hardwareHint.text}
            >{hardwareHint.text}
            {#if hardwareHint.downloads}<button
                class="link-button"
                type="button"
                on:click={() =>
                  attempt('Could not open the download page', () => api.openDownloadPage())}
                >Download page</button
              >{/if}</span
          >{/if}
        {#if queueEta && !saving && !cancelling}<span
            class="queue-eta"
            title={nextQueueEstimate
              ? timeText(nextQueueEstimate, { form: 'line' }).title
              : 'Approximate timings from measured jobs with the same model and settings. Model loading and export can change the estimate.'}
          >
            Current item: {shownEta.current === null ? 'measuring…' : `≈ ${shownEta.current}`} · Whole
            queue: {shownEta.queue === null
              ? `measuring ${queueEta.unknownItems} item${queueEta.unknownItems === 1 ? '' : 's'}…`
              : `≈ ${shownEta.queue}`}
          </span><span class="queue-next"
            >Next: {queueEta.nextName} · {shownEta.next === null
              ? 'time not yet measured'
              : `≈ ${shownEta.next}`}</span
          >{/if}
      </div>
    </div>
    {#if livePreviewWarning}<span class="inline-warning preview-warning" role="status"
        >Preview warning: {livePreviewWarning} Processing continues normally.</span
      >{/if}
    {#if snapshot.runtime.active_job_id}<Progress
        class="progress"
        edge="top"
        sheen
        label="Job progress"
        value={snapshot.runtime.progress / 100}
      />{:else if downloadStatus}<Progress
        class="progress"
        edge="top"
        label="Download progress"
        value={downloadStatus.percent / 100}
        valueText={[
          `${Math.round(downloadStatus.percent)}%`,
          downloadStatus.detail.replace(/ · /g, ', '),
        ]
          .filter(Boolean)
          .join(', ')}
      />{/if}
    <div class="status-actions">
      {#if snapshot.runtime.engine_retry}<button
          class="button"
          disabled={retryingEngine}
          title="Start the inference engine again"
          on:click={() => void retryEngine()}>Try again</button
        >{/if}
      {#if resultActionsVisible}<button
          class="button"
          title={`Show ${selectedOutputName} in its folder`}
          on:click={() =>
            attempt('Could not show the result', () => api.revealResult(selectedOutputPath))}
          >{resultActions.reveal}</button
        ><button
          class="button"
          title={`Open ${selectedOutputName}`}
          on:click={() =>
            attempt('Could not open the result', () => api.openResult(selectedOutputPath))}
          >{resultActions.open}</button
        >{#if canSaveResultAs}<button
            class="button"
            disabled={savingResultCopy}
            aria-busy={savingResultCopy ? 'true' : undefined}
            title={`Save a copy of ${selectedOutputName} under another name or in another folder`}
            on:click={() => void saveResultAs()}>{savingResultCopy ? 'Saving…' : 'Save as…'}</button
          >{/if}<button
          class="button result-last"
          title="Add this result to Inputs so it can be processed again"
          on:click={() => void useResultAsInput()}>Use as input</button
        >{/if}
      {#if snapshot.runtime.active_job_id || queueStuck}
        <!-- The button stays for the whole run, so the bar keeps its width (EQ-2). -->
        {#if addLabel.pair}<button
            type="button"
            class="button queue-more"
            disabled={addSingleDisabled}
            title={addSingleTitle}
            on:click={() => void addToQueue(false)}>Add this one</button
          ><button
            type="button"
            class="button primary queue-more"
            disabled={!canAddMore}
            title={addMoreTitle}
            on:click={() => void addToQueue(true)}>{addLabel.rest}</button
          >{:else}<button
            type="button"
            class="button primary queue-more"
            disabled={addSingleDisabled}
            title={addSingleTitle}
            on:click={() => void addToQueue(false)}>Add to queue</button
          >{/if}
        {#if canCancelSelectedImage}
          <button
            class="button"
            disabled={cancelling || cancellingImage}
            title={selectedIsRunning
              ? "Cancel this file's queued runs and stop its running one. Other files stay queued; finished results stay."
              : 'Cancel the queued runs of the selected file. The running file and the rest of the queue go on.'}
            on:click={() => void cancelSelectedImage()}
            >{!selectedIsRunning
              ? 'Take selected out of queue'
              : selectedMedia?.kind === 'video'
                ? 'Cancel runs for this file'
                : 'Cancel runs for this photo'}</button
          >
        {/if}
        <button class="button danger" disabled={cancelling} on:click={cancelWork}
          >{cancelling ? 'Stopping…' : inflightJobCount > 1 ? 'Cancel queue' : 'Cancel'}</button
        >
      {:else if preparing}
        <button
          class="button danger start"
          title="Stops the download. What is already downloaded is kept, and the next download continues from there."
          on:click={() => void cancelPreparation()}
          >{preparingCancelled
            ? 'Cancelling…'
            : Math.max(activeDownloads.length, preparingPendingIds.length) > 1
              ? 'Cancel downloads'
              : 'Cancel download'}</button
        >
      {:else}
        {#if downloadStatus}<button
            class="button"
            title="Stops the download. What is already downloaded is kept, and the next download continues from there."
            on:click={() => void cancelAllDownloads()}
            >{cancellingDownloads
              ? 'Cancelling…'
              : activeDownloads.length > 1
                ? 'Cancel downloads'
                : 'Cancel download'}</button
          >{/if}
        {#if squareOffered || sectionOffer || anyPreviewOn}
          <span class="pop-anchor" bind:this={previewMenuAnchor}>
            <button
              bind:this={previewMenuBtn}
              type="button"
              class="button foot-preview-btn"
              class:active={anyPreviewOn}
              aria-pressed={bothPreviewsOffered && !anyPreviewOn ? undefined : anyPreviewOn}
              aria-haspopup={bothPreviewsOffered && !anyPreviewOn ? 'menu' : undefined}
              aria-expanded={bothPreviewsOffered && !anyPreviewOn ? previewMenuOpen : undefined}
              disabled={footPreviewDisabled}
              title={footPreviewTitle}
              on:click={() => void clickFootPreview()}
            >
              <span>{anyPreviewOn ? 'Preview on' : 'Preview'}</span>
              {#if bothPreviewsOffered && !anyPreviewOn}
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
            {#if previewMenuOpen && bothPreviewsOffered && !anyPreviewOn}
              <div class="pop above preview-menu" role="menu" aria-label="Preview options">
                <button
                  type="button"
                  role="menuitem"
                  disabled={squareDisabled}
                  title={squareDisabledReason || undefined}
                  on:click={() => {
                    previewMenuOpen = false;
                    void openSquarePreview();
                  }}
                >
                  <span>Square on this frame</span>
                  <kbd>P</kbd>
                </button>
                <button
                  type="button"
                  role="menuitem"
                  disabled={sectionDisabled}
                  title={sectionDisabledReason || undefined}
                  on:click={() => {
                    previewMenuOpen = false;
                    void openSectionPreview();
                  }}
                >
                  <span>A few seconds of video</span>
                  <kbd>⇧P</kbd>
                </button>
              </div>
            {/if}
          </span>
        {/if}
        {#if scopeChoice}
          <button
            type="button"
            class="button start scope-one"
            disabled={!canStartOne && !canPrepareOne}
            title={oneTitle ||
              (!canStartOne && !canPrepareOne ? startBlockReason : '') ||
              undefined}
            on:click={() => void startScope(false)}
            >Only this one{settings.output_location === 'ask' ? '…' : ''}</button
          >
          <button
            type="button"
            class="button start"
            class:primary={!offerEditRest}
            disabled={!canStartAll && !canPrepareAll}
            title={allTitle || (!canStartAll && !canPrepareAll ? allBlockReason : '') || undefined}
            on:click={() => void startScope(true)}
            >{canPrepareAll
              ? `Download ${formatBytes(downloads.bytes)}, then ${allPhrase}`
              : allPhrase.charAt(0).toUpperCase() + allPhrase.slice(1)}{settings.output_location ===
            'ask'
              ? '…'
              : ''}</button
          >
          {#if offerEditRest}
            <button
              type="button"
              class="button primary start"
              disabled={!canStartRest}
              title={canStartRest
                ? `Edits the ${editBatchLeft.length === 1 ? 'photo' : `${editBatchLeft.length} photos`} of the last batch that ${editBatchLeft.length === 1 ? 'has' : 'have'} no result yet, with this instruction and seed ${settings.edit_seed}.`
                : startBlockReason}
              on:click={() => void startEditRest()}
              >Edit the other {editBatchLeft.length}{settings.output_location === 'ask'
                ? '…'
                : ''}</button
            >
          {/if}
        {:else if canPrepare}
          <button
            type="button"
            class="button primary start"
            title={singleHint || undefined}
            on:click={() => void prepareAndStart()}
            >{`Download ${formatBytes(downloads.bytes)}, then ${startVerb}`}{settings.output_location ===
            'ask'
              ? '…'
              : ''}</button
          >
        {:else if startAfterOffer && (!batchLabel || queueSelection.length)}
          <button
            type="button"
            class="button primary start"
            aria-pressed={Boolean(startAfterDownload)}
            title={startAfterDownload
              ? 'Starts by itself when the download is done. Press again to not start.'
              : 'The model is downloading. Press to start by itself when it is done.'}
            on:click={armStartAfterDownload}
            >{startAfterDownload
              ? 'Starts when downloaded'
              : `${startVerb === 'start video' ? 'Start video' : startVerb.charAt(0).toUpperCase() + startVerb.slice(1)} when downloaded${settings.output_location === 'ask' ? '…' : ''}`}</button
          >
        {:else if !batchLabel || queueSelection.length}
          <button
            type="button"
            class="button primary start"
            disabled={!canStart}
            title={singleHint || (!canStart ? startBlockReason : '') || undefined}
            on:click={() => start()}
            >{settings.task === 'video'
              ? 'Start selected video'
              : settings.task === 'denoise' || startVerb === 'restore'
                ? 'Restore selected'
                : settings.task === 'edit'
                  ? 'Edit selected'
                  : 'Upscale selected'}{settings.output_location === 'ask' ? '…' : ''}</button
          >
        {/if}
      {/if}
    </div>
  </footer>
</div>

{#if libraryOpen}
  <ModelLibrary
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
    {downloadErrors}
    {downloadFailures}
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
    tryOnLabel={selectedMedia?.kind === 'video' ? 'Try on this frame' : 'Try on this photo'}
    tryOnPhotoOpen={Boolean(patchMedia)}
    useVideoForJob={useVideoModelForJob}
    usePhotoForJob={usePhotoModelForJob}
    rememberFix={rememberFixModel}
    forgetFix={forgetFixModel}
    {useEditModel}
    setEditSpeed={(speed) => updateSettings({ edit_speed: speed })}
    pin={pinPreset}
    download={(model, accepted) => runDownload(model, accepted ?? false)}
    importFile={(model, accepted) => runDownload(model, accepted)}
    remove={removeModel}
    chooseCustom={chooseCustomModel}
    {selectCustomModel}
    {renameCustomModel}
    openCustomEdit={() => (customEditOpen = true)}
    openLicense={openAnyLicense}
    openSource={openAnySource}
    openExampleSource={api.openExampleSource}
    loadSpeeds={api.modelSpeeds}
    jobPhoto={libraryContext.slot !== 'browse' &&
    selectedMedia?.kind === 'image' &&
    selectedMedia.width > 0 &&
    selectedMedia.height > 0
      ? { width: selectedMedia.width, height: selectedMedia.height }
      : undefined}
  />
{/if}

{#if recipesLibraryOpen}
  <RecipesLibrary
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
  />
{/if}

{#if settingsOpen}
  <SettingsSheet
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
    {linuxMenuBusy}
    portable={snapshot.portable ?? null}
    setPreference={(name, value) => void setPreference(name, value)}
    updateSettings={updateDefaults}
    {chooseModelFolder}
    {resetModelFolder}
    clearCache={askClearCache}
    loadCacheSize={() => void loadCacheSize()}
    loadDataFolder={() => void refresh()}
    revealDataFolder={() => attempt('Could not show the data folder', () => api.revealDataFolder())}
    refreshCapabilities={async () => {
      try {
        await api.refreshCapabilities();
        return true;
      } catch (error) {
        showModal('Could not refresh the hardware', String(error));
        return false;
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
    close={() => (customEditOpen = false)}
  />
{/if}

{#if ffmpegNotice}
  <FFmpegNotice
    context={ffmpegNotice.context}
    mediaNames={mediaNamesFor(ffmpegNotice.paths)}
    systemCodecs={systemCodecs(snapshot.capabilities)?.label ?? ''}
    container={settings.video_container ?? 'mp4'}
    onSelected={useExternalFFmpeg}
    onClose={() => (ffmpegNotice = null)}
  />
{/if}

{#if crashNotice && settings.crash_reports && !reportOpen && !booting && settings.privacy_choice_made !== false}
  <div class="modal-backdrop" role="presentation">
    <div
      class="modal"
      role="dialog"
      aria-modal="true"
      aria-labelledby="crash-title"
      tabindex="-1"
      use:modal={() => (crashNotice = false)}
    >
      <h2 id="crash-title">LocalSR quit unexpectedly last time.</h2>
      <p>
        A crash report is stored on this computer. Review it before choosing whether to open an
        issue.
      </p>
      <div class="modal-actions">
        <button class="button" on:click={discardCrash}>Don't send</button>
        <button class="button primary" on:click={reviewCrash}>Review report…</button>
      </div>
    </div>
  </div>
{/if}

{#if reportOpen}
  <div class="modal-backdrop" role="presentation">
    <div
      class="modal"
      role="dialog"
      aria-modal="true"
      aria-labelledby="report-title"
      tabindex="-1"
      use:modal={closeReport}
    >
      <h2 id="report-title">Report a problem</h2>
      <p>
        This opens a new GitHub issue in your browser. Nothing is sent until you submit it there.
      </p>
      <label>What happened?<textarea maxlength="400" bind:value={reportHappened}></textarea></label>
      <p>
        <label
          ><input type="checkbox" bind:checked={reportIncludeDiagnostics} /> Include diagnostics</label
        >
      </p>
      {#if reportIncludeDiagnostics}<details open={!!reviewedCrash}>
          <summary>Preview diagnostics</summary><textarea readonly value={reportDiagnostics}
          ></textarea>
        </details>{/if}
      {#if reportMessage}<p role="status">{reportMessage}</p>{/if}
      <div class="modal-actions">
        <button class="button" on:click={closeReport}>Cancel</button><button
          class="button"
          disabled={reportLoading}
          on:click={openReport}>Open GitHub Issue</button
        >
      </div>
    </div>
  </div>
{/if}

{#if engineDialogOpen && snapshot.engines?.supported && !snapshot.engines.managed_by_store}
  <EngineManagerDialog
    engines={snapshot.engines}
    processing={workLocked || inflightMediaIds.size > 0 || Boolean(activeDownload)}
    actionBusy={engineActionBusy}
    refreshingCatalog={engineRefreshingCatalog}
    errorMessage={engineError}
    errorBackend={engineErrorBackend}
    errorAction={engineErrorAction}
    verifiedBackend={engineVerifiedBackend}
    onClose={() => {
      engineDialogOpen = false;
      engineError = '';
      engineErrorBackend = '';
      engineErrorAction = '';
      engineVerifiedBackend = '';
    }}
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
  <!-- svelte-ignore a11y_no_static_element_interactions a11y_click_events_have_key_events -->
  <div
    class="modal-backdrop"
    role="presentation"
    on:click={(event) => {
      if (event.target === event.currentTarget) closeStopModal();
    }}
  >
    <div
      class="modal stop-modal"
      role="dialog"
      aria-modal="true"
      aria-labelledby="stop-modal-title"
      tabindex="-1"
      use:modal={closeStopModal}
    >
      <h2 id="stop-modal-title">Stop {stopPrompt.fileName}?</h2>
      <p class="modal-message">{stopPromptBody}</p>
      <label class="stop-dont-ask">
        <input type="checkbox" bind:checked={stopDontAskAgain} />
        <span>Don't ask again</span>
      </label>
      <div class="modal-actions">
        <button type="button" class="button" on:click={() => void confirmStopModal(false)}
          >Discard</button
        >
        <button
          type="button"
          class="button primary"
          data-autofocus
          on:click={() => void confirmStopModal(true)}>Keep finished part</button
        >
      </div>
    </div>
  </div>
{/if}

{#if modalTitle}
  <div class="modal-backdrop" role="presentation" on:click={closeFromBackdrop}>
    <div
      class="modal"
      class:performance-modal={modalKind === 'performance'}
      role="dialog"
      aria-modal="true"
      aria-labelledby="modal-title"
      tabindex="-1"
      bind:this={modalElement}
      use:modal={closeModal}
    >
      <h2 id="modal-title">{modalTitle}</h2>
      <p class="modal-message">{modalMessage}</p>
      {#if modalDetails.length}
        <ul class="modal-path-list" aria-label="Candidate photo paths">
          {#each modalDetails as detail}
            <li>{detail}</li>
          {/each}
        </ul>
      {/if}
      {#if modalKind === 'performance'}
        <section class="crash-reports-panel" aria-label="Crash reports">
          {#if !settings.crash_reports}
            <div class="crash-reports-row">
              <span>Crash reports are off. Turn them on in Settings.</span>
              <button
                type="button"
                class="button"
                on:click={() => {
                  closeModal();
                  openSettings('privacy');
                }}>Open Settings</button
              >
            </div>
          {/if}
          <div class="crash-reports-row">
            <span>Stored crash reports: {crashReports.length}</span>
            <div class="crash-reports-actions">
              <button class="button" disabled={!crashReports.length} on:click={reviewCrash}
                >Review</button
              >
              <button class="button" disabled={!crashReports.length} on:click={removeAllCrashes}
                >Delete all</button
              >
            </div>
          </div>
        </section>
        <section class="benchmark-panel" aria-labelledby="benchmark-title">
          <div class="benchmark-heading">
            <div>
              <span class="eyebrow">Benchmark v3</span>
              <h3 id="benchmark-title">CPU & GPU Benchmarks</h3>
            </div>
            <span class="benchmark-private">On this computer until shared</span>
          </div>
          <p class="benchmark-intro">
            Measures every available processor side by side on your downloaded Quick and Best
            Quality preset models, plus a built-in CPU cleanup pass. You can also run and compare
            scores in{' '}
            <button
              type="button"
              class="link-button"
              on:click={() => {
                closeModal();
                openSettings('benchmark');
              }}>Settings › Benchmark</button
            >.
          </p>

          <div class="benchmark-actions">
            <button
              class="button primary"
              disabled={benchmarkRunning
                ? cancelling
                : benchmarkSetup !== 'idle' || Boolean(benchmarkStartBlockReason)}
              title={benchmarkStartBlockReason ||
                (benchmarkMissingPresets.length
                  ? `Downloads ${benchmarkMissingPresets.map((entry) => entry.model.name).join(', ')} for the test.`
                  : undefined)}
              on:click={() => (benchmarkRunning ? cancelWork() : runBenchmark())}
              >{cancelling && benchmarkRunning
                ? 'Cancelling…'
                : benchmarkRunning
                  ? 'Cancel Benchmark'
                  : benchmarkError && benchmarkMissingPresets.length
                    ? 'Try again'
                    : benchmarkMissingPresets.length
                      ? `Download ${formatBytes(benchmarkMissingPresets.reduce((sum, entry) => sum + entry.model.size_bytes, 0))}, then run`
                      : 'Run Benchmark'}</button
            >
            {#if benchmarkMissingPresets.length && benchmarkInstalledPresets.length && !benchmarkRunning && benchmarkSetup === 'idle'}
              <button
                class="link-button"
                disabled={Boolean(benchmarkStartBlockReason)}
                title={`Runs the short test with ${benchmarkInstalledPresets.map((entry) => entry.model.name).join(', ')}.`}
                on:click={() => runBenchmark(true)}>Run with what is installed</button
              >
            {/if}
            {#if snapshot.latest_benchmark}<button
                class="button"
                disabled={benchmarkRunning}
                on:click={copyBenchmark}>Copy JSON</button
              ><button class="button" disabled={benchmarkRunning} on:click={exportBenchmark}
                >Export JSON…</button
              >{/if}
          </div>
          {#if benchmarkDownloadId}
            <p role="status">
              Downloading {benchmarkPresetModels.find(
                (entry) => entry.model.model_id === benchmarkDownloadId,
              )?.model.name ?? benchmarkDownloadId}… {Math.round(
                downloadMap.get(benchmarkDownloadId)?.progress ?? 0,
              )}%
            </p>
            <button class="button compact" on:click={cancelBenchmarkDownload}
              >Cancel download</button
            >
          {/if}
          {#if benchmarkError}<p class="error-message" role="alert">{benchmarkError}</p>{/if}
          {#if !benchmarkRunning && benchmarkStartBlockReason}<p role="status">
              {benchmarkStartBlockReason}
            </p>{/if}
          {#if snapshot.latest_benchmark && !benchmarkRunning && benchmarkAddedModels.length}
            <p>
              Downloaded for this test: {benchmarkAddedModels.map((model) => model.name).join(', ')} ({formatBytes(
                benchmarkAddedModels.reduce((sum, model) => sum + model.size_bytes, 0),
              )}).
              <button
                class="link-button"
                disabled={benchmarkDownloadView.removalBusy}
                title={benchmarkDownloadView.removalBusy
                  ? 'Finish or cancel the current work first.'
                  : 'Quick and Best use these models. If you remove them, LocalSR downloads them again when you upscale.'}
                on:click={removeBenchmarkModels}>Remove them</button
              >
              ·
              <button class="link-button" on:click={() => setBenchmarkAdded([])}>Keep</button>
            </p>
          {/if}
          {#if benchmarkRemovalMessage}<p role="status">{benchmarkRemovalMessage}</p>{/if}
          {#if benchmarkRunning}
            <div class="benchmark-running-card" role="status" aria-live="polite">
              <div>
                <strong>{snapshot.runtime.status_title}</strong><b
                  >{Math.round(snapshot.runtime.progress)}%</b
                >
              </div>
              <span>{snapshot.runtime.status_detail}</span>
              <Progress
                class="benchmark-progress"
                gap="9px"
                label={`Benchmark ${Math.round(snapshot.runtime.progress)}%`}
                value={snapshot.runtime.progress / 100}
              />
            </div>
          {/if}

          <p class="setting-desc">
            Live benchmark tiles are in <button
              type="button"
              class="link-button"
              on:click={() => openSettings('benchmark')}>Settings › Benchmark</button
            >.
          </p>

          {#if snapshot.latest_benchmark && !benchmarkRunning}
            {#if snapshot.latest_benchmark.workload_version.startsWith('localsr-benchmark-v3')}
              <div class:unstable={!snapshot.latest_benchmark.stable} class="benchmark-hero">
                <div class="benchmark-score-block">
                  <div class="benchmark-score-label">
                    <span>Recommended device</span>
                    <span
                      class:unstable={!snapshot.latest_benchmark.stable}
                      class="benchmark-status-pill"
                    >
                      {snapshot.latest_benchmark.stable
                        ? '● Stable result'
                        : snapshot.latest_benchmark.cv_percent == null
                          ? '● Consistency unmeasured'
                          : '● Unstable result'}
                    </span>
                  </div>
                  {#if snapshot.latest_benchmark.recommended_device_name && snapshot.latest_benchmark.recommended_device_seconds_per_input_mp != null}
                    <div class="benchmark-score-value">
                      <strong
                        >{snapshot.latest_benchmark.recommended_device_seconds_per_input_mp.toFixed(
                          1,
                        )}</strong
                      >
                      <span>s / input MP</span>
                    </div>
                    <p>
                      {snapshot.latest_benchmark.recommended_device_name} · {benchmarkOneMpExample(
                        snapshot.latest_benchmark.recommended_device_seconds_per_input_mp,
                        snapshot.latest_benchmark.scale || 4,
                      )}
                    </p>
                  {:else}
                    <div class="benchmark-score-value text-score">
                      <strong>No verified device</strong>
                    </div>
                    <p>No device matched the CPU output within the accuracy threshold.</p>
                  {/if}
                </div>

                <div class="benchmark-comparison">
                  <span>Recommended CPU threads</span>
                  <strong>{snapshot.latest_benchmark.recommended_cpu_threads ?? '—'}</strong>
                  {#if snapshot.latest_benchmark.cpu_threads?.tested}
                    <b>
                      {snapshot.latest_benchmark.cpu_threads.physical_cores} physical ({snapshot.latest_benchmark.cpu_threads.physical_seconds_per_input_mp?.toFixed(
                        1,
                      )} s/MP) vs {snapshot.latest_benchmark.cpu_threads.logical_cores} logical ({snapshot.latest_benchmark.cpu_threads.logical_seconds_per_input_mp?.toFixed(
                        1,
                      )} s/MP)
                    </b>
                  {:else if snapshot.latest_benchmark.cpu_threads}
                    <b>
                      {snapshot.latest_benchmark.cpu_threads.physical_cores} physical / {snapshot
                        .latest_benchmark.cpu_threads.logical_cores} logical cores
                    </b>
                  {:else}
                    <b>Lower s / input MP is faster</b>
                  {/if}
                </div>
              </div>

              <dl class="benchmark-facts">
                <div>
                  <dt>Consistency</dt>
                  <dd class:warning-value={!snapshot.latest_benchmark.stable}>
                    {snapshot.latest_benchmark.cv_percent == null
                      ? 'Too few repetitions'
                      : `${snapshot.latest_benchmark.cv_percent.toFixed(1)}% spread`}
                  </dd>
                </div>
                <div>
                  <dt>Total time</dt>
                  <dd>
                    {formatDuration(
                      snapshot.latest_benchmark.result_elapsed_seconds ??
                        snapshot.latest_benchmark.total_elapsed_seconds,
                    )}
                  </dd>
                </div>
                <div>
                  <dt>CPU tensor layout</dt>
                  <dd>
                    {snapshot.latest_benchmark.cpu_avx2 === false
                      ? 'NCHW (pre-AVX2)'
                      : (snapshot.latest_benchmark.cpu_memory_format ?? 'nchw').toUpperCase()}
                  </dd>
                </div>
              </dl>

              {#if snapshot.latest_benchmark.missing_presets?.length}
                <p class="benchmark-note">
                  Skipped (not downloaded): {snapshot.latest_benchmark.missing_presets
                    .map((entry) => `${entry.model_name} (${entry.preset_label})`)
                    .join(', ')}.
                </p>
              {/if}

              {#each snapshot.latest_benchmark.benchmarked_models?.length ? snapshot.latest_benchmark.benchmarked_models : [{ preset: 'quick', preset_label: 'Preset', model_id: snapshot.latest_benchmark.model_id, model_name: snapshot.latest_benchmark.model_name, scale: snapshot.latest_benchmark.scale || 4 }] as modelSummary (modelSummary.model_id)}
                {@const modelDevices = benchmarkScores.filter(
                  (entry) => !entry.model_id || entry.model_id === modelSummary.model_id,
                )}
                {#if modelDevices.length}
                  <div class="benchmark-section-title">
                    <strong>{modelSummary.preset_label} · {modelSummary.model_name}</strong>
                    <span
                      >{modelSummary.recommended_device_name &&
                      modelSummary.recommended_seconds_per_input_mp != null
                        ? `Fastest: ${modelSummary.recommended_device_name} · ${benchmarkOneMpExample(modelSummary.recommended_seconds_per_input_mp, modelSummary.scale)}`
                        : 'Seconds per input megapixel (lower is faster)'}</span
                    >
                  </div>
                  <div
                    class="benchmark-devices"
                    aria-label={`${modelSummary.model_name} per-device benchmark results`}
                  >
                    {#each modelDevices as device (`${modelSummary.model_id}:${device.device}`)}
                      {@const mismatch =
                        device.matched_cpu === false || device.status === 'mismatch'}
                      {@const validSpeed = !mismatch && device.seconds_per_input_mp != null}
                      <article
                        class="benchmark-device"
                        class:cpu={device.device_type === 'cpu'}
                        class:recommended={Boolean(device.recommended)}
                        aria-label={`${device.device_name} benchmark result`}
                      >
                        <div class="benchmark-device-heading">
                          <div>
                            <span
                              >{device.recommended
                                ? 'Recommended'
                                : device.device_type === 'cpu'
                                  ? 'CPU'
                                  : device.device_type === 'coreml'
                                    ? 'Neural Engine'
                                    : device.device_type === 'npu'
                                      ? 'NPU'
                                      : 'GPU'}</span
                            ><strong><FileName name={device.device_name} /></strong>
                          </div>
                          <div class="benchmark-device-score">
                            {#if mismatch}
                              <strong class="warning-value">No score</strong>
                              <span>did not match the CPU</span>
                            {:else if validSpeed && device.seconds_per_input_mp != null}
                              <strong>{device.seconds_per_input_mp.toFixed(1)}</strong>
                              <span>s / input MP</span>
                            {:else}
                              <strong>—</strong>
                              <span>{device.status_note ?? 'Unavailable'}</span>
                            {/if}
                          </div>
                        </div>
                        <div class="benchmark-device-track" aria-hidden="true">
                          <i
                            style={`width:${validSpeed ? benchmarkSpeedBarWidth(device.seconds_per_input_mp, modelDevices) : 0}%`}
                          ></i>
                        </div>
                        {#if validSpeed && device.seconds_per_input_mp != null}
                          <div class="benchmark-device-example">
                            {benchmarkOneMpExample(
                              device.seconds_per_input_mp,
                              modelSummary.scale || 4,
                            )}
                          </div>
                        {/if}
                        <div class="benchmark-device-meta">
                          {#if mismatch}
                            <span class="warning-value">did not match the CPU</span>
                            {#if device.psnr_db != null}
                              <span>{device.psnr_db.toFixed(1)} dB</span>
                            {/if}
                          {:else if validSpeed}
                            <span class:warning-value={!device.stable}
                              >{device.stable
                                ? '● Stable'
                                : device.cv_percent == null
                                  ? '● Unmeasured consistency'
                                  : '● Unstable'}</span
                            >
                            <span
                              >{device.cv_percent == null
                                ? 'Too few repetitions'
                                : `${device.cv_percent.toFixed(1)}% spread`}</span
                            >
                            {#if device.psnr_db != null}
                              <span>{device.psnr_db.toFixed(1)} dB vs CPU</span>
                            {:else if device.device_type !== 'cpu' && device.matched_cpu}
                              <span>Exact CPU match</span>
                            {/if}
                            <span>{device.thermal_state}</span>
                          {:else}
                            <span class="warning-value"
                              >{device.status_note ?? device.status ?? 'Skipped'}</span
                            >
                          {/if}
                        </div>
                        {#if device.scenes.length}
                          <details class="benchmark-scenes">
                            <summary>Scene breakdown</summary>
                            {#each device.scenes as scene (scene.scene_id)}
                              <div class="benchmark-scene">
                                <span class="scene-name">{benchmarkSceneLabel(scene.scene_id)}</span
                                >
                                <strong
                                  >{scene.seconds_per_input_mp != null
                                    ? `${scene.seconds_per_input_mp.toFixed(1)} s/MP`
                                    : `${scene.megapixels_per_second.toFixed(2)} MP/s`}</strong
                                >
                                <span class="scene-metric">{scene.median_ms.toFixed(0)} ms</span>
                                <span class="scene-metric subtle">{scene.iterations} runs</span>
                              </div>
                            {/each}
                          </details>
                        {/if}
                      </article>
                    {/each}
                  </div>
                {/if}
              {/each}
              <p class="benchmark-note">
                Lower seconds per input megapixel is faster. Devices that fail the CPU output check
                receive no score and are not recommended.
              </p>
            {:else if snapshot.latest_benchmark.workload_version.startsWith('localsr-benchmark-v2')}
              <div class:unstable={!snapshot.latest_benchmark.stable} class="benchmark-hero">
                <div class="benchmark-score-block">
                  <div class="benchmark-score-label">
                    <span
                      >Latest {snapshot.latest_benchmark.device_results?.[0]?.device_type === 'cpu'
                        ? 'CPU'
                        : 'GPU'} score · Older v2 benchmark</span
                    >
                    <span
                      class:unstable={!snapshot.latest_benchmark.stable}
                      class="benchmark-status-pill"
                    >
                      {snapshot.latest_benchmark.stable
                        ? '● Stable result'
                        : snapshot.latest_benchmark.cv_percent == null
                          ? '● Consistency unmeasured'
                          : '● Unstable result'}
                    </span>
                  </div>
                  {#if snapshot.latest_benchmark.stable}
                    {#if snapshot.latest_benchmark.system_score != null}
                      <div class="benchmark-score-value">
                        <strong>{snapshot.latest_benchmark.system_score.toFixed(2)}</strong>
                        <span>output MP/s</span>
                      </div>
                      <p>Higher is faster · GPU score across all three scenes</p>
                    {:else}
                      <div class="benchmark-score-value">
                        <strong>{(snapshot.latest_benchmark.cpu_score ?? 0).toFixed(2)}</strong
                        ><span>output MP/s</span>
                      </div>
                      <p>CPU score across all three scenes</p>
                    {/if}
                  {:else if snapshot.latest_benchmark.cv_percent == null}
                    <div class="benchmark-score-value text-score">
                      <strong>Consistency unmeasured</strong>
                    </div>
                    <p>
                      This device completed too few repetitions within the measurement window. Scene
                      timings are saved below.
                    </p>
                  {:else}
                    <div class="benchmark-score-value text-score">
                      <strong>Run varied too much</strong>
                    </div>
                    <p>Close background apps and rerun for a publishable score.</p>
                  {/if}
                </div>

                <div class="benchmark-comparison">
                  {#if snapshot.latest_benchmark.stable && snapshot.latest_benchmark.reference_label && snapshot.latest_benchmark.reference_ratio != null}
                    <span>Compared with reference</span>
                    <strong>{snapshot.latest_benchmark.reference_ratio.toFixed(2)}×</strong>
                    <b>{snapshot.latest_benchmark.reference_label}</b>
                    <div
                      class="benchmark-reference-track"
                      aria-label={`${snapshot.latest_benchmark.reference_ratio.toFixed(2)} times the ${snapshot.latest_benchmark.reference_label} reference`}
                    >
                      <i
                        style={`width:${Math.max(4, Math.min(100, snapshot.latest_benchmark.reference_ratio * 50))}%`}
                      ></i>
                      <span>1×</span>
                    </div>
                  {:else}
                    <span>Result confidence</span>
                    <strong
                      >{snapshot.latest_benchmark.cv_percent == null
                        ? '—'
                        : `${snapshot.latest_benchmark.cv_percent.toFixed(1)}%`}</strong
                    >
                    <b
                      >{snapshot.latest_benchmark.cv_percent == null
                        ? 'more repetitions needed'
                        : 'timing spread · target ≤ 5%'}</b
                    >
                  {/if}
                </div>
              </div>

              <dl class="benchmark-facts">
                {#if snapshot.latest_benchmark.cv_percent == null}
                  <div>
                    <dt>Consistency</dt>
                    <dd>Too few repetitions</dd>
                  </div>
                {:else if snapshot.latest_benchmark.stable}
                  <div>
                    <dt>Consistency</dt>
                    <dd>{(snapshot.latest_benchmark.cv_percent ?? 0).toFixed(1)}% spread</dd>
                  </div>
                {:else}
                  <div>
                    <dt>Consistency</dt>
                    <dd class="warning-value">
                      {(snapshot.latest_benchmark.cv_percent ?? 0).toFixed(1)}% spread
                    </dd>
                  </div>
                {/if}
                <div>
                  <dt>Total time</dt>
                  <dd>
                    {formatDuration(
                      snapshot.latest_benchmark.result_elapsed_seconds ??
                        snapshot.latest_benchmark.total_elapsed_seconds,
                    )}
                  </dd>
                </div>
                <div>
                  <dt>Workload</dt>
                  <dd>Older v2 benchmark · SPAN</dd>
                </div>
              </dl>

              {#if benchmarkScores.length}
                <div class="benchmark-section-title">
                  <strong>Hardware results</strong><span>Relative throughput</span>
                </div>
                <div class="benchmark-devices" aria-label="Per-device benchmark results">
                  {#each benchmarkScores as device (device.device)}
                    <article
                      class="benchmark-device"
                      class:cpu={device.device_type === 'cpu'}
                      aria-label={`${device.device_name} benchmark result`}
                    >
                      <div class="benchmark-device-heading">
                        <div>
                          <span>{device.device_type === 'cpu' ? 'CPU' : 'GPU'}</span><strong
                            ><FileName name={device.device_name} /></strong
                          >
                        </div>
                        <div class="benchmark-device-score">
                          <strong>{device.score.toFixed(2)}</strong><span>output MP/s</span>
                        </div>
                      </div>
                      <div class="benchmark-device-track" aria-hidden="true">
                        <i
                          style={`width:${benchmarkDeviceBarWidth(device.score, benchmarkScores)}%`}
                        ></i>
                      </div>
                      <div class="benchmark-device-meta">
                        <span class:warning-value={!device.stable}
                          >{device.stable
                            ? '● Stable'
                            : device.cv_percent == null
                              ? '● Unmeasured consistency'
                              : '● Unstable'}</span
                        >
                        <span
                          >{device.cv_percent == null
                            ? 'Too few repetitions'
                            : `${device.cv_percent.toFixed(1)}% spread`}</span
                        >
                        <span>{device.thermal_state}</span>
                        {#if device.completed_at_unix}<span
                            >Saved {new Date(
                              device.completed_at_unix * 1000,
                            ).toLocaleString()}</span
                          >{/if}
                      </div>
                      <details class="benchmark-scenes">
                        <summary>Scene breakdown</summary>
                        {#each device.scenes as scene (scene.scene_id)}
                          <div class="benchmark-scene">
                            <span class="scene-name">{benchmarkSceneLabel(scene.scene_id)}</span>
                            <strong>{scene.megapixels_per_second.toFixed(2)} MP/s</strong>
                            <span class="scene-metric">{scene.median_ms.toFixed(0)} ms</span>
                            <span class="scene-metric subtle"
                              >{scene.encode_ms != null
                                ? `+${scene.encode_ms.toFixed(0)} ms encode`
                                : `${scene.iterations} runs`}</span
                            >
                          </div>
                        {/each}
                      </details>
                    </article>
                  {/each}
                </div>
              {/if}
              <p class="benchmark-note">
                This is an older v2 benchmark (SPAN only). Run the benchmark again to compare every
                device on your current Quick and Best preset models.
              </p>
            {:else}
              <div class="benchmark-hero legacy-score">
                <div class="benchmark-score-block">
                  <div class="benchmark-score-label">
                    <span>Legacy score</span><span class="benchmark-status-pill"
                      >Older v1 benchmark</span
                    >
                  </div>
                  <div class="benchmark-score-value">
                    <strong>{snapshot.latest_benchmark.score.toFixed(2)}</strong><span>points</span>
                  </div>
                  <p>Keep this result for comparison with other v1 runs only.</p>
                </div>
              </div>
              <dl class="benchmark-facts legacy-facts">
                <div>
                  <dt>Median / p95</dt>
                  <dd>
                    {snapshot.latest_benchmark.median_inference_ms.toFixed(1)} / {snapshot.latest_benchmark.p95_inference_ms.toFixed(
                      1,
                    )} ms
                  </dd>
                </div>
                <div>
                  <dt>Throughput</dt>
                  <dd>
                    {snapshot.latest_benchmark.end_to_end_fps.toFixed(2)} fps · {snapshot.latest_benchmark.processed_megapixels_per_second.toFixed(
                      3,
                    )} MP/s
                  </dd>
                </div>
                <div>
                  <dt>Device</dt>
                  <dd>
                    {snapshot.latest_benchmark.device} · {snapshot.latest_benchmark.model_name}
                  </dd>
                </div>
                <div>
                  <dt>Peak process memory</dt>
                  <dd>
                    {snapshot.latest_benchmark.peak_memory_bytes
                      ? formatBytes(snapshot.latest_benchmark.peak_memory_bytes)
                      : 'Not reliably available'}
                  </dd>
                </div>
              </dl>
              <p class="benchmark-note">
                This is an older v1 result. Run the benchmark again to compare every device on your
                current Quick and Best preset models.
              </p>
            {/if}
          {:else if !benchmarkRunning}
            <div class="benchmark-empty">
              <div class="benchmark-empty-gauge" aria-hidden="true"><i></i></div>
              <div>
                <strong>No benchmark result yet</strong><span
                  >Run the v3 benchmark to measure every processor and recommend the fastest one.</span
                >
              </div>
            </div>
          {/if}
        </section>

        {#if benchmarkRunning}
          <div class="performance-section-heading">
            <strong>Benchmark scope</strong><span>All available devices</span>
          </div>
          <dl class="performance-grid">
            <div>
              <dt>Devices</dt>
              <dd>{snapshot.capabilities.devices.map((device) => device.name).join(', ')}</dd>
            </div>
            <div>
              <dt>Preset models</dt>
              <dd>{benchmarkInstalledPresets.map((entry) => entry.model.name).join(', ')}</dd>
            </div>
            <div>
              <dt>Timing and memory</dt>
              <dd>Measurements appear in the completed results.</dd>
            </div>
          </dl>
        {:else}
          <div class="performance-section-heading">
            <strong>Live hardware</strong><span>Current worker state</span>
          </div>
          <dl class="performance-grid">
            <div>
              <dt>Backend</dt>
              <dd>{activeDevice?.type?.toUpperCase() ?? 'Detecting'}</dd>
            </div>
            <div>
              <dt>Device</dt>
              <dd>{activeDevice?.name ?? 'Detecting'}</dd>
            </div>
            <div>
              <dt>Worker</dt>
              <dd>{snapshot.runtime.worker}</dd>
            </div>
            <div>
              <dt>Device memory</dt>
              <dd>
                {snapshot.runtime.device_free_memory
                  ? `${formatBytes(snapshot.runtime.device_free_memory)} free · ${formatBytes(snapshot.runtime.device_allocated_memory)} used`
                  : activeDevice?.free_memory
                    ? `${formatBytes(activeDevice.free_memory)} free`
                    : 'Not reported'}
              </dd>
            </div>
            <div>
              <dt>System memory</dt>
              <dd>
                {formatBytes(
                  snapshot.runtime.live_system_ram_available ||
                    snapshot.capabilities.system_ram_available,
                )} available
              </dd>
            </div>
            <div>
              <dt>Memory pressure</dt>
              <dd>
                {Math.round(
                  snapshot.runtime.live_memory_pressure_percent ||
                    snapshot.capabilities.system_memory_pressure_percent,
                )}% · {snapshot.capabilities.system_memory_pressure_level}
              </dd>
            </div>
            <div>
              <dt>Throughput</dt>
              <dd>
                {snapshot.runtime.throughput
                  ? `${snapshot.runtime.throughput.toFixed(2)} ${snapshot.runtime.throughput_unit}`
                  : 'Waiting for a job'}
              </dd>
            </div>
            <div>
              <dt>Elapsed / ETA</dt>
              <dd>
                {formatDuration(snapshot.runtime.elapsed_seconds)} / {shownEta.job ?? '—'}
              </dd>
            </div>
            <div>
              <dt>Tile</dt>
              <dd>
                {snapshot.runtime.active_tile_size || settings.tile_size}px · halo {settings.halo}px
              </dd>
            </div>
            <div>
              <dt>Thermals</dt>
              <dd>{snapshot.runtime.thermal_status}</dd>
            </div>
          </dl>
        {/if}
      {:else if modalKind === 'integrations' && integration}
        <p class="integration-detail">
          Command: <code>{integration.command_name}</code><br />Platform: {integration.platform}
        </p>
      {:else if diagnostics}
        <textarea readonly>{diagnostics}</textarea>
      {/if}
      <div class="modal-actions">
        {#if modalKind === 'performance'}<button class="button" on:click={showReport}
            >Report a problem…</button
          ><button class="button" on:click={copyDiagnostics}>Copy diagnostics</button>{/if}
        {#if modalKind === 'integrations' && integration}<button
            class="button"
            class:danger={integration.installed}
            on:click={() => changeIntegrations(!integration?.installed)}
            >{integration.installed ? 'Remove integrations' : 'Install integrations'}</button
          >{/if}
        {#if modalConfirm}
          <button class="button" data-autofocus on:click={() => closeModal()}>Cancel</button>
          <button
            class="button"
            class:primary={Boolean(modalConfirm.primary)}
            class:danger={!modalConfirm.primary}
            on:click={confirmModal}>{modalConfirm.label}</button
          >
        {:else}
          <button
            class="button primary"
            data-autofocus={modalKind === 'message' ? '' : undefined}
            on:click={closeModal}>OK</button
          >
        {/if}
      </div>
    </div>
  </div>
{/if}
