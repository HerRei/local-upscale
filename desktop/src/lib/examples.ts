import manifest from '../assets/examples/examples.json';
import { dereflectSizeName, dereflectTech } from './dereflect';
import { editVariantName } from './editing';
import { formatNumber, translate, type Translator } from './i18n';
import { fixLabel, modelVariantLabel, stepLabel } from './modelCopy';
import { displayName, fixesOf } from './plan';
import { videoModelShortName } from './videoEngines';
import type { CatalogModel, CatalogVideoModel, EditModel, FixKind } from './types';

/**
 * What an example shows (scripts/make_model_examples.py writes them): an upscaler, a fix, a
 * face model with its upscaler, a step's model, a video model, frame interpolation or an
 * editing model.
 */
export type ExampleKind = 'upscale' | 'fix' | 'face' | 'step' | 'video' | 'interpolate' | 'edit';

/** A before and after of the same size. */
export interface ExamplePair {
  before: string;
  after: string;
  width: number;
  height: number;
}

export interface ModelExampleEntry extends ExamplePair {
  id: string;
  kind: ExampleKind;
  fix?: Exclude<FixKind, 'faces'>;
  /** The step a step model's example ran: `remove_background`, `repair`, `lowlight`, ... */
  step?: string;
  model_id: string;
  /** `detail`: a part of the result at 1:1; `whole`: the whole picture, reduced. */
  view: 'detail' | 'whole';
  /** The part shown, in pixels of the source picture. */
  crop: { x: number; y: number; width: number; height: number };
  /** The whole picture, reduced, for kinds where it shows the change. */
  whole?: ExamplePair;
  /** Parameter stops of the same model on the same source (e.g. Kandinsky Creativity stops). */
  variants?: { label: string; after: string; settings?: string }[];
  alt: string;
  source: { id: string; title: string; author: string; url: string; licence: string };
  made: {
    app: string;
    /** The job in the plan line's words. */
    settings: string;
    /** What was done to the source and for display, one entry each. */
    notes: string[];
    /** Edit examples: the prompt's title and text, and the edit model the job ran with. */
    prompt_title?: string;
    prompt?: string;
    base_model_id?: string;
    device: string;
    seconds: number;
  };
}

export const EXAMPLES = manifest as ModelExampleEntry[];

const urls = import.meta.glob('../assets/examples/*.webp', {
  eager: true,
  query: '?url',
  import: 'default',
}) as Record<string, string>;

/** The bundled URL of one example file; empty when the file is not there. */
export function exampleUrl(file: string): string {
  return urls[`../assets/examples/${file}`] ?? '';
}

/** The `examples` parameters below are the bundled manifest; tests hand in their own. */
export function exampleForModel(
  modelId: string,
  examples: ModelExampleEntry[] = EXAMPLES,
): ModelExampleEntry | undefined {
  return examples.find((example) => example.model_id === modelId);
}

export function exampleForFix(
  fix: FixKind,
  examples: ModelExampleEntry[] = EXAMPLES,
): ModelExampleEntry | undefined {
  return examples.find((example) => example.kind === 'fix' && example.fix === fix);
}

/**
 * What the example logic needs to know of any model that can have a picture: an image, step,
 * video, interpolation or editing model, or a speed add-on. The library builds them from its
 * catalogs (`subjectOf*`), so this file does not depend on how each catalog is shaped.
 */
export interface ExampleSubject {
  model_id: string;
  /** Models that are sizes of one design share a family; empty for a model without one. */
  family: string;
  /** The size in plain words (`Small`, `Balanced`); empty when the model has none. */
  variant: string;
  /** The technical name of the size (`Q4_K_M`), used when two sizes share a variant name. */
  tag: string;
  /** The download, for finding the nearest size. */
  download: number;
  /** How the model is named in `Example made with …`. */
  label: string;
  /** The problems a fix model solves, for the fix's example. */
  fixes: Exclude<FixKind, 'faces'>[];
  /** Speed add-ons: the steps the add-on runs. */
  steps?: number;
}

