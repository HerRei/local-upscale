import { available, engineSupportsImageModel } from './comingSoon';
import { dereflectDefault, dereflectSizeName, dereflectTech } from './dereflect';
import { editVariantName, recommendAnyEditModel } from './editing';
import {
  choosePhotoBundleForPreset,
  chooseVideoBundleForPreset,
  rankFixesForHardware,
  rankUpscalersForHardware,
} from './hardwarePreset';
import { formatNumber, translate, type Translator } from './i18n';
import { modelVariantLabel } from './modelCopy';
import { displayName, type Fit } from './plan';
import { isExtraVariant } from './photoBundles';
import type {
  AppSnapshot,
  CapabilityInfo,
  CatalogModel,
  CatalogVideoModel,
  DeviceInfo,
  EditModel,
  EngineInfo,
  ModelFile,
  PhotoPlanEntry,
  VideoPlanPreview,
} from './types';

const GIB = 1024 ** 3;
const KANDINSKY_MLX_MIN_BYTES = 8 * GIB;
const MAC_8GB_LIMIT_BYTES = 8 * GIB;

/** Current machine and engine context used to check whether LocalSR's own quant/optimisation applies. */
export interface LocalQuantContext {
  /** Selected photo/video device id (`device?.id || settings.device_id`). */
  deviceId: string;
  /** Selected edit GPU device id (`editGpu?.id`), when an edit GPU is available. */
  editDeviceId?: string;
  /** Engine handshake info (`snapshot.engine`). */
  engine: Pick<EngineInfo, 'features' | 'video_engines'> | null | undefined;
  /** Machine memory and device list (`snapshot.capabilities`). */
  capabilities: Pick<CapabilityInfo, 'system_ram_total' | 'system_ram_available' | 'devices'>;
  /** Live available system RAM when idle (`0` when unknown or busy). */
  liveAvailableRam?: number;
  /** Current precision setting (`settings.precision`). */
  precision?: string;
  /** Build architecture (`snapshot.build?.arch`), when known. */
  buildArch?: 'x64' | 'arm64';
  /** Authoritative worker photo bundle memory plans (`photoPlans`), when available. */
  photoPlans?: Readonly<Record<string, PhotoPlanEntry | undefined>>;
}

function isAppleSiliconDevice(deviceId: string, buildArch?: 'x64' | 'arm64'): boolean {
  return deviceId === 'mps' && buildArch !== 'x64';
}

function hasUsableMlx(
  deviceId: string,
  buildArch: 'x64' | 'arm64' | undefined,
  engine: LocalQuantContext['engine'],
): boolean {
  // On macOS arm64, `video_engines` lists `flashvsr` iff `mlx_installed() and mlx_usable()`
  // (`src/localsr/core/video_engines.py:143-155`).
  return (
    isAppleSiliconDevice(deviceId, buildArch) && Boolean(engine?.video_engines.includes('flashvsr'))
  );
}

/**
 * One plain sentence describing LocalSR's own quant or optimisation when the engine actually takes
 * that path on this computer, or an empty string otherwise.
 */
