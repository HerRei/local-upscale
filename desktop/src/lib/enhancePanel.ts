import type { DownloadFailure } from './downloadProgress';
import type { MediaFacts } from './fixRows';
import { formatClipLength } from './format';
import { translate, type Translator } from './i18n';
import type { AreaFacts, PaintBounds } from './maskPaint';
import type { PlanState } from './jobPlanClient';
import {
  containerLabel,
  imageQualityName,
  isFitsName,
  isRawName,
  photoDepthRow,
} from './outputFormats';
import type { ChangedPick } from './picks';
import {
  ALPHA_FORMAT_NOTE,
  activeStepStages,
  NOT_RAW_FORMAT,
  outputFormatKeepingAlpha,
  type Fit,
  type PendingDownloads,
  type PlanStage,
} from './plan';
import type { StepDefinition } from './steps';
import type { Workflow } from './workflows';
import type {
  AppSnapshot,
  AutopilotPlan,
  CatalogModel,
  CatalogVideoModel,
  DeviceInfo,
  EditModel,
  EditReference,
  EditSpeed,
  Estimate,
  ImproveEstimateScope,
  FixKind,
  FixStageSelection,
  MediaItem,
  ModelDownloadStatus,
  PhotoPlanEntry,
  Quality,
  Recipe,
  SettingsSection,
  TaskKind,
  UiSettings,
  VideoCodec,
  VideoMemoryStatus,
} from './types';
import type { VideoUnavailable } from './videoEngines';

const PHOTO_FORMAT_NAMES: Record<UiSettings['output_format'], string> = {
  png: 'PNG',
  jpg: 'JPEG',
  tif: 'TIFF',
  webp: 'WebP',
  heic: 'HEIC',
  dng: 'DNG',
  fits: 'FITS',
};

const VIDEO_CODEC_NAMES: Record<VideoCodec, string> = {
  auto: 'Automatic',
  av1: 'AV1',
  vp9: 'VP9',
  ffv1: 'FFV1',
  h264: 'H.264',
  hevc: 'HEVC',
  prores: 'ProRes',
  prores_hq: 'ProRes 422 HQ',
  png16: 'PNG 16-bit',
  tiff16: 'TIFF 16-bit',
};

/** The containing folder of an input, including Unix and Windows roots. */
export function inputFolder(path: string): string {
  const trimmed = path.replace(/[\\/]+$/, '');
  const index = Math.max(trimmed.lastIndexOf('/'), trimmed.lastIndexOf('\\'));
  if (index < 0) return '';
  if (index === 0 || (index === 2 && trimmed[1] === ':')) return trimmed.slice(0, index + 1);
  return trimmed.slice(0, index);
}

function outputFolderName(directory: string, tr: Translator): string {
  const trimmed = directory.trim().replace(/[\\/]+$/, '');
  if (!trimmed) return directory.trim() ? '/' : tr('enhance.outputSummary.chooseFolder');
  const parts = trimmed.split(/[\\/]/);
  return parts[parts.length - 1] || trimmed;
}

const PHOTO_EXTENSION_NAMES: Record<string, string> = {
  jpg: 'JPEG',
  jpeg: 'JPEG',
  png: 'PNG',
  tif: 'TIFF',
  tiff: 'TIFF',
  webp: 'WebP',
  heic: 'HEIC',
  fits: 'FITS',
  fit: 'FITS',
  fts: 'FITS',
};

function photoTypeFromName(name: string): string {
  const match = /\.([^.]+)$/.exec(name.trim());
  if (!match) return '';
  const ext = match[1].toLowerCase();
  return PHOTO_EXTENSION_NAMES[ext] ?? ext.toUpperCase();
}

/** One-line facts for the Enhance pane header (dimensions live in the viewer header). */
export function mediaFacts(media: MediaItem | undefined, tr: Translator = translate): string {
  if (!media || media.probe_status !== 'ready' || media.width <= 0 || media.height <= 0) {
    return '';
  }
  if (media.kind === 'video') {
    const fps = media.fps > 0 ? `${Number(media.fps.toFixed(3))} fps` : '';
    const duration = media.duration_seconds > 0 ? formatClipLength(media.duration_seconds) : '';
    const hdr = media.hdr_format || '';
    return [fps, duration, hdr].filter(Boolean).join(' · ');
  }
  const bits = media.bits ? tr('output.bitDepth.bits', { bits: media.bits }) : '';
  if (media.source_format === 'fits' || isFitsName(media.name)) {
    const mono = media.fits?.mono ? 'mono' : '';
    return ['FITS', bits, mono].filter(Boolean).join(' · ');
  }
  return [photoTypeFromName(media.name), bits].filter(Boolean).join(' · ');
}

