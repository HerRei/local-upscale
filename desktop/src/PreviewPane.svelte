<script lang="ts">
  import { themeColor } from './lib/themeColor';
  import { activeLocale, formatNumber, t, translateTemplate } from './lib/i18n';
  import { onMount, tick, type Snippet } from 'svelte';
  import VideoComparison from './VideoComparison.svelte';
  import VideoTransport from './VideoTransport.svelte';
  import EmptyStage from './EmptyStage.svelte';
  import EmptyState from './EmptyState.svelte';
  import CropGuide from './CropGuide.svelte';
  import MaskPaint from './MaskPaint.svelte';
  import FindMarks from './FindMarks.svelte';
  import PaintBar from './PaintBar.svelte';
  import ExpandOverlay from './ExpandOverlay.svelte';
  import {
    atSideLimit,
    isEmpty,
    NO_SIDES,
    shapeTooLarge,
    sideLimit,
    tooSmall as expandPhotoTooSmall,
  } from './lib/expand';
  import { expandPhotoModelMissing, plannedRoom, viewMargin } from './lib/expandUi';
  import { expandShape, expandSides, setExpand } from './lib/expandStore';
  import RemoveFill from './RemoveFill.svelte';
  import RemoveFind from './RemoveFind.svelte';
  import TextFind from './TextFind.svelte';
  import FileName from './FileName.svelte';
  import MediaIllustration from './MediaIllustration.svelte';
  import PreviewActivity from './PreviewActivity.svelte';
  import SplitComparison from './SplitComparison.svelte';
  import UnfinishedTiles from './UnfinishedTiles.svelte';
  import ViewerHud, { VIEWER_HEADER_ZOOM_MIN_WIDTH } from './ViewerHud.svelte';
  import StepChips from './StepChips.svelte';
  import HelpTip from './HelpTip.svelte';
  import InlineMessage from './InlineMessage.svelte';
  import PreviewPatch from './PreviewPatch.svelte';
  import { claimHoldMHint } from './lib/holdMHint';
  import { radioGroupKeydown } from './lib/keyboard';
  import { isSequenceName } from './lib/outputFormats';
  import { plainError, probeErrorAllowsRetry, probeErrorSentence } from './lib/plainError';
  import { isPlayableSequence, isSequenceProxyReady } from './lib/previewSquare';
  import { sequenceFps } from './lib/videoSection';
  import {
    PATCH_SIZE,
    centreRegion,
    clampPatchPan,
    normalizePatchSize,
    patchPanBounds,
    pickPatchRegion,
    placeRegion,
    resizePatchRegion,
    sideFor,
    snapRegion,
    type PatchPlanEntry,
  } from './lib/previewPatch';
  import {
    areaTip,
    editMaskTip,
    brushLimits,
    brushModes,
    commit,
    EDIT_MASK_STEP,
    emptyHistory,
    inverted,
    paintBounds,
    paintMarks,
    redo,
    removeTip,
    repairTip,
    stepBrush,
    targetName,
    targetStep,
    textTip,
    undo,
    type PaintHistory,
    type PaintTarget,
    type RepairStroke,
  } from './lib/maskPaint';
  import { detectPlatform } from './lib/platform';
  import SectionBar from './SectionBar.svelte';
  import { openingRange, type SectionPhase, type SectionRange } from './lib/videoSection';
  import type { RemoveMethod } from './lib/fixRows';
  import { marksCount, nextMark, viewForMark } from './lib/foundMarks';
  import type { FoundMark, StampKind, StampRegion } from './lib/types';
  import type { StepChip } from './lib/jobSteps';
  import type { ViewerBackground } from './lib/viewerBackground';
  import type { PaneUnfinished } from './lib/unfinished';
  import type { ComparisonSide } from './lib/results';
  import {
    clipUnderCrop,
    cropStyle,
    regionHasAlpha,
    previewRegionsFor,
    sameRegion,
    type PreviewRegions,
    type RegionResult,
  } from './lib/compareRegions';
  import * as api from './lib/api';
  import { comparisonFromKey, comparisonFromPointer } from './lib/comparison';
  import {
    boundedPreviewSize,
    canvasTileRect,
    paintTileGrid,
    tilePercentages,
    type OutputTile,
  } from './lib/progressive-preview';
  import {
    clampPan,
    comparisonGeometry,
    fitSize,
    panBounds,
    panSquareIntoView,
    pointerCenteredPan,
    SQUARE_VIEW_MARGIN,
    squareOpeningZoom,
    unscroll,
    zoomLimits,
  } from './lib/viewport';
  import type {
    CatalogModel,
    DeviceInfo,
    MediaItem,
    PatchRegion,
    PatchState,
    PreviewPatchSize,
    SequenceProxyStatus,
    UiSettings,
    VideoComparisonSources,
    VideoComparisonProgress,
    WorkerEnvelope,
  } from './lib/types';

  export let tabs: Snippet | undefined = undefined;
  export let selectedMedia: MediaItem | undefined;
  /** The Showing side: a saved result's preview, '' while there is none to compare. */
  export let resultPreview: string;
  export let comparisonError: unknown = '';
  // A saved result as the reference (against). The Original then stays under it
  // and only holding M shows it.
  export let referenceIsResult = false;
  export let referencePreview = '';
  /** Side labels; '' keeps the single-result view without labels. */
  export let showingLabel = '';
  export let referenceLabel = '';
  export let showingState: ComparisonSide['state'] = 'ready';
  export let referenceState: ComparisonSide['state'] = 'ready';
  export let showingError = '';
  export let referenceError = '';
  export let pairGeneration = 0;
  export let showingWidth = 0;
  export let showingHeight = 0;
  export let showingPreviewWidth = 0;
  export let showingPreviewHeight = 0;
  export let showingRegion: RegionResult | null = null;
  export let referenceWidth = 0;
  export let referenceHeight = 0;
  export let referencePreviewWidth = 0;
  export let referencePreviewHeight = 0;
  export let referenceRegion: RegionResult | null = null;
  export let originalRegion: RegionResult | null = null;
  export let requestRegions: (
    mediaId: string,
    generation: number,
    regions: PreviewRegions,
  ) => Promise<void> = async () => {};
  export let clearRegions: () => Promise<void> = async () => {};
  /** Records a crop that did not load or did not come, for a problem report (#230). */
  export let noteCrop: (
    kind: 'pane_load_failed' | 'pane_missing',
    detail: string,
  ) => Promise<void> = async () => {};
  /** Showing alone in its own framing (an Edit result that does not match the source). */
  /** The result a pair is still waiting for: the picture stays as it was, no divider or view options. */
  export let loadingLabel = '';
  export let singleFrame: { width: number; height: number } | null = null;
  /** A side shows a stopped job's kept part: its mark and, for a photo, its finished tiles. */
  export let showingUnfinished: PaneUnfinished | null = null;
  export let referenceUnfinished: PaneUnfinished | null = null;
  /** Frame rate of the video shown. */
  export let videoFps = 0;
  /** Live tiles of a running job; off once a saved result was chosen for this image. */
  export let showLiveTiles = true;
  /** Full-image result from an earlier stage (for example colour before upscaling). */
  export let stagePreview = '';
  /** Current step label shown in the corner for multi-step jobs. */
  export let stepLabel = '';
  /** Result chips shown in the header after a multi-step photo job. */
  export let stepChips: StepChip[] = [];
  export let selectStepChip: (id: string) => void = () => {};
  /** The preview patch (section 3 of the build spec). The app decides availability and asks the host. */
  export let patchAvailable = false;
  export let patchShown = false;
  export let setPatchShown: (shown: boolean) => void = () => {};
  /** A job runs or waits: the button is disabled and the patch hides. */
  export let patchJobBusy = false;
  export let patch: PatchState | null = null;
  /** Two models: variant B's state, the two names, and which side the frame shows. */
  export let patchB: PatchState | null = null;
  export let patchCompare: {
    kind?: 'model' | 'plan';
    label?: string;
    groupLabel?: string;
    aName: string;
    bName: string;
    /** The plan slot B replaces (`noise`, `upscale`) and the model it runs there. */
    fix?: string;
    modelId?: string;
    bEntries?: PatchPlanEntry[];
  } | null = null;
  export let patchSide: 'a' | 'b' = 'a';
  /** The picture on a slot is of settings that have since changed; its new run is not reported yet. */
  export let patchPending: { a: boolean; b: boolean } = { a: false, b: false };
  export let useCandidate: () => void = () => {};
  /** The plan line's names, one per step; empty when nothing would run. */
  export let patchPlan: PatchPlanEntry[] = [];
  export let patchNeedsDownload = false;
  export let patchDownloadSize = '';
  export let patchDownloadProgress: {
    phase: 'downloading' | 'verifying' | 'preparing';
    percent: number;
    started?: boolean;
    current?: number;
    total?: number;
  } | null = null;
  export let patchPreferredSize: PreviewPatchSize = PATCH_SIZE;
  export let patchMemoryLimitedSize: PreviewPatchSize | null = null;
  export let onSelectPatchSize: (size: PreviewPatchSize) => void = () => {};
  export let patchKandinskyTileScale: number | null = null;
  export let patchPendingDownload: {
    targetsCount: number;
    fileCount: number;
    onlyTaef1: boolean;
    resumable: boolean;
    singleName: string;
    sizeLabel: string;
    tooltip: string;
  } | null = null;
  export let offline = false;
  export let patchEstimateSeconds = 0;
  /** The panel's line for a plan with nothing in it. */
  export let patchEmptyReason = '';
  /** The row that opened the preview, when the Enhance panel is a page of its own (`Noise`). */
  export let patchBackTo = '';
  export let patchBack: () => void = () => {};
  export let patchCompareEnded = '';
  /** The Enhance panel is a page of its own: a step that needs a file can lead there. */
  export let patchOpenEnhanceOffered = false;
  export let patchOpenEnhance: () => void = () => {};
  /** The patch moved (and once for a file's first position): ask for a new preview. */
  export let patchMoved: (mediaId: string, region: PatchRegion) => void = () => {};
  export let patchFrame = -1;
  export let patchFrameChanged: (mediaId: string, frame: number) => void = () => {};
  export let updatePatch: () => void = () => {};
  export let onPatchDownloadAndPreview: (() => void) | null = null;
  /**
   * P on a square whose models are not downloaded: the window shows the size and asks first
   * (every time, also when it thinks it is offline). Without it, P downloads as the button does.
   */
  export let onPatchDownloadAsk: (() => void) | null = null;
  /** Hide the viewer-header Preview toggle when the Enhance panel foot already owns it. */
  export let hidePatchToggle = false;
  export let hideSectionToggle = false;
  /** Use GPU WebGL shaders for synchronized split video comparison. */
  export let useWebgl = true;
  /** Strokes shown by the read-only mask peek layer and whether it is visible. */
  export let peekMask = false;
  export let peekStrokes: readonly RepairStroke[] = [];
  /** Saved strokes of the open photo's edit mask (used to clip the running shimmer). */
  export let editMaskStrokes: readonly RepairStroke[] = [];
  /** Why a pair is shown as a single result, for example a different framing. */
  export let comparisonNote = '';
  export let completedVideoOutput: string;
  /** The result is slow motion: it plays on its own clock, so only Enhanced is offered. */
  export let slowResult = false;
  /** The video result ran Stabilise, which crops and shifts moving edges relative to the source. */
  export let stabilisedVideoResult = false;
  export let videoResultId = '';
  /** Playback proxy for a completed sequence result when available (W-20). */
  export let videoResultProxy: SequenceProxyStatus | null = null;
  export let onMakeSequenceProxy: ((mediaId: string) => void) | undefined = undefined;
  export let onCancelSequenceProxy: ((mediaId: string) => void) | undefined = undefined;
  export let compactHidden = false;
  export let viewerBackground: ViewerBackground = 'checker';
  export let setViewerBackground: (value: ViewerBackground) => void = () => {};
  // The status bar reports the job; the pane only says which live frame it shows.
  export let liveFrame = -1;
  $: liveFrame = progressiveFrame;
  export let editing = false;
  export let processing = false;
  /** The fraction Stabilise's open popover crops off each edge, drawn over a video's still picture. */
  export let cropGuide: number | null = null;
  /**
   * Dust & scratches: painting on the open photo. The app keeps each photo's history and the
   * brush size for the session; the pane draws the paint, the bar and the keys.
   */
  export let painting = false;
  /** What is painted: the bar's name and tip follow it. */
  export let paintTarget: PaintTarget = { kind: 'repair' };
  export let paintHistory: PaintHistory = emptyHistory();
  /** Brush width in source pixels; held to the open photo's limits here. */
  export let paintSize = 0;
  export let onPaint: (history: PaintHistory) => void = () => {};
  export let onPaintSize: (size: number) => void = () => {};
  export let onPaintDone: () => void = () => {};
  /** A model fills the wider marks (MI-GAN); its formatted size while it is not downloaded yet, for the bar's tip. */
  export let repairModel = false;
  export let repairModelMissing = '';
  /** Remove objects: the Fill list in the bar, and the MI-GAN download the first start fetches. */
  export let removeMethod: RemoveMethod = 'auto';
  export let removeBlocked: (method: RemoveMethod) => string = () => '';
  export let onRemoveMethod: (method: RemoveMethod) => void = () => {};
  export let removeModelMissing = '';
  export let onRemovePreview: (() => void) | undefined = undefined;
  export let removePreviewBlocked = '';
  /** Remove objects: `Find…` popover (`remove_find` + `text_detect`, W-16). */
  export let removeFindOffered = false;
  export let removeFindStatus: 'idle' | 'searching' | 'found' | 'failed' = 'idle';
  export let removeFindRegions: readonly StampRegion[] = [];
  export let removeFindOmitted: ReadonlySet<number> = new Set();
  export let removeFindMessage = '';
  export let removeFindDetectorMissing = false;
  export let removeFindDetectorSize = 0;
  export let onFindStamps: (kinds: StampKind[]) => void = () => {};
  export let onStopFindStamps: () => void = () => {};
  export let onToggleStampRegion: (index: number) => void = () => {};
  export let onPaintOverStamps: (strokes: RepairStroke[]) => void = () => {};
  export let onClearFoundStamps: () => void = () => {};
  /** Find marks (`dust_find`): the popover of Dust & scratches' bar. */
  export let findOffered = false;
  /** The found marks as a PNG data URL, drawn over the photo while painting; empty for none. */
  export let found = '';
  /** The boxes of the found marks, top to bottom: `N` steps through them. */
  export let foundMarks: FoundMark[] = [];
  export let findFound = 0;
  export let findStatus: 'idle' | 'searching' | 'failed' = 'idle';
  export let findMany = false;
  export let findSearched = false;
  export let findMessage = '';
  export let findSensitivity = 0.35;
  export let onFindSensitivity: (value: number) => void = () => {};
  export let onFind: () => void = () => {};
  export let onStopFind: () => void = () => {};
  export let onClearFound: () => void = () => {};
  /** Text detection (`text_detect`): outlines and status/sensitivity in the Text paint bar. */
  export let textLines: readonly number[][] = [];
  export let textFindStatus: 'idle' | 'searching' | 'found' | 'failed' = 'idle';
  export let textFindMessage = '';
  export let textSensitivity = 0.5;
  export let onTextSensitivity: (value: number) => void = () => {};
  export let onRetryTextFind: () => void = () => {};
  export let catalogModels: readonly CatalogModel[] = [];
  /**
   * Edit › Mode = Expand for the open photo (Labs on, the engine lists it): the frame and its
   * handles are live while the viewer shows the original.
   */
  export let expandActive = false;
  /** The open photo is being processed: the planned area stays, without handles. */
  export let expandLocked = false;
  export let stepSettings: Pick<UiSettings, 'step_stages'> | undefined = undefined;
  export let updateStepSettings: ((patch: Partial<UiSettings>) => void) | undefined = undefined;
  export let settingsLocked = false;
  export let activeDevice: DeviceInfo | undefined = undefined;
  export let videoEngineBusy = false;
  export let videoWaiting = false;
  export let videoPlayerReady = false;
  /** The section preview of a video: the host can run a range of this one (a frame count and rate are known). */
  export let sectionOffered = false;
  /** A job runs or waits. */
  export let sectionBlocked = false;
  /** The panel has nothing to run. */
  export let sectionEmpty = false;
  export let sectionShown = false;
  export let setSectionShown: (shown: boolean) => void = () => {};
  /** The range of a file changed (seconds), for the app that starts the run. */
  export let sectionMoved: (mediaId: string, range: SectionRange) => void = () => {};
  /** What the bar says: ready, running, a clip, a failure or nothing to run. */
  export let sectionState: SectionPhase = { kind: 'ready', seconds: null };
  /** The clip of the last section run of a video, and where in the video it starts (seconds). */
  export let sectionClip: { mediaId: string; jobId: string; offset: number } | null = null;
  export let activeTileSize = 0;
  export let addFiles: () => void = () => {};
  export let addFolder: (() => void) | undefined = undefined;
  export let openWorkflows: () => void = () => {};
  export let openWhatsNew: (opener?: HTMLElement | null) => void = () => {};
  export let dropping = false;
  export let photoFocus = false;
  export let onExitPhotoFocus: (() => void) | undefined = undefined;

  let videoRequestId = '';
  let videoPreparation = false;
  let videoPreparationStarted = 0;
  let videoPreparationElapsed = 0;
  let videoPreparationProgress: VideoComparisonProgress | null = null;
  let playbackFallbackUsed = false;
  let playbackListener: Promise<() => void> | undefined;
  let compare = 50;
  let zoom = 1;
  let panX = 0;
  let panY = 0;
  let dragging = false;
  let pointerOverCanvas = false;
  let draggingComparison = false;
  let dragStartX = 0;
  let dragStartY = 0;
  let panStartX = 0;
  let panStartY = 0;
  let canvasWell: HTMLDivElement | undefined;
  let progressiveCanvas: HTMLCanvasElement | undefined;
  let sourceImg: HTMLImageElement | undefined;
  let canvasWidth = 1;
  let canvasHeight = 1;
  let previewNaturalWidth = 1;
  let previewNaturalHeight = 1;
  let sourcePreviewWidth = 0;
  let sourcePreviewHeight = 0;
  let lastSourceUrl = '';
  let stageWidth = 1;
  let stageHeight = 1;
  let regionTimer: ReturnType<typeof setTimeout> | undefined;
  let regionKey = '';
  let regionQueue = Promise.resolve();
  let hadRegionRequest = false;
  /** How long a crop may take before the pane records it as missing. */
  const CROP_WATCH_MS = 10_000;
  let cropWatch: ReturnType<typeof setTimeout> | undefined;
  /** The view whose crop failed to load and was asked for again: once per view. */
  let cropRetryKey = '';
  // The divider keeps its place on screen and its size at every zoom; both
  // images move under it, so a deep zoom still shows before and after.
  $: comparison = comparisonGeometry(
    { width: canvasWidth, height: canvasHeight },
    { width: stageWidth, height: stageHeight },
    zoom,
    { x: panX, y: panY },
    compare,
  );
  // The floating comparison pill keeps one label set (Original | Split | Result);
  // holding M peeks at the other side (or the real Original when comparing two results).
  type ComparisonView = 'original' | 'split' | 'enhanced';
  $: fmtInt = (n: number) => formatNumber(n, { useGrouping: false });
  $: effectiveReferenceLabel = referenceLabel || $t('modelExample.original');
  $: comparisonViews = [
    {
      id: 'original',
      label: $t('modelExample.original'),
      title: referenceIsResult ? $t('viewer.view.referenceTitle') : $t('viewer.view.originalTitle'),
    },
    {
      id: 'split',
      label: $t('viewer.view.split'),
      title: referenceIsResult
        ? $t('viewer.view.splitReferenceTitle')
        : $t('viewer.view.splitTitle'),
    },
    {
      id: 'enhanced',
      label: $t('modelExample.resultFallback'),
      title: referenceIsResult ? $t('viewer.view.showingTitle') : $t('viewer.view.resultTitle'),
    },
  ] as { id: ComparisonView; label: string; title: string }[];
  let comparisonView: ComparisonView = 'split';
  let holdingOriginal = false;
  $: if (slowResult && comparisonView !== 'enhanced') comparisonView = 'enhanced';
  // Two saved sides compare even while one of them is still decoding.
  $: loading = loadingLabel !== '';
  $: pairShown = referenceIsResult && !singleFrame && selectedMedia?.kind === 'image' && !loading;
  $: hasLiveTiles = progressiveVisible && !resultPreview && showLiveTiles && !pairShown;
  // W-22 #9: a video shows Original | Split | Result only once it has a completed result or a finished section preview.
  $: hasVideoResult = Boolean(
    selectedMedia?.kind === 'video' &&
    (completedVideoOutput || (sectionClipShown && sectionState.kind === 'done')),
  );
  $: playableSequence = isPlayableSequence(selectedMedia);
  $: sourceSequenceProxyReady = isSequenceProxyReady(selectedMedia);
  $: resultIsSequence = Boolean(completedVideoOutput && isSequenceName(completedVideoOutput));
  $: resultSequenceProxyReady = Boolean(
    resultIsSequence && videoResultProxy?.state === 'ready' && videoResultProxy.url,
  );
  $: activeSequenceProxy = ((): SequenceProxyStatus | null => {
    if (!selectedMedia || processing || patchBar) return null;
    if (playableSequence && !sourceSequenceProxyReady) {
      return selectedMedia.proxy ?? { state: 'none', progress: 0 };
    }
    if (resultIsSequence && !sectionClipShown && !resultSequenceProxyReady && videoResultProxy) {
      return videoResultProxy;
    }
    return null;
  })();
  $: canCompare =
    !loading &&
    (selectedMedia?.kind === 'video'
      ? selectedMedia.image_sequence && !videoComparison?.enhanced_url
        ? Boolean(completedVideoOutput && resultPreview && !singleFrame)
        : Boolean(hasVideoResult && videoComparison?.enhanced_url)
      : Boolean(
          (resultPreview &&
            !singleFrame &&
            (referenceIsResult ||
              (showingLabel !== 'Original' && showingLabel !== $t('modelExample.original')))) ||
          pairShown,
        ));
  $: canPeek =
    painting ||
    canCompare ||
    patchVisible ||
    Boolean(singleFrame && resultPreview) ||
    Boolean(processing && (committedStagePreview || hasLiveTiles || videoSourcePreview));
  $: if (!canPeek) {
    holdingOriginal = false;
  }
  // Painting shows the Original; the chosen view comes back when it ends.
  $: activeView = painting ? 'original' : comparisonView;
  $: activeSingleFrame = painting ? null : singleFrame;
  $: peekSwapsView = holdingOriginal && !slowResult && !painting && !patchVisible;
  $: shownView = !peekSwapsView
    ? activeView
    : pairShown || !canCompare
      ? 'original'
      : activeView === 'original'
        ? 'enhanced'
        : 'original';
  $: resultClip = loading
    ? 0
    : activeSingleFrame
      ? holdingOriginal
        ? 100
        : 0
      : shownView === 'original'
        ? 100
        : shownView === 'enhanced'
          ? 0
          : comparison.imagePercent;
  // Where a result is drawn, the layers under it are not: a cut-out (a picture with
  // transparency) shows the viewer's background there, not the picture below it.
  $: sourceRight =
    showingSide?.src && resultClip < 100
      ? referenceSide?.src && !(holdingOriginal && !painting)
        ? 0
        : resultClip
      : 100;
  $: sourceClip = sourceRight < 100 ? `clip-path: inset(0 ${100 - sourceRight}% 0 0)` : '';
  $: splitActive = canCompare && !videoComparison;
  $: canRequestRegions = Boolean(
    selectedMedia?.kind === 'image' &&
    selectedMedia.probe_status === 'ready' &&
    selectedMedia.width > 0 &&
    selectedMedia.height > 0 &&
    sourcePreview &&
    !videoComparison &&
    !loading &&
    !liveTilesShown,
  );
  $: showingPreviewSize =
    showingPreviewWidth > 0 && showingPreviewHeight > 0
      ? { width: showingPreviewWidth, height: showingPreviewHeight }
      : resultPreview === sourcePreview && sourcePreviewWidth > 0 && sourcePreviewHeight > 0
        ? { width: sourcePreviewWidth, height: sourcePreviewHeight }
        : null;
  $: desiredRegions = canRequestRegions
    ? previewRegionsFor({
        cell: { width: canvasWidth, height: canvasHeight },
        fit: { width: stageWidth, height: stageHeight },
        zoom,
        pan: { x: panX, y: panY },
        pixelRatio: typeof window === 'undefined' ? 1 : window.devicePixelRatio || 1,
        comparisonView:
          activeView === 'original' && shownView === 'enhanced' ? 'enhanced' : activeView,
        peeking: holdingOriginal && !painting,
        singleFrame: Boolean(activeSingleFrame),
        referenceIsResult: pairShown,
        original:
          sourcePreviewWidth > 0 && sourcePreviewHeight > 0 && selectedMedia
            ? {
                image: { width: selectedMedia.width, height: selectedMedia.height },
                preview: { width: sourcePreviewWidth, height: sourcePreviewHeight },
              }
            : null,
        showing:
          resultPreview &&
          showingState === 'ready' &&
          showingWidth > 0 &&
          showingHeight > 0 &&
          showingPreviewSize
            ? {
                image: { width: showingWidth, height: showingHeight },
                preview: showingPreviewSize,
              }
            : null,
        against:
          pairShown &&
          referencePreview &&
          referenceState === 'ready' &&
          referenceWidth > 0 &&
          referenceHeight > 0 &&
          referencePreviewWidth > 0 &&
          referencePreviewHeight > 0
            ? {
                image: { width: referenceWidth, height: referenceHeight },
                preview: { width: referencePreviewWidth, height: referencePreviewHeight },
              }
            : null,
      })
    : { original: null, showing: null, against: null };
  $: currentOriginalRegion =
    originalRegion && sameRegion(originalRegion.bounds, desiredRegions.original)
      ? originalRegion
      : null;
  $: currentShowingRegion =
    showingRegion && sameRegion(showingRegion.bounds, desiredRegions.showing)
      ? showingRegion
      : null;
  $: originalCropShown = Boolean(
    currentOriginalRegion && !liveTilesShown && (!activeSingleFrame || holdingOriginal),
  );
  // Not drawn under its own crop, or a cut-out's crop shows it twice. A contained
  // Original (in a result's framing) does not fill the stage, so it keeps its clip.
  $: sourceImageClip = clipUnderCrop(
    sourceClip,
    { left: 0, right: sourceRight },
    originalCropShown && currentOriginalRegion && selectedMedia && !activeSingleFrame
      ? {
          bounds: currentOriginalRegion.bounds,
          image: { width: selectedMedia.width, height: selectedMedia.height },
          alpha: regionHasAlpha(currentOriginalRegion),
        }
      : null,
  );
  $: currentReferenceRegion =
    referenceRegion && sameRegion(referenceRegion.bounds, desiredRegions.against)
      ? referenceRegion
      : null;
  $: desiredRegionKey = canRequestRegions
    ? JSON.stringify([selectedMedia?.id ?? '', pairGeneration, desiredRegions])
    : '';
  $: if (canRequestRegions && selectedMedia) {
    scheduleRegions(desiredRegionKey, selectedMedia.id, pairGeneration, desiredRegions);
  }
  let showingSide: ComparisonSide;
  $: showingSide = {
    src: resultPreview,
    label: showingLabel,
    state: pairShown ? showingState : 'ready',
    error: showingError,
    width: showingWidth,
    height: showingHeight,
    region: currentShowingRegion,
  };
  let referenceSide: ComparisonSide | undefined;
  $: referenceSide = pairShown
    ? {
        src: referencePreview,
        label: effectiveReferenceLabel,
        state: referenceState,
        error: referenceError,
        width: referenceWidth,
        height: referenceHeight,
        region: currentReferenceRegion,
      }
    : undefined;
  $: dividerPercent = Math.round(100 - comparison.enhancedPercent);
  // A mark shows while its side does. Hovering it, or focusing it with the keyboard, shows
  // that side's finished tiles; a click keeps them shown for as long as the same result
  // holds the side. Between two results each mark sits over its own side, like the labels.
  type MarkSide = 'reference' | 'showing';
  $: resultShown = Boolean((resultPreview && !loading) || videoComparison?.enhanced_url);
  $: marks = (
    [
      ['reference', referenceIsResult && shownView !== 'enhanced' ? referenceUnfinished : null],
      ['showing', !sectionClipShown && shownView !== 'original' ? showingUnfinished : null],
    ] as [MarkSide, PaneUnfinished | null][]
  ).flatMap(([side, mark]) => (mark && resultShown && !holdingOriginal ? [{ side, mark }] : []));
  let tilesPinned: Record<MarkSide, string> = { reference: '', showing: '' };
  let tilesHovered: MarkSide | '' = '';
  let tilesFocused: MarkSide | '' = '';
  $: tilesLit = (side: MarkSide, mark: PaneUnfinished) =>
    tilesPinned[side] === mark.id || tilesHovered === side || tilesFocused === side;
  $: if (tilesHovered && !marks.some((entry) => entry.side === tilesHovered)) tilesHovered = '';
  $: if (tilesFocused && !marks.some((entry) => entry.side === tilesFocused)) tilesFocused = '';
  $: liveTilesShown = hasLiveTiles && !holdingOriginal;
  let holdMHintVisible = false;
  let holdMHintTimer: ReturnType<typeof setTimeout> | undefined;
  let holdMHintClaimedHere = false;
  $: mainHoldMReady = canCompare && !slowResult && !painting && !processing && !patchBar;
  $: headerZoom =
    Boolean(selectedMedia && sourcePreview && (!videoComparison || patchBar)) &&
    selectedMedia?.kind !== 'video' &&
    !painting &&
    canvasWidth >= VIEWER_HEADER_ZOOM_MIN_WIDTH;
  function dismissHoldMHint(): void {
    holdMHintVisible = false;
    clearTimeout(holdMHintTimer);
    holdMHintTimer = undefined;
  }
  $: if (mainHoldMReady && pointerOverCanvas && !holdingOriginal) {
    if (!holdMHintClaimedHere && claimHoldMHint()) {
      holdMHintClaimedHere = true;
      holdMHintVisible = true;
      clearTimeout(holdMHintTimer);
      holdMHintTimer = setTimeout(() => {
        holdMHintVisible = false;
      }, 4000);
    }
  } else if (!mainHoldMReady) {
    holdMHintClaimedHere = false;
    dismissHoldMHint();
  } else if (!pointerOverCanvas || holdingOriginal) {
    dismissHoldMHint();
  }
  $: frameKey = activeSingleFrame ? `${activeSingleFrame.width}x${activeSingleFrame.height}` : '';
  let laidOutFrame = '';
  $: if (frameKey !== laidOutFrame) {
    laidOutFrame = frameKey;
    scheduleViewportReset();
  }
  let minZoom = 1;
  let maxZoom = 8;
  let actualPixelZoom = 1;
  let viewedMediaId = '';
  let laidOutSourcePreview = '';
  let previewRetryMediaId = '';
  let progressiveVisible = false;
  let progressiveJobId = '';
  let progressiveFrame = -1;
  let progressiveStage = 0;
  let committedStagePreview = '';
  // The newest tile the worker started, until it completes: a step picture that clears the
  // canvas puts its outline back.
  let startedTile: { data: WorkerEnvelope['data']; jobId: string } | null = null;
  let decodingStagePreview = '';
  let stagePreviewGeneration = 0;
  let stageDecodeWork: Promise<void> = Promise.resolve();
  let awaitingStagePreview = false;
  let stagePreviewTimer: ReturnType<typeof setTimeout> | undefined;
  let pendingStepClear = false;
  let pendingStepTiles: { data: WorkerEnvelope['data']; jobId: string }[] = [];
  let stageTilesDrawn = 0;
  let videoSourceFrame = -1;
  let videoSourcePreview = '';
  let progressiveOutputWidth = 0;
  let progressiveOutputHeight = 0;
  let progressiveGeneration = 0;
  let progressiveWork: Promise<void> = Promise.resolve();
  let progressivePendingCount = 0;
  let lastProgressivePaintAt = 0;
  let activeTileVisible = false;
  let activeTileX = 0;
  let activeTileY = 0;
  let activeTileWidth = 0;
  let activeTileHeight = 0;
  let videoComparison: VideoComparisonSources | null = null;
  let videoPlayer: VideoComparison | undefined;
  $: videoPlayerReady = Boolean(videoPlayer);
  /** The video could not be opened for playback (the viewer shows its error bar). */
  export let videoFailed = false;
  let videoComparisonKey = '';
  let videoComparisonError = '';
  let videoComparisonErrorRaw: unknown = '';
  $: videoFailed = Boolean(videoComparisonError) && !videoPlayer;
  const isDeferredPlayback = (error: unknown): boolean =>
    String(error).includes('current video is done');
  let disposed = false;

  $: sourcePreview = selectedMedia?.preview_data_url ?? '';
  $: if (sourcePreview !== lastSourceUrl) {
    lastSourceUrl = sourcePreview;
    sourcePreviewWidth = 0;
    sourcePreviewHeight = 0;
  }
  // The preview patch. Its position is kept per file for the session; the picture comes from
  // the host through `patch`.
  let patchPositions: Record<string, PatchRegion> = {};
  let patchPicked: string | null = null;
  let patchVideoEl: HTMLVideoElement | undefined;
  let patchVideoReady = false;
  let patchVideoPlaying = false;
  let patchPlaybackRate = 1;
  const PATCH_RATES = [0.5, 1, 1.5, 2];
  let patchScrubFrame = 0;
  let patchScrubbing = false;
  $: patchVideoFps =
    selectedMedia?.kind === 'video' && selectedMedia.fps > 0 ? selectedMedia.fps : 24;
  $: patchMaxFrame =
    selectedMedia?.kind === 'video' ? Math.max(0, (selectedMedia.frame_count ?? 1) - 1) : 0;
  $: if (
    !patchScrubbing &&
    !patchVideoPlaying &&
    patchFrame >= 0 &&
    selectedMedia?.kind === 'video'
  ) {
    patchScrubFrame = Math.max(0, Math.min(patchMaxFrame, patchFrame));
  }
  function seekPatchVideo(frame: number): void {
    if (!patchVideoEl || !selectedMedia || selectedMedia.kind !== 'video') return;
    const fps = patchVideoFps;
    const clamped = Math.max(0, Math.min(patchMaxFrame, frame));
    const target = (clamped + 0.01) / fps;
    if (Number.isFinite(target) && Math.abs(patchVideoEl.currentTime - target) > 0.002) {
      try {
        patchVideoEl.currentTime = target;
      } catch {
        // Ignore seek before metadata loads; on:loadedmetadata re-seeks.
      }
    }
  }
  $: if (patchBar && patchVideoEl && !patchVideoPlaying && selectedMedia?.kind === 'video') {
    seekPatchVideo(patchScrubFrame);
  }
  function commitPatchFrame(frame: number): void {
    if (!selectedMedia || selectedMedia.kind !== 'video') return;
    if (patchVideoEl && !patchVideoEl.paused) patchVideoEl.pause();
    patchVideoPlaying = false;
    const clamped = Math.max(0, Math.min(patchMaxFrame, Math.round(frame)));
    patchScrubFrame = clamped;
    patchScrubbing = false;
    seekPatchVideo(clamped);
    patchFrameChanged(selectedMedia.id, clamped);
  }
  function togglePatchVideoPlay(): void {
    if (!patchVideoEl || !selectedMedia || selectedMedia.kind !== 'video') return;
    if (patchVideoPlaying) {
      patchVideoEl.pause();
      patchVideoPlaying = false;
      commitPatchFrame(Math.round(patchVideoEl.currentTime * patchVideoFps));
    } else {
      patchVideoEl.playbackRate = patchPlaybackRate;
      void patchVideoEl.play().then(
        () => {
          patchVideoPlaying = true;
        },
        () => {
          patchVideoPlaying = false;
        },
      );
    }
  }
  function nextPatchPlaybackRate(): void {
    patchPlaybackRate =
      PATCH_RATES[(PATCH_RATES.indexOf(patchPlaybackRate) + 1) % PATCH_RATES.length];
    if (patchVideoEl) patchVideoEl.playbackRate = patchPlaybackRate;
  }
  // Offered for a photo or frame-by-frame video (the still first frame takes the player's place
  // while the square is open). Not offered while two saved results are compared, or for a single-
  // frame result in its own framing.
  $: patchOffered =
    patchAvailable &&
    !editing &&
    (selectedMedia?.kind === 'image' || selectedMedia?.kind === 'video') &&
    !pairShown &&
    !singleFrame;
  $: patchEmpty = patchPlan.length === 0 && !patchCompare?.bEntries?.length;
  $: patchBlocked = processing || patchJobBusy;
  $: patchUnreadyReason =
    selectedMedia && selectedMedia.probe_status !== 'ready'
      ? selectedMedia.probe_status === 'failed'
        ? $t('viewer.patch.unreadyFailed', {
            name: selectedMedia.name,
            error: selectedMedia.error,
          })
        : $t('viewer.patch.unreadyPending', { name: selectedMedia.name })
      : '';
  // Pressed exactly while the bar is on screen.
  $: patchPressed = patchBar;
  $: patchButtonTitle = patchBlocked
    ? $t('modelPicker.availableWhenFinished')
    : patchPressed
      ? $t('viewer.patch.closePreviewTitle')
      : patchUnreadyReason
        ? patchUnreadyReason
        : patchEmpty
          ? $t('viewer.patch.tickToolOrSize')
          : selectedMedia?.kind === 'video'
            ? $t('viewer.patch.placeSquareVideo')
            : $t('viewer.patch.placeSquarePhoto');
  $: patchRegion = selectedMedia ? (patchPositions[selectedMedia.id] ?? null) : null;
  $: patchState = patch && selectedMedia && patch.media_id === selectedMedia.id ? patch : null;
  $: patchStateB = patchB && selectedMedia && patchB.media_id === selectedMedia.id ? patchB : null;
  // The bar is there whenever the preview is on; the frame only when its picture can be placed.
  $: patchBar = Boolean(
    patchOffered && patchShown && !patchBlocked && !painting && selectedMedia && patchRegion,
  );
  $: patchLoading = loading || !sourcePreview || selectedMedia?.probe_status !== 'ready';
  $: patchVisible = Boolean(
    patchBar &&
    !pairShown &&
    !patchLoading &&
    (!canCompare || comparisonView === 'original') &&
    patch?.state !== 'busy',
  );
  // Each time the preview opens is a session; a callback queued for one does not act on the next.
  let patchSession = 0;
  let patchWasShown = false;
  $: if (patchShown !== patchWasShown) {
    patchWasShown = patchShown;
    if (patchShown) {
      patchSession += 1;
      if (
        !slowResult &&
        canCompare &&
        comparisonView !== 'original' &&
        !pairShown &&
        patchOffered
      ) {
        comparisonView = 'original';
      }
    }
  }
  // The preview ends by itself where the photo it is cut from is not what the viewer shows: a
  // result view (Split, Enhanced), two saved results, or a mode that has no preview. It does
  // not come back, and the user's choice is what shows.
  $: if (
    patchShown &&
    viewedMediaId === selectedMedia?.id &&
    (!patchOffered || (canCompare && comparisonView !== 'original') || pairShown)
  ) {
    setPatchShown(false);
  }
  $: normalizedPatchPreferredSize = normalizePatchSize(patchPreferredSize);
  $: effectivePatchSize =
    patchMemoryLimitedSize !== null && patchMemoryLimitedSize < normalizedPatchPreferredSize
      ? normalizePatchSize(patchMemoryLimitedSize)
      : normalizedPatchPreferredSize;
  // A remembered "on" has no position yet for a file opened later.
  $: if (patchOffered && patchShown && selectedMedia && !patchPositions[selectedMedia.id]) {
    const first = startingPatchPosition(selectedMedia);
    if (first) {
      patchPositions = { ...patchPositions, [selectedMedia.id]: first };
      patchMoved(selectedMedia.id, first);
    }
  }
  $: if (selectedMedia && selectedMedia.width > 0 && selectedMedia.height > 0) {
    const currentRegion = patchPositions[selectedMedia.id];
    if (currentRegion) {
      const image = { width: selectedMedia.width, height: selectedMedia.height };
      const expectedSide = sideFor(image, effectivePatchSize);
      if (currentRegion.width !== expectedSide || currentRegion.height !== expectedSide) {
        const resized = resizePatchRegion(currentRegion, effectivePatchSize, image);
        patchPositions = { ...patchPositions, [selectedMedia.id]: resized };
        patchMoved(selectedMedia.id, resized);
      }
    }
  }

  function sourcePixels(media: MediaItem) {
    const img = sourceImg;
    if (!img || !img.complete || img.naturalWidth < 2 || img.naturalHeight < 2) return null;
    // The element is shared by every file: while it still holds the picture of another one, its
    // pixels say nothing about this photo.
    if (img.getAttribute('src') !== displayedSourcePreview) return null;
    if (Math.abs(img.naturalWidth / img.naturalHeight / (media.width / media.height) - 1) > 0.02) {
      return null;
    }
    try {
      const factor = Math.min(1, 128 / Math.max(img.naturalWidth, img.naturalHeight));
      const width = Math.max(2, Math.round(img.naturalWidth * factor));
      const height = Math.max(2, Math.round(img.naturalHeight * factor));
      const surface = document.createElement('canvas');
      surface.width = width;
      surface.height = height;
      const context = surface.getContext('2d', { willReadFrequently: true });
      if (!context) return null;
      context.drawImage(img, 0, 0, width, height);
      return { width, height, data: context.getImageData(0, 0, width, height).data };
    } catch {
      // A picture the canvas may not read: the patch starts in the middle.
      return null;
    }
  }

  function startingPatchPosition(media: MediaItem): PatchRegion | null {
    if (media.width <= 0 || media.height <= 0) return null;
    const image = { width: media.width, height: media.height };
    const pixels = sourcePixels(media);
    return pixels
      ? pickPatchRegion(pixels, image, effectivePatchSize)
      : centreRegion(image, effectivePatchSize);
  }

  function movePatchTo(region: PatchRegion): void {
    if (!selectedMedia) return;
    patchPositions = { ...patchPositions, [selectedMedia.id]: region };
    patchMoved(selectedMedia.id, region);
  }

  // Room above the square for its pill (Move, On/Off, A/B, Close): the pill sits 32 px above
  // the square and keeps 12 px from the canvas edge, so a square at the photo's top edge does
  // not get its pill drawn over its picture.
  const PILL_ROOM = 32 + SQUARE_VIEW_MARGIN;

  function patchTopInset(): number {
    if (!patchBar) return 0;
    const bar = paneRoot?.querySelector<HTMLElement>('.patch-bar');
    if (!bar || bar.offsetHeight <= 0) return PILL_ROOM;
    return bar.offsetTop + bar.offsetHeight + 8;
  }

  /**
   * The view the preview opens with (W-18 #2, #3): never zooms in. Keeps the current zoom when
   * the square is at least 240 screen px wide, otherwise goes to 100 % centred on the square,
   * and scrolls so both the square and its pill fit inside the viewer with 12 px to spare.
   */
  function openingView(region: PatchRegion): void {
    if (!selectedMedia) return;
    const image = {
      width: Math.max(1, selectedMedia.width),
      height: Math.max(1, selectedMedia.height),
    };
    const fitted = { width: stageWidth, height: stageHeight };
    const nextZoom = squareOpeningZoom(image, fitted, region.width, zoom);
    const zoomedOut = nextZoom < zoom - 0.001;
    const pillEl = paneRoot?.querySelector<HTMLElement>('.patch-handle-bar');
    const pillWidth =
      pillEl && pillEl.offsetWidth > 0
        ? pillEl.offsetWidth
        : patchCompare && patchCompare.kind !== 'plan'
          ? 460
          : 196;
    const pillHeight = pillEl && pillEl.offsetHeight > 0 ? pillEl.offsetHeight + 4 : 32;
    zoom = nextZoom;
    const bounded = panSquareIntoView({
      region,
      image,
      fitted,
      zoom: nextZoom,
      canvas: { width: canvasWidth, height: canvasHeight },
      pan: { x: panX, y: panY },
      pillHeight,
      pillWidth,
      margin: SQUARE_VIEW_MARGIN,
      centre: zoomedOut || nextZoom <= 1,
    });
    panX = bounded.x;
    panY = bounded.y;
  }

  async function settleOpeningView(region: PatchRegion, session: number): Promise<void> {
    await tick();
    if (disposed || session !== patchSession || !patchBar) return;
    if (patchTopInset() <= 0) {
      await new Promise((resolve) => setTimeout(resolve, 0));
      if (disposed || session !== patchSession || !patchBar) return;
    }
    if (patchTopInset() > 0) openingView(region);
  }

  /** Moves focus to the square's Move handle after `Use B` ends a comparison. */
  export function focusPatchSquare(): void {
    patchLayer?.focusSquare();
  }

  // What to put back when the user closes the preview: the file, its zoom and pan, the
  // comparison view, and the element that had focus. A close the app makes does not use it.
  let patchReturn: {
    mediaId: string;
    zoom: number;
    panX: number;
    panY: number;
    view: ComparisonView;
    focus: Element | null;
  } | null = null;
  let paneRoot: HTMLElement | undefined;
  $: if (!patchShown) patchReturn = null;

  let wasPatchBar = false;
  $: if (patchBar !== wasPatchBar) {
    wasPatchBar = patchBar;
    if (!patchBar && canvasWell) {
      const bounded = clampPatchPan({ x: panX, y: panY }, currentPanBounds());
      panX = bounded.x;
      panY = bounded.y;
    }
  }

  /** Turning it on shows the Original, with the whole square in view, and focus on its chip. */
  export function showPatch(point?: { x: number; y: number } | null): void {
    if (
      !patchOffered ||
      patchBlocked ||
      patchEmpty ||
      painting ||
      !selectedMedia ||
      selectedMedia.probe_status !== 'ready'
    )
      return;
    let region: PatchRegion | null = patchPositions[selectedMedia.id] ?? null;
    const image = { width: selectedMedia.width, height: selectedMedia.height };
    if (point) {
      region = placeRegion(point, image, effectivePatchSize);
      patchPositions = { ...patchPositions, [selectedMedia.id]: region };
      patchMoved(selectedMedia.id, region);
    } else if (region) {
      region = snapRegion(region, image, effectivePatchSize);
    } else {
      region = startingPatchPosition(selectedMedia);
      if (region) {
        patchPositions = { ...patchPositions, [selectedMedia.id]: region };
        patchMoved(selectedMedia.id, region);
      }
    }
    // A photo whose size is not known has no place for the square yet: nothing opens.
    if (!region) return;
    const expectedSession = patchPressed ? patchSession : patchSession + 1;
    const shouldCentre = !patchPressed || point !== undefined;
    if (!patchPressed) {
      updateViewport(false);
      if (selectedMedia.kind === 'video') {
        const fps = selectedMedia.fps > 0 ? selectedMedia.fps : 24;
        const maxFrame = Math.max(0, (selectedMedia.frame_count ?? 1) - 1);
        const initialTime = videoPlayer ? videoPlayer.frameTime() : Math.max(0, patchFrame) / fps;
        const initialFrame = Math.max(0, Math.min(maxFrame, Math.round(initialTime * fps)));
        patchScrubFrame = initialFrame;
        patchFrameChanged(selectedMedia.id, initialFrame);
      }
      patchReturn = {
        mediaId: selectedMedia.id,
        zoom,
        panX,
        panY,
        view: comparisonView,
        focus: document.activeElement,
      };
      comparisonView = 'original';
      if (selectedMedia.kind === 'video' && point === undefined) {
        zoom = 1;
        panX = 0;
        panY = 0;
      } else {
        openingView(region);
      }
    } else if (point !== undefined) {
      updateViewport(false);
      openingView(region);
    }
    setPatchShown(true);
    if (shouldCentre && (selectedMedia.kind !== 'video' || point !== undefined)) {
      void settleOpeningView(region, expectedSession);
    }
    // Every preview, a comparison too, opens with the focus on the square's Move handle.
    void focusPatchTarget('.patch-move-handle');
  }

  async function focusPatchTarget(selector: string): Promise<void> {
    const focus = (): boolean => {
      const target = paneRoot?.querySelector<HTMLElement>(selector);
      target?.focus();
      return Boolean(target);
    };
    await tick();
    if (!focus()) {
      await new Promise((resolve) => setTimeout(resolve, 0));
      focus();
    }
  }

  /**
   * The user closes the preview (✕, Esc, P or the head button): the zoom, pan and view from
   * before come back if the same file is still shown, and focus goes back to where it was.
   */
  function closeByUser(): void {
    const back = patchReturn;
    patchReturn = null;
    setPatchShown(false);
    if (back && selectedMedia?.id === back.mediaId) {
      zoom = back.zoom;
      panX = back.panX;
      panY = back.panY;
      comparisonView = back.view;
      if (selectedMedia.kind === 'video') {
        returnTo = { time: patchScrubFrame / patchVideoFps, rate: 1 };
      }
    }
    void restoreFocus(back?.focus ?? null, patchSession);
  }

  async function restoreFocus(opener: Element | null, session: number): Promise<void> {
    // The head draws another button once the preview is off: look for it after that.
    await tick();
    await new Promise((resolve) => setTimeout(resolve, 0));
    if (disposed || session !== patchSession) return;
    if (opener instanceof HTMLElement && opener !== document.body && opener.isConnected) {
      opener.focus();
    } else if (!document.activeElement || document.activeElement === document.body) {
      (
        paneRoot?.querySelector<HTMLElement>('.patch-toggle') ??
        document.querySelector<HTMLElement>('.foot-preview-btn')
      )?.focus();
    }
  }

  /** Shows the patch with this step's chip pressed (the fix popover's link or Remove objects' Preview). */
  export function showPatchStep(key: string, point?: { x: number; y: number } | null): void {
    if (point && selectedMedia?.width && selectedMedia?.height) {
      const region = placeRegion(
        point,
        {
          width: selectedMedia.width,
          height: selectedMedia.height,
        },
        effectivePatchSize,
      );
      patchPositions = { ...patchPositions, [selectedMedia.id]: region };
      patchMoved(selectedMedia.id, region);
    }
    patchPicked = patchCompare ? key : null;
    showPatch(point);
  }

  function togglePatch(): void {
    if (patchPressed) closeByUser();
    else showPatch();
  }

  // The section preview of a video. The range is kept per file for the session; the player
  // keeps the time and rate it had when the bar opened, and gets them back when the user closes it.
  let sectionRanges: Record<string, SectionRange> = {};
  let sectionReturn: { mediaId: string; time: number; rate: number; focus: Element | null } | null =
    null;
  let sectionFor = '';
  $: sectionAvailable = sectionOffered && !editing && selectedMedia?.kind === 'video';
  $: sectionRange = selectedMedia ? (sectionRanges[selectedMedia.id] ?? null) : null;
  // Pressed exactly while the bar is on screen.
  $: sectionPressed = Boolean(
    sectionAvailable &&
    sectionShown &&
    !sectionBlocked &&
    sectionRange &&
    sectionFor === selectedMedia?.id,
  );
  $: sectionButtonTitle = sectionBlocked
    ? $t('modelPicker.availableWhenFinished')
    : sectionPressed
      ? $t('viewer.patch.closePreviewTitle')
      : sectionEmpty
        ? $t('viewer.patch.tickFixOrSize')
        : $t('viewer.patch.runsSectionTitle');
  // With a clip the viewer plays it against the same part of the original, starting on Split;
  // Original shows the whole video again, with the marked part, to change it.
  let sectionView: 'original' | 'split' | 'enhanced' = 'split';
  let sectionClipId = '';
  $: if ((sectionClip?.jobId ?? '') !== sectionClipId) {
    sectionClipId = sectionClip?.jobId ?? '';
    sectionView = 'split';
  }
  $: sectionHasClip = Boolean(
    sectionPressed &&
    sectionClip &&
    sectionClip.mediaId === selectedMedia?.id &&
    sectionState.kind === 'done',
  );
  $: sectionClipShown = Boolean(sectionHasClip && sectionView !== 'original');
  $: pillView = sectionHasClip ? sectionView : comparisonView;
  $: viewSwitchDisabledReason = painting
    ? $t('viewer.view.disabledPainting')
    : patchPressed
      ? $t('viewer.view.disabledSquare')
      : sectionPressed && !sectionHasClip
        ? $t('viewer.view.disabledSection')
        : loading
          ? $t('viewer.view.disabledLoading')
          : singleFrame
            ? comparisonNote || $t('viewer.view.disabledFraming')
            : !sectionHasClip && !canCompare
              ? $t('viewer.view.disabledNoResult')
              : '';
  $: showViewSwitchPill = Boolean(selectedMedia && (videoComparison || sourcePreview));
  // The preview ends by itself where the file it is for is not the one shown, or the job starts.
  $: if (
    sectionShown &&
    (!sectionAvailable || sectionBlocked || (selectedMedia && sectionFor !== selectedMedia.id))
  ) {
    sectionReturn = null;
    setSectionShown(false);
  }
  $: if (!sectionShown) sectionReturn = null;

  // Where the player of the video starts after the clip's player closes.
  let returnTo: { time: number; rate: number } | null = null;
  $: if (returnTo && selectedMedia?.id !== sectionFor) returnTo = null;

  function setRange(range: SectionRange): void {
    if (!selectedMedia) return;
    sectionRanges = { ...sectionRanges, [selectedMedia.id]: range };
    sectionMoved(selectedMedia.id, range);
  }

  /** Turning it on pauses the player at its frame and marks five seconds from there. */
  export function showSection(): void {
    if (!sectionAvailable || sectionBlocked || !selectedMedia || !videoPlayer) return;
    if (sectionPressed) return;
    if (sectionEmpty) return;
    const id = selectedMedia.id;
    const state = videoPlayer.playerState();
    const effFps = sequenceFps(selectedMedia);
    const seqDur =
      playableSequence && selectedMedia.frame_count > 0 && effFps > 0
        ? selectedMedia.frame_count / effFps
        : 0;
    const duration =
      state.displayDuration > 0
        ? state.displayDuration
        : seqDur > 0
          ? seqDur
          : state.duration > 0
            ? state.duration
            : selectedMedia.duration_seconds;
    const kept = sectionRanges[id];
    let range: SectionRange | null = kept && kept.end <= duration + 1e-6 ? kept : null;
    if (!range) {
      range = openingRange(videoPlayer.frameTime(), duration, effFps);
      if (!range) return;
    }
    sectionReturn = {
      mediaId: id,
      time: state.time,
      rate: state.rate,
      focus: document.activeElement,
    };
    returnTo = null;
    videoPlayer.pausePlayer();
    sectionFor = id;
    if (range !== kept) setRange(range);
    setSectionShown(true);
  }

  /** The user closes it (✕, Esc, P or the head button): the player goes back to its time and rate. */
  function closeSectionByUser(): void {
    const back = sectionReturn;
    const remounts = sectionClipShown;
    sectionReturn = null;
    setSectionShown(false);
    if (back && selectedMedia?.id === back.mediaId) {
      if (remounts) {
        // The clip's player gives way to the video's: the new one starts where this one was.
        returnTo = { time: back.time, rate: back.rate };
        previewWindowPosition = null;
      } else if (videoPlayer) {
        videoPlayer.goTo(back.time);
        videoPlayer.setRate(back.rate);
      }
    }
    void restoreSectionFocus(back?.focus ?? null);
  }

  async function restoreSectionFocus(opener: Element | null): Promise<void> {
    await tick();
    await new Promise((resolve) => setTimeout(resolve, 0));
    if (disposed) return;
    if (opener instanceof HTMLElement && opener !== document.body && opener.isConnected) {
      opener.focus();
    } else if (!document.activeElement || document.activeElement === document.body) {
      (
        paneRoot?.querySelector<HTMLElement>('.patch-toggle') ??
        document.querySelector<HTMLElement>('.foot-preview-btn')
      )?.focus();
    }
  }

  export function toggleSection(): void {
    if (sectionPressed) closeSectionByUser();
    else showSection();
  }

  /**
   * P opens and closes the section preview, Esc closes it, I and O mark its ends (with Shift
   * they go to them). P and Esc work while focus is in the viewer or on nothing, also on the
   * timeline; I and O while the bar is on. None of them in a text field.
   */
  function sectionKey(event: KeyboardEvent): boolean {
    if (selectedMedia?.kind !== 'video' || !sectionAvailable) return false;
    if (event.metaKey || event.ctrlKey || event.altKey || event.repeat) return false;
    if (event.defaultPrevented) return false;
    const key = event.key.toLowerCase();
    if (event.key !== 'Escape' && key !== 'p' && key !== 'i' && key !== 'o') return false;
    if (paneRoot && getComputedStyle(paneRoot).display === 'none') return false;
    const target = event.target instanceof Element ? event.target : null;
    const marking = key === 'i' || key === 'o';
    if (
      target &&
      target !== document.body &&
      target !== document.documentElement &&
      (target.closest(
        'textarea, select, [contenteditable], [aria-modal="true"], [role="listbox"], [role="combobox"], [role="menu"]',
      ) ||
        target.closest('input:not(.transport-scrubber)') ||
        // P and Esc work where the viewer has the focus; I and O wherever the bar is on.
        (!marking &&
          target.closest(
            '.preview-pane, nav.compact-nav, nav[aria-label="Workspace"], .foot-preview-btn, .preview-menu, .media-list',
          ) === null))
    ) {
      return false;
    }
    if (event.key === 'Escape') {
      if (!sectionPressed) return false;
      // A tip, a popover or a dialog takes its own Escape first: judge it once all have run.
      setTimeout(() => {
        if (!event.defaultPrevented && sectionPressed) closeSectionByUser();
      }, 0);
      return false;
    }
    if (key === 'p') {
      toggleSection();
      event.preventDefault();
      return true;
    }
    if (!sectionPressed || !videoPlayer) return false;
    const handle = key === 'i' ? 'start' : 'end';
    if (event.shiftKey) videoPlayer.jumpToSection(handle);
    else videoPlayer.markSection(handle);
    event.preventDefault();
    return true;
  }

  $: handleStagePreviewChange(stagePreview);
  // A video run's frame is named, so it does not read as a finished result (GUI test R2 B2-12).
  $: shownStepLabel =
    stepLabel ||
    (processing && selectedMedia?.kind === 'video' && videoSourcePreview
      ? $t('viewer.video.livePreview')
      : '');
  $: displayedSourcePreview =
    (processing &&
      !holdingOriginal &&
      (videoSourcePreview ||
        (showLiveTiles && !resultPreview && !pairShown ? committedStagePreview : ''))) ||
    sourcePreview;
  $: deferredPreview = Boolean(
    videoEngineBusy &&
    selectedMedia &&
    !sourcePreview &&
    (selectedMedia.probe_status === 'pending' ||
      (selectedMedia.probe_status === 'ready' && selectedMedia.kind === 'image')),
  );
  $: waitingForVideoFrame =
    processing &&
    selectedMedia?.kind === 'video' &&
    progressiveFrame > 0 &&
    videoSourceFrame !== progressiveFrame;
  // A finished video plays as a comparison; any other video plays alone. While a
  // job runs, the stage shows its live tiles instead. Image sequences play once
  // their background playback copy is ready (W-20).
  $: desiredVideoComparisonKey =
    selectedMedia?.kind !== 'video'
      ? ''
      : selectedMedia.image_sequence
        ? !playableSequence || !sourceSequenceProxyReady
          ? ''
          : sectionClipShown && sectionClip && !processing
            ? `${selectedMedia.id}:section:${sectionClip.jobId}`
            : completedVideoOutput
              ? resultIsSequence
                ? resultSequenceProxyReady
                  ? `${selectedMedia.id}:seq-pair:${videoResultId || completedVideoOutput}:${selectedMedia.proxy?.url ?? ''}:${videoResultProxy?.url ?? ''}`
                  : ''
                : `${selectedMedia.id}:${completedVideoOutput}`
              : processing || selectedMedia.probe_status !== 'ready'
                ? ''
                : `${selectedMedia.id}:seq-source:${selectedMedia.proxy?.url ?? ''}`
        : sectionClipShown && sectionClip && !processing
          ? `${selectedMedia.id}:section:${sectionClip.jobId}`
          : completedVideoOutput
            ? resultIsSequence
              ? ''
              : `${selectedMedia.id}:${completedVideoOutput}`
            : processing || selectedMedia.probe_status !== 'ready'
              ? ''
              : `${selectedMedia.id}:source`;
  $: if (desiredVideoComparisonKey !== videoComparisonKey) {
    void loadVideoComparison(desiredVideoComparisonKey);
  }
  let videoWasBusy = false;
  $: if (videoWasBusy !== videoEngineBusy) {
    videoWasBusy = videoEngineBusy;
    if (videoEngineBusy) previewRetryMediaId = '';
    if (!videoEngineBusy && videoComparisonKey && videoWaiting)
      void loadVideoComparison(
        videoComparisonKey,
        playbackFallbackUsed,
        previewWindowPosition ?? undefined,
      );
  }

  $: if ((selectedMedia?.id ?? '') !== viewedMediaId) {
    // The window decides whether a selection owns an open preview. An initially opened video
    // still starts in the normal player.
    if (!viewedMediaId && selectedMedia?.kind === 'video' && patchShown) setPatchShown(false);
    viewedMediaId = selectedMedia?.id ?? '';
    patchVideoPlaying = false;
    previewNaturalWidth = Math.max(1, selectedMedia?.width ?? 1);
    previewNaturalHeight = Math.max(1, selectedMedia?.height ?? 1);
    sourcePreviewWidth = 0;
    sourcePreviewHeight = 0;
    laidOutSourcePreview = '';
    previewRetryMediaId = '';
    patchPicked = null;
    patchVideoReady = false;
    clearScheduledRegions(true);
    resetProgressivePreview();
    resetMediaViewport();
    if (patchShown) comparisonView = 'original';
    scheduleViewportReset();
  }

  $: if (sourcePreview && sourcePreview !== laidOutSourcePreview) {
    laidOutSourcePreview = sourcePreview;
    scheduleViewportReset();
  }

  $: if (
    selectedMedia &&
    selectedMedia.probe_status === 'ready' &&
    !sourcePreview &&
    !videoEngineBusy
  ) {
    void repairSelectedPreview();
  }

  let videoHudEl: HTMLElement | null = null;
  let videoHudObserver: ResizeObserver | undefined;
  function syncVideoHudRoom(): void {
    if (!canvasWell) return;
    const hud = canvasWell.querySelector<HTMLElement>('.video-hud');
    if (hud !== videoHudEl) {
      if (videoHudEl) videoHudObserver?.unobserve(videoHudEl);
      videoHudEl = hud;
      if (hud) videoHudObserver?.observe(hud);
    }
    const height = hud ? Math.ceil(hud.getBoundingClientRect().height) : 0;
    if (height > 0) canvasWell.style.setProperty('--video-hud-room', `${height + 10}px`);
    else canvasWell.style.removeProperty('--video-hud-room');
    // The Original / Split / Result switch and the playback notes sit above the video bar;
    // the picture is fitted above them, so they never cover it (GUI test R2 B2-08).
    const well = canvasWell.getBoundingClientRect();
    let top = well.bottom;
    if (hud) {
      for (const overlay of canvasWell.querySelectorAll<HTMLElement>(
        '.comparison-view-pill, .playback-note, .viewer-banner, .playback-preparation',
      )) {
        if (overlay.closest('.video-comparison')) continue;
        const box = overlay.getBoundingClientRect();
        if (box.height > 0) top = Math.min(top, box.top);
      }
    }
    const room = Math.ceil(well.bottom - top) - (height + 10);
    if (room > 0) canvasWell.style.setProperty('--video-overlay-room', `${room + 6}px`);
    else canvasWell.style.removeProperty('--video-overlay-room');
  }
  $: if (canvasWell) {
    void videoComparison;
    void videoPreparation;
    void videoWaiting;
    void patchBar;
    void sectionPressed;
    void tick().then(syncVideoHudRoom);
  }

  onMount(() => {
    const preparationClock = setInterval(() => {
      if (videoPreparation)
        videoPreparationElapsed = Math.floor((Date.now() - videoPreparationStarted) / 1000);
    }, 1000);
    const observer =
      typeof ResizeObserver === 'undefined'
        ? undefined
        : new ResizeObserver(() => {
            updateViewport();
            syncVideoHudRoom();
          });
    videoHudObserver =
      typeof ResizeObserver === 'undefined' ? undefined : new ResizeObserver(syncVideoHudRoom);
    if (canvasWell) observer?.observe(canvasWell);
    syncVideoHudRoom();
    scheduleViewportReset();
    return () => {
      disposed = true;
      clearInterval(preparationClock);
      if (videoRequestId) void api.cancelVideoComparison(videoRequestId).catch(() => {});
      if (windowPrefetch) void api.cancelVideoComparison(windowPrefetch.requestId).catch(() => {});
      void playbackListener?.then((unlisten) => unlisten()).catch(() => {});
      observer?.disconnect();
      videoHudObserver?.disconnect();
      videoHudEl = null;
      progressiveGeneration += 1;
      clearTimeout(stagePreviewTimer);
      stagePreviewTimer = undefined;
      dismissHoldMHint();
      clearTimeout(regionTimer);
      clearTimeout(cropWatch);
      regionKey = '';
      hadRegionRequest = false;
      regionQueue = regionQueue
        .catch(() => {})
        .then(() => clearRegions())
        .catch(() => {});
    };
  });

  function clearScheduledRegions(notifyHost: boolean): void {
    clearTimeout(regionTimer);
    clearTimeout(cropWatch);
    regionKey = '';
    if (notifyHost && hadRegionRequest) {
      hadRegionRequest = false;
      regionQueue = regionQueue
        .catch(() => {})
        .then(() => clearRegions())
        .catch(() => {});
    }
  }

  function scheduleRegions(
    key: string,
    mediaId: string,
    generation: number,
    regions: PreviewRegions,
  ): void {
    if (!mediaId || key === regionKey) return;
    if (key !== cropRetryKey) cropRetryKey = '';
    const anyRequested = Boolean(regions.original || regions.showing || regions.against);
    if (!anyRequested && !hadRegionRequest) {
      regionKey = key;
      return;
    }
    regionKey = key;
    clearTimeout(regionTimer);
    clearTimeout(cropWatch);
    regionTimer = setTimeout(() => {
      hadRegionRequest = anyRequested;
      const send = () => (disposed ? undefined : requestRegions(mediaId, generation, regions));
      regionQueue = regionQueue
        .catch(() => {})
        .then(send)
        // A refused crop request left the zoom soft without a word (#230): say so, try once more.
        .catch((error) => {
          console.warn('LocalSR: the full-resolution crop was refused, trying again', error);
          return new Promise((resolve) => setTimeout(resolve, 400)).then(() =>
            regionKey === key ? send() : undefined,
          );
        })
        .then(() => {
          if (anyRequested && regionKey === key && !disposed) watchCrops(key);
        })
        .catch((error) => console.warn('LocalSR: no full-resolution crop', error));
    }, 160);
  }

  /** The sides whose crop the view asks for but does not show. */
  function missingCrops(): string[] {
    return [
      desiredRegions.original && !currentOriginalRegion ? 'original' : '',
      desiredRegions.showing && !currentShowingRegion ? 'showing' : '',
      desiredRegions.against && !currentReferenceRegion ? 'against' : '',
    ].filter(Boolean);
  }

  // A crop that has not come long after it was asked for is recorded for a problem report,
  // and not asked for again: a large result's crop can take that long, and asking again
  // would start it over (#230).
  function watchCrops(key: string): void {
    clearTimeout(cropWatch);
    cropWatch = setTimeout(() => {
      if (regionKey !== key || disposed) return;
      const missing = missingCrops();
      if (missing.length > 0)
        void noteCrop(
          'pane_missing',
          `${missing.join(', ')} after ${CROP_WATCH_MS / 1000} s`,
        ).catch(() => {});
    }, CROP_WATCH_MS);
  }

  // A crop image that does not load leaves its side soft: the host is asked for this view
  // once more, which stores the crop again (#230).
  function cropFailed(): void {
    void noteCrop('pane_load_failed', missingCrops().join(', ') || 'crop image').catch(() => {});
    if (!canRequestRegions || !selectedMedia || cropRetryKey === desiredRegionKey) return;
    cropRetryKey = desiredRegionKey;
    regionKey = '';
    scheduleRegions(desiredRegionKey, selectedMedia.id, pairGeneration, desiredRegions);
  }

  export function actualSize(): void {
    if (videoPlayer) videoPlayer.actualSize();
    else setZoom(actualPixelZoom);
  }

  export function allowPreviewRetry(): void {
    previewRetryMediaId = '';
  }

  function scheduleViewportReset(): void {
    void tick().then(() => {
      if (disposed) return;
      updateViewport(true);
      // The native webview can report a transient 0×0/1×1 rectangle during
      // its first layout pass. Re-check on the next painted frame so an image
      // selected at startup cannot remain as a one-pixel stage.
      if (typeof requestAnimationFrame === 'function') {
        requestAnimationFrame(() => updateViewport(true));
      }
    });
  }

  async function repairSelectedPreview(): Promise<void> {
    const media = selectedMedia;
    if (!media || !api.isTauri() || previewRetryMediaId === media.id) return;
    previewRetryMediaId = media.id;
    try {
      await api.probePath(media.path);
    } catch (error) {
      console.error('Could not refresh the selected media preview', error);
    }
  }

  function onSourcePreviewError(): void {
    previewRetryMediaId = '';
    if (!videoEngineBusy) void repairSelectedPreview();
  }

  function clearProgressiveCanvas(): void {
    stageTilesDrawn = 0;
    progressiveOutputWidth = 0;
    progressiveOutputHeight = 0;
    progressiveVisible = false;
    progressivePendingCount = 0;
    lastProgressivePaintAt = 0;
    activeTileVisible = false;
    progressiveGeneration += 1;
    progressiveWork = Promise.resolve();
    const context = progressiveCanvas?.getContext('2d');
    if (progressiveCanvas && context) {
      context.clearRect(0, 0, progressiveCanvas.width, progressiveCanvas.height);
    }
  }

  function showStartedTile(): void {
    const started = startedTile;
    if (!started || selectedMedia?.kind === 'video' || started.jobId !== progressiveJobId) return;
    if (numeric(started.data.stage_index) !== progressiveStage) return;
    const percentage = tilePercentages(
      tileFromData(started.data),
      boundedPreviewSize({
        width: numeric(started.data.image_width),
        height: numeric(started.data.image_height),
      }),
    );
    if (!percentage) return;
    activeTileX = percentage.x;
    activeTileY = percentage.y;
    activeTileWidth = percentage.width;
    activeTileHeight = percentage.height;
    activeTileVisible = true;
    enqueueProgressiveTile(started.data, started.jobId, progressiveGeneration);
  }

  function handleStagePreviewChange(url: string): void {
    if (!url) {
      clearTimeout(stagePreviewTimer);
      stagePreviewTimer = undefined;
      committedStagePreview = '';
      decodingStagePreview = '';
      stagePreviewGeneration += 1;
      stageDecodeWork = Promise.resolve();
      awaitingStagePreview = false;
      pendingStepClear = false;
      pendingStepTiles = [];
      return;
    }
    if (url === committedStagePreview || url === decodingStagePreview) return;
    const generation = ++stagePreviewGeneration;
    decodingStagePreview = url;
    const work = decodeStageImage(url)
      .then(() => {
        if (disposed || generation !== stagePreviewGeneration || stagePreview !== url) return;
        decodingStagePreview = '';
        committedStagePreview = url;
        const shouldClear = progressiveVisible || awaitingStagePreview;
        awaitingStagePreview = false;
        pendingStepClear = false;
        clearTimeout(stagePreviewTimer);
        stagePreviewTimer = undefined;
        const toFlush = pendingStepTiles;
        pendingStepTiles = [];
        if (shouldClear) {
          clearProgressiveCanvas();
          showStartedTile();
        }
        if (toFlush.length > 0) {
          const tileGeneration = progressiveGeneration;
          for (const entry of toFlush) {
            enqueueProgressiveTile(entry.data, entry.jobId, tileGeneration);
          }
        }
      })
      .catch(() => {
        if (generation === stagePreviewGeneration && decodingStagePreview === url) {
          decodingStagePreview = '';
        }
      });
    stageDecodeWork = work;
  }

  async function decodeStageImage(source: string): Promise<HTMLImageElement> {
    if (!source) throw new Error('preview source is empty');
    const image = new Image();
    if (typeof image.decode === 'function') {
      image.src = source;
      await image.decode();
      return image;
    }
    await new Promise<void>((resolve, reject) => {
      image.onload = () => resolve();
      image.onerror = () => reject(new Error('preview image could not be decoded'));
      image.src = source;
    });
    return image;
  }

  export function resetProgressivePreview(jobId = '', frame = -1): void {
    if (jobId !== progressiveJobId || frame !== videoSourceFrame) {
      videoSourceFrame = -1;
      videoSourcePreview = '';
    }
    if (!jobId || jobId !== progressiveJobId) {
      committedStagePreview = '';
      decodingStagePreview = '';
      stagePreviewGeneration += 1;
      stageDecodeWork = Promise.resolve();
    }
    clearTimeout(stagePreviewTimer);
    stagePreviewTimer = undefined;
    awaitingStagePreview = false;
    pendingStepClear = false;
    pendingStepTiles = [];
    progressiveFrame = frame;
    progressiveStage = 0;
    startedTile = null;
    progressiveJobId = jobId;
    clearProgressiveCanvas();
  }

  function isFullImageTile(tile: OutputTile): boolean {
    return (
      tile.image_width > 0 &&
      tile.image_height > 0 &&
      tile.output_x === 0 &&
      tile.output_y === 0 &&
      tile.output_width === tile.image_width &&
      tile.output_height === tile.image_height
    );
  }

  export function queueVideoSource(message: WorkerEnvelope, activeJobId: string): void {
    const data = message.data;
    const jobId = String(data.job_id ?? '');
    const frame = Number(data.frame_index ?? -1);
    if (
      !jobId ||
      jobId !== activeJobId ||
      frame < 0 ||
      frame < progressiveFrame ||
      typeof data.jpeg_base64 !== 'string' ||
      !data.jpeg_base64
    )
      return;
    if (jobId !== progressiveJobId || frame > progressiveFrame)
      resetProgressivePreview(jobId, frame);
    videoSourceFrame = frame;
    videoSourcePreview = `data:image/jpeg;base64,${data.jpeg_base64}`;
  }

  function enqueueProgressiveTile(
    data: WorkerEnvelope['data'],
    jobId: string,
    generation: number,
  ): void {
    progressivePendingCount += 1;
    progressiveWork = progressiveWork
      .then(() => paintProgressiveTile(data, jobId, generation))
      .catch((error) => console.error('Could not draw progressive tile', error))
      .finally(() => {
        if (generation === progressiveGeneration) {
          progressivePendingCount = Math.max(0, progressivePendingCount - 1);
        }
      });
  }

  export function queueProgressiveTile(message: WorkerEnvelope, activeJobId: string): void {
    const data = message.data;
    const jobId = String(data.job_id ?? '');
    if (!jobId || jobId !== activeJobId) return;
    const phase = String(data.phase ?? '');
    const frame = Number(data.frame_index ?? -1);
    const stage = numeric(data.stage_index);
    const tile = tileFromData(data);
    const encoded = typeof data.jpeg_base64 === 'string' ? data.jpeg_base64 : '';
    const fullImage = phase === 'completed' && Boolean(encoded) && isFullImageTile(tile);
    if (fullImage && selectedMedia?.kind !== 'video') return;
    if (jobId === progressiveJobId && stage < progressiveStage) return;
    if (frame >= 0 && frame < progressiveFrame) return;
    if (frame > progressiveFrame || phase === 'reset') {
      resetProgressivePreview(jobId, frame);
      progressiveStage = stage;
    }
    if (!progressiveJobId) progressiveJobId = jobId;
    if (jobId !== progressiveJobId) return;
    if (stage > progressiveStage) {
      const hadTiles = progressiveVisible && stageTilesDrawn > 0 && selectedMedia?.kind !== 'video';
      progressiveStage = stage;
      if (hadTiles) {
        if (!awaitingStagePreview) {
          awaitingStagePreview = true;
          pendingStepClear = false;
          pendingStepTiles = [];
          clearTimeout(stagePreviewTimer);
          const generation = progressiveGeneration;
          stagePreviewTimer = setTimeout(() => {
            stagePreviewTimer = undefined;
            if (disposed || generation !== progressiveGeneration || !awaitingStagePreview) return;
            awaitingStagePreview = false;
            pendingStepClear = true;
            pendingStepTiles = [];
          }, 2000);
        }
      } else {
        awaitingStagePreview = false;
        pendingStepClear = false;
        pendingStepTiles = [];
        clearTimeout(stagePreviewTimer);
        stagePreviewTimer = undefined;
        progressiveOutputWidth = 0;
        progressiveOutputHeight = 0;
      }
    }

    const now = typeof performance === 'undefined' ? Date.now() : performance.now();
    if (phase === 'started') startedTile = { data, jobId };
    else if (phase === 'completed') startedTile = null;
    if (phase === 'started') {
      // Geometry is cheap; never sample it together with JPEG decoding. Fast
      // restoration models can finish several tiles within one display frame.
      // Keep the newest model position even while older JPEGs are decoding.
      const percentage = tilePercentages(
        tile,
        boundedPreviewSize({ width: tile.image_width, height: tile.image_height }),
      );
      if (percentage) {
        activeTileX = percentage.x;
        activeTileY = percentage.y;
        activeTileWidth = percentage.width;
        activeTileHeight = percentage.height;
        activeTileVisible = true;
      }
      if (awaitingStagePreview || pendingStepClear || progressiveVisible) return;
    }
    if (phase === 'completed') {
      // Completion metadata has no pixels. It must not consume the display
      // throttle before the asynchronous JPEG arrives a few milliseconds later.
      if (!data.jpeg_base64) {
        const percentage = tilePercentages(tile, progressiveCanvas);
        if (
          percentage &&
          percentage.x === activeTileX &&
          percentage.y === activeTileY &&
          percentage.width === activeTileWidth &&
          percentage.height === activeTileHeight
        ) {
          activeTileVisible = false;
        }
        return;
      }
      if (awaitingStagePreview) {
        if (pendingStepTiles.length < 64) {
          pendingStepTiles.push({ data, jobId });
        }
        return;
      }
      if (pendingStepClear) {
        pendingStepClear = false;
        clearProgressiveCanvas();
      }
      // Decoding every JPEG can monopolize WKWebView when a lightweight model
      // finishes many tiny tiles per second. A sampled live mosaic stays useful
      // while preserving input responsiveness; completion always loads the
      // authoritative full output image.
      if (
        (lastProgressivePaintAt > 0 && now - lastProgressivePaintAt < 75) ||
        progressivePendingCount >= 3
      ) {
        return;
      }
      lastProgressivePaintAt = now;
    } else if (progressivePendingCount >= 3) {
      return;
    }

    enqueueProgressiveTile(data, jobId, progressiveGeneration);
  }

  function tileFromData(data: WorkerEnvelope['data']): OutputTile {
    return {
      output_x: numeric(data.output_x),
      output_y: numeric(data.output_y),
      output_width: numeric(data.output_width),
      output_height: numeric(data.output_height),
      image_width: numeric(data.image_width),
      image_height: numeric(data.image_height),
      grid_width:
        ((numeric(data.active_tile_size) || activeTileSize) * numeric(data.image_width)) /
        Math.max(1, selectedMedia?.width ?? 1),
      grid_height:
        ((numeric(data.active_tile_size) || activeTileSize) * numeric(data.image_height)) /
        Math.max(1, selectedMedia?.height ?? 1),
    };
  }

  async function paintProgressiveTile(
    data: WorkerEnvelope['data'],
    jobId: string,
    generation: number,
  ): Promise<void> {
    if (generation !== progressiveGeneration || jobId !== progressiveJobId) return;
    const phase = String(data.phase ?? '');
    const tile = tileFromData(data);
    if (tile.image_width <= 0 || tile.image_height <= 0) return;

    if (phase === 'reset') {
      progressiveOutputWidth = 0;
      progressiveOutputHeight = 0;
      progressiveVisible = false;
      activeTileVisible = false;
      return;
    }
    // Video VAE regions and the regions of photo steps (the windows of Dust & scratches, a face, a
    // strip of Low light) differ in size and may overlap: no regular grid stands for them.
    const ready = await ensureProgressiveCanvas(
      tile,
      jobId,
      generation,
      Boolean(data.processing_stage) || data.regions === true,
    );
    if (!ready || generation !== progressiveGeneration || jobId !== progressiveJobId) return;

    const percentage = tilePercentages(tile, progressiveCanvas);
    // Started geometry was applied synchronously. An older queued event must
    // not move the outline backwards when its canvas initialization finishes.
    if (phase === 'started') return;

    if (phase !== 'completed') return;
    const encoded = typeof data.jpeg_base64 === 'string' ? data.jpeg_base64 : '';
    const canvas = progressiveCanvas;
    const context = canvas?.getContext('2d');
    const destination = canvas
      ? canvasTileRect(tile, { width: canvas.width, height: canvas.height })
      : null;
    if (encoded && canvas && context && destination) {
      const image = await loadHtmlImage(`data:image/jpeg;base64,${encoded}`);
      if (generation !== progressiveGeneration || jobId !== progressiveJobId) return;
      context.drawImage(image, destination.x, destination.y, destination.width, destination.height);
      stageTilesDrawn += 1;
    }
    // JPEG encoding is asynchronous: a previous tile can arrive after the
    // next tile started. Keep that newer model tile's outline visible.
    if (
      percentage &&
      percentage.x === activeTileX &&
      percentage.y === activeTileY &&
      percentage.width === activeTileWidth &&
      percentage.height === activeTileHeight
    ) {
      activeTileVisible = false;
    }
  }

  async function ensureProgressiveCanvas(
    tile: OutputTile,
    jobId: string,
    generation: number,
    overlappingRegions = false,
  ): Promise<boolean> {
    if (decodingStagePreview) {
      await stageDecodeWork;
      if (generation !== progressiveGeneration || jobId !== progressiveJobId) return false;
    }
    const canvas = progressiveCanvas;
    if (!canvas) return false;
    if (
      progressiveOutputWidth === tile.image_width &&
      progressiveOutputHeight === tile.image_height &&
      canvas.width > 1 &&
      canvas.height > 1
    ) {
      return true;
    }

    const size = boundedPreviewSize({ width: tile.image_width, height: tile.image_height });
    canvas.width = size.width;
    canvas.height = size.height;
    const context = canvas.getContext('2d');
    if (!context) return false;
    if (selectedMedia?.kind === 'video') {
      // The current decoded frame stays in its own image layer. A late source
      // JPEG must never erase completed model pixels in the canvas above it.
      context.clearRect(0, 0, size.width, size.height);
      // VAE regions overlap; a regular HAT grid would misrepresent their bounds.
      if (!overlappingRegions) paintTileGrid(context, tile, size, true);
      progressiveOutputWidth = tile.image_width;
      progressiveOutputHeight = tile.image_height;
      progressiveVisible = true;
      return true;
    }
    const stageBase = committedStagePreview;
    context.fillStyle = themeColor('--preview-canvas-background');
    context.fillRect(0, 0, size.width, size.height);
    try {
      const source = await loadHtmlImage(stageBase || sourcePreview);
      if (generation !== progressiveGeneration || jobId !== progressiveJobId) return false;
      if (source) context.drawImage(source, 0, 0, size.width, size.height);
    } catch {
      // The bounded mosaic can still show completed tiles while the source
      // preview is being repaired independently.
    }
    // Image restoration is 1×, while upscalers can be 2×/4×. Paint the
    // pending grid from the worker's actual output bounds for both tasks, also
    // over the picture an earlier step left.
    if (!overlappingRegions) paintTileGrid(context, tile, size, true);
    progressiveOutputWidth = tile.image_width;
    progressiveOutputHeight = tile.image_height;
    progressiveVisible = true;
    return true;
  }

  function loadHtmlImage(source: string): Promise<HTMLImageElement> {
    return new Promise((resolve, reject) => {
      if (!source) {
        reject(new Error('preview source is empty'));
        return;
      }
      const image = new Image();
      image.onload = () => resolve(image);
      image.onerror = () => reject(new Error('preview image could not be decoded'));
      image.src = source;
    });
  }

  function numeric(value: unknown): number {
    const number = Number(value ?? 0);
    return Number.isFinite(number) ? number : 0;
  }

  // Dust & scratches. The mode starts at Paint each time painting opens; Space held moves the
  // picture instead of painting.
  let maskPaint: MaskPaint | undefined;
  let paintMode: RepairStroke['mode'] = 'paint';
  let lastPaintTargetStep = '';
  let spaceHeld = false;
  let paintRing: { x: number; y: number } | null = null;
  const mac = detectPlatform() === 'macos';
  $: paintsHere = painting && selectedMedia?.kind === 'image' && Boolean(sourcePreview);
  $: {
    const activeStep = painting ? targetStep(paintTarget) : '';
    if (activeStep !== lastPaintTargetStep) {
      lastPaintTargetStep = activeStep;
      paintMode = 'paint';
    }
  }
  $: if (!painting) {
    paintMode = 'paint';
    spaceHeld = false;
    paintRing = null;
  }
  $: paintImage = {
    width: Math.max(1, selectedMedia?.width ?? 1),
    height: Math.max(1, selectedMedia?.height ?? 1),
  };
  $: paintLimits = brushLimits(paintImage);
  $: brush = Math.min(paintLimits.max, Math.max(paintLimits.min, paintSize || paintLimits.first));

  function ringAt(event: PointerEvent): { x: number; y: number } | null {
    if (!canvasWell || spaceHeld || dragging) return null;
    const box = canvasWell.getBoundingClientRect();
    return { x: event.clientX - box.left, y: event.clientY - box.top };
  }

  /** The shimmer's clip box around the painted edit mask; inverted masks stay unclipped. */
  $: editSweepBounds =
    editing &&
    processing &&
    selectedMedia?.kind === 'image' &&
    selectedMedia.width > 0 &&
    selectedMedia.height > 0 &&
    editMaskStrokes.length > 0
      ? paintBounds(editMaskStrokes, {
          width: selectedMedia.width,
          height: selectedMedia.height,
        })
      : null;
  $: sweepClip = (() => {
    if (!editSweepBounds || editSweepBounds.inverted || !selectedMedia) return '';
    const imgLeft = canvasWidth / 2 + panX - (stageWidth * zoom) / 2;
    const imgTop = canvasHeight / 2 + panY - (stageHeight * zoom) / 2;
    const sx = (stageWidth * zoom) / Math.max(1, selectedMedia.width);
    const sy = (stageHeight * zoom) / Math.max(1, selectedMedia.height);
    const top = Math.max(0, Math.round(imgTop + editSweepBounds.top * sy));
    const left = Math.max(0, Math.round(imgLeft + editSweepBounds.left * sx));
    const right = Math.max(0, Math.round(canvasWidth - (imgLeft + editSweepBounds.right * sx)));
    const bottom = Math.max(0, Math.round(canvasHeight - (imgTop + editSweepBounds.bottom * sy)));
    return `clip-path:inset(${top}px ${right}px ${bottom}px ${left}px)`;
  })();

  /** The area's strokes swapped, as one step; null when the host would not take the list. */
  $: invertedArea = paintTarget.kind === 'area' ? inverted(paintHistory.strokes, paintImage) : null;

  function invertArea(): void {
    if (invertedArea) onPaint(commit(paintHistory, invertedArea));
  }

  function addStroke(stroke: RepairStroke): void {
    onPaint(commit(paintHistory, [...paintHistory.strokes, stroke]));
  }

  // `N` and `Shift+N` go to the next and the previous found mark and ring the current one.
  let markShown: number | null = null;
  let markRingShown = false;
  $: if (!painting || foundMarks.length === 0) {
    markShown = null;
    markRingShown = false;
  }
  $: (foundMarks, (markShown = null), (markRingShown = false));
  $: activeFoundMark =
    painting && paintTarget.kind === 'repair' && markRingShown && markShown !== null
      ? (foundMarks[markShown] ?? null)
      : null;
  $: markAnnouncement =
    activeFoundMark && markShown !== null
      ? $t('viewer.mark.announcement', {
          index: fmtInt(markShown + 1),
          total: fmtInt(foundMarks.length),
        })
      : '';
  $: liveRepairMarks =
    paintHistory.strokes.length > 0 || paintHistory.past.length > 0
      ? marksCount({
          repair_marks: findFound + paintMarks(paintHistory.strokes),
          repair_found: findFound,
        })
      : marksCount({
          repair_marks: Math.max(selectedMedia?.repair_marks ?? 0, findFound),
          repair_found: findFound,
        });

  /** Brings a mark into view if hidden or tiny, without changing the view otherwise. */
  function showMark(mark: FoundMark): void {
    const next = viewForMark(mark, {
      canvas: { width: canvasWidth, height: canvasHeight },
      stage: { width: stageWidth, height: stageHeight },
      image: paintImage,
      zoom,
      pan: { x: panX, y: panY },
      minZoom,
      maxZoom,
    });
    zoom = next.zoom;
    panX = next.pan.x;
    panY = next.pan.y;
  }

  function stepMark(direction: 1 | -1): boolean {
    const next = nextMark(foundMarks, markShown, direction);
    if (next === null) return false;
    markShown = next;
    markRingShown = true;
    showMark(foundMarks[next]);
    return true;
  }

  /** The painting keys; false when the key is not one of them or focus is where it types. */
  function paintKey(event: KeyboardEvent): boolean {
    const target = event.target instanceof Element ? event.target : null;
    if (
      target?.closest(
        'input:not([type="range"]), textarea, select, [contenteditable], [aria-modal="true"], [role="listbox"], [role="combobox"], [role="menu"]',
      )
    ) {
      return false;
    }
    const key = event.key.toLowerCase();
    const command = event.metaKey || event.ctrlKey;
    if (event.key === ' ' && !command) {
      if (
        target?.closest(
          'button, input, [role="slider"], [role="switch"], [role="checkbox"], [role="radio"]',
        )
      ) {
        return false;
      }
      spaceHeld = true;
      paintRing = null;
    } else if (command && key === 'z') {
      onPaint(event.shiftKey ? redo(paintHistory) : undo(paintHistory));
    } else if (event.ctrlKey && key === 'y') {
      onPaint(redo(paintHistory));
    } else if (
      (event.key === '[' || event.key === ']') &&
      !event.metaKey &&
      (!event.ctrlKey || event.altKey)
    ) {
      // German, Swiss and French Mac layouts type [ ] with Option, Windows ones with AltGr
      // (Ctrl+Alt); ⌘[ and Ctrl+[ stay free.
      onPaintSize(stepBrush(brush, event.key, paintImage));
    } else if (command || event.altKey) {
      return false;
    } else if (key === 'n') {
      // Only for Dust & scratches with marks found, and not while the bar's popover is open.
      if (paintTarget.kind !== 'repair' || document.querySelector('.paint-bar .pop')) return false;
      if (!stepMark(event.shiftKey ? -1 : 1)) return false;
    } else if (key === 'b') {
      paintMode = 'paint';
    } else if (key === 'e') {
      paintMode = 'erase';
    } else if (event.key === 'Escape') {
      if (event.defaultPrevented) return false;
      // An open popover of the bar (Find marks) takes this Escape and closes.
      if (document.querySelector('.paint-bar .pop')) return false;
      onPaintDone();
    } else {
      return false;
    }
    event.preventDefault();
    return true;
  }

  function onWheel(event: WheelEvent): void {
    if ((videoComparison && !patchBar) || !sourcePreview || event.deltaY === 0) return;
    event.preventDefault();
    setZoom(zoom * (event.deltaY < 0 ? 1.12 : 1 / 1.12), event.clientX, event.clientY);
  }

  function pointerDown(event: PointerEvent): void {
    if (videoComparison && !patchBar) return;
    const target = event.target instanceof Element ? event.target : null;
    if (paintsHere) {
      if (target?.closest('button, input, select, textarea')) return;
      if (event.button === 0 && !spaceHeld && target?.closest('.found-region-outline')) return;
      if (event.button === 0 && !spaceHeld) {
        maskPaint?.begin(event);
        (event.currentTarget as HTMLElement).setPointerCapture?.(event.pointerId);
        event.preventDefault();
        return;
      }
      // Space and the main button, or the middle button, move the picture.
      if (event.button !== 0 && event.button !== 1) return;
      event.preventDefault();
      startPan(event);
      return;
    }
    if (event.button !== 0) return;
    if (splitActive && shownView === 'split' && target?.closest('.compare-line')) {
      draggingComparison = true;
      dragging = false;
      dismissHoldMHint();
      updateComparisonFromPointer(event.clientX);
      (event.currentTarget as HTMLElement).setPointerCapture?.(event.pointerId);
      event.preventDefault();
      return;
    }
    if (target?.closest('button, input, select, textarea, a')) return;
    dismissHoldMHint();
    patchLayer?.dismissHint();
    // Preview square is repositioned only via its Move handle so stray clicks never trigger recompute.
    clickStart = null;
    startPan(event);
  }

  const CLICK_SLOP = 4;
  let clickStart: { pointerId: number; x: number; y: number; panX: number; panY: number } | null =
    null;
  let patchLayer: PreviewPatch | undefined;

  /** The press at (x, y) of the canvas, as a point of the photo in source pixels; null off it. */
  function sourcePointAt(
    clientX: number,
    clientY: number,
    pan: { x: number; y: number },
  ): { x: number; y: number } | null {
    if (!canvasWell || !selectedMedia || stageWidth <= 0 || stageHeight <= 0) return null;
    const rectangle = canvasWell.getBoundingClientRect();
    const fx = (clientX - rectangle.left - rectangle.width / 2 - pan.x) / (zoom * stageWidth) + 0.5;
    const fy =
      (clientY - rectangle.top - rectangle.height / 2 - pan.y) / (zoom * stageHeight) + 0.5;
    if (fx < 0 || fx > 1 || fy < 0 || fy > 1) return null;
    return { x: fx * selectedMedia.width, y: fy * selectedMedia.height };
  }

  function placeByClick(event: PointerEvent): void {
    const start = clickStart;
    clickStart = null;
    if (!start || event.pointerId !== start.pointerId || event.type !== 'pointerup') return;
    if (Math.hypot(event.clientX - start.x, event.clientY - start.y) > CLICK_SLOP) return;
    if (!patchBar || !selectedMedia) return;
    // Where the photo was when the press began: a slip of the hand does not move the target.
    const point = sourcePointAt(start.x, start.y, { x: start.panX, y: start.panY });
    if (!point) return;
    patchLayer?.moveTo(
      placeRegion(
        point,
        { width: selectedMedia.width, height: selectedMedia.height },
        effectivePatchSize,
      ),
    );
  }

  function startPan(event: PointerEvent): void {
    const bounds = currentPanBounds();
    if (bounds.x <= 0 && bounds.minY >= 0 && bounds.maxY <= 0) return;
    dragging = true;
    dragStartX = event.clientX;
    dragStartY = event.clientY;
    panStartX = panX;
    panStartY = panY;
    (event.currentTarget as HTMLElement).setPointerCapture?.(event.pointerId);
  }

  function comparisonPointerDown(event: PointerEvent): void {
    if (event.button !== 0 || !splitActive) return;
    draggingComparison = true;
    dragging = false;
    dismissHoldMHint();
    updateComparisonFromPointer(event.clientX);
    (event.currentTarget as HTMLElement).setPointerCapture?.(event.pointerId);
    event.preventDefault();
  }

  function comparisonPointerMove(event: PointerEvent): void {
    if (!draggingComparison) return;
    updateComparisonFromPointer(event.clientX);
    event.preventDefault();
  }

  function comparisonPointerUp(event: PointerEvent): void {
    draggingComparison = false;
    const target = event.currentTarget as HTMLElement;
    if (target.hasPointerCapture?.(event.pointerId)) {
      target.releasePointerCapture?.(event.pointerId);
    }
  }

  function pointerMove(event: PointerEvent): void {
    if (paintsHere) {
      paintRing = ringAt(event);
      if (maskPaint?.stroking()) {
        maskPaint.extend(event);
        return;
      }
    }
    if (draggingComparison) {
      updateComparisonFromPointer(event.clientX);
      return;
    }
    // A press that has gone beyond the slop is a drag, also when it comes back to where it began.
    if (
      clickStart &&
      Math.hypot(event.clientX - clickStart.x, event.clientY - clickStart.y) > CLICK_SLOP
    ) {
      clickStart = null;
    }
    if (!dragging) return;
    const dx = event.clientX - dragStartX;
    const dy = event.clientY - dragStartY;
    const bounded = clampPatchPan(
      {
        x: panStartX + dx,
        y: panStartY + dy,
      },
      currentPanBounds(),
    );
    panX = bounded.x;
    panY = bounded.y;
  }

  function pointerUp(event?: PointerEvent): void {
    if (event) placeByClick(event);
    else clickStart = null;
    if (maskPaint?.stroking()) maskPaint.end();
    dragging = false;
    draggingComparison = false;
    if (event && (event.currentTarget as HTMLElement).hasPointerCapture?.(event.pointerId)) {
      (event.currentTarget as HTMLElement).releasePointerCapture?.(event.pointerId);
    }
  }

  /** A new divider position, held on the visible part of the image. */
  function placedComparison(percent: number): number {
    return comparisonGeometry(
      { width: canvasWidth, height: canvasHeight },
      { width: stageWidth, height: stageHeight },
      zoom,
      { x: panX, y: panY },
      percent,
    ).percent;
  }

  function updateComparisonFromPointer(clientX: number): void {
    if (!canvasWell) return;
    const rectangle = canvasWell.getBoundingClientRect();
    compare = placedComparison(comparisonFromPointer(clientX, rectangle.left, rectangle.width));
  }

  function compareKeyDown(event: KeyboardEvent): void {
    // Keys step through the visible image, the range the slider reports.
    const next = comparisonFromKey(100 - comparison.enhancedPercent, event.key, event.shiftKey);
    if (next === null) return;
    const x = comparison.left + ((comparison.right - comparison.left) * next) / 100;
    compare = (x / canvasWidth) * 100;
    event.preventDefault();
  }

  function holdsOriginalKey(event: KeyboardEvent): boolean {
    return event.key.toLowerCase() === 'm' && !event.metaKey && !event.ctrlKey && !event.altKey;
  }

  /** Focus is in the viewer pane or on nothing: where the preview's own keys work. */
  function focusInViewer(event: KeyboardEvent): boolean {
    // A pane that is not on screen (another page of the narrow layout) takes no keys.
    if (paneRoot && getComputedStyle(paneRoot).display === 'none') return false;
    const target = event.target instanceof Element ? event.target : null;
    if (!target || target === document.body || target === document.documentElement) return true;
    if (
      target.closest(
        'input, textarea, select, [contenteditable], [aria-modal="true"], [role="listbox"], [role="combobox"], [role="menu"]',
      )
    ) {
      return false;
    }
    // The Workspace buttons that show the viewer at 1024 px, and the file list, keep focus after a press.
    return (
      target.closest(
        '.preview-pane, nav.compact-nav, nav[aria-label="Workspace"], .foot-preview-btn, .preview-menu, .media-list',
      ) !== null
    );
  }

  /**
   * `P` opens or closes the preview, Esc closes it. True when the key was taken. A tip, a
   * popover or a dialog takes its Escape with preventDefault, and which listener of the window
   * runs first depends on when each was mounted; so the Escape is judged once all have run.
   */
  function patchKey(event: KeyboardEvent): boolean {
    if (event.metaKey || event.ctrlKey || event.altKey || event.repeat) return false;
    const isP = !event.shiftKey && event.key.toLowerCase() === 'p';
    if (!isP && event.key !== 'Escape') return false;
    if (event.defaultPrevented || !focusInViewer(event)) return false;
    if (event.key === 'Escape') {
      if (!patchPressed) return false;
      const session = patchSession;
      setTimeout(() => {
        if (session === patchSession && !event.defaultPrevented && patchPressed) closeByUser();
      }, 0);
      return false;
    }
    if (!patchPressed && !patchOffered) return false;
    if (patchPressed) closeByUser();
    else if (patchNeedsDownload && !patchDownloadProgress && onPatchDownloadAsk)
      onPatchDownloadAsk();
    else if (patchNeedsDownload && !patchDownloadProgress && onPatchDownloadAndPreview) {
      if (!offline) onPatchDownloadAndPreview();
    } else showPatch();
    event.preventDefault();
    return true;
  }

  function windowKeyDown(event: KeyboardEvent): void {
    if (
      markRingShown &&
      event.key.toLowerCase() !== 'n' &&
      !['Shift', 'Control', 'Alt', 'Meta'].includes(event.key)
    ) {
      markRingShown = false;
    }
    if (paintsHere && paintKey(event)) return;
    if (patchKey(event)) return;
    if (sectionKey(event)) return;
    if (!canPeek || slowResult || !holdsOriginalKey(event)) return;
    if (compactHidden || (paneRoot && getComputedStyle(paneRoot).display === 'none')) return;
    const target = event.target instanceof Element ? event.target : null;
    if (
      target?.closest(
        'input, textarea, select, [contenteditable], [aria-modal="true"], [role="listbox"], [role="combobox"], [role="menu"]',
      )
    )
      return;
    dismissHoldMHint();
    patchLayer?.dismissHint();
    holdingOriginal = true;
    event.preventDefault();
  }

  function windowKeyUp(event: KeyboardEvent): void {
    if (event.key.toLowerCase() === 'm') holdingOriginal = false;
    if (event.key === ' ') spaceHeld = false;
  }

  /** The View menu's comparison commands; they do nothing without a result. */
  export function setComparisonView(view: ComparisonView): void {
    if (sectionHasClip) {
      sectionView = view;
      return;
    }
    if (canCompare && !(slowResult && view !== 'enhanced')) comparisonView = view;
  }

  let previewWindowPosition: { time: number; rate: number } | null = null;
  // The host cuts playback windows at multiples of 10 s (video_comparison_sources).
  const previewWindowIndex = (time: number) => Math.floor(Math.max(0, time) / 10);
  /** The next window, made ahead of time while the current one plays. */
  let windowPrefetch: {
    key: string;
    mediaId: string;
    forceCompatible: boolean;
    window: number;
    requestId: string;
    sources: Promise<VideoComparisonSources>;
  } | null = null;

  function prefetchVideoWindow(time: number): void {
    // A running request is the host's active one; a prefetch would cancel it.
    if (
      !api.isTauri() ||
      !selectedMedia ||
      !videoComparisonKey ||
      videoPreparation ||
      inPlaceLoading
    )
      return;
    const key = videoComparisonKey;
    const requestId = crypto.randomUUID();
    const sources = api.prepareVideoComparison(
      selectedMedia.id,
      requestId,
      playbackFallbackUsed,
      key.includes(':section:') && sectionClip ? sectionClip.jobId : videoResultId,
      videoEngineBusy,
      time,
    );
    // A prefetch that fails or is replaced costs nothing; the real request reports its own error.
    sources.catch(() => {});
    windowPrefetch = {
      key,
      mediaId: selectedMedia.id,
      forceCompatible: playbackFallbackUsed,
      window: previewWindowIndex(time),
      requestId,
      sources,
    };
  }

  /**
   * Loads a comparison. `inPlace` keeps the current player on screen while the next window of a
   * playing video loads (the player shows its own short loading line and plays on).
   */
  async function loadVideoComparison(
    key: string,
    forceCompatible = false,
    windowPosition?: { time: number; rate: number },
    inPlace = false,
  ): Promise<void> {
    const oldRequest = videoRequestId;
    videoRequestId = '';
    if (oldRequest && api.isTauri()) void api.cancelVideoComparison(oldRequest).catch(() => {});
    const wasSection = videoComparisonKey.includes(':section:');
    previewWindowPosition = windowPosition ?? null;
    videoComparisonKey = key;
    const prefetched =
      inPlace &&
      windowPosition &&
      windowPrefetch?.key === key &&
      windowPrefetch.mediaId === selectedMedia?.id &&
      windowPrefetch.forceCompatible === forceCompatible &&
      windowPrefetch.window === previewWindowIndex(windowPosition.time)
        ? windowPrefetch
        : null;
    windowPrefetch = null;
    if (!windowPosition && key && !key.includes(':section:')) {
      comparisonView = patchShown
        ? 'original'
        : completedVideoOutput
          ? slowResult || stabilisedVideoResult
            ? 'enhanced'
            : 'split'
          : 'original';
      if (completedVideoOutput && !wasSection) returnTo = null;
    }
    if (!inPlace) videoComparison = null;
    videoWaiting = false;
    videoComparisonError = '';
    videoComparisonErrorRaw = '';
    videoPreparationProgress = null;
    videoPreparation = false;
    if (!forceCompatible && !windowPosition) playbackFallbackUsed = false;
    if (!key || !selectedMedia) return;
    if (
      key.includes(':seq-source:') &&
      selectedMedia.proxy?.state === 'ready' &&
      selectedMedia.proxy.url
    ) {
      videoComparison = {
        original_url: api.resolveSequenceProxyUrl(selectedMedia.proxy.url),
        enhanced_url: '',
        playback_note: '',
      };
      return;
    }
    if (
      key.includes(':seq-pair:') &&
      selectedMedia.proxy?.state === 'ready' &&
      selectedMedia.proxy.url &&
      videoResultProxy?.state === 'ready' &&
      videoResultProxy.url
    ) {
      videoComparison = {
        original_url: api.resolveSequenceProxyUrl(selectedMedia.proxy.url),
        enhanced_url: api.resolveSequenceProxyUrl(videoResultProxy.url),
        playback_note: '',
      };
      return;
    }
    if (!api.isTauri()) {
      if (inPlace) videoComparison = null;
      return;
    }
    const mediaId = selectedMedia.id;
    const requestId = prefetched?.requestId ?? crypto.randomUUID();
    videoRequestId = requestId;
    videoPreparationStarted = Date.now();
    videoPreparationElapsed = 0;
    // In place, the banner (progress and Stop) only shows when the next window is slow.
    if (inPlace) {
      inPlaceLoading = requestId;
      setTimeout(() => {
        if (!disposed && inPlaceLoading === requestId) videoPreparation = true;
      }, 1000);
    } else videoPreparation = true;
    try {
      playbackListener ??= api.listenVideoComparisonProgress((data) => {
        if (
          !disposed &&
          videoPreparation &&
          data.request_id === videoRequestId &&
          data.media_id === selectedMedia?.id
        ) {
          videoPreparationProgress = data;
        }
      });
      await playbackListener.catch((error) => {
        playbackListener = undefined;
        throw error;
      });
      if (disposed || requestId !== videoRequestId) return;
      // Back from a section preview, the video's player asks for the window of its return time.
      const playhead =
        windowPosition?.time ?? (!key.includes(':section:') ? returnTo?.time : undefined);
      const playbackArgs: [boolean?, number?] =
        playhead !== undefined ? [videoEngineBusy, playhead] : videoEngineBusy ? [true] : [];
      const sources = await (prefetched?.sources ??
        api.prepareVideoComparison(
          mediaId,
          requestId,
          forceCompatible,
          key.includes(':section:') && sectionClip ? sectionClip.jobId : videoResultId,
          ...playbackArgs,
        ));
      if (disposed || requestId !== videoRequestId || mediaId !== selectedMedia?.id) return;
      videoComparison = sources;
    } catch (error) {
      if (disposed || requestId !== videoRequestId) return;
      if (inPlace) videoComparison = null;
      if (isDeferredPlayback(error)) {
        videoWaiting = true;
      } else {
        videoComparisonError = key.endsWith(':source')
          ? $t('viewer.video.playbackUnavailable')
          : $t('viewer.video.comparisonUnavailable');
        videoComparisonErrorRaw = error;
      }
    } finally {
      if (requestId === videoRequestId) videoPreparation = false;
      if (inPlaceLoading === requestId) inPlaceLoading = '';
    }
  }
  let inPlaceLoading = '';

  function compatiblePlayback(): void {
    if (playbackFallbackUsed || !videoComparisonKey || !api.isTauri()) return;
    playbackFallbackUsed = true;
    const position = videoPlayer?.playerState();
    void loadVideoComparison(
      videoComparisonKey,
      true,
      position && position.time > 0 ? position : undefined,
    );
  }

  function cancelPlaybackPreparation(): void {
    const request = videoRequestId;
    videoRequestId = '';
    videoPreparation = false;
    // A next window that was loading in place: the player it would have replaced goes too.
    if (inPlaceLoading) videoComparison = null;
    inPlaceLoading = '';
    videoWaiting = false;
    videoComparisonError = videoComparisonKey.endsWith(':source')
      ? $t('viewer.video.stoppedPlaybackCopy')
      : $t('viewer.video.stoppedPlaybackCopyKept');
    videoComparisonErrorRaw = '';
    if (request) void api.cancelVideoComparison(request).catch(() => {});
  }

  /** New media selected: fit it in Split while keeping the last divider position (FINAL U1 / F-3). */
  function resetMediaViewport(): void {
    comparisonView = slowResult || stabilisedVideoResult ? 'enhanced' : 'split';
    fitView();
  }

  /** New media or a new result: fit it and return to a centred split. */
  export function resetView(): void {
    compare = 50;
    comparisonView = slowResult || stabilisedVideoResult ? 'enhanced' : 'split';
    fitView();
  }

  /** Land in Split when the open photo's result arrives, keeping pan, zoom and the last divider. */
  export function landInSplit(): void {
    if (!slowResult) comparisonView = 'split';
  }

  // Expand mode keeps room round the photo: a quarter of its size on each side (half once a side
  // passes 20 %), and always the whole new size. The room changes when a drag ends or a value is
  // typed, never during a drag. A result in view (Split, Result, its own framing) shows no frame;
  // Original brings it back. While the photo is processed the planned area stays, without handles.
  let expandRoom = 1;
  // Entering Expand, or opening another photo in it, on a photo with a result shows the
  // Original once, so the frame and its handles are in view (GUI R2 C2-07). A view chosen
  // afterwards stays.
  let expandOriginalFor = '';
  $: {
    const key =
      expandActive && selectedMedia?.kind === 'image' && canCompare ? selectedMedia.id : '';
    if (key !== expandOriginalFor) {
      expandOriginalFor = key;
      if (key && !singleFrame && comparisonView !== 'original') comparisonView = 'original';
    }
  }
  $: expandSourceInView = !singleFrame && (!canCompare || shownView === 'original');
  $: expandShownHere = Boolean(
    expandActive &&
    selectedMedia?.kind === 'image' &&
    expandSourceInView &&
    (!expandLocked || $expandSides[selectedMedia.id]),
  );
  $: expandingHere = expandShownHere && !expandLocked;
  function refreshExpandMargin(): void {
    const media = selectedMedia;
    const sides = media ? $expandSides[media.id] : undefined;
    const planned = media && sides ? plannedRoom(media, sides) : 1;
    const next =
      media && media.kind === 'image' && expandShownHere
        ? expandingHere
          ? Math.max(1 + 2 * viewMargin(media, sides ?? NO_SIDES), planned)
          : planned
        : 1;
    if (next === expandRoom) return;
    expandRoom = next;
    updateViewport();
  }
  $: (expandingHere, expandShownHere, selectedMedia?.id, refreshExpandMargin());
  // Without handles a change of the expansion (Clear, a shape) refits the view at once.
  $: if (!expandingHere && selectedMedia) {
    void $expandSides[selectedMedia.id];
    refreshExpandMargin();
  }
  $: expandTooSmallHere = Boolean(
    selectedMedia?.kind === 'image' &&
    selectedMedia.width > 0 &&
    selectedMedia.height > 0 &&
    (expandPhotoTooSmall(selectedMedia) ||
      (sideLimit(selectedMedia, 'left') === 0 && sideLimit(selectedMedia, 'top') === 0)),
  );
  $: expandHere = selectedMedia ? ($expandSides[selectedMedia.id] ?? NO_SIDES) : NO_SIDES;
  $: expandHint = !expandingHere
    ? ''
    : expandTooSmallHere
      ? $t('expand.panel.tooSmall')
      : isEmpty(expandHere)
        ? $t('expand.hint.start')
        : selectedMedia && atSideLimit(selectedMedia, expandHere)
          ? $t('expand.hint.cap')
          : expandPhotoModelMissing(catalogModels)
            ? $t('expand.hint.bicubic')
            : '';
  const reducedMotion = (): boolean =>
    typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches;
  $: expandStageMotion =
    expandingHere && !reducedMotion() ? ';transition:width 200ms ease,height 200ms ease' : '';

  /** Fit keeps the divider where it was put. */
  export function fitView(): void {
    videoPlayer?.fitView();
    zoom = 1;
    panX = 0;
    panY = 0;
    updateViewport(true);
  }

  function onPreviewLoad(event: Event): void {
    if (videoSourcePreview && selectedMedia?.kind === 'video') return;
    const image = event.currentTarget as HTMLImageElement;
    previewRetryMediaId = '';
    if (displayedSourcePreview !== sourcePreview) return;
    if (image.naturalWidth > 0 && image.naturalHeight > 0) {
      sourcePreviewWidth = image.naturalWidth;
      sourcePreviewHeight = image.naturalHeight;
    }
    previewNaturalWidth = Math.max(1, image.naturalWidth);
    previewNaturalHeight = Math.max(1, image.naturalHeight);
    if (processing || patchBar || zoom !== 1 || panX !== 0 || panY !== 0) {
      updateViewport(false);
      return;
    }
    updateViewport(true);
    scheduleViewportReset();
  }

  function updateViewport(reset = false): void {
    if (!canvasWell) return;
    if (
      displayedSourcePreview === sourcePreview &&
      sourcePreviewWidth === 0 &&
      sourceImg?.complete &&
      sourceImg.naturalWidth > 0 &&
      sourceImg.naturalHeight > 0
    ) {
      sourcePreviewWidth = sourceImg.naturalWidth;
      sourcePreviewHeight = sourceImg.naturalHeight;
    }
    const rectangle = canvasWell.getBoundingClientRect();
    canvasWidth = Math.max(1, rectangle.width);
    canvasHeight = Math.max(1, rectangle.height);
    // A result in its own framing sets the stage; otherwise the source does,
    // and every result is drawn into that source-shaped stage.
    const sourceWidth = Math.max(
      1,
      activeSingleFrame?.width || selectedMedia?.width || previewNaturalWidth,
    );
    const sourceHeight = Math.max(
      1,
      activeSingleFrame?.height || selectedMedia?.height || previewNaturalHeight,
    );
    const room = expandRoom;
    const whole = fitSize(
      { width: canvasWidth, height: canvasHeight },
      { width: sourceWidth, height: sourceHeight },
    );
    const fitted = { width: whole.width / room, height: whole.height / room };
    stageWidth = fitted.width;
    stageHeight = fitted.height;
    const limits = zoomLimits({ width: sourceWidth, height: sourceHeight }, fitted);
    minZoom = limits.min;
    maxZoom = limits.max;
    actualPixelZoom = Math.max(limits.min, Math.min(limits.max, limits.actual));
    if (reset) zoom = 1;
    zoom = Math.max(limits.min, Math.min(limits.max, zoom));
    const bounded = clampPatchPan({ x: panX, y: panY }, currentPanBounds());
    panX = bounded.x;
    panY = bounded.y;
  }

  function currentPanBounds(nextZoom = zoom) {
    return patchPanBounds(
      { width: canvasWidth, height: canvasHeight },
      { width: stageWidth, height: stageHeight },
      nextZoom,
      patchTopInset(),
      patchBar ? SQUARE_VIEW_MARGIN : 0,
    );
  }

  function setZoom(nextZoom: number, clientX?: number, clientY?: number): void {
    const boundedZoom = Math.max(minZoom, Math.min(maxZoom, nextZoom));
    if (boundedZoom === zoom) return;
    if (boundedZoom === 1 || !canvasWell) {
      zoom = boundedZoom;
      panX = 0;
      panY = 0;
      return;
    }
    const rectangle = canvasWell.getBoundingClientRect();
    const pointer = {
      x: (clientX ?? rectangle.left + rectangle.width / 2) - rectangle.left - rectangle.width / 2,
      y: (clientY ?? rectangle.top + rectangle.height / 2) - rectangle.top - rectangle.height / 2,
    };
    const bounds = currentPanBounds(boundedZoom);
    const nextPan = clampPatchPan(
      pointerCenteredPan({ x: panX, y: panY }, pointer, zoom, boundedZoom, {
        x: bounds.x,
        y: Math.max(Math.abs(bounds.minY), bounds.maxY),
      }),
      bounds,
    );
    zoom = boundedZoom;
    panX = nextPan.x;
    panY = nextPan.y;
  }

  $: holdMParts = (() => {
    const template = translateTemplate(
      activeView === 'original' && !pairShown
        ? 'viewer.holdM.forResult'
        : 'viewer.holdM.forOriginal',
      undefined,
      $activeLocale,
    );
    const parts = template.split('{{key}}');
    return { before: parts[0] ?? '', after: parts[1] ?? '' };
  })();
