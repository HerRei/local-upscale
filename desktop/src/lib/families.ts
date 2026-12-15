import { available } from './comingSoon';
import { editVariantName } from './editing';
import { dereflectSizeName, dereflectTech } from './dereflect';
import { displayName, type Fit } from './plan';
import type { AppSnapshot, CatalogModel, EditModel } from './types';

/** One member of a family: a size of one design, as `Sizes of this model` lists it. */
export interface SizeLine {
  model_id: string;
  /** The size in plain words: `Small`, `Compact`. */
  variant: string;
  /** The technical name: `HAT-S ×4`, `Q4_K_M`. */
  tag: string;
  /** The download in bytes, for the order and for the line. */
  download: number;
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
        min_vram_gb: 0,
        min_unified_memory_gb: 0,
        need: '',
        fit: context.imageFit(model),
        kind: 'image',
      }));
  }
  const pickedVideo = video.find((model) => model.model_id === modelId);
  if (pickedVideo?.family) {
    lines = video
      .filter((model) => model.family === pickedVideo.family)
      .map((model) => ({
        model_id: model.model_id,
        variant: model.variant ?? '',
        tag: model.name.replace(/\s+—\s+Labs$/, ''),
        download: model.total_size_bytes,
        min_vram_gb: model.min_vram_gb,
        min_unified_memory_gb: model.min_unified_memory_gb,
        need: formatSizeNeed(model),
        fit: context.videoUnavailable[model.model_id] ? 'unavailable' : 'runs',
        kind: 'video',
      }));
  }
  const pickedPhoto = photoBundles.find((model) => model.model_id === modelId);
  if (pickedPhoto?.family) {
    lines = photoBundles
      .filter((model) => model.family === pickedPhoto.family)
      .map((model) => {
        const shortTag =
          /\b(Q\d+\S*|BF16|FP16|FP8)\b/i.exec(model.name)?.[1] ??
          model.name.replace(/\s+—\s+Labs$/, '');
        return {
          model_id: model.model_id,
          variant: model.variant || (/q8/i.test(shortTag) ? 'Compact' : 'Full detail'),
          tag: shortTag,
          download: model.total_size_bytes,
          min_vram_gb: model.min_vram_gb,
          min_unified_memory_gb: model.min_unified_memory_gb,
          peak_vram_bytes: model.peak_vram_bytes,
          need: formatSizeNeed(model),
          fit: context.photoUnavailable?.[model.model_id] ? 'too_heavy' : 'runs',
          kind: 'photo_bundle' as const,
        };
      });
  }
  if (bundle && !bundle.kind) {
    lines = availableEditModels
      .filter((model) => model.family === bundle.family && !model.kind)
      .map((model) => ({
        model_id: model.model_id,
        variant: editVariantName(model),
        tag: model.quantization,
        download: model.total_size_bytes,
        min_vram_gb: model.min_vram_gb,
        min_unified_memory_gb: model.min_unified_memory_gb,
        need: formatSizeNeed(model),
        fit: context.editFit(model),
        kind: 'edit',
      }));
  }
  if (reflections.some((model) => model.model_id === modelId)) {
    lines = reflections.map((model) => ({
      model_id: model.model_id,
      variant: dereflectSizeName(model, reflections),
      tag: dereflectTech(model),
      download: model.total_size_bytes,
      min_vram_gb: model.min_vram_gb,
      min_unified_memory_gb: model.min_unified_memory_gb,
      need: formatSizeNeed(model),
      fit: context.reflectionFit(model),
      kind: 'reflection',
    }));
  }
  return lines.length >= 2 ? lines.sort((left, right) => left.download - right.download) : [];
}