function outputFolder(
  settings: UiSettings,
  options: {
    includeFolder?: boolean;
    besideFolder?: string | null;
    runBusy?: boolean;
    activeAskFolder?: string;
  } = {},
  tr: Translator = translate,
): string {
  if (options.includeFolder === false) return '';
  const mode = settings.output_location ?? 'folder';
  const destination =
    mode === 'beside'
      ? (options.besideFolder ?? '')
      : mode === 'ask' && options.runBusy
        ? options.activeAskFolder || settings.output_directory
        : settings.output_directory;
  return mode === 'ask' && !options.runBusy
    ? tr('enhance.outputSummary.asksAtStart')
    : mode === 'beside' && !destination
      ? tr('enhance.outputSummary.nextToEachOriginal')
      : outputFolderName(destination, tr);
}

/** One-line summary for the Output row in the Enhance panel foot. */
export function outputSummary(
  settings: UiSettings,
  options: {
    preservingHdr?: boolean;
    audioDisabled?: boolean;
    /** Slow motion applies: the file has no sound, whatever Clean up audio says. */
    slowMotion?: boolean;
    includeFolder?: boolean;
    /** The step registry; tests add steps that exist only in them. */
    steps?: readonly StepDefinition[];
    /** The open photo's name: DNG/FITS is saved as a 16-bit TIFF for a photo that is not RAW/FITS. */
    photoName?: string;
    /** The open photo's probed source_format (e.g. `fits`). */
    sourceFormat?: string;
    /** The open photo's source bit depth (8, 16, or 32) for resolving Automatic photo depth. */
    photoBits?: number;
    besideFolder?: string | null;
    runBusy?: boolean;
    activeAskFolder?: string;
    /** The video is written in 10-bit SDR (the Bit depth row is on and pressed). */
    highDepth?: boolean;
    /** SDR to HDR is chosen: the line names the HDR format after the codec. */
    sdrToHdr?: 'pq' | 'hlg' | null;
  } = {},
  tr: Translator = translate,
): string {
  const folder = outputFolder(settings, options, tr);
  if (settings.task === 'video') {
    const container = containerLabel(settings.video_container, tr);
    const codec = settings.video_codec ?? 'auto';
    const codecName =
      codec === 'auto'
        ? tr('settings.general.previewPatch.auto')
        : (VIDEO_CODEC_NAMES[codec] ?? codec.toUpperCase());
    const crf =
      codec === 'ffv1' ||
      codec === 'prores' ||
      codec === 'prores_hq' ||
      settings.video_container === 'sequence'
        ? ''
        : `CRF ${settings.video_crf}`;
    const hdr = options.preservingHdr
      ? 'HDR'
      : options.sdrToHdr === 'pq'
        ? 'HDR10'
        : options.sdrToHdr === 'hlg'
          ? 'HLG'
          : '';
    const audio = options.audioDisabled
      ? ''
      : options.slowMotion
        ? tr('enhance.outputSummary.noSound')
        : '';
    const depth =
      options.highDepth && !options.preservingHdr ? tr('output.bitDepth.bits', { bits: 10 }) : '';
    return [container, codecName, depth, hdr, crf, audio, folder].filter(Boolean).join(' · ');
  }
  // A step that sets the alpha saves in a format that keeps it, as the start input does.
  const saved = savedPhotoFormat(settings, options.steps);
  const alphaReplaced = saved !== settings.output_format;
  const format =
    savesAsTiff(saved, options.photoName) ||
    savesFitsAsTiff(saved, options.photoName, options.sourceFormat)
      ? `${PHOTO_FORMAT_NAMES[NOT_RAW_FORMAT]} ${tr('output.bitDepth.bits', { bits: 16 })}`
      : (PHOTO_FORMAT_NAMES[saved] ?? saved.toUpperCase());
  const chosenName =
    PHOTO_FORMAT_NAMES[settings.output_format] ?? settings.output_format.toUpperCase();
  const formatPart = alphaReplaced
    ? tr('enhance.outputSummary.formatNotChosen', { saved: format, chosen: chosenName })
    : imageQualityName(saved)
      ? `${format} ${settings.jpeg_quality}`
      : format;
  const photoDepth = photoDepthRow(
    settings,
    options.photoBits !== undefined ? { bits: options.photoBits } : undefined,
    options.steps,
  );
  // 16-bit is named; so is 8-bit when it lowers a deeper photo, so the line does not read as if
  // the header's source depth were kept (GUI round 2, D2-09).
  const depth =
    photoDepth.shown &&
    (photoDepth.resolved === 16 || (options.photoBits !== undefined && options.photoBits > 8))
      ? tr('output.bitDepth.bits', { bits: photoDepth.resolved })
      : '';
  const transparent = setsAlpha(settings, options.steps)
    ? tr('enhance.outputSummary.transparent')
    : '';
  const shownFolder = alphaReplaced ? '' : folder;
  return [formatPart, depth, transparent, shownFolder].filter(Boolean).join(' · ');
}