export function localQuantNote(
  modelId: string,
  fit: SizeLine['fit'],
  ctx: LocalQuantContext | undefined,
  tr: Translator = translate,
): string {
  if (!ctx || fit === 'too_heavy' || fit === 'unavailable') return '';
  const totalRam = ctx.capabilities.system_ram_total ?? 0;
  const availableRam =
    (ctx.liveAvailableRam ?? 0) > 0
      ? ctx.liveAvailableRam!
      : (ctx.capabilities.system_ram_available ?? 0);

  if (modelId === 'kandinsky_imagesr_2_q8') {
    if (!isAppleSiliconDevice(ctx.deviceId, ctx.buildArch)) return '';
    const plan = ctx.photoPlans?.['kandinsky_imagesr_2_q8'];
    if (plan) {
      return plan.admitted && plan.execution_unit === 'mlx'
        ? tr('modelSizes.local.kandinskyQ8Mlx')
        : '';
    }
    if (!hasUsableMlx(ctx.deviceId, ctx.buildArch, ctx.engine)) return '';
    if (!ctx.engine?.features.includes('image_kandinsky_sr')) return '';
    // `_dtypes("mps", precision, True)` selects bf16 unless precision is explicitly fp16.
    if (ctx.precision === 'fp16') return '';
    if (totalRam > 0 && Math.round(totalRam / GIB) < 16) return '';
    if (availableRam > 0 && availableRam < KANDINSKY_MLX_MIN_BYTES) return '';
    return tr('modelSizes.local.kandinskyQ8Mlx');
  }

  if (modelId === 'seedvr2_3b_q4') {
    if (!hasUsableMlx(ctx.deviceId, ctx.buildArch, ctx.engine)) return '';
    if (!ctx.engine?.video_engines.includes('seedvr2')) return '';
    if (totalRam > 0 && Math.round(totalRam / GIB) < 16) return '';
    return tr('modelSizes.local.seedvr2Q4Mlx');
  }

  if (modelId === 'flux2_klein_4b_q4_0') {
    // `_unified_8gb_need` in `src/localsr/core/edit_memory.py` only applies to <= 8 GiB Macs.
    if (!isAppleSiliconDevice(ctx.editDeviceId ?? '', ctx.buildArch)) return '';
    if (totalRam <= 0 || totalRam > MAC_8GB_LIMIT_BYTES) return '';
    return tr('modelSizes.local.flux2Klein8GbMac');
  }

  if (modelId === 'kandinsky_5_i2i_lite_int8') {
    const editDev = ctx.editDeviceId ?? '';
    if (isAppleSiliconDevice(editDev, ctx.buildArch)) {
      if (totalRam > 0 && Math.round(totalRam / GIB) < 24) return '';
      return tr('modelSizes.local.kandinskyI2iInt8Mac');
    }
    if (/^cuda(?::\d+)?$/.test(editDev)) {
      return tr('modelSizes.local.kandinskyI2iInt8Gpu');
    }
    return '';
  }

  if (modelId === 'qwen_edit_2511_small') {
    if (!ctx.editDeviceId) return '';
    return tr('modelSizes.local.qwenSmallOwnQuant');
  }

  return '';
}

/** One member of a family: a size of one design, as `Sizes of this model` lists it. */
export interface SizeLine {
  model_id: string;
  /** The size in plain words: `Small`, `Compact`. */
  variant: string;
  /** Optional canonical English variant for locale-independent blurb matching. */
  rawVariant?: string;
  /** The technical name: `HAT-S ×4`, `Q4_K_M`. */
  tag: string;
  /** The download in bytes, for the order and for the line. */
  download: number;
  /** Whether this size is already installed locally. */
  installed?: boolean;
  /** Missing bytes to download (counting shared family files once, excluding local files). */
  missingBytes?: number;
  /** Visible inline reason when this size cannot run here (replaces the time slot). */
  blockedReason?: string;
  /** Minimum graphics memory in GB from the catalog; 0 when none applies. */
  min_vram_gb: number;
  /** Minimum Mac unified memory in GB from the catalog; 0 when none applies. */
  min_unified_memory_gb: number;
  /** Resident graphics memory peak in bytes, when the model streams weights on smaller cards. */
  peak_vram_bytes?: number;
  /** `graphics card 4 GB+ · Mac 16 GB+` for a model that is a bundle; empty for a classic model. */
  need: string;
  /** How it fits the selected device; `over_gpu` when allowed above the card; `unavailable` for a video model the engine cannot use. */
  fit: Fit | 'over_gpu' | 'unavailable';
  /** Which kind of model, so the caller can look up its time. */
  kind: 'image' | 'video' | 'edit' | 'reflection' | 'photo_bundle';
  /** One plain sentence describing LocalSR's own quant/optimisation on this computer, when active. */
  localNote?: string;
}