/** The subject of a classic catalog model. */
export function subjectOfCatalog(model: CatalogModel, tr: Translator = translate): ExampleSubject {
  const variant = modelVariantLabel(model.variant ?? '', tr);
  return {
    model_id: model.model_id,
    family: model.family ?? '',
    variant,
    tag: '',
    download: model.size_bytes,
    label: variant || displayName(model),
    fixes: fixesOf(model).filter((fix): fix is Exclude<FixKind, 'faces'> => fix !== 'faces'),
  };
}

/** The subject of a video or frame interpolation model. */
export function subjectOfVideo(
  model: CatalogVideoModel,
  tr: Translator = translate,
): ExampleSubject {
  const variant = modelVariantLabel(model.variant ?? '', tr);
  return {
    model_id: model.model_id,
    family: model.family,
    variant,
    tag: '',
    download: model.total_size_bytes,
    label: variant || videoModelShortName(model),
    fixes: [],
  };
}

/**
 * The subject of an editing bundle, a step's bundle or a speed add-on. An add-on is no size of
 * its family: it has no family here, and `steps` lets the switch name its two pictures. A
 * Reflections bundle is named like the library's list names it (`Small`, `Medium`, `Large`),
 * by its place among `reflections`, the step's bundles; a real edit model by its quantization.
 */
export function subjectOfEdit(
  model: EditModel,
  reflections: readonly EditModel[] = [],
  tr: Translator = translate,
): ExampleSubject {
  const variant =
    model.kind === 'step_model'
      ? dereflectSizeName(model, reflections, tr)
      : editVariantName(model, tr);
  const addon = model.kind === 'speed_addon';
  // The library's small label of a Reflections size is `Q4`, not the bundle's long name.
  const tag = model.kind === 'step_model' ? dereflectTech(model) : model.quantization;
  return {
    model_id: model.model_id,
    family: addon ? '' : model.family,
    variant,
    tag,
    download: model.total_size_bytes,
    label: `${variant} \u00b7 ${tag}`,
    fixes: [],
    steps: model.default_steps,
  };
}

export interface ExampleChoice {
  example: ModelExampleEntry;
  /** True when the picture was made with another model than the one shown. */
  borrowed: boolean;
  /** Borrowed from a family member (`family`) or from the model's fix (`fix`). */
  via?: 'family' | 'fix';
  /** The model that made a borrowed picture, as `Example made with …` names it. */
  maker?: string;
}

/**
 * A model's own example; else its family's member nearest in download size; else, for a fix
 * model, the fix's first example; else none (the library draws no frame, no placeholder).
 */
export function exampleChoice(
  model: ExampleSubject,
  pool: ExampleSubject[] = [],
  examples: ModelExampleEntry[] = EXAMPLES,
): ExampleChoice | undefined {
  const own = exampleForModel(model.model_id, examples);
  if (own) return { example: own, borrowed: false };
  if (model.family) {
    const relatives = pool
      .filter((other) => other.family === model.family && other.model_id !== model.model_id)
      .filter((other) => exampleForModel(other.model_id, examples))
      .sort(
        (a, b) =>
          Math.abs(a.download - model.download) - Math.abs(b.download - model.download) ||
          a.download - b.download,
      );
    const near = relatives[0];
    if (near) {
      return {
        example: exampleForModel(near.model_id, examples)!,
        borrowed: true,
        via: 'family',
        maker: near.label,
      };
    }
  }
  for (const fix of model.fixes) {
    const shared = exampleForFix(fix, examples);
    if (shared) return { example: shared, borrowed: true, via: 'fix' };
  }
  return undefined;
}

function sameBefore(a: ModelExampleEntry, b: ModelExampleEntry): boolean {
  return a.before === b.before && a.width === b.width && a.height === b.height && a.view === b.view;
}

/** The other picture the switch's third segment flips to. */
export interface ExamplePartner {
  example: ModelExampleEntry;
  /** The segment's name for the shown model's own picture. */
  ownLabel: string;
  /** The segment's name for the partner's picture. */
  label: string;
}

/**
 * The picture to flip to: in a family, the largest member that has an example on the same
 * source and crop (for the largest itself, the smallest); for a speed add-on, the model it
 * was made with. Nowhere else, and never for a borrowed example.
 */