/** Whether a stored step sets the alpha channel of the photo it runs on. */
export function setsAlpha(
  settings: Pick<UiSettings, 'task' | 'step_stages'>,
  steps?: readonly StepDefinition[],
): boolean {
  return activeStepStages(settings, false, steps).some(({ step }) => step.output_alpha === true);
}

/** The format a photo job saves in: the chosen one, or PNG when a step needs transparency. */
export function savedPhotoFormat(
  settings: Pick<UiSettings, 'task' | 'step_stages' | 'output_format'>,
  steps?: readonly StepDefinition[],
): UiSettings['output_format'] {
  return outputFormatKeepingAlpha(
    activeStepStages(settings, false, steps).map(({ selection }) => selection),
    settings.output_format,
    steps,
  );
}

/** DNG is chosen for a photo that is not a camera RAW: it is saved as a 16-bit TIFF instead. */
function savesAsTiff(saved: UiSettings['output_format'], photoName: string | undefined): boolean {
  return saved === 'dng' && photoName !== undefined && !isRawName(photoName);
}

/** FITS is chosen for a photo that is not a FITS file: it is saved as a 16-bit TIFF instead. */
function savesFitsAsTiff(
  saved: UiSettings['output_format'],
  photoName: string | undefined,
  sourceFormat?: string,
): boolean {
  return (
    saved === 'fits' && photoName !== undefined && sourceFormat !== 'fits' && !isFitsName(photoName)
  );
}

const NOT_RAW_NOTE = 'This photo is not a camera RAW, so it is saved as a 16-bit TIFF.';
const NOT_FITS_NOTE = 'This photo is not a FITS file, so it is saved as a 16-bit TIFF.';

const AUDIO_CLEANED_NOTE = 'Audio is cleaned.';

/** The Output line, plus why the format differs when a transparent result replaced it. */
export function outputTitle(
  settings: UiSettings,
  options: Parameters<typeof outputSummary>[1] = {},
  tr: Translator = translate,
): string {
  const summary = outputSummary(settings, options, tr);
  const audioCleaned =
    settings.task === 'video' &&
    Boolean(settings.video_clean_audio) &&
    !options.audioDisabled &&
    !options.slowMotion;
  const audioNote = audioCleaned ? tr('enhance.outputSummary.audioCleanedNote') : '';
  if (settings.output_location === 'beside') {
    const base = options.besideFolder
      ? tr('enhance.outputSummary.savedNextToIn', { folder: options.besideFolder })
      : tr('enhance.outputSummary.savedNextToEach');
    return [base, audioNote].filter(Boolean).join(' · ');
  }
  if (settings.task === 'video') return [summary, audioNote].filter(Boolean).join(' · ');
  const saved = savedPhotoFormat(settings, options.steps);
  if (savesAsTiff(saved, options.photoName)) {
    return `${summary} · ${tr('enhance.outputSummary.notRawNote')}`;
  }
  if (savesFitsAsTiff(saved, options.photoName, options.sourceFormat)) {
    return `${summary} · ${tr('enhance.outputSummary.notFitsNote')}`;
  }
  if (saved !== settings.output_format) {
    return [summary, outputFolder(settings, options, tr), ALPHA_FORMAT_NOTE]
      .filter(Boolean)
      .join(' · ');
  }
  return summary;
}