/** Count unique destination files once, excluding files already verified on disk (SPEC §5/§12). */
export function computeMissingBundleBytes(
  files: readonly Pick<ModelFile, 'filename' | 'size_bytes'>[],
  installedFiles?: ReadonlySet<string>,
): number {
  const seen = new Set<string>();
  let total = 0;
  for (const file of files) {
    if (!file.filename || seen.has(file.filename)) continue;
    seen.add(file.filename);
    if (installedFiles?.has(file.filename)) continue;
    total += file.size_bytes;
  }
  return total;
}

function installedFamilyFilenames(
  siblings: readonly { installed?: boolean; files?: readonly Pick<ModelFile, 'filename'>[] }[],
  extra?: ReadonlySet<string>,
): Set<string> {
  const present = new Set<string>(extra ?? []);
  for (const sibling of siblings) {
    if (!sibling.installed || !sibling.files) continue;
    for (const file of sibling.files) {
      if (file.filename) present.add(file.filename);
    }
  }
  return present;
}

function unavailableReasonText(entry: unknown): string | undefined {
  if (!entry || typeof entry !== 'object') return undefined;
  const tag = (entry as { tag?: unknown }).tag;
  if (typeof tag === 'string' && tag.trim()) return tag;
  const reason = (entry as { reason?: unknown }).reason;
  return typeof reason === 'string' && reason.trim() ? reason : undefined;
}

/** What the family of a bundle model needs from the window: the device, not the catalog. */
export interface FamilyContext {
  /** Whether the editing device is the Mac's GPU: its memory is unified. */
  onMac: boolean;
  /** How a classic model fits the selected device. */
  imageFit: (model: CatalogModel) => Fit;
  editFit: (model: EditModel) => Fit | 'over_gpu';
  reflectionFit: (model: EditModel) => Fit;
  /** The sizes Reflections comes in (`dereflectModels`). */
  reflections: EditModel[];
  /** The reasons the engine cannot run a video model, by model id. */
  videoUnavailable: Record<string, unknown>;
  /** The reasons the engine cannot run a photo bundle (Kandinsky), by model id. */
  photoUnavailable?: Record<
    string,
    { hidden?: boolean; reason?: string; tag?: string } | undefined
  >;
  /** Optional verified local filenames (used to compute exact missing bytes for shared files). */
  installedFiles?: ReadonlySet<string>;
  /** Current machine/engine context for LocalSR's own quant/optimisation notes. */
  localQuant?: LocalQuantContext;
}

/**
 * Hardware requirement line for a quantisation box, built from catalog minimums so it reads
 * distinctly as memory rather than download size (`graphics card 4 GB+ · Mac 16 GB+`).
 */
export function formatSizeNeed(
  model: {
    min_vram_gb: number;
    min_unified_memory_gb: number;
  },
  tr: Translator = translate,
): string {
  const fmtInt = (n: number) => formatNumber(n, { useGrouping: false });
  const parts: string[] = [];
  if (model.min_vram_gb > 0) {
    parts.push(tr('modelSizes.need.gpu', { gb: fmtInt(model.min_vram_gb) }));
  }
  if (model.min_unified_memory_gb > 0) {
    parts.push(tr('modelSizes.need.mac', { gb: fmtInt(model.min_unified_memory_gb) }));
  }
  return parts.join(' · ');
}

/**
 * Compact memory requirement for a details fact cell (`12 GB+ GPU · 16 GB+ Mac`), built from
 * catalog minimums.
 */
export function formatFactMemory(
  model: {
    min_vram_gb: number;
    min_unified_memory_gb: number;
  },
  tr: Translator = translate,
): string {
  const fmtInt = (n: number) => formatNumber(n, { useGrouping: false });
  const parts: string[] = [];
  if (model.min_vram_gb > 0) {
    parts.push(tr('modelSizes.factMemory.gpu', { gb: fmtInt(model.min_vram_gb) }));
  }
  if (model.min_unified_memory_gb > 0) {
    parts.push(tr('modelSizes.factMemory.mac', { gb: fmtInt(model.min_unified_memory_gb) }));
  }
  return parts.join(' · ');
}

