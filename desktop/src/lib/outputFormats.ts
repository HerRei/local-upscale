/**
 * Output formats the engine offers. PNG, JPEG, TIFF and WebP, and the MP4 and MKV
 * containers, work everywhere. HEIC images and MOV videos (HEVC or Apple ProRes) are
 * written by macOS's own encoders, so they appear only when the engine announces them. So
 * does DNG, a Linear DNG for camera RAW photos (the engine announces it when it can write one).
 */
import { translate, type Translator } from './i18n';
import { activeStepStages, outputFormatKeepingAlpha } from './plan';
import type { FfmpegPlatform } from './platform';
import type { StepDefinition } from './steps';
import type { CapabilityInfo, MediaItem, UiSettings, VideoCodec } from './types';

type ImageFormat = UiSettings['output_format'];
type VideoContainer = UiSettings['video_container'];

const IMAGE_LABELS: Record<ImageFormat, string> = {
  png: 'PNG',
  jpg: 'JPEG',
  tif: 'TIFF',
  webp: 'WebP',
  heic: 'HEIC',
  dng: 'DNG',
  fits: 'FITS',
};
const CONTAINER_LABELS: Record<VideoContainer, string> = {
  mp4: 'MP4',
  mkv: 'MKV',
  mov: 'MOV',
  sequence: 'Image sequence',
};
const EVERYWHERE_IMAGE: ImageFormat[] = ['png', 'jpg', 'tif', 'webp'];
const EVERYWHERE_CONTAINERS: VideoContainer[] = ['mp4', 'mkv'];
const MOV_CODECS: VideoCodec[] = ['hevc', 'prores'];
const SEQUENCE_CODECS: VideoCodec[] = ['png16', 'tiff16'];

/** `current` stays listed, so a saved choice the engine has not announced yet shows as chosen. */
function withCurrent<T extends string>(values: T[], current?: T): T[] {
  return current && !values.includes(current) ? [...values, current] : values;
}

/** The extensions of a camera RAW photo: the host's `RAW_EXTENSIONS` (commands.rs). */
const RAW_EXTENSIONS = new Set([
  'dng',
  'cr2',
  'cr3',
  'nef',
  'nrw',
  'arw',
  'srf',
  'sr2',
  'raf',
  'orf',
  'rw2',
  'pef',
  'srw',
  '3fr',
  'iiq',
  'erf',
  'rwl',
  'mrw',
  'mef',
  'mos',
  'dcr',
  'kdc',
]);

/** Whether a file name or path is a camera RAW photo, by its extension in any case. */
export function isRawName(name: string): boolean {
  const dot = name.lastIndexOf('.');
  return dot > 0 && RAW_EXTENSIONS.has(name.slice(dot + 1).toLowerCase());
}

/** The extensions of a FITS astronomy photo: the host's `FITS_EXTENSIONS` (commands.rs). */
const FITS_EXTENSIONS = new Set(['fits', 'fit', 'fts']);

/** The engine feature that enables FITS input and output (W-04). */
export const FITS_FEATURE = 'image_fits';

/** Whether a file name or path is a FITS photo, by its extension in any case. */
export function isFitsName(name: string): boolean {
  const dot = name.lastIndexOf('.');
  return dot > 0 && FITS_EXTENSIONS.has(name.slice(dot + 1).toLowerCase());
}

/** Whether a media item is a FITS photo, by its probed source_format or filename/path. */
export function isFitsMedia(
  media: Partial<Pick<MediaItem, 'name' | 'path' | 'source_format'>> | undefined,
): boolean {
  if (!media) return false;
  return (
    media.source_format === 'fits' ||
    Boolean(media.name && isFitsName(media.name)) ||
    Boolean(media.path && isFitsName(media.path))
  );
}

export interface ImageFormatChoice {
  value: ImageFormat;
  label: string;
  disabled?: true;
  title?: string;
}

/**
 * The Format list. DNG is for camera RAW photos: with none in the queue it reads `DNG · RAW
 * photos only` and is disabled, unless it is the saved choice. FITS follows the same rule when the
 * engine announces `image_fits`. Saved choices that this engine cannot write stay listed with the
 * reason as their title.
 */