/** What the preview on the photo can be asked to show: a fix, or a step by its id. */
export type PatchStepId =
  | FixKind
  | 'lowlight'
  | 'dereflect'
  | 'upscale'
  | 'dehalo'
  | 'sharpen'
  | 'grain'
  | 'faces'
  | 'text';

export interface EnhancePanelView {
  page: 'media' | 'preview' | 'enhance';
  snapshot: AppSnapshot;
  settings: UiSettings;
  defaultSettings: UiSettings;
  selectedMedia: MediaItem | undefined;
  settingsLocked: boolean;
  /** A job runs or waits. The panel stays open (EQ-1); a few controls still wait for it. */
  runBusy: boolean;
  /** The open photo is the one a running job works on: it takes no paint until that is done. */
  paintClosedHere: boolean;
  movingModels: boolean;
  lockReason: string;
  activeQuality: Quality;
  restoring: boolean;
  usingTemporalVideo: boolean;
  videoTask: 'upscale' | 'denoise';
  selectedModel: CatalogModel | undefined;
  selectedVideoModel: CatalogVideoModel | undefined;
  editModel: EditModel | undefined;
  editFit: Fit;
  editOverMinimum: boolean;
  /** The speed an edit runs (Quick is `lightning`, Best is `full`); null when the row is not offered. */
  editSpeed: EditSpeed | null;
  /** The speed add-on of the chosen model, which the Quality row's Quick uses. */
  editAddon: EditModel | undefined;
  editRuntime: string;
  editingDevice: DeviceInfo | undefined;
  editSupported: boolean;
  editBlockReason: string;
  editPlanNote?: string;
  editAlternativeText?: string;
  /** Expand (Labs) is set but the chosen model cannot expand: the foot line and its one action
   * (none when no model can: no GPU for Expand here). */
  expandNeedsModel?: { text: string; action: string; use: () => void } | null;
  editPreviews?: import('./editing').EditMemoryPreview[];
  editMemoryPreview?: import('./editing').EditMemoryPreview | null;
  preservingHdr: boolean;
  hdrPreservationAvailable: boolean;
  hdrModelCompatible: boolean;
  audioDisabled: boolean;
  audioModels: CatalogVideoModel[];
  selectedAudioModel: CatalogVideoModel | undefined;
  quickDownload: string;
  bestDownload: string;
  activeRecipeIds: Set<string>;
  updatableRecipe: Recipe | undefined;
  sizeResult: string;
  /** The pixels of the photos a size is worked out for: the batch of the job, or the open photo. */
  sizePhotos: readonly (readonly [number, number])[];
  sizeMaxScale: number;
  bestModel: CatalogModel | undefined;
  imageFixes: FixStageSelection[];
  noRestoreModel: boolean;
  planState: PlanState;
  plan: PlanStage[];
  /** The models chosen in a row's list for this job that differ from the pressed preset's. */
  changedPicks: ChangedPick[];
  videoAvailable: Record<string, VideoUnavailable | undefined>;
  activeDevice: DeviceInfo | undefined;
  downloadMap: Map<string, ModelDownloadStatus>;
  /** What the failed downloads said, by model id. */
  downloadFailures: Record<string, DownloadFailure>;
  canOpenTrials: boolean;
  canTryOthers: boolean;
  customModelNeedsOptIn: boolean;
  /** True on the Intel Mac edition where unverified pickle checkpoint approval is disabled. */
  intelMacEdition?: boolean;
  /** True on the Windows on ARM edition, whose build has no editing runtime. */
  windowsArmEdition?: boolean;
  licenseReviewModel: CatalogModel | undefined;
  preparing: boolean;
  hasNothingToRun: boolean;
  nothingToRunReason: string;
  /** First reason shown in the foot when every Start button is disabled and idle (W-26 L207). */
  disabledStartReason?: string;
  temporalUnavailableReason: string;
  /** Note above Start when stored Generative Remove objects paint crosses the size limit (W-15). */
  removeGenerativeNote?: string;
  /** Note above Start when the Remove objects paint covers the whole photo (GUI R2 C2-05). */
  removeWholeNote?: string;
  /** The photo bundle chosen in Upscale (Kandinsky ImageSR) and why it cannot run here ('' when it can). */
  chosenPhotoModel: CatalogVideoModel | undefined;
  photoModelReason: string;
  /** Weight-free worker memory plans for photo bundles on the selected device. */
  photoPlans?: Record<string, PhotoPlanEntry>;
  fixPlanSupported: boolean;
  downloads: PendingDownloads;
  flashVideo: boolean;
  videoMemoryEngine: string;
  selectedMemory: VideoMemoryStatus | undefined;
  outputDimensions: string;
  lastFailure: string;
  lastFailureRaw?: string;
  acceleratorFailure: boolean;
  safeMemoryFixOffered?: boolean;
  upscaleAt2xFixOffered?: boolean;
  interpolationSupported: boolean;
  /** What the fix popover offers for the preview patch; empty when there is none. */
  patchLink: 'photo' | 'example' | '';
  /** Whether a suggestion comparison is open in the preview. */
  suggestionPreviewing: boolean;
  /** Measured run time of what Start would process; null until there is an honest number. */
  startSeconds: number | null;
  startAnswer: Estimate | null;
  /** An estimate request for the current settings is on its way (`createStartEstimate`). */
  estimatePending?: boolean;
  estimateScope: ImproveEstimateScope | null;
  /** How many edits the time is for; shown on the cost line for an Edit batch (more than one). */
  costCount: number;
  /** The open photo's marks and the queue's, for the Dust & scratches row. */
  repairFacts: MediaFacts;
  /** The open photo's Remove objects areas and the queue's. */
  removeFacts: MediaFacts;
  /** The open photo's Text mask strokes and the queue's. */
  textFacts: MediaFacts;
  /** The area line of the rows' popovers: offered by the host, a photo open, its painted areas. */
  areaFacts: AreaFacts;
  /** Edit composer mask and reference state. */
  editMasked?: boolean;
  editMaskPainting?: boolean;
  editMaskBounds?: PaintBounds | null;
  editSeveral?: boolean;
  editBatchCount?: number;
  editPaintedCount?: number;
  editReferences?: readonly EditReference[];
  editUserLoras?: readonly import('./types').EditUserLora[];
  editUserLoraNote?: string;
  editUserLorasPicking?: boolean;
  editDropCount?: number;
  editDropping?: boolean;
  /** One-square preview button next to Upscale (works for photos and frame-by-frame videos). */
  patchOffered?: boolean;
  patchShown?: boolean;
  patchBlocked?: boolean;
  patchEmpty?: boolean;
  /** Whether the current Content choice was auto-detected for the open media. */
  contentAuto?: boolean;
  /** Short explanation of why Content was auto-detected (tooltip). */
  contentAutoReason?: string;
  /** True when the window uses the narrow (<1280 px) toolbar layout. */
  compactLayout?: boolean;
}