/** Short plain-word summary shown under the active quantisation box (without repeating memory numbers). */
export function quantBlurb(
  line: Pick<SizeLine, 'kind' | 'tag' | 'variant' | 'rawVariant'> &
    Partial<Pick<SizeLine, 'min_vram_gb' | 'min_unified_memory_gb' | 'peak_vram_bytes'>>,
  tr: Translator = translate,
): string {
  const rawTag = line.tag.toLowerCase();
  const combined = `${rawTag} ${line.rawVariant ?? line.variant}`.toLowerCase();
  if (line.kind === 'photo_bundle') {
    if (/\bint8\b/.test(rawTag)) {
      return tr('modelSizes.blurb.photoInt8');
    }
    if (/\bq8\b|q8_/.test(rawTag)) {
      return tr('modelSizes.blurb.photoQ8');
    }
    if (/bf16|fp16/.test(rawTag)) {
      return tr('modelSizes.blurb.photo16');
    }
  }
  if (line.kind === 'edit' || line.kind === 'reflection') {
    if (/q2_k\s*mix/.test(rawTag)) {
      return tr('modelSizes.blurb.editQ2Mix');
    }
    if (/\bq2\b|q2_/.test(rawTag)) {
      return tr('modelSizes.blurb.editQ2');
    }
    if (/\bq3\b|q3_/.test(rawTag)) {
      return tr('modelSizes.blurb.editQ3');
    }
    if (/\bq4\b|q4_/.test(rawTag)) {
      return tr('modelSizes.blurb.editQ4');
    }
    if (/\bq5\b|q5_/.test(rawTag)) {
      return tr('modelSizes.blurb.editQ5');
    }
    if (/\bq6\b|q6_/.test(rawTag)) {
      return tr('modelSizes.blurb.editQ6');
    }
    if (/\bq8\b|q8_|bf16|fp8/.test(rawTag)) {
      return tr('modelSizes.blurb.editQ8');
    }
    if (/compact|small/.test(combined)) {
      return tr('modelSizes.blurb.editCompact');
    }
    if (/balanced/.test(combined)) {
      return tr('modelSizes.blurb.editBalanced');
    }
    if (/high detail|full detail/.test(combined)) {
      return tr('modelSizes.blurb.editHigh');
    }
  }
  if (line.kind === 'video') {
    if (/sharp/.test(combined)) {
      return tr('modelSizes.blurb.videoSharp');
    }
    if (/7b.*\bq4\b/.test(combined)) {
      return tr('modelSizes.blurb.video7bQ4');
    }
    if (/q4/.test(combined)) {
      return tr('modelSizes.blurb.videoQ4');
    }
    if (/fp8/.test(combined)) {
      return tr('modelSizes.blurb.videoFp8');
    }
    if (/bf16|fp16|full/.test(combined)) {
      return tr('modelSizes.blurb.videoFull');
    }
  }
  return '';
}

/**
 * The members of the family the model belongs to, smallest download first; empty when it
 * has no family or the family has one member in the catalog.
 */