</script>

<svelte:window
  on:keydown={windowKeyDown}
  on:keyup={windowKeyUp}
  on:pointerdown={() => {
    markRingShown = false;
  }}
  on:pointermove={(event) => {
    if (!pointerOverCanvas || !canvasWell) return;
    const rect = canvasWell.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    if (
      event.clientX < rect.left ||
      event.clientX >= rect.right ||
      event.clientY < rect.top ||
      event.clientY >= rect.bottom
    ) {
      pointerOverCanvas = false;
      paintRing = null;
    }
  }}
  on:blur={() => {
    holdingOriginal = false;
    spaceHeld = false;
  }}
/>

<section bind:this={paneRoot} class="preview-pane" class:compact-hidden={compactHidden}>
  {#snippet viewSwitch()}
    {#if showViewSwitchPill}
      <div
        class="view-switch seg-inline comparison-view-pill"
        class:disabled={Boolean(viewSwitchDisabledReason)}
        role="radiogroup"
        tabindex="-1"
        aria-label={$t('viewer.view.groupAria')}
        title={viewSwitchDisabledReason || undefined}
        on:pointerdown|stopPropagation
        on:wheel|stopPropagation
      >
        {#each comparisonViews as option (option.id)}
          {@const optionDisabled =
            Boolean(viewSwitchDisabledReason) ||
            (slowResult && !sectionHasClip && option.id !== 'enhanced')}
          <button
            type="button"
            role="radio"
            aria-checked={pillView === option.id}
            class:active={pillView === option.id}
            tabindex={pillView === option.id ? 0 : -1}
            disabled={optionDisabled}
            title={viewSwitchDisabledReason ||
              (slowResult && !sectionHasClip && option.id !== 'enhanced'
                ? $t('viewer.view.slowMotionDisabledTitle')
                : sectionHasClip && option.id === 'original'
                  ? $t('viewer.section.viewOriginalTitle')
                  : option.title)}
            on:keydown={radioGroupKeydown}
            on:click={() => {
              if (sectionHasClip) sectionView = option.id;
              else comparisonView = option.id;
            }}
          >
            {option.label}
          </button>
        {/each}
      </div>
    {/if}
  {/snippet}

  {#snippet zoomHeader()}
    {#if headerZoom}
      <ViewerHud
        placement="header"
        label={$t('viewer.hud.previewZoomReadoutAria')}
        {zoom}
        {minZoom}
        {maxZoom}
        {actualPixelZoom}
        onZoomOut={() => setZoom(zoom / 1.25)}
        onZoomIn={() => setZoom(zoom * 1.25)}
        onFit={fitView}
        onActualSize={() => setZoom(actualPixelZoom)}
        {viewerBackground}
        {setViewerBackground}
      />
    {/if}
  {/snippet}

  {#snippet patchView()}
    {#if patchBar && patchRegion && selectedMedia}
      <PreviewPatch
        bind:this={patchLayer}
        media={{ id: selectedMedia.id, width: selectedMedia.width, height: selectedMedia.height }}
        stageStyle={`width:${stageWidth}px;height:${stageHeight}px;left:50%;top:50%;transform:translate(calc(-50% + ${panX}px), calc(-50% + ${panY}px)) scale(${zoom})`}
        {zoom}
        canvas={{ width: canvasWidth, height: canvasHeight }}
        stage={{ width: stageWidth, height: stageHeight }}
        pan={{ x: panX, y: panY }}
        region={patchRegion}
        frameIndex={selectedMedia.kind === 'video' ? patchFrame : -1}
        showFrame={patchVisible}
        loadingPhoto={patchLoading}
        patch={patchState}
        patchB={patchStateB}
        pending={patchPending}
        compare={patchCompare}
        bind:side={patchSide}
        onUseB={useCandidate}
        plan={patchPlan}
        bind:picked={patchPicked}
        {holdingOriginal}
        pointerOver={pointerOverCanvas}
        spacePanning={spaceHeld}
        painting={paintsHere}
        keyInViewer={focusInViewer}
        downloadProgress={patchDownloadProgress}
        preferredSize={normalizedPatchPreferredSize}
        memoryLimitedSize={patchMemoryLimitedSize}
        onSelectSize={onSelectPatchSize}
        kandinskyTileScale={patchKandinskyTileScale}
        pendingDownload={patchPendingDownload ??
          (patchNeedsDownload
            ? {
                targetsCount: 1,
                fileCount: 1,
                onlyTaef1: false,
                resumable: false,
                singleName: '',
                sizeLabel: patchDownloadSize,
                tooltip: '',
              }
            : null)}
        {offline}
        onDownload={() => onPatchDownloadAndPreview?.()}
        expectedSeconds={patchEstimateSeconds}
        emptyReason={patchEmptyReason || undefined}
        backTo={patchBackTo}
        onBack={patchBack}
        compareEnded={patchCompareEnded}
        openEnhance={patchOpenEnhanceOffered}
        onOpenEnhance={patchOpenEnhance}
        onMove={movePatchTo}
        onUpdate={updatePatch}
        onRetry={updatePatch}
        onClose={closeByUser}
      />
    {/if}
  {/snippet}

  {#snippet patchButton()}
    {#if patchOffered && !hidePatchToggle}
      {@const dlAction =
        !patchPressed && patchNeedsDownload && !patchBlocked && !patchDownloadProgress}
      <button
        type="button"
        class="patch-toggle"
        aria-pressed={dlAction ? undefined : patchPressed}
        disabled={patchBlocked ||
          (Boolean(patchUnreadyReason) && !patchPressed) ||
          (patchEmpty && !patchPressed) ||
          Boolean(dlAction && offline)}
        title={dlAction
          ? offline
            ? $t('viewer.patch.offline')
            : patchDownloadSize
              ? $t('viewer.patch.downloadThenPreviewTitle', { size: patchDownloadSize })
              : $t('viewer.patch.downloadThenPreviewUnknownTitle')
          : patchButtonTitle}
        on:click={() => {
          if (dlAction && onPatchDownloadAndPreview) onPatchDownloadAndPreview();
          else togglePatch();
        }}
      >
        {dlAction
          ? patchDownloadSize
            ? $t('statusBar.downloadThenPreview', { size: patchDownloadSize })
            : $t('statusBar.downloadThenPreviewUnknown')
          : selectedMedia?.kind === 'video'
            ? $t('viewer.patch.buttonVideo')
            : $t('settings.general.previewPatch.label')}
      </button>
    {/if}
  {/snippet}

  {#snippet sectionButton()}
    {#if sectionAvailable && !hideSectionToggle}
      <button
        type="button"
        class="patch-toggle"
        aria-pressed={sectionPressed}
        disabled={sectionBlocked || !videoPlayer || (sectionEmpty && !sectionPressed)}
        title={sectionButtonTitle}
        on:click={toggleSection}
      >
        {$t('statusBar.previewSection')}
      </button>
    {/if}
  {/snippet}

  {#snippet focusRestore()}
    {#if photoFocus && onExitPhotoFocus}
      <button
        type="button"
        class="photo-focus-restore"
        aria-keyshortcuts="F"
        title={$t('viewer.focus.showPanelsTitle')}
        on:click={onExitPhotoFocus}
      >
        {$t('viewer.focus.showPanels')}
      </button>
    {/if}
  {/snippet}

  <div
    class="preview-header"
    class:has-steps={stepChips.length > 0 && !patchPressed && !sectionPressed}
    data-tauri-drag-region
  >
    {@render tabs?.()}
    <div class="header-file" data-tauri-drag-region>
      {#if selectedMedia}<span class="header-name">
          <FileName name={selectedMedia.name} />
        </span>{/if}{#if !selectedMedia}<span class="header-size" data-tauri-drag-region>
          {$t('viewer.header.noMediaSelected')}
        </span>{:else if selectedMedia.probe_status !== 'failed' && selectedMedia.width > 0 && selectedMedia.height > 0}<span
          class="header-size"
          data-tauri-drag-region
        >
          {selectedMedia.kind === 'video'
            ? $t('viewer.header.dimensionsVideo', {
                width: fmtInt(selectedMedia.width),
                height: fmtInt(selectedMedia.height),
              })
            : `${selectedMedia.width} × ${selectedMedia.height}`}
        </span>{:else if selectedMedia.kind === 'video'}<span
          class="header-size"
          data-tauri-drag-region
        >
          {$t('recipes.media.video')}
        </span>{/if}
    </div>
    {#if selectedMedia && !painting}
      <span class="header-help">
        <HelpTip
          label={$t('shell.mainTabs.preview')}
          text={selectedMedia.kind === 'video'
            ? playableSequence
              ? $t('viewer.header.helpSequence')
              : $t('viewer.header.helpVideo')
            : $t('viewer.header.helpPhoto')}
        />
      </span>
    {/if}
    {#if painting}
      {#if photoFocus && onExitPhotoFocus}
        <div class="header-tools" data-tauri-drag-region>{@render focusRestore()}</div>
      {/if}
    {:else if patchPressed || sectionPressed}
      <!-- While the preview is on, the bar has the steps; the head keeps the file and the button. -->
      <div class="header-tools" data-tauri-drag-region>
        {@render focusRestore()}
        {@render zoomHeader()}
        {@render patchButton()}
        {@render sectionButton()}
      </div>
    {:else if stepChips.length > 0}
      <div class="header-steps" data-tauri-drag-region>
        <StepChips
          chips={stepChips}
          label={$t('recipes.stepsAria')}
          ariaLabel={$t('viewer.header.resultAfterStepAria')}
          onSelect={selectStepChip}
        />
        <div class="header-tools" data-tauri-drag-region>
          {@render focusRestore()}
          {@render zoomHeader()}
          {@render patchButton()}
          {@render sectionButton()}
        </div>
      </div>
    {:else if headerZoom || (photoFocus && onExitPhotoFocus) || (patchOffered && !hidePatchToggle) || (sectionAvailable && !hideSectionToggle)}
      <div class="header-tools" data-tauri-drag-region>
        {@render focusRestore()}
        {@render zoomHeader()}
        {@render patchButton()}
        {@render sectionButton()}
      </div>
    {/if}
  </div>

  <div
    bind:this={canvasWell}
    class="canvas-well"
    class:rendering={liveTilesShown}
    class:panning={dragging}
    class:comparing={draggingComparison}
    class:painting={paintsHere && !spaceHeld}
    class:moving={paintsHere && spaceHeld}
    role="application"
    aria-label={$t('viewer.canvas.aria')}
    on:scroll={unscroll}
    on:wheel={onWheel}
    on:pointerenter={() => (pointerOverCanvas = true)}
    on:pointerleave={() => {
      pointerOverCanvas = false;
      paintRing = null;
    }}
    on:mouseleave={() => {
      pointerOverCanvas = false;
      paintRing = null;
    }}
    on:pointerdown={pointerDown}
    on:pointermove={pointerMove}
    on:pointerup={pointerUp}
    on:pointercancel={pointerUp}
  >
    {#if selectedMedia}
      {#if comparisonError}<InlineMessage
          class="viewer-inline-message comparison-error"
          overlay
          raw={comparisonError}
          message={$t('viewer.comparison.unavailable', {
            message: plainError(comparisonError, undefined, $t).message,
          })}
        />{:else if comparisonNote}<p class="viewer-note comparison-note" role="status">
          {comparisonNote}
        </p>{/if}
      <!-- Always mounted: showing and hiding it must never restart its animation. -->
      <div
        class="edit-sweep"
        class:on={processing && editing}
        style={sweepClip}
        aria-hidden="true"
      ></div>
      {#if videoComparison && !patchBar}
        {#key videoComparisonKey}
          <VideoComparison
            bind:this={videoPlayer}
            originalSrc={videoComparison.original_url}
            sourceWidth={selectedMedia.width}
            sourceHeight={selectedMedia.height}
            enhancedSrc={hasVideoResult ? videoComparison.enhanced_url : ''}
            combined={videoComparison.combined}
            frameMatched={!!videoComparison.enhanced_url && !playableSequence}
            cropGuide={processing ? null : cropGuide}
            fps={sectionClipShown
              ? sequenceFps(selectedMedia)
              : playableSequence && !completedVideoOutput
                ? sequenceFps(selectedMedia)
                : videoFps}
            sequence={playableSequence}
            sequenceFrames={playableSequence ? selectedMedia.frame_count : 0}
            sourceFrames={!hasVideoResult && !playableSequence && !sectionClipShown
              ? selectedMedia.frame_count
              : 0}
            keptFrames={videoComparison.enhanced_url && !sectionClipShown
              ? (showingUnfinished?.frames ?? 0)
              : 0}
            keptSeconds={videoComparison.enhanced_url && !sectionClipShown
              ? (showingUnfinished?.seconds ?? 0)
              : 0}
            bind:compare
            section={sectionPressed && !sectionClipShown ? sectionRange : null}
            sectionFps={sequenceFps(selectedMedia)}
            onSectionChange={setRange}
            startTime={previewWindowPosition?.time ?? returnTo?.time ?? 0}
            startRate={previewWindowPosition?.rate ?? returnTo?.rate ?? 1}
            windowStart={videoComparison.window_start}
            fullDuration={videoComparison.full_duration}
            onWindowSeek={(time, rate) =>
              void loadVideoComparison(videoComparisonKey, playbackFallbackUsed, { time, rate })}
            onWindowContinue={(time, rate) =>
              void loadVideoComparison(
                videoComparisonKey,
                playbackFallbackUsed,
                { time, rate },
                true,
              )}
            onWindowPrefetch={prefetchVideoWindow}
            originalOffset={sectionClipShown ? (sectionClip?.offset ?? 0) : 0}
            loops={sectionClipShown}
            view={sectionClipShown
              ? holdingOriginal
                ? sectionView === 'original'
                  ? 'enhanced'
                  : 'original'
                : sectionView
              : shownView}
            peeking={holdingOriginal && !painting}
            resultLabel={showingLabel || $t('modelExample.resultFallback')}
            onCanvasPress={dismissHoldMHint}
            {viewerBackground}
            {setViewerBackground}
            {useWebgl}
            on:compatibilityneeded={compatiblePlayback}
          />
        {/key}
      {:else if sourcePreview}
        <SplitComparison
          stageStyle={`width:${stageWidth}px;height:${stageHeight}px;left:50%;top:50%;transform:translate(calc(-50% + ${panX}px), calc(-50% + ${panY}px)) scale(${zoom})${expandStageMotion}`}
          split={splitActive}
          view={shownView}
          peeking={holdingOriginal && !painting}
          {resultClip}
          showing={showingSide}
          reference={referenceSide}
          showingAlt={referenceIsResult || showingLabel
            ? $t('viewer.showingAlt', {
                label: showingLabel || $t('viewer.showingAltFallback'),
              })
            : $t('modelExample.resultFallback')}
          divider={{ ...comparison, percent: dividerPercent }}
          dividerDown={comparisonPointerDown}
          dividerMove={comparisonPointerMove}
          dividerUp={comparisonPointerUp}
          dividerKey={compareKeyDown}
          {cropFailed}
        >
          <img
            bind:this={sourceImg}
            class="source-image"
            class:waiting-frame={waitingForVideoFrame}
            class:contained={Boolean(activeSingleFrame)}
            class:covered={Boolean(activeSingleFrame) && !holdingOriginal}
            style={sourceImageClip}
            src={displayedSourcePreview}
            alt={processing && videoSourcePreview
              ? $t('viewer.sourceFrameAlt', {
                  frame: fmtInt(videoSourceFrame + 1),
                  name: selectedMedia.name,
                })
              : $t('viewer.previewOfAlt', { name: selectedMedia.name })}
            decoding="async"
            draggable="false"
            on:load={onPreviewLoad}
            on:error={onSourcePreviewError}
          />
          {#if patchBar && selectedMedia.kind === 'video' && videoComparison?.original_url}
            <video
              bind:this={patchVideoEl}
              class="source-image patch-video-source"
              class:ready={patchVideoReady}
              src={videoComparison.original_url}
              muted
              playsinline
              preload="auto"
              on:loadedmetadata={() => seekPatchVideo(patchScrubFrame)}
              on:loadeddata={() => {
                patchVideoReady = true;
                seekPatchVideo(patchScrubFrame);
              }}
              on:timeupdate={() => {
                if (patchVideoPlaying && patchVideoEl) {
                  patchScrubFrame = Math.max(
                    0,
                    Math.min(patchMaxFrame, Math.round(patchVideoEl.currentTime * patchVideoFps)),
                  );
                }
              }}
              on:ended={() => {
                patchVideoPlaying = false;
                commitPatchFrame(patchMaxFrame);
              }}
              on:emptied={() => {
                patchVideoReady = false;
                patchVideoPlaying = false;
              }}
            ></video>
          {/if}
          {#if originalCropShown && currentOriginalRegion}
            <!-- Clipped like the Original: a cut-out's transparent parts show the background. -->
            <div class="region-overlay" style={sourceClip}>
              <img
                class="region-image"
                style={cropStyle(currentOriginalRegion.bounds, {
                  width: selectedMedia.width,
                  height: selectedMedia.height,
                })}
                src={currentOriginalRegion.data_url}
                alt=""
                decoding="async"
                draggable="false"
                on:error={cropFailed}
              />
            </div>
          {/if}
          {#if cropGuide !== null && selectedMedia.kind === 'video' && !processing}
            <CropGuide fraction={cropGuide} />
          {/if}
          <canvas
            bind:this={progressiveCanvas}
            class="progressive-image"
            class:visible={liveTilesShown}
            aria-label={$t('viewer.progressiveCanvasAria')}
          ></canvas>
          {#if liveTilesShown && activeTileVisible}
            <div
              class="active-tile"
              aria-hidden="true"
              style={`left:${activeTileX}%;top:${activeTileY}%;width:${activeTileWidth}%;height:${activeTileHeight}%`}
            ></div>
          {/if}
        </SplitComparison>
        {#if expandShownHere && selectedMedia}
          {@const expandId = selectedMedia.id}
          {@const pickedExpandShape = $expandShape[expandId] ?? 'free'}
          <ExpandOverlay
            media={{ width: selectedMedia.width, height: selectedMedia.height }}
            stageStyle={`width:${stageWidth}px;height:${stageHeight}px;left:50%;top:50%;transform:translate(calc(-50% + ${panX}px), calc(-50% + ${panY}px)) scale(${zoom})${expandStageMotion}`}
            scale={(stageWidth * zoom) / Math.max(1, selectedMedia.width)}
            sides={expandHere}
            shape={pickedExpandShape !== 'free' && shapeTooLarge(selectedMedia, pickedExpandShape)
              ? 'free'
              : pickedExpandShape}
            editing={expandingHere && !expandTooSmallHere}
            onChange={(next) => setExpand(expandId, next)}
            onCommit={refreshExpandMargin}
          />
          {#if expandHint}
            <p class="viewer-note expand-hint">{expandHint}</p>
          {/if}
        {/if}
        {#if paintsHere && selectedMedia}
          <MaskPaint
            bind:this={maskPaint}
            media={{ width: selectedMedia.width, height: selectedMedia.height }}
            stageStyle={`width:${stageWidth}px;height:${stageHeight}px;left:50%;top:50%;transform:translate(calc(-50% + ${panX}px), calc(-50% + ${panY}px)) scale(${zoom})`}
            stage={{ width: stageWidth, height: stageHeight }}
            {zoom}
            pan={{ x: panX, y: panY }}
            well={canvasWell}
            strokes={paintHistory.strokes}
            {found}
            textLines={paintTarget.kind === 'text' ? textLines : []}
            foundRegions={paintTarget.kind === 'remove' ? removeFindRegions : []}
            omittedRegions={paintTarget.kind === 'remove' ? removeFindOmitted : new Set()}
            onToggleRegion={onToggleStampRegion}
            currentMark={activeFoundMark}
            size={brush}
            mode={paintMode}
            allowExclude={paintTarget.kind === 'text'}
            hidden={holdingOriginal}
            ring={paintRing}
            onStroke={addStroke}
          />
          <PaintBar
            mode={paintMode}
            modes={brushModes(paintTarget, mac, $t)}
            size={brush}
            limits={paintLimits}
            canUndo={paintHistory.past.length > 0}
            canClear={paintHistory.strokes.length > 0}
            {mac}
            onMode={(mode) => (paintMode = mode)}
            onSize={onPaintSize}
            onUndo={() => onPaint(undo(paintHistory))}
            onClear={() => onPaint(commit(paintHistory, []))}
            onDone={onPaintDone}
            onInvert={paintTarget.kind === 'area' ? invertArea : undefined}
            canInvert={invertedArea !== null}
            onPreview={paintTarget.kind === 'remove' ? onRemovePreview : undefined}
            previewBlocked={removePreviewBlocked}
            name={targetName(paintTarget, $t)}
            tip={paintTarget.kind === 'repair'
              ? repairTip(repairModel, repairModelMissing, $t)
              : paintTarget.kind === 'remove'
                ? removeTip(removeModelMissing, selectedMedia?.remove_generative?.limit, $t)
                : paintTarget.kind === 'text'
                  ? textTip(mac, true, $t)
                  : paintTarget.step === EDIT_MASK_STEP
                    ? editMaskTip($t)
                    : areaTip(paintTarget.label, $t)}
          >
            {#if paintTarget.kind === 'text'}
              <TextFind
                status={textFindStatus}
                count={textLines.length}
                message={textFindMessage}
                sensitivity={textSensitivity}
                setSensitivity={onTextSensitivity}
                retry={onRetryTextFind}
                models={catalogModels}
                settings={stepSettings}
                updateSettings={updateStepSettings}
                disabled={settingsLocked}
                {activeDevice}
              />
            {/if}
            {#if paintTarget.kind === 'repair' && findOffered}
              <FindMarks
                found={findFound}
                painted={paintMarks(paintHistory.strokes)}
                total={liveRepairMarks}
                status={findStatus}
                many={findMany}
                searched={findSearched}
                steppable={foundMarks.length > 0}
                message={findMessage}
                sensitivity={findSensitivity}
                setSensitivity={onFindSensitivity}
                find={onFind}
                stop={onStopFind}
                clearFound={onClearFound}
                models={catalogModels}
                settings={stepSettings}
                updateSettings={updateStepSettings}
                disabled={settingsLocked}
                {activeDevice}
              />
            {/if}
            {#if paintTarget.kind === 'remove'}
              {#if removeFindOffered}
                <RemoveFind
                  status={removeFindStatus}
                  regions={removeFindRegions}
                  omitted={removeFindOmitted}
                  message={removeFindMessage}
                  detectorMissing={removeFindDetectorMissing}
                  detectorSizeBytes={removeFindDetectorSize}
                  image={paintImage}
                  find={onFindStamps}
                  stop={onStopFindStamps}
                  paintOver={onPaintOverStamps}
                  clearFound={onClearFoundStamps}
                />
              {/if}
              <RemoveFill
                method={removeMethod}
                blocked={removeBlocked}
                generativeTooLarge={selectedMedia?.remove_generative ?? null}
                choose={onRemoveMethod}
              />
            {/if}
          </PaintBar>
          {#if paintTarget.kind === 'repair'}
            <span class="visually-hidden" role="status">{markAnnouncement}</span>
          {/if}
        {:else if editing && selectedMedia?.kind === 'image' && sourcePreview && peekStrokes.length > 0}
          <div class="mask-peek" class:on={peekMask} aria-hidden="true">
            <MaskPaint
              readonly
              media={{ width: selectedMedia.width, height: selectedMedia.height }}
              stageStyle={`width:${stageWidth}px;height:${stageHeight}px;left:50%;top:50%;transform:translate(calc(-50% + ${panX}px), calc(-50% + ${panY}px)) scale(${zoom})`}
              stage={{ width: stageWidth, height: stageHeight }}
              {zoom}
              pan={{ x: panX, y: panY }}
              strokes={peekStrokes}
            />
          </div>
        {/if}
        {@render patchView()}
        {#if patchBar && selectedMedia?.kind === 'video'}
          <div
            class="video-hud patch-video-hud"
            role="group"
            aria-label={$t('viewer.video.previewControlsAria')}
            on:pointerdown|stopPropagation
            on:wheel|stopPropagation
          >
            <VideoTransport
              playing={patchVideoPlaying}
              currentTime={patchScrubFrame / patchVideoFps}
              duration={patchMaxFrame / patchVideoFps}
              playbackRate={patchPlaybackRate}
              label={$t('viewer.video.defaultTargetVideo')}
              toggle={togglePatchVideoPlay}
              seek={(seconds) => commitPatchFrame(Math.round(seconds * patchVideoFps))}
              nextRate={nextPatchPlaybackRate}
              step={patchMaxFrame > 0
                ? (dir) => commitPatchFrame(patchScrubFrame + dir)
                : undefined}
              frames={patchMaxFrame + 1}
              frame={patchScrubFrame}
              seekFrame={(index) => commitPatchFrame(index)}
              sequence={playableSequence}
            />
            <ViewerHud
              placement="bar"
              label={$t('viewer.hud.previewZoomAria')}
              {zoom}
              {minZoom}
              {maxZoom}
              {actualPixelZoom}
              onZoomOut={() => setZoom(zoom / 1.25)}
              onZoomIn={() => setZoom(zoom * 1.25)}
              onFit={fitView}
              onActualSize={() => setZoom(actualPixelZoom)}
              {viewerBackground}
              {setViewerBackground}
              stopEvents={false}
            />
          </div>
        {/if}
        {#if loading}<div class="pair-loading">
            <PreviewActivity media={selectedMedia} loading={loadingLabel} />
          </div>{/if}
        {#if resultPreview && !loading}
          {#if showingUnfinished?.tiles}<UnfinishedTiles
              {...showingUnfinished.tiles}
              fit={{ width: stageWidth, height: stageHeight }}
              {zoom}
              pan={{ x: panX, y: panY }}
              clipLeft={resultClip}
              lit={tilesLit('showing', showingUnfinished)}
            />{/if}
          {#if referenceUnfinished?.tiles && referenceIsResult && !holdingOriginal}<UnfinishedTiles
              {...referenceUnfinished.tiles}
              fit={{ width: stageWidth, height: stageHeight }}
              {zoom}
              pan={{ x: panX, y: panY }}
              clipRight={100 - resultClip}
              lit={tilesLit('reference', referenceUnfinished)}
            />{/if}
        {/if}
        {#if selectedMedia?.kind !== 'video'}<ViewerHud
            placement="hud"
            headerActive={headerZoom}
            shown={pointerOverCanvas}
            label={$t('viewer.hud.previewZoomAria')}
            {zoom}
            {minZoom}
            {maxZoom}
            {actualPixelZoom}
            onZoomOut={() => setZoom(zoom / 1.25)}
            onZoomIn={() => setZoom(zoom * 1.25)}
            onFit={fitView}
            onActualSize={() => setZoom(actualPixelZoom)}
            {viewerBackground}
            {setViewerBackground}
          />{/if}
      {:else}
        {#if deferredPreview}
          <div class="canvas-empty preview-error">
            <EmptyState
              title={$t('viewer.deferred.title')}
              line={$t('viewer.deferred.line')}
              status
            >
              {#snippet picture()}
                <MediaIllustration still playBadge={selectedMedia.kind === 'video'} />
              {/snippet}
            </EmptyState>
          </div>
        {:else if selectedMedia.probe_status === 'pending'}
          {#key selectedMedia.id}<PreviewActivity media={selectedMedia} />{/key}
        {:else}
          <div class="canvas-empty preview-error">
            <EmptyState
              title={$t('viewer.error.cantOpenFile', { name: selectedMedia.name })}
              line={probeErrorSentence(selectedMedia) || $t('viewer.error.noPreviewFallback')}
              tone="error"
              actions={probeErrorAllowsRetry(selectedMedia)
                ? [
                    {
                      label: $t('common.tryAgain'),
                      onClick: () => {
                        previewRetryMediaId = '';
                        void repairSelectedPreview();
                      },
                    },
                  ]
                : []}
            >
              {#snippet picture()}
                <MediaIllustration still playBadge={selectedMedia.kind === 'video'} />
              {/snippet}
            </EmptyState>
          </div>
        {/if}
        {@render patchView()}
      {/if}
      {#if sectionPressed && sectionRange}
        <SectionBar range={sectionRange} phase={sectionState} onClose={closeSectionByUser} />
      {/if}
      {@render viewSwitch()}
      {#each marks as { side, mark } (side)}
        {#if mark.tiles && !videoComparison}
          <button
            type="button"
            class="unfinished-chip"
            class:right={side === 'showing' && referenceIsResult}
            class:paired={referenceIsResult}
            aria-pressed={tilesPinned[side] === mark.id}
            aria-label={$t('viewer.unfinished.showTilesAria', { label: mark.label })}
            title={$t('viewer.unfinished.showTilesTitle')}
            on:pointerdown|stopPropagation
            on:pointerenter={() => (tilesHovered = side)}
            on:pointerleave={() => (tilesHovered = '')}
            on:focus={(event) =>
              (tilesFocused = event.currentTarget.matches(':focus-visible') ? side : '')}
            on:blur={() => (tilesFocused = '')}
            on:click={() =>
              (tilesPinned = {
                ...tilesPinned,
                [side]: tilesPinned[side] === mark.id ? '' : mark.id,
              })}
          >
            <svg viewBox="0 0 11 11" aria-hidden="true">
              <rect x="0.5" y="0.5" width="4" height="4" /><rect
                x="6.5"
                y="0.5"
                width="4"
                height="4"
              /><rect x="0.5" y="6.5" width="4" height="4" /><rect
                class="open"
                x="6.5"
                y="6.5"
                width="4"
                height="4"
              />
            </svg>{mark.label}
          </button>
        {:else}
          <span
            class="unfinished-chip"
            class:right={side === 'showing' && referenceIsResult}
            class:paired={referenceIsResult}
            role="status"
          >
            {mark.label}
          </span>
        {/if}
      {/each}
      {#if processing && shownStepLabel && !holdingOriginal && !resultPreview && !pairShown}
        <div class="step-label" aria-hidden="true">
          <span class="activity-dot"></span><span>{shownStepLabel}</span>
        </div>
      {/if}
      {#if activeSequenceProxy && selectedMedia}
        <PreviewActivity
          media={selectedMedia}
          sequenceProxy={activeSequenceProxy}
          onStop={() => onCancelSequenceProxy?.(selectedMedia.id)}
          onMake={() => onMakeSequenceProxy?.(selectedMedia.id)}
        />
      {/if}
      {#if videoPreparation}
        <div
          class="viewer-banner playback-preparation"
          role="status"
          on:pointerdown|stopPropagation
        >
          <span class="playback-spinner" aria-hidden="true"></span>
          <span>
            {$t('viewer.video.prepElapsed', {
              stage: videoPreparationProgress?.stage ?? $t('viewer.video.preparingComparison'),
              seconds: fmtInt(videoPreparationElapsed),
            })}
            {#if videoPreparationProgress}
              · {videoPreparationProgress.total > 0
                ? $t('viewer.video.prepFramesApprox', {
                    frame: fmtInt(videoPreparationProgress.frame),
                    total: fmtInt(videoPreparationProgress.total),
                  })
                : $t('viewer.video.prepFrames', {
                    frame: fmtInt(videoPreparationProgress.frame),
                  })}
            {/if}
          </span>
          <button class="button" on:click={cancelPlaybackPreparation}>
            {$t('viewer.video.cancelPreview')}
          </button>
        </div>
      {/if}
      {#if videoComparison?.window_start !== undefined}
        <p class="viewer-note playback-note" role="status">{$t('viewer.video.playbackWindow')}</p>
      {:else if videoComparison?.playback_note}
        <p class="viewer-note playback-note" role="status">{videoComparison.playback_note}</p>
      {/if}
      {#if videoWaiting}
        <p class="viewer-note playback-note" role="status">
          {$t('viewer.video.playbackLoadsWhenDone')}
        </p>
      {:else if videoComparisonError}
        <InlineMessage
          class="viewer-inline-message video-comparison-load-error"
          overlay
          message={videoComparisonError}
          raw={videoComparisonErrorRaw}
          onTryAgain={() => void loadVideoComparison(videoComparisonKey)}
        />
      {/if}
      {#if holdMHintVisible}
        <p class="viewer-note hold-m-hint" aria-hidden="true">
          {holdMParts.before}<kbd>M</kbd>{holdMParts.after}
        </p>
      {/if}
    {:else}
      <EmptyStage {addFiles} {addFolder} {dropping} {openWorkflows} {openWhatsNew} />
    {/if}
  </div>
</section>

<style>
  /* Expand's hint, where the bar used to be: centred near the top of the viewer. */
  /* Top centre, where the bar was; one line while it fits, wrapped in a narrow viewer. */
  .expand-hint {
    top: 16px;
    bottom: auto;
    left: 50%;
    width: max-content;
    transform: translateX(-50%);
    text-align: center;
  }
  .pair-loading {
    position: absolute;
    inset: 0;
    display: grid;
    place-items: center;
    pointer-events: none;
  }
  /* Where the Original chip sits; the two never show together. Between two results the
     Showing side's mark moves to the right corner, over its side. */
  .unfinished-chip {
    position: absolute;
    z-index: 6;
    left: 16px;
    top: 16px;
    display: inline-flex;
    align-items: center;
    gap: 7px;
    max-width: calc(100% - 32px);
    padding: var(--space-2) var(--space-4);
    overflow: hidden;
    border: 1px solid var(--chip-border);
    border-radius: var(--radius);
    background: var(--chip-bg);
    color: var(--chip-text);
    font-size: var(--text-sm);
    line-height: 1.3;
    white-space: nowrap;
    text-overflow: ellipsis;
  }
  .canvas-well:has(:global(.divider-labels)) .unfinished-chip {
    top: calc(16px + 11px * var(--ui-scale) * 1.3 + 10px + 8px);
  }
  .canvas-well:has(:global(.patch-bar)) .unfinished-chip {
    top: 52px;
  }
  .unfinished-chip.right {
    left: auto;
    right: 16px;
  }
  .unfinished-chip.paired {
    max-width: calc(50% - 24px);
  }
  button.unfinished-chip {
    cursor: pointer;
  }
  button.unfinished-chip:hover,
  button.unfinished-chip[aria-pressed='true'] {
    border-color: var(--accent-line);
    color: var(--text);
  }
  .unfinished-chip svg {
    flex: none;
    width: 11px;
    height: 11px;
    fill: currentColor;
    stroke: currentColor;
    stroke-width: 1;
  }
  .unfinished-chip svg .open {
    fill: none;
  }
  .playback-spinner {
    width: 16px;
    height: 16px;
    flex-shrink: 0;
    border: 2px solid var(--spinner-track);
    border-top-color: var(--spinner-head);
    border-radius: 50%;
    animation: playback-spin 1s linear infinite;
  }
  @keyframes playback-spin {
    to {
      transform: rotate(360deg);
    }
  }
  @media (prefers-reduced-motion: reduce) {
    .playback-spinner {
      animation: none;
    }
  }

  /* A long name or error without spaces breaks anywhere, so the block keeps to the stage and
     stays centred. */
  .preview-error {
    width: 100%;
    max-width: 520px;
    padding: 0 var(--space-7);
    overflow-wrap: anywhere;
  }
  /* The band is a layer as wide as the picture, moved by transform on the compositor. */
  .edit-sweep {
    position: absolute;
    inset: 0;
    z-index: 7;
    overflow: hidden;
    pointer-events: none;
    opacity: 0;
  }
  .edit-sweep.on {
    opacity: 1;
  }
  .edit-sweep::before {
    content: '';
    position: absolute;
    inset: 0;
    background: linear-gradient(
      100deg,
      transparent 40%,
      var(--shimmer-highlight) 50%,
      transparent 60%
    );
    animation: sweep 3.2s linear infinite;
    animation-play-state: paused;
  }
  .edit-sweep.on::before {
    animation-play-state: running;
  }
  .active-tile {
    animation: tile-pulse 1.2s ease-in-out infinite;
  }
  @keyframes sweep {
    from {
      transform: translateX(-100%);
    }
    to {
      transform: translateX(100%);
    }
  }
  .source-image.waiting-frame,
  .source-image.covered {
    visibility: hidden;
  }
  /* A result in its own framing sets the stage; the peeked Original keeps its shape. */
  .source-image.contained {
    object-fit: contain;
  }
  @keyframes tile-pulse {
    50% {
      border-color: var(--retry-border);
      background: var(--retry-hover-bg);
    }
  }
  .mask-peek {
    position: absolute;
    inset: 0;
    z-index: 2;
    pointer-events: none;
    opacity: 0;
    transition: opacity var(--dur-2) var(--ease);
  }
  .mask-peek.on {
    opacity: 1;
    transition: opacity var(--dur-1) var(--ease);
  }
  @media (prefers-reduced-motion: reduce) {
    .active-tile,
    .edit-sweep::before {
      animation: none;
    }
    .mask-peek,
    .mask-peek.on {
      transition: none;
    }
  }
</style>
