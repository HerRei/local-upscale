import { available } from './comingSoon';
import { dereflectDefault, dereflectSizeName, dereflectTech } from './dereflect';
import { editVariantName, recommendAnyEditModel } from './editing';
import {
  choosePhotoBundleForPreset,
  chooseVideoBundleForPreset,
  rankFixesForHardware,
  rankUpscalersForHardware,
} from './hardwarePreset';
import { displayName, type Fit } from './plan';
import type {
  AppSnapshot,
  CatalogModel,
  CatalogVideoModel,
  DeviceInfo,
  EditModel,
  ModelFile,
  VideoPlanPreview,
} from './types';

/** One member of a family: a size of one design, as `Sizes of this model` lists it. */
export interface SizeLine {
  model_id: string;
  /** The size in plain words: `Small`, `Compact`. */
  variant: string;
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
}

const GIB = 1024 ** 3;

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
  photoUnavailable?: Record<string, unknown>;
  /** Optional verified local filenames (used to compute exact missing bytes for shared files). */
  installedFiles?: ReadonlySet<string>;
}

/**
 * Hardware requirement line for a quantisation box, built from catalog minimums so it reads
 * distinctly as memory rather than download size (`graphics card 4 GB+ · Mac 16 GB+`).
 */
export function formatSizeNeed(model: {
  min_vram_gb: number;
  min_unified_memory_gb: number;
}): string {
  const parts: string[] = [];
  if (model.min_vram_gb > 0) parts.push(`graphics card ${model.min_vram_gb} GB+`);
  if (model.min_unified_memory_gb > 0) parts.push(`Mac ${model.min_unified_memory_gb} GB+`);
  return parts.join(' · ');
}

/**
 * Compact memory requirement for a details fact cell (`12 GB+ GPU · 16 GB+ Mac`), built from
 * catalog minimums.
 */
export function formatFactMemory(model: {
  min_vram_gb: number;
  min_unified_memory_gb: number;
}): string {
  const parts: string[] = [];
  if (model.min_vram_gb > 0) parts.push(`${model.min_vram_gb} GB+ GPU`);
  if (model.min_unified_memory_gb > 0) parts.push(`${model.min_unified_memory_gb} GB+ Mac`);
  return parts.join(' · ');
}

function hardwareFitsPhrase(line: Pick<SizeLine, 'min_vram_gb' | 'min_unified_memory_gb'>): string {
  const parts: string[] = [];
  if (line.min_vram_gb > 0) parts.push(`${line.min_vram_gb} GB+ graphics cards`);
  if (line.min_unified_memory_gb > 0) parts.push(`${line.min_unified_memory_gb} GB+ Macs`);
  return parts.join(' and ');
}

function streamingClause(line: Pick<SizeLine, 'min_vram_gb' | 'peak_vram_bytes'>): string {
  if (!line.min_vram_gb || !line.peak_vram_bytes) return '';
  const residentGb = Math.round(line.peak_vram_bytes / GIB);
  return residentGb > line.min_vram_gb ? ` (streams weights under ${residentGb} GB, slower)` : '';
}

