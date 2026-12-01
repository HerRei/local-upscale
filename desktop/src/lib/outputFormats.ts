/**
 * Output formats the engine offers. PNG, JPEG, TIFF and WebP, and the MP4 and MKV
 * containers, work everywhere. HEIC images and MOV videos (HEVC or Apple ProRes) are
 * written by macOS's own encoders, so they appear only when the engine announces them. So
 * does DNG, a Linear DNG for camera RAW photos (the engine announces it when it can write one).
 */
import type { CapabilityInfo, UiSettings, VideoCodec } from './types';

type ImageFormat = UiSettings['output_format'];
type VideoContainer = UiSettings['video_container'];

const IMAGE_LABELS: Record<ImageFormat, string> = {
  png: 'PNG',
  jpg: 'JPEG',
  tif: 'TIFF',
  webp: 'WebP',
  heic: 'HEIC',
  dng: 'DNG',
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

export interface ImageFormatChoice {
  value: ImageFormat;
  label: string;
  disabled?: true;
  title?: string;
}

/**
 * The Format list. DNG is for camera RAW photos: with none in the queue it reads `DNG · RAW
 * photos only` and is disabled, unless it is the saved choice. A saved DNG that this engine
 * cannot write stays listed, with the reason as its title.
 */
export function imageFormatChoices(
  capabilities?: CapabilityInfo | null,
  current?: ImageFormat,
  rawQueued = false,
): ImageFormatChoice[] {
  const announced = (capabilities?.media?.image_output ?? []).filter(
    (name): name is ImageFormat => name === 'heic' || name === 'dng',
  );
  return withCurrent([...EVERYWHERE_IMAGE, ...announced], current).map((value) => {
    if (value !== 'dng') return { value, label: IMAGE_LABELS[value] };
    const stored = current === 'dng';
    const writable = announced.includes('dng');
    return {
      value,
      label: rawQueued ? IMAGE_LABELS.dng : `${IMAGE_LABELS.dng} · RAW photos only`,
      ...(!rawQueued && !stored ? { disabled: true as const } : {}),
      ...(!writable
        ? { title: 'This engine cannot save DNG files. Update LocalSR or choose another format.' }
        : {}),
    };
  });
}

/** The lossy formats show a quality slider; the others have none. */
export function imageQualityName(format: ImageFormat): string | null {
  return format === 'jpg' || format === 'webp' || format === 'heic' ? IMAGE_LABELS[format] : null;
}

/** Whether the system encoders write MOV (HEVC and ProRes), as the engine announced. */
function movAvailable(capabilities?: CapabilityInfo | null): boolean {
  const system = capabilities?.media?.system_codecs;
  return Boolean(system?.containers?.includes('mov') && system.encode?.includes('prores'));
}

export function containerChoices(
  capabilities?: CapabilityInfo | null,
  current?: VideoContainer,
): { value: VideoContainer; label: string }[] {
  const values: VideoContainer[] = movAvailable(capabilities)
    ? [...EVERYWHERE_CONTAINERS, 'mov']
    : EVERYWHERE_CONTAINERS;
  return withCurrent(values, current).map((value) => ({ value, label: CONTAINER_LABELS[value] }));
}

/** The codecs a container holds. MOV: HEVC or ProRes; MP4 and MKV keep the usual choices. */
export function codecsForContainer(container: VideoContainer): VideoCodec[] {
  return container === 'mov' ? MOV_CODECS : ['auto', 'av1', 'vp9', 'ffv1', 'h264', 'hevc'];
}

/**
 * Choosing a container moves the codec to one it holds. Both settings change in one
 * update: the host rejects a pair such as MOV with AV1.
 */
export function containerPatch(container: VideoContainer, codec: VideoCodec): Partial<UiSettings> {
  if (container === 'mov') {
    return MOV_CODECS.includes(codec)
      ? { video_container: container }
      : { video_container: container, video_codec: 'hevc' };
  }
  return codec === 'prores'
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
      : codec === 'prores'
        ? { video_codec: codec, video_container: 'mov' }
        : { video_codec: codec };
  return eight ? { ...patch, video_bit_depth: 8 } : patch;
}

/** The engine lists 10-bit SDR export (`server.py`; the host names it for the window, H3). */
export const HIGH_DEPTH_FEATURE = 'video_high_depth_sdr';

/** The things that work on 8-bit pictures and so cannot be on with 10-bit output. */
export function highDepthBlocks(
  settings: Pick<UiSettings, 'deflicker' | 'video_interpolation' | 'fix_stages'>,
): string[] {
  return [
    ...(settings.deflicker ? ['De-flicker'] : []),
    ...((settings.video_interpolation ?? 'off') !== 'off' ? ['added frames'] : []),
    ...(settings.fix_stages.some((stage) => stage.fix === 'colour') ? ['Colour'] : []),
  ];
}

export interface BitDepthContext {
  /** `engine.features`. */
  features: readonly string[];
  usingTemporalVideo: boolean;
  preservingHdr: boolean;
}

export interface BitDepthState {
  /** The row is on offer. */
  shown: boolean;
  /** The segment that reads pressed. */
  value: 8 | 10;
  /** The segment that cannot be pressed, and why. */
  disabled: { segment: 8 | 10; reason: string } | null;
}

function turnOffReason(blocks: readonly string[]): string {
  const list =
    blocks.length > 1 ? `${blocks.slice(0, -1).join(', ')} and ${blocks.at(-1)}` : blocks[0];
  const plural = blocks.length > 1 || blocks[0] === 'added frames';
  return `Turn off ${list} first: ${plural ? 'they work' : 'it works'} on 8-bit pictures.`;
}

/**
 * The Bit depth row of the Output sheet: whether it is offered, which segment is pressed and
 * which cannot be, with the reason (docs/design/gui-wave2.md, Bit depth states).
 */
export function bitDepthState(settings: UiSettings, context: BitDepthContext): BitDepthState {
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
  if ((settings.step_stages ?? []).some((stage) => stage.step === 'sdr_to_hdr')) {
    return {
      shown: true,
      value: 10,
      disabled: { segment: 8, reason: 'HDR video is always 10-bit.' },
    };
  }
  if (codec === 'prores_hq') {
    return {
      shown: true,
      value: 10,
      disabled: { segment: 8, reason: 'ProRes 422 HQ is always 10-bit.' },
    };
  }
  if (codec === 'h264') {
    return {
      shown: true,
      value: 8,
      disabled: {
        segment: 10,
        reason: 'H.264 is written in 8-bit here. Choose HEVC, AV1, VP9 or FFV1.',
      },
    };
  }
  if (codec === 'prores') {
    return {
      shown: true,
      value: 8,
      disabled: {
        segment: 10,
        reason: 'Apple ProRes 422 is written in 8-bit here. Choose ProRes 422 HQ.',
      },
    };
  }
  const value = settings.video_bit_depth === 10 ? 10 : 8;
  const blocks = highDepthBlocks(settings);
  // A stored 10-bit with one of them on stays pressed: 8-bit is the way back.
  return {
    shown: true,
    value,
    disabled:
      value === 8 && blocks.length > 0 ? { segment: 10, reason: turnOffReason(blocks) } : null,
  };
}

/**
 * The output is high-bit-depth, so De-flicker, Colour and added frames are off: a shown 10-bit
 * row at 10, or ProRes 422 HQ. A stored 10-bit that the row does not show is no lock, as
 * nothing could unlock it.
 */
export function highDepthLock(settings: UiSettings, context: BitDepthContext): boolean {
  if (settings.task !== 'video' || context.usingTemporalVideo || context.preservingHdr) {
    return false;
  }
  if (settings.video_codec === 'prores_hq') return true;
  const state = bitDepthState(settings, context);
  return state.shown && state.value === 10;
}