export function imageFormatChoices(
  capabilities?: CapabilityInfo | null,
  current?: ImageFormat,
  rawQueued = false,
  fitsQueued = false,
  features: readonly string[] = [],
  tr: Translator = translate,
): ImageFormatChoice[] {
  const announced = (capabilities?.media?.image_output ?? []).filter(
    (name): name is ImageFormat => name === 'heic' || name === 'dng',
  );
  const fitsWritable =
    features.includes(FITS_FEATURE) || (capabilities?.media?.image_output ?? []).includes('fits');
  const listed: ImageFormat[] = [
    ...EVERYWHERE_IMAGE,
    ...announced,
    ...(fitsWritable ? (['fits'] as const) : []),
  ];
  return withCurrent(listed, current).map((value) => {
    if (value === 'dng') {
      const stored = current === 'dng';
      const writable = announced.includes('dng');
      return {
        value,
        label: rawQueued ? IMAGE_LABELS.dng : tr('output.format.dngRawOnly'),
        ...(!rawQueued && !stored ? { disabled: true as const } : {}),
        ...(!writable
          ? {
              title: tr('output.format.dngUnsupported'),
            }
          : {}),
      };
    }
    if (value === 'fits') {
      const stored = current === 'fits';
      return {
        value,
        label: fitsQueued ? IMAGE_LABELS.fits : tr('output.format.fitsOnly'),
        ...(!fitsQueued && !stored ? { disabled: true as const } : {}),
        ...(!fitsWritable
          ? {
              title: tr('output.format.fitsUnsupported'),
            }
          : !fitsQueued && !stored
            ? { title: tr('output.format.fitsNeedsFile') }
            : {}),
      };
    }
    return { value, label: IMAGE_LABELS[value] };
  });
}

/** The lossy formats show a quality slider; the others have none. */
export function imageQualityName(format: ImageFormat): string | null {
  return format === 'jpg' || format === 'webp' || format === 'heic' ? IMAGE_LABELS[format] : null;
}

export type PhotoBitDepth = NonNullable<UiSettings['photo_bit_depth']>;

export interface PhotoDepthRow {
  /** The Bit depth row is shown (PNG and TIFF photos). */
  shown: boolean;
  /** The active segment (`auto`, `8`, or `16`). */
  value: PhotoBitDepth;
  /** Resolved output bit depth for the open photo (`8` or `16`). */
  resolved: 8 | 16;
}

/** Read a settings object's photo bit depth, falling back to legacy `output_bit_depth: 16`. */
export function settingsPhotoBitDepth(
  settings: Pick<UiSettings, 'photo_bit_depth' | 'output_bit_depth'>,
): PhotoBitDepth {
  if (
    settings.photo_bit_depth === 'auto' ||
    settings.photo_bit_depth === '8' ||
    settings.photo_bit_depth === '16'
  ) {
    return settings.photo_bit_depth;
  }
  return settings.output_bit_depth === 16 ? '16' : 'auto';
}

function storesSixteenBits(format: UiSettings['output_format']): boolean {
  return format === 'png' || format === 'tif' || format === 'dng' || format === 'fits';
}

/**
 * The settings a Bit depth choice writes. The legacy `output_bit_depth` goes with it: the host
 * reads `output_bit_depth: 16` as 16-bit when `photo_bit_depth` is Automatic, so a 16-bit preset
 * would otherwise keep 8-bit photos at 16 bits after Automatic is chosen (bug hunt F2). It is set
 * the way a saved recipe records it (`recipeFromSettings`).
 */
export function photoBitDepthPatch(
  value: PhotoBitDepth,
  outputFormat: UiSettings['output_format'],
): Pick<UiSettings, 'photo_bit_depth' | 'output_bit_depth'> {
  return {
    photo_bit_depth: value,
    output_bit_depth: value === '16' && storesSixteenBits(outputFormat) ? 16 : 8,
  };
}

/**
 * The settings a Format choice writes. A format that cannot store 16 bits also drops a 16-bit
 * `output_bit_depth`, which the host refuses to save with it.
 */
export function outputFormatPatch(
  format: UiSettings['output_format'],
  outputBitDepth: UiSettings['output_bit_depth'] | undefined,
): Pick<UiSettings, 'output_format'> & Partial<Pick<UiSettings, 'output_bit_depth'>> {
  return outputBitDepth === 16 && !storesSixteenBits(format)
    ? { output_format: format, output_bit_depth: 8 }
    : { output_format: format };
}

/**
 * The Bit depth row for PNG and TIFF photos (W-07): offered only when the saved photo format is
 * PNG or TIFF (including with Remove background), and resolves `Automatic` from `media.bits`
 * (16 or 32 keeps 16 bits, else 8).
 */