/** Short quality and hardware summary shown under the active quantisation box. */
export function quantBlurb(
  line: Pick<
    SizeLine,
    'kind' | 'tag' | 'variant' | 'min_vram_gb' | 'min_unified_memory_gb' | 'peak_vram_bytes'
  >,
): string {
  const rawTag = line.tag.toLowerCase();
  const combined = `${rawTag} ${line.variant}`.toLowerCase();
  const hardware = hardwareFitsPhrase(line);
  const streaming = streamingClause(line);
  if (line.kind === 'photo_bundle') {
    if (/\bq8\b|q8_/.test(rawTag)) {
      return hardware
        ? `8-bit quantized weights; fits ${hardware} with near-identical detail${streaming}.`
        : '8-bit quantized weights with near-identical detail.';
    }
    if (/bf16|fp16/.test(rawTag)) {
      const precision = /fp16/.test(rawTag) ? 'FP16' : 'BF16';
      return hardware
        ? `Full 16-bit ${precision} weights; original precision for ${hardware}${streaming}.`
        : `Full 16-bit ${precision} weights; original precision.`;
    }
  }
  if (line.kind === 'edit' || line.kind === 'reflection') {
    if (/q2_k\s*mix/.test(rawTag)) {
      return 'Mixed 2-bit; smallest download & lowest memory, softens fine detail.';
    }
    if (/\bq2\b|q2_/.test(rawTag)) {
      return hardware
        ? `2-bit compact; fits ${hardware} with slightly softer fine detail.`
        : '2-bit compact; slightly softer fine detail.';
    }
    if (/\bq3\b|q3_/.test(rawTag)) {
      return '3-bit compact; sharper than Q2 with moderate memory use.';
    }
    if (/\bq4\b|q4_/.test(rawTag)) {
      return '4-bit balanced; best everyday trade-off of size, speed, and edit detail.';
    }
    if (/\bq5\b|q5_/.test(rawTag)) {
      return '5-bit sharper; closer to full fidelity with a larger download.';
    }
    if (/\bq6\b|q6_/.test(rawTag)) {
      return '6-bit high detail; near-lossless edit fidelity on higher-memory machines.';
    }
    if (/\bq8\b|q8_|bf16|fp8/.test(rawTag)) {
      return '8-bit full detail; closest to original weights, largest download.';
    }
    if (/compact|small/.test(combined)) {
      return 'Smaller download & lower memory; slight loss in fine detail.';
    }
    if (/balanced/.test(combined)) {
      return 'Good balance of download size, speed, and edit detail.';
    }
    if (/high detail|full detail/.test(combined)) {
      return 'Highest fidelity, closest to original weights; largest download.';
    }
  }
  if (line.kind === 'video') {
    if (/sharp/.test(combined)) {
      return 'Crisper 4-bit Sharp tuning for stronger fine edge detail.';
    }
    if (/7b.*\bq4\b/.test(combined)) {
      return 'Standard 4-bit 7B weights; smoother grain and natural texture.';
    }
    if (/q4/.test(combined)) {
      return 'Compact 4-bit weights; smallest download and lowest memory.';
    }
    if (/fp8/.test(combined)) {
      return '8-bit FP8 weights; mid-size download for higher-memory GPUs.';
    }
    if (/bf16|fp16|full/.test(combined)) {
      return 'Full 16-bit weights; largest download.';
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
): SizeLine[] {
  const availableModels = available(snapshot.catalog.models);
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
        variant: model.variant ?? '',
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
      return {
        model_id: model.model_id,
        variant: model.variant ?? '',
        tag: model.name.replace(/\s+—\s+Labs$/, ''),
        download: model.total_size_bytes,
        installed: model.installed,
        missingBytes,
        blockedReason: unavailableReasonText(unavail),
        min_vram_gb: model.min_vram_gb,
        min_unified_memory_gb: model.min_unified_memory_gb,
        need: formatSizeNeed(model),
        fit: unavail ? 'unavailable' : 'runs',
        kind: 'video',
      };
    });
  }
  const pickedPhoto = photoBundles.find((model) => model.model_id === modelId);
  if (pickedPhoto?.family) {
    const siblings = photoBundles.filter((model) => model.family === pickedPhoto.family);
    const presentFiles = installedFamilyFilenames(siblings, context.installedFiles);
    lines = siblings.map((model) => {
      const shortTag =
        /\b(Q\d+\S*|BF16|FP16|FP8)\b/i.exec(model.name)?.[1] ??
        model.name.replace(/\s+—\s+Labs$/, '');
      const missingBytes = model.installed
        ? 0
        : model.files?.length
          ? computeMissingBundleBytes(model.files, presentFiles)
          : model.total_size_bytes;
      const unavail = context.photoUnavailable?.[model.model_id];
      return {
        model_id: model.model_id,
        variant: model.variant || (/q8/i.test(shortTag) ? 'Compact' : 'Full detail'),
        tag: shortTag,
        download: model.total_size_bytes,
        installed: model.installed,
        missingBytes,
        blockedReason: unavailableReasonText(unavail),
        min_vram_gb: model.min_vram_gb,
        min_unified_memory_gb: model.min_unified_memory_gb,
        peak_vram_bytes: model.peak_vram_bytes,
        need: formatSizeNeed(model),
        fit: unavail ? 'too_heavy' : 'runs',
        kind: 'photo_bundle' as const,
      };
    });
  }
  if (bundle && !bundle.kind) {
    const siblings = availableEditModels.filter(
      (model) => model.family === bundle.family && !model.kind,
    );
    const presentFiles = installedFamilyFilenames(siblings, context.installedFiles);
    lines = siblings.map((model) => ({
      model_id: model.model_id,
      variant: editVariantName(model),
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
      need: formatSizeNeed(model),
      fit: context.editFit(model),
      kind: 'edit',
    }));
  }
  if (reflections.some((model) => model.model_id === modelId)) {
    const presentFiles = installedFamilyFilenames(reflections, context.installedFiles);
    lines = reflections.map((model) => ({
      model_id: model.model_id,
      variant: dereflectSizeName(model, reflections),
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
      need: formatSizeNeed(model),
      fit: context.reflectionFit(model),
      kind: 'reflection',
    }));
  }
  return lines.length >= 2 ? lines.sort((left, right) => left.download - right.download) : [];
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