export function examplePartner(
  model: ExampleSubject,
  pool: ExampleSubject[],
  examples: ModelExampleEntry[] = EXAMPLES,
  tr: Translator = translate,
): ExamplePartner | undefined {
  const own = exampleForModel(model.model_id, examples);
  if (!own) return undefined;
  const baseId = own.made.base_model_id;
  if (baseId && baseId !== model.model_id) {
    const base = exampleForModel(baseId, examples);
    const baseSubject = pool.find((other) => other.model_id === baseId);
    if (!base || !baseSubject || !sameBefore(own, base)) return undefined;
    if (model.steps === undefined || baseSubject.steps === undefined) return undefined;
    return {
      example: base,
      ownLabel: tr('modelExample.partnerSteps', {
        count: model.steps,
        formatted: formatNumber(model.steps, { useGrouping: false }),
      }),
      label: tr('modelExample.partnerSteps', {
        count: baseSubject.steps,
        formatted: formatNumber(baseSubject.steps, { useGrouping: false }),
      }),
    };
  }
  if (!model.family) return undefined;
  const members = pool
    .filter((other) => other.family === model.family && other.model_id !== model.model_id)
    .filter((other) => {
      const theirs = exampleForModel(other.model_id, examples);
      return Boolean(theirs && sameBefore(own, theirs));
    });
  if (!members.length) return undefined;
  const bySize = [...members].sort((a, b) => a.download - b.download);
  const largest = bySize[bySize.length - 1];
  const partner = model.download >= largest.download ? bySize[0] : largest;
  const shared = Boolean(model.variant) && model.variant === partner.variant;
  return {
    example: exampleForModel(partner.model_id, examples)!,
    ownLabel: shared ? model.tag || model.label : model.variant || model.label,
    label: shared ? partner.tag || partner.label : partner.variant || partner.label,
  };
}

/** Translate known variant stop labels in examples.json (Faithful, Balanced, Creative). */
export function exampleVariantLabel(label: string, tr: Translator = translate): string {
  if (label === 'Faithful') return tr('modelLibrary.alternative.faithful');
  if (label === 'Balanced') return tr('modelLibrary.creativity.balanced');
  if (label === 'Creative') return tr('modelLibrary.creativity.creative');
  return modelVariantLabel(label, tr);
}

/** How many other models show the same before picture. */
export function sharedCount(example: ModelExampleEntry): number {
  return EXAMPLES.filter((other) => other !== example && other.before === example.before).length;
}

/** What an example is of, in a word or two: `Noise`, `4×`, `Faces`, `Remove background`. */
function exampleLabel(
  example: ModelExampleEntry,
  models: CatalogModel[],
  scale: number | undefined,
  tr: Translator,
): string {
  switch (example.kind) {
    case 'upscale': {
      const shownScale =
        scale ?? models.find((model) => model.model_id === example.model_id)?.native_scale;
      return `${formatNumber(shownScale ?? 4, { useGrouping: false })}×`;
    }
    case 'fix':
      return fixLabel(example.fix as FixKind, tr);
    case 'face':
      return fixLabel('faces', tr);
    case 'step':
      return (example.step ? stepLabel(example.step, tr) : '') || tr('modelExample.label.step');
    case 'video':
      return tr('modelExample.label.videoFrame');
    case 'interpolate':
      return tr('modelExample.label.frameInterpolation');
    case 'edit': {
      const rawTitle = example.made.prompt_title;
      const title =
        rawTitle === 'Colour'
          ? tr('benchmark.role.colour')
          : rawTitle || tr('statusBar.action.edit');
      return tr('modelExample.label.editPrompt', { title });
    }
  }
}

/** `Example · Noise`, `Example · 4×`, or the borrowed form naming the model that made it. */
export function exampleCaption(
  choice: ExampleChoice,
  models: CatalogModel[],
  options?: { scale?: number },
  tr: Translator = translate,
): string {
  const { example, borrowed } = choice;
  if (choice.via === 'family') {
    return tr('modelExample.caption.madeWith', { maker: choice.maker ?? example.model_id });
  }
  const label = exampleLabel(example, models, options?.scale, tr);
  if (!borrowed) return tr('modelExample.caption.of', { label });
  const maker = models.find((model) => model.model_id === example.model_id);
  return tr('modelExample.caption.fixMadeWith', {
    label,
    maker: maker ? displayName(maker) : example.model_id,
  });
}