export function photoDepthRow(
  settings: Pick<
    UiSettings,
    'task' | 'output_format' | 'photo_bit_depth' | 'output_bit_depth' | 'step_stages'
  >,
  media?: Pick<MediaItem, 'bits'> & Partial<Pick<MediaItem, 'kind'>>,
  steps?: readonly StepDefinition[],
): PhotoDepthRow {
  const value = settingsPhotoBitDepth(settings);
  if (settings.task === 'video' || settings.task === 'edit') {
    return { shown: false, value, resolved: 8 };
  }
  const saved = outputFormatKeepingAlpha(
    activeStepStages(settings, false, steps).map(({ selection }) => selection),
    settings.output_format,
    steps,
  );
  if (saved === 'dng' || saved === 'fits') {
    return { shown: false, value, resolved: 16 };
  }
  if (saved !== 'png' && saved !== 'tif') {
    return { shown: false, value, resolved: 8 };
  }
  const bits = media?.kind === 'video' ? undefined : media?.bits;
  const resolved: 8 | 16 = value === '16' ? 16 : value === '8' ? 8 : (bits ?? 8) > 8 ? 16 : 8;
  return { shown: true, value, resolved };
}

const IMAGE_EXTENSION_LABELS: Record<string, string> = {
  png: IMAGE_LABELS.png,
  jpg: IMAGE_LABELS.jpg,
  jpeg: IMAGE_LABELS.jpg,
  tif: IMAGE_LABELS.tif,
  tiff: IMAGE_LABELS.tif,
  webp: IMAGE_LABELS.webp,
  heic: IMAGE_LABELS.heic,
  heif: IMAGE_LABELS.heic,
  dng: IMAGE_LABELS.dng,
  fits: IMAGE_LABELS.fits,
  fit: IMAGE_LABELS.fits,
  fts: IMAGE_LABELS.fits,
};

/** The display label of a saved image's format from its file name, or empty if unknown. */
export function imageFormatLabel(name: string): string {
  const dot = name.lastIndexOf('.');
  if (dot <= 0) return '';
  return IMAGE_EXTENSION_LABELS[name.slice(dot + 1).toLowerCase()] ?? '';
}

/** Whether the system encoders write MOV (HEVC and ProRes), as the engine announced. */
function movAvailable(capabilities?: CapabilityInfo | null): boolean {
  const system = capabilities?.media?.system_codecs;
  return Boolean(system?.containers?.includes('mov') && system.encode?.includes('prores'));
}

/**
 * The FFmpeg the user selected under Settings → Storage (`external_ffmpeg_path`) writes ProRes
 * 422 HQ, and 10-bit HEVC, into MOV where the system codecs cannot. LocalSR never runs an
 * FFmpeg it only found (`external_ffmpeg.detected` stays empty), so only that choice counts.
 */
function ffmpegWritesProres(userFfmpeg: string): boolean {
  return userFfmpeg.trim() !== '';
}

/**
 * MOV is missing from the Container list only for want of an FFmpeg the user selected: the
 * system codecs here write no MOV (Windows, Linux). The Container tip then says how to add it.
 */
export function movNeedsUserFfmpeg(capabilities?: CapabilityInfo | null, userFfmpeg = ''): boolean {
  return !movAvailable(capabilities) && !ffmpegWritesProres(userFfmpeg);
}

/** The engine lists image-sequence export (`server.py`; the host names it for the window, H3). */
export const SEQUENCE_OUTPUT_FEATURE = 'video_sequence_output';

/** A container as the Output line writes it: `MP4`, `Image sequence`. */
export function containerLabel(
  container: VideoContainer | undefined,
  tr: Translator = translate,
): string {
  const key = container ?? 'mp4';
  return key === 'sequence' ? tr('output.container.imageSequence') : CONTAINER_LABELS[key];
}

/** Whether a name or path is an image sequence result: a `.frames` folder. */
export function isSequenceName(name: string): boolean {
  const dot = name.lastIndexOf('.');
  return dot > 0 && name.slice(dot + 1).toLowerCase() === 'frames';
}

/**
 * What the status bar's two direct buttons for a finished result say: Show in Finder on macOS
 * (Show in folder on Windows/Linux), and Open (or Open folder for a .frames sequence).
 */
