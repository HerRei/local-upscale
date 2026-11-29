import manifest from '../assets/examples/examples.json';
import { displayName, fixesOf } from './plan';
import { FIX_LABELS, STEPS } from './steps';
import type { CatalogModel, FixKind } from './types';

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

export function exampleForModel(modelId: string): ModelExampleEntry | undefined {
  return EXAMPLES.find((example) => example.model_id === modelId);
}

export function exampleForFix(fix: FixKind): ModelExampleEntry | undefined {
  return EXAMPLES.find((example) => example.kind === 'fix' && example.fix === fix);
}

export interface ExampleChoice {
  example: ModelExampleEntry;
  /** True when the picture was made with another model of the same fix. */
  borrowed: boolean;
}

/**
 * A model's own example; a fix model without one shows its fix's example; an upscaler
 * without one shows none.
 */
export function exampleChoice(model: CatalogModel): ExampleChoice | undefined {
  const own = exampleForModel(model.model_id);
  if (own) return { example: own, borrowed: false };
  for (const fix of fixesOf(model)) {
    const shared = fix === 'faces' ? undefined : exampleForFix(fix);
    if (shared) return { example: shared, borrowed: true };
  }
  return undefined;
}

/** What an example is of, in a word or two: `Noise`, `4×`, `Faces`, `Remove background`. */
function exampleLabel(example: ModelExampleEntry, models: CatalogModel[]): string {
  switch (example.kind) {
    case 'upscale': {
      const scale = models.find((model) => model.model_id === example.model_id)?.native_scale;
      return `${scale ?? 4}×`;
    }
    case 'fix':
      return FIX_LABELS[example.fix as FixKind];
    case 'face':
      return FIX_LABELS.faces;
    case 'step':
      return STEPS.find((step) => step.id === example.step)?.label ?? 'Step';
    case 'video':
      return 'one video frame';
    case 'interpolate':
      return 'Frame interpolation';
    case 'edit':
      return `\u201c${example.made.prompt_title ?? 'Edit'}\u201d prompt`;
  }
}

/** `Example · Noise`, `Example · 4×`, or the borrowed form naming the model that made it. */
export function exampleCaption(choice: ExampleChoice, models: CatalogModel[]): string {
  const { example, borrowed } = choice;
  const label = exampleLabel(example, models);
  if (!borrowed) return `Example · ${label}`;
  const maker = models.find((model) => model.model_id === example.model_id);
  return `Example of the ${label} fix, made with ${maker ? displayName(maker) : example.model_id}`;
}