export function familyOf(
  modelId: string,
  snapshot: AppSnapshot,
  context: FamilyContext,
  tr: Translator = translate,
): SizeLine[] {
  const availableModels = available(snapshot.catalog.models).filter((model) =>
    engineSupportsImageModel(model, snapshot.engine),
  );
  const image = availableModels.find((model) => model.model_id === modelId);
  const video = [
    ...available(snapshot.catalog.video_models),
    ...available(snapshot.catalog.interpolation_models ?? []),
  ];
  const photoBundles = available(snapshot.catalog.photo_models ?? []);
  const availableEditModels = available(snapshot.edit.models);
  const bundle = availableEditModels.find((model) => model.model_id === modelId);
  const { reflections } = context;
  let lines: SizeLine[] = [];
  if (image?.family) {
    lines = availableModels
      .filter((model) => model.family === image.family)
      .map((model) => ({
        model_id: model.model_id,
        variant: modelVariantLabel(model.variant ?? '', tr),
        rawVariant: model.variant ?? '',
        tag: displayName(model),
        download: model.size_bytes,
        installed: model.installed,
        missingBytes: model.installed ? 0 : model.size_bytes,
        min_vram_gb: 0,
        min_unified_memory_gb: 0,
        need: '',
        fit: context.imageFit(model),
        kind: 'image',
      }));
  }
  const pickedVideo = video.find((model) => model.model_id === modelId);
  if (pickedVideo?.family) {
    const siblings = video.filter((model) => model.family === pickedVideo.family);
    const presentFiles = installedFamilyFilenames(siblings, context.installedFiles);
    lines = siblings.map((model) => {
      const missingBytes = model.installed
        ? 0
        : model.files?.length
          ? computeMissingBundleBytes(model.files, presentFiles)
          : model.total_size_bytes;
      const unavail = context.videoUnavailable[model.model_id];
      const fit: SizeLine['fit'] = unavail ? 'unavailable' : 'runs';
      return {
        model_id: model.model_id,
        variant: modelVariantLabel(model.variant ?? '', tr),
        rawVariant: model.variant ?? '',
        tag: model.name.replace(/\s+—\s+Labs$/, ''),
        download: model.total_size_bytes,
        installed: model.installed,
        missingBytes,
        blockedReason: unavailableReasonText(unavail),
        min_vram_gb: model.min_vram_gb,
        min_unified_memory_gb: model.min_unified_memory_gb,
        need: formatSizeNeed(model, tr),
        fit,
        kind: 'video',
        localNote: localQuantNote(model.model_id, fit, context.localQuant, tr) || undefined,
      };
    });
  }
  const pickedPhoto = photoBundles.find((model) => model.model_id === modelId);
  if (pickedPhoto?.family) {
    const siblings = photoBundles.filter(
      (model) =>
        model.family === pickedPhoto.family && !context.photoUnavailable?.[model.model_id]?.hidden,
    );
    const presentFiles = installedFamilyFilenames(siblings, context.installedFiles);
    lines = siblings.map((model) => {
      const shortTag =
        /\b(\d+M|Q\d+\S*|INT8|BF16|FP16|FP8)\b/i.exec(model.name)?.[1] ??
        model.name.replace(/\s+—\s+Labs$/, '');
      const missingBytes = model.installed
        ? 0
        : model.files?.length
          ? computeMissingBundleBytes(model.files, presentFiles)
          : model.total_size_bytes;
      const unavail = context.photoUnavailable?.[model.model_id];
      const rawVariant = model.variant || (/q8|int8/i.test(shortTag) ? 'Compact' : 'Full detail');
      const fit: SizeLine['fit'] = unavail ? 'too_heavy' : 'runs';
      return {
        model_id: model.model_id,
        variant: modelVariantLabel(rawVariant, tr),
        rawVariant,
        tag: shortTag,
        download: model.total_size_bytes,
        installed: model.installed,
        missingBytes,
        blockedReason: unavailableReasonText(unavail),
        min_vram_gb: model.min_vram_gb,
        min_unified_memory_gb: model.min_unified_memory_gb,
        peak_vram_bytes: model.peak_vram_bytes,
        need: formatSizeNeed(model, tr),
        fit,
        kind: 'photo_bundle' as const,
        localNote: localQuantNote(model.model_id, fit, context.localQuant, tr) || undefined,
      };
    });
  }
  if (bundle && !bundle.kind) {
    const siblings = availableEditModels.filter(
      (model) => model.family === bundle.family && !model.kind,
    );
    const presentFiles = installedFamilyFilenames(siblings, context.installedFiles);
    lines = siblings.map((model) => {
      const fit = context.editFit(model);
      return {
        model_id: model.model_id,
        variant: editVariantName(model, tr),
        rawVariant: model.variant_name ?? '',
        tag: model.quantization,
        download: model.total_size_bytes,
        installed: model.installed,
        missingBytes: model.installed
          ? 0
          : model.files?.length
            ? computeMissingBundleBytes(model.files, presentFiles)
            : model.total_size_bytes,
        min_vram_gb: model.min_vram_gb,
        min_unified_memory_gb: model.min_unified_memory_gb,
        need: formatSizeNeed(model, tr),
        fit,
        kind: 'edit',
        localNote: localQuantNote(model.model_id, fit, context.localQuant, tr) || undefined,
      };
    });
  }
  if (reflections.some((model) => model.model_id === modelId)) {
    const presentFiles = installedFamilyFilenames(reflections, context.installedFiles);
    lines = reflections.map((model) => ({
      model_id: model.model_id,
      variant: dereflectSizeName(model, reflections, tr),
      rawVariant: model.quantization,
      tag: dereflectTech(model),
      download: model.total_size_bytes,
      installed: model.installed,
      missingBytes: model.installed
        ? 0
        : model.files?.length
          ? computeMissingBundleBytes(model.files, presentFiles)
          : model.total_size_bytes,
      min_vram_gb: model.min_vram_gb,
      min_unified_memory_gb: model.min_unified_memory_gb,
      need: formatSizeNeed(model, tr),
      fit: context.reflectionFit(model),
      kind: 'reflection',
    }));
  }
  // An AMD-only extra (INT8) sorts after the default sizes whatever its download.
  const extras = new Set(photoBundles.filter(isExtraVariant).map((model) => model.model_id));
  return lines.length >= 2
    ? lines.sort(
        (left, right) =>
          Number(extras.has(left.model_id)) - Number(extras.has(right.model_id)) ||
          left.download - right.download,
      )
    : [];
}