export function resultActionLabels(
  path: string,
  fileManager: string,
  tr: Translator = translate,
): { open: string; reveal: string } {
  const reveal =
    fileManager === 'Finder' ? tr('outputs.row.showInFinder') : tr('outputs.row.showInFolder');
  return isSequenceName(path)
    ? { open: tr('outputs.row.openFolder'), reveal }
    : { open: tr('outputs.row.open'), reveal };
}

/** What the system calls its Trash: `Recycle Bin` on Windows, `Trash` on macOS and Linux. */
export function trashName(platform: FfmpegPlatform, tr: Translator = translate): string {
  return platform === 'windows'
    ? tr('outputs.trash.nameWindows')
    : tr('outputs.trash.nameMacLinux');
}

/**
 * The Container list: MP4 and MKV everywhere, MOV where the system codecs or the FFmpeg the user
 * selected (`userFfmpeg`) write it, Image sequence where the engine lists it (a stored choice
 * stays listed either way).
 */
export function containerChoices(
  capabilities?: CapabilityInfo | null,
  current?: VideoContainer,
  features: readonly string[] = [],
  tr: Translator = translate,
  userFfmpeg = '',
): { value: VideoContainer; label: string }[] {
  const values: VideoContainer[] = [
    ...EVERYWHERE_CONTAINERS,
    ...(movNeedsUserFfmpeg(capabilities, userFfmpeg) ? [] : (['mov'] as const)),
    ...(features.includes(SEQUENCE_OUTPUT_FEATURE) ? (['sequence'] as const) : []),
  ];
  return withCurrent(values, current).map((value) => ({
    value,
    label: containerLabel(value, tr),
  }));
}

/**
 * The codecs a container holds. MOV: HEVC and ProRes where the system codecs write them, and
 * ProRes 422 HQ where they or the FFmpeg the user selected do. Image sequence: PNG and TIFF,
 * 16-bit. MP4 and MKV keep the usual choices.
 */
export function codecsForContainer(
  container: VideoContainer,
  capabilities?: CapabilityInfo | null,
  userFfmpeg = '',
): VideoCodec[] {
  if (container === 'sequence') return SEQUENCE_CODECS;
  if (container !== 'mov') return ['auto', 'av1', 'vp9', 'ffv1', 'h264', 'hevc'];
  const system = movAvailable(capabilities);
  const list: VideoCodec[] = [
    ...(system ? MOV_CODECS : []),
    ...(system || ffmpegWritesProres(userFfmpeg) ? (['prores_hq'] as const) : []),
  ];
  // A stored MOV on a computer that cannot write it still lists what it held.
  return list.length > 0 ? list : MOV_CODECS;
}

/**
 * Choosing a container moves the codec to one it holds. Both settings change in one
 * update: the host rejects a pair such as MOV with AV1. Image sequence takes PNG 16-bit, and
 * leaving it, or a ProRes, goes to Automatic.
 */
export function containerPatch(
  container: VideoContainer,
  codec: VideoCodec,
  holds: readonly VideoCodec[] = MOV_CODECS,
): Partial<UiSettings> {
  if (container === 'sequence') {
    return SEQUENCE_CODECS.includes(codec)
      ? { video_container: container }
      : { video_container: container, video_codec: 'png16' };
  }
  if (container === 'mov') {
    return [...MOV_CODECS, 'prores_hq'].includes(codec)
      ? { video_container: container }
      : { video_container: container, video_codec: holds.includes('hevc') ? 'hevc' : holds[0] };
  }
  return codec === 'prores' || codec === 'prores_hq' || SEQUENCE_CODECS.includes(codec)
    ? { video_container: container, video_codec: 'auto' }
    : { video_container: container };
}

/**
 * FFV1 is lossless and only fits MKV, ProRes only MOV; the others keep the container. With
 * 10-bit on, H.264 and Apple ProRes 422 are written in 8-bit: choosing one writes 8 in the same
 * update, as the host refuses the pair.
 */
export function codecPatch(codec: VideoCodec, bitDepth: 8 | 10 = 8): Partial<UiSettings> {
  const eight = bitDepth === 10 && (codec === 'h264' || codec === 'prores');
  const patch: Partial<UiSettings> =
    codec === 'ffv1'
      ? { video_codec: codec, video_container: 'mkv' }
      : codec === 'prores' || codec === 'prores_hq'
        ? { video_codec: codec, video_container: 'mov' }
        : codec === 'png16' || codec === 'tiff16'
          ? { video_codec: codec, video_container: 'sequence' }
          : { video_codec: codec };
  return eight ? { ...patch, video_bit_depth: 8 } : patch;
}