export interface EnhancePanelActions {
  setTask: (
    task: TaskKind,
    nextVideoTask?: 'upscale' | 'denoise',
    enlarge?: { scale: number; modelId: string },
  ) => void;
  /** Switches the open item between shared Enhance settings (`all`) and its own copy (`one`) (W-24). */
  setMediaScope?: (scope: 'all' | 'one') => void;
  updateSettings: (patch: Partial<UiSettings>) => void;
  openRecipeEditor: () => Promise<void>;
  openRecipesLibrary: () => void;
  applyPreset: (kind: 'quick' | 'best', preserveSize?: boolean) => void;
  applyRecipe: (recipe: Recipe) => void;
  addRecipe: () => Promise<void>;
  updateRecipe: () => Promise<void>;
  applyWorkflow: (workflow: Workflow) => void;
  setContent: (content: UiSettings['content'], preserveSize?: boolean) => void;
  /** Switch between classical faithful/frame-by-frame upscaling and Redraw · AI / Video AI. */
  setUpscaleMethod?: (method: 'faithful' | 'generative', preserveSize?: boolean) => void;
  radioGroupKeydown: (event: KeyboardEvent) => void;
  toggleFix: (fix: FixKind) => void;
  /** A fix model chosen in its row's list: a pick for this job, nothing saved. */
  pickFixModel: (model: CatalogModel, fix: Exclude<FixKind, 'faces'>) => void;
  /** The upscaler chosen in its list: a pick for this job, nothing saved. */
  pickUpscaler: (model: CatalogModel) => void;
  /** A photo bundle (Kandinsky ImageSR) chosen in the Upscaler list for this job. */
  pickPhotoModel?: (model: CatalogVideoModel) => void;
  /** A temporal video model (FlashVSR / SeedVR2) chosen in the Video model list for this job. */
  pickVideoModel?: (model: CatalogVideoModel) => void;
  /** Forgets every pick and goes back to the pressed preset's models. */
  resetPicks: () => void;
  /** Turns the preview patch on with this fix's (or step's) chip pressed. */
  seeFixOnPhoto: (fix: PatchStepId) => void;
  /**
   * A step's parameters while a slider moves, or null when it is let go. A state of the
   * window, not a setting: the patch follows it and nothing is saved.
   */
  previewStepParams: (step: string, params: Record<string, unknown> | null) => void;
  /** The viewer dims this fraction of each edge while Stabilise's popover is open; null clears it. */
  showCropGuide: (fraction: number | null) => void;
  /** Opens painting Dust & scratches on the open photo. */
  setSequenceRate: (mediaId: string, fps: number | null) => void;
  paintRepair: () => void;
  paintRemove: () => void;
  /** Switches Remove objects fill method to MI-GAN from the foot note (W-15). */
  useRemoveMiGan?: () => void;
  paintText: () => void;
  /** Opens painting the area of a step (named as its row is) on the open photo. */
  paintArea: (step: string, label: string) => void;
  /** Takes the open photo's area of a step off: the step works on the whole photo again. */
  clearArea: (step: string) => void;
  paintEditMask?: () => void;
  clearEditMask?: () => void;
  /** Expand's shape or size changed in the panel: a result in view gives way to the Original. */
  expandChanged?: () => void;
  showEditMask?: (on: boolean) => void;
  addEditReferences?: () => void;
  removeEditReferences?: (ids: string[]) => void;
  chooseEditUserLoras?: () => Promise<void>;
  removeEditUserLora?: (id: string) => Promise<void>;
  setEditUserLoraWeight?: (id: string, weight: number) => Promise<void>;
  setSize: (scale: 1 | 2 | 3 | 4) => void;
  openLibrary: (
    slot: 'primary' | 'fix' | 'face' | 'browse' | 'edit' | 'try',
    fix?: Exclude<FixKind, 'faces'>,
    select?: string,
  ) => void;
  moveFix: (fix: Exclude<FixKind, 'faces'>, offset: -1 | 1) => Promise<void>;
  chooseCustomModel: () => Promise<void>;
  changeCheckpointConsent: (allow: boolean) => Promise<void>;
  openAnyLicense: (modelId: string) => Promise<void>;
  openAnySource: (modelId: string) => Promise<void>;
  openCustomEdit: () => void;
  runDownload: (
    target?: CatalogModel | CatalogVideoModel | EditModel,
    accepted?: boolean,
  ) => Promise<void>;
  retryPlan: () => void;
  chooseEditRuntime: () => Promise<void>;
  checkEditMemory?: () => void;
  useEditAlternative?: () => void;
  useRecommendedEdit?: () => void;
  retryOnCpu: () => Promise<void>;
  retryWithSafeMemory?: () => Promise<void>;
  retryAt2x?: () => Promise<void>;
  chooseModelFolder: () => Promise<void>;
  resetModelFolder: () => Promise<void>;
  chooseInAdvanced: (patch: Partial<UiSettings>) => void;
  useDefaultsForSession: () => void;
  chooseOutput: () => Promise<void>;
  openSettings: (section?: SettingsSection, focusTarget?: 'hardware' | 'ffmpeg' | null) => void;
  refreshCapabilities: () => Promise<boolean>;
  /** Suggestions (Labs): `Check this photo`, `Use` and `Undo` (docs/design/autopilot.md, 4.1, 4.3). */
  checkPhoto: (mediaId: string) => Promise<void>;
  /** Stops the download of the check's model. */
  cancelCheckDownload: (modelId: string) => Promise<void>;
  useSuggestion: (planId: string, offers?: string[]) => Promise<void>;
  undoSuggestion: () => Promise<void>;
  suggestionCost?: (
    planId: string,
    offers: string[],
  ) => Promise<import('./types').AutopilotPlanCost>;
  previewSuggestion: (plan: AutopilotPlan, offers?: string[]) => void;
  /** The card's Dismiss: also ends a plan comparison on the photo. */
  dismissSuggestion?: () => void;
  /** This computer's measured speeds, for the time a suggestion adds. */
  loadSpeeds: (device: string) => Promise<import('./modelTime').ModelSpeedsAnswer>;
  /** Enables Suggestions when the user clicks Auto recipe before flipping the Labs switch. */
}