export interface FamilyRecommendationOptions {
  quality: 'quick' | 'best';
  device?: DeviceInfo;
  editDevice?: DeviceInfo;
  quickEditFor?: (model: EditModel) => boolean;
  videoPreviews?: Readonly<Record<string, VideoPlanPreview>>;
}

function isRunnableLine(line: Pick<SizeLine, 'fit'>): boolean {
  return line.fit !== 'too_heavy' && line.fit !== 'unavailable';
}

function tieBreakLines(lines: readonly SizeLine[]): SizeLine | undefined {
  return [...lines].sort(
    (left, right) =>
      (left.installed === right.installed ? 0 : left.installed ? -1 : 1) ||
      (left.missingBytes ?? left.download) - (right.missingBytes ?? right.download) ||
      left.model_id.localeCompare(right.model_id),
  )[0];
}

/**
 * Pick the single recommended size in a multi-size family for this machine and preset (SPEC §5).
 * Returns `undefined` when every size in the family is blocked.
 */
export function recommendedSizeForFamily(
  lines: readonly SizeLine[],
  snapshot: AppSnapshot,
  options: FamilyRecommendationOptions,
): string | undefined {
  const runnable = lines.filter(isRunnableLine);
  if (runnable.length === 0) return undefined;
  const runnableIds = new Set(runnable.map((line) => line.model_id));
  const kind = runnable[0].kind;

  if (kind === 'photo_bundle') {
    const candidates = available(snapshot.catalog.photo_models ?? []).filter((model) =>
      runnableIds.has(model.model_id),
    );
    if (candidates.length > 0 && candidates.every((model) => model.engine_kind === 'steppe')) {
      const findSteppe = (suffix: string) =>
        candidates.find((model) => model.model_id.endsWith(suffix))?.model_id;
      if (options.quality === 'quick') {
        return findSteppe('_20m') ?? findSteppe('_100m') ?? findSteppe('_500m');
      }
      const isMac = options.device?.type.toLowerCase() === 'mps';
      const ramGb = Math.round((snapshot.capabilities.system_ram_total ?? 0) / GIB);
      const vramGb = Math.round((options.device?.total_memory ?? 0) / GIB);
      const canPrefer500m = isMac ? ramGb >= 16 : !options.device?.is_integrated && vramGb >= 8;
      if (canPrefer500m) {
        const large = findSteppe('_500m');
        if (large) return large;
      }
      return findSteppe('_100m') ?? findSteppe('_20m') ?? findSteppe('_500m');
    }
    const picked = choosePhotoBundleForPreset(
      candidates,
      options.quality,
      options.device,
      snapshot.capabilities.system_ram_total,
    );
    if (picked) return picked.model_id;
  } else if (kind === 'video') {
    const candidates = available(snapshot.catalog.video_models ?? []).filter((model) =>
      runnableIds.has(model.model_id),
    );
    // SPEC §5: Within 7B use standard Q4, leave Sharp explicit.
    if (candidates.length > 0 && candidates.every((model) => /7b/i.test(model.model_id))) {
      const standard = candidates.find((model) => !/sharp/i.test(model.model_id));
      return (standard ?? candidates[0]).model_id;
    }
    const picked = chooseVideoBundleForPreset(
      candidates as CatalogVideoModel[],
      options.quality,
      options.device,
      snapshot.capabilities.system_ram_total,
      options.videoPreviews,
    );
    if (picked) return picked.model_id;
  } else if (kind === 'edit') {
    // Prefer sizes that run comfortably (`fit === 'runs'`) over `heavy` / `over_gpu` sizes so a
    // family never recommends a "Heavy here" file while a cleanly-fitting size exists.
    const runsIds = new Set(
      runnable.filter((line) => line.fit === 'runs').map((line) => line.model_id),
    );
    const preferredIds = runsIds.size > 0 ? runsIds : runnableIds;
    const candidates = available(snapshot.edit.models).filter(
      (model) => !model.kind && preferredIds.has(model.model_id),
    );
    const preferred = recommendAnyEditModel(
      candidates,
      snapshot.capabilities,
      options.editDevice ?? options.device,
      options.quickEditFor,
    );
    if (preferred && preferredIds.has(preferred.model_id)) return preferred.model_id;
    // Gated / Labs families (e.g. FLUX.3) are excluded from first-run recommendAnyEditModel:
    // reuse the exact same preference within the family while leaving alternatives explicit (SPEC §5).
    const withinFamily = recommendAnyEditModel(
      candidates.map((model) => ({
        ...model,
        terms_acceptance_required: false,
        support_tier: undefined,
      })),
      snapshot.capabilities,
      options.editDevice ?? options.device,
      options.quickEditFor,
    );
    if (withinFamily && preferredIds.has(withinFamily.model_id)) return withinFamily.model_id;
    const nonAlt = runnable.filter((line) => {
      if (!preferredIds.has(line.model_id)) return false;
      const model = candidates.find((entry) => entry.model_id === line.model_id);
      return !model?.alternative_to;
    });
    // Opening a family for inspection still starts with its smallest offered standard size
    // when hardware cannot supply a default for an automatic Edit.
    return (
      nonAlt[0]?.model_id ??
      runnable.filter((line) => preferredIds.has(line.model_id)).at(-1)?.model_id
    );
  } else if (kind === 'reflection') {
    const candidates = available(snapshot.edit.step_models ?? []).filter((model) =>
      runnableIds.has(model.model_id),
    );
    const picked = dereflectDefault(
      candidates,
      snapshot.capabilities,
      options.editDevice ?? options.device,
    );
    if (picked && runnableIds.has(picked.model_id)) return picked.model_id;
  } else if (kind === 'image') {
    const candidates = available(snapshot.catalog.models).filter((model) =>
      runnableIds.has(model.model_id),
    );
    if (candidates.length > 0) {
      const npuArchs = snapshot.capabilities.npu_architectures ?? undefined;
      const ranked =
        candidates[0].native_scale === 1
          ? rankFixesForHardware(candidates, options.quality, options.device, npuArchs)
          : rankUpscalersForHardware(candidates, options.quality, options.device, npuArchs);
      if (ranked[0]) return ranked[0].model_id;
    }
  }

  return tieBreakLines(runnable)?.model_id;
}