/** The engine lists 10-bit SDR export (`server.py`; the host names it for the window, H3). */
export const HIGH_DEPTH_FEATURE = 'video_high_depth_sdr';

/** The engine lists SVT-AV1 film-grain synthesis (`server.py`). */
export const AV1_FILM_GRAIN_FEATURE = 'video_av1_film_grain';

/** Whether the chosen video output resolves to AV1 (explicitly or via Automatic). */
export function av1ExportSelected(
  settings: Pick<UiSettings, 'video_codec' | 'video_container' | 'video_hdr_mode' | 'step_stages'>,
  capabilities?: CapabilityInfo | null,
): boolean {
  const container = settings.video_container ?? 'mp4';
  if (container === 'mov' || container === 'sequence') return false;
  const codec = settings.video_codec ?? 'auto';
  if (codec === 'av1') return true;
  if (codec !== 'auto') return false;
  const system = capabilities?.media?.system_codecs;
  const hasSdrToHdr = (settings.step_stages ?? []).some((stage) => stage.step === 'sdr_to_hdr');
  const automaticHardware =
    Boolean(system?.containers?.includes('mp4') && system.encode?.includes('hevc')) &&
    container === 'mp4' &&
    settings.video_hdr_mode !== 'preserve' &&
    !hasSdrToHdr;
  return !automaticHardware;
}

export interface Av1FilmGrainContext {
  capabilities?: CapabilityInfo | null;
  features: readonly string[];
  usingTemporalVideo: boolean;
  preservingHdr: boolean;
}

/** AV1 film-grain synthesis is offered when Film grain is ticked and output is AV1. */
export function av1FilmGrainOffered(
  settings: Pick<
    UiSettings,
    | 'task'
    | 'video_codec'
    | 'video_container'
    | 'video_hdr_mode'
    | 'step_stages'
    | 'video_av1_film_grain'
  >,
  context: Av1FilmGrainContext,
): boolean {
  return (
    settings.task === 'video' &&
    !context.usingTemporalVideo &&
    !context.preservingHdr &&
    (settings.step_stages ?? []).some((stage) => stage.step === 'grain') &&
    av1ExportSelected(settings, context.capabilities) &&
    (context.features.includes(AV1_FILM_GRAIN_FEATURE) || Boolean(settings.video_av1_film_grain))
  );
}

/** The things that work on 8-bit pictures and so cannot be on with 10-bit output. */
export function highDepthBlocks(
  settings: Pick<UiSettings, 'deflicker' | 'video_interpolation' | 'fix_stages' | 'step_stages'>,
  tr: Translator = translate,
): string[] {
  return [
    ...(settings.deflicker ? [tr('modelCatalog.step.deflicker')] : []),
    ...((settings.video_interpolation ?? 'off') !== 'off'
      ? [tr('output.bitDepth.addedFrames')]
      : []),
    ...(settings.fix_stages.some((stage) => stage.fix === 'colour')
      ? [tr('benchmark.role.colour')]
      : []),
    ...((settings.step_stages ?? []).some((stage) => stage.step === 'temporal_denoise')
      ? [tr('modelCatalog.step.temporalDenoise')]
      : []),
  ];
}

export interface BitDepthContext {
  /** `engine.features`. */
  features: readonly string[];
  usingTemporalVideo: boolean;
  preservingHdr: boolean;
  /** The open video's source is HDR: a stored SDR to HDR step does nothing for it. */
  sourceHdr?: boolean;
}

export interface BitDepthState {
  /** The row is on offer. */
  shown: boolean;
  /** The segment that reads pressed. */
  value: 8 | 10;
  /** The segment that cannot be pressed, and why. */
  disabled: { segment: 8 | 10; reason: string } | null;
}

function turnOffReason(
  blocks: readonly string[],
  hasInterpolation: boolean,
  tr: Translator,
): string {
  const list =
    blocks.length > 1 ? `${blocks.slice(0, -1).join(', ')} and ${blocks.at(-1)}` : blocks[0];
  const plural = blocks.length > 1 || (blocks.length === 1 && hasInterpolation);
  return tr(plural ? 'output.bitDepth.turnOffPlural' : 'output.bitDepth.turnOffSingular', { list });
}

