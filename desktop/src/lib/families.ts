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
  /** `needs 16 GB` for a model that is a bundle; empty for a classic model. */
  need: string;
  /** How it fits the selected device; `over_gpu` when allowed above the card; `unavailable` for a video model the engine cannot use. */
  fit: Fit | 'over_gpu' | 'unavailable';
  /** Which kind of model, so the caller can look up its time. */
  kind: 'image' | 'video' | 'edit' | 'reflection' | 'photo_bundle';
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
}

function need(
  model: { min_unified_memory_gb: number; min_vram_gb: number },
  onMac: boolean,
): string {
  const gigabytes = onMac ? model.min_unified_memory_gb : model.min_vram_gb;
  return gigabytes ? `needs ${gigabytes} GB` : '';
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
        need: need(model, context.onMac),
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
          need: need(model, context.onMac),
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
        need: need(model, context.onMac),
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
      need: need(model, context.onMac),
      fit: context.reflectionFit(model),
      kind: 'reflection',
    }));
  }
  return lines.length >= 2 ? lines.sort((left, right) => left.download - right.download) : [];
}