/** Whether the selected video output is a 16-bit image sequence (PNG16 or TIFF16). */
function isSequenceOutput(settings: Pick<UiSettings, 'video_container' | 'video_codec'>): boolean {
  return (
    settings.video_container === 'sequence' ||
    settings.video_codec === 'png16' ||
    settings.video_codec === 'tiff16'
  );
}

/**
 * Why H.264 or HEVC cannot write this output, or null: both need an even width and height, and
 * the engine refuses an odd size at the start (`require_even_dimensions` in media_codecs.py).
 * Automatic switches to AV1 for an odd size by itself, so it is never refused here.
 */
export function evenSizeBlockReason(
  codec: VideoCodec | undefined,
  width: number,
  height: number,
  tr: Translator = translate,
): string | null {
  if (codec !== 'h264' && codec !== 'hevc') return null;
  if (width <= 0 || height <= 0 || (width % 2 === 0 && height % 2 === 0)) return null;
  return tr('app.video.evenSizeNeeded', {
    codec: codec === 'h264' ? 'H.264' : 'HEVC',
    width,
    height,
  });
}

/** Short reason why a high-bit-depth output cannot run while 8-bit options are active, or null. */
export function highDepthBlockReason(
  settings: Pick<UiSettings, 'deflicker' | 'video_interpolation' | 'fix_stages' | 'step_stages'>,
  tr: Translator = translate,
): string | null {
  const blocks = highDepthBlocks(settings, tr);
  const hasInterpolation = (settings.video_interpolation ?? 'off') !== 'off';
  return blocks.length > 0 ? turnOffReason(blocks, hasInterpolation, tr) : null;
}

/** Short reason shown on 8-bit controls locked by the selected high-bit-depth output. */
export function highDepthLockReason(
  settings: Pick<UiSettings, 'video_container' | 'video_codec'>,
  tr: Translator = translate,
): string {
  return isSequenceOutput(settings)
    ? tr('output.bitDepth.notAvailableSequence')
    : tr('output.bitDepth.notAvailable10Bit');
}

/**
 * The Bit depth row of the Output sheet: whether it is offered, which segment is pressed and
 * which cannot be, with the reason (docs/design/gui-wave2.md, Bit depth states).
 */
export function bitDepthState(
  settings: UiSettings,
  context: BitDepthContext,
  tr: Translator = translate,
): BitDepthState {
  const hidden: BitDepthState = { shown: false, value: 8, disabled: null };
  if (
    settings.task !== 'video' ||
    !context.features.includes(HIGH_DEPTH_FEATURE) ||
    context.usingTemporalVideo ||
    context.preservingHdr ||
    settings.video_container === 'sequence'
  ) {
    return hidden;
  }
  const codec = settings.video_codec ?? 'auto';
  if (
    !context.sourceHdr &&
    (settings.step_stages ?? []).some((stage) => stage.step === 'sdr_to_hdr')
  ) {
    return {
      shown: true,
      value: 10,
      disabled: { segment: 8, reason: tr('output.bitDepth.hdrAlways10Bit') },
    };
  }
  if (codec === 'prores_hq') {
    return {
      shown: true,
      value: 10,
      disabled: { segment: 8, reason: tr('output.bitDepth.proresHqAlways10Bit') },
    };
  }
  if (codec === 'h264') {
    return {
      shown: true,
      value: 8,
      disabled: {
        segment: 10,
        reason: tr('output.bitDepth.h2648Bit'),
      },
    };
  }
  if (codec === 'prores') {
    return {
      shown: true,
      value: 8,
      disabled: {
        segment: 10,
        reason: tr('output.bitDepth.prores8Bit'),
      },
    };
  }
  const value = settings.video_bit_depth === 10 ? 10 : 8;
  const blocks = highDepthBlocks(settings, tr);
  const hasInterpolation = (settings.video_interpolation ?? 'off') !== 'off';
  // A stored 10-bit with one of them on stays pressed: 8-bit is the way back.
  return {
    shown: true,
    value,
    disabled:
      value === 8 && blocks.length > 0
        ? { segment: 10, reason: turnOffReason(blocks, hasInterpolation, tr) }
        : null,
  };
}

/**
 * The output is high-bit-depth, so De-flicker, Colour and added frames are off: a shown 10-bit
 * row at 10, ProRes 422 HQ, or a 16-bit image sequence. A stored 10-bit that the row does not
 * show is no lock, as nothing could unlock it.
 */
export function highDepthLock(settings: UiSettings, context: BitDepthContext): boolean {
  if (settings.task !== 'video' || context.usingTemporalVideo || context.preservingHdr) {
    return false;
  }
  if (settings.video_codec === 'prores_hq' || isSequenceOutput(settings)) return true;
  const state = bitDepthState(settings, context);
  return state.shown && state.value === 10;
}

/** The engine lists SDR to HDR for video (the step `sdr_to_hdr`'s feature). */
export const SDR_TO_HDR_FEATURE = 'video_sdr_to_hdr';
export const HDR_STRENGTH_DEFAULT = 0.5;

export type ColourOutputChoice = 'sdr' | 'pq' | 'hlg';

/** The Colour output list of an SDR video: it stays SDR, or is written as HDR. */
export function colourOutputChoices(
  tr: Translator = translate,
): { value: ColourOutputChoice; label: string }[] {
  return [
    { value: 'sdr', label: 'SDR' },
    { value: 'pq', label: tr('output.colourOutput.hdr10') },
    { value: 'hlg', label: tr('output.colourOutput.hlg') },
  ];
}

export interface SdrToHdrContext {
  features: readonly string[];
  usingTemporalVideo: boolean;
  /** The open video's source is HDR: its row keeps today's two options. */
  sourceHdr: boolean;
  /** A video is open. */
  hasVideo: boolean;
}

/** The Colour output row offers SDR to HDR: a frame-by-frame video with an SDR source. */
export function sdrToHdrOffered(settings: UiSettings, context: SdrToHdrContext): boolean {
  return (
    settings.task === 'video' &&
    context.hasVideo &&
    !context.sourceHdr &&
    !context.usingTemporalVideo &&
    context.features.includes(SDR_TO_HDR_FEATURE)
  );
}

type StepEntry = NonNullable<UiSettings['step_stages']>[number];

function hdrEntry(settings: Pick<UiSettings, 'step_stages'>): StepEntry | undefined {
  return (settings.step_stages ?? []).find((entry) => entry.step === 'sdr_to_hdr');
}

/** What the Colour output of an SDR video is set to, from its `sdr_to_hdr` step. */
export function colourOutputValue(settings: Pick<UiSettings, 'step_stages'>): ColourOutputChoice {
  const entry = hdrEntry(settings);
  if (!entry) return 'sdr';
  return entry.params?.format === 'hlg' ? 'hlg' : 'pq';
}

/** HDR strength in percent, 0 to 100: the step's 0 to 1, or 50. */
export function hdrStrength(settings: Pick<UiSettings, 'step_stages'>): number {
  const value = hdrEntry(settings)?.params?.strength;
  return typeof value === 'number' && value >= 0 && value <= 1
    ? Math.round(value * 100)
    : HDR_STRENGTH_DEFAULT * 100;
}

/** A format SDR to HDR cannot be written into: 8-bit H.264, ProRes 422 and 422 HQ, sequences. */
export function sdrOnlyFormat(
  codec: VideoCodec | undefined,
  container: VideoContainer | undefined,
): boolean {
  return (
    container === 'sequence' ||
    codec === 'h264' ||
    codec === 'prores' ||
    codec === 'prores_hq' ||
    codec === 'png16' ||
    codec === 'tiff16'
  );
}

/**
 * Choosing a Colour output of an SDR video, as one update: SDR removes the step; an HDR choice
 * writes it with the format and the strength (a percent; the step's own when none is given) and
 * moves a format that cannot hold HDR to Automatic in MP4.
 */
export function hdrPatch(
  settings: UiSettings,
  choice: ColourOutputChoice,
  strengthPercent?: number,
): Partial<UiSettings> {
  const others = (settings.step_stages ?? []).filter((entry) => entry.step !== 'sdr_to_hdr');
  if (choice === 'sdr') return { step_stages: others };
  const strength =
    strengthPercent !== undefined ? strengthPercent / 100 : hdrStrength(settings) / 100;
  const entry: StepEntry = { step: 'sdr_to_hdr', params: { format: choice, strength } };
  const at = (settings.step_stages ?? []).findIndex((item) => item.step === 'sdr_to_hdr');
  const step_stages =
    at < 0
      ? [...others, entry]
      : (settings.step_stages ?? []).map((item, index) => (index === at ? entry : item));
  return {
    step_stages,
    ...(sdrOnlyFormat(settings.video_codec, settings.video_container)
      ? { video_codec: 'auto' as const, video_container: 'mp4' as const }
      : {}),
  };
}
