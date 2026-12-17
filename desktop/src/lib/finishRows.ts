import { available } from './comingSoon';
import { formatBytes } from './format';
import { STRENGTH_STOPS, strengthLabel, type MediaFacts, type RowChoice } from './fixRows';
import { formatNumber, translate, type Translator } from './i18n';
import { fitFor, servesStep, type Fit } from './plan';
import { PHASES, STEPS, type StepDefinition } from './steps';
import type { CatalogModel, DeviceInfo, StepStageSelection } from './types';

/** The steps that run after the main model, in the Finish list. */
export const FINISH_STEPS = ['faces', 'text', 'dehalo', 'sharpen', 'grain'] as const;
export type FinishStep = (typeof FINISH_STEPS)[number];

export const FACES_STEP = 'faces';
export const TEXT_STEP = 'text';
export const DEHALO_STEP = 'dehalo';
export const SHARPEN_STEP = 'sharpen';
export const GRAIN_STEP = 'grain';
export const TEXT_MASK_FEATURE = 'text_mask';
export const TEXT_DETECT_FEATURE = 'text_detect';

export const FINISH_DEFAULT_FACES = 0.7;
export const SHARPEN_DEFAULT = 0.5;
export const GRAIN_DEFAULT = { strength: 25, size: 1, colour: false } as const;

/** Dehalo's stops: Full is the engine's default. */
export const DEHALO_STOPS = [
  { value: 0.4, label: 'Light', title: '40 %' },
  { value: 0.7, label: 'Medium', title: '70 %' },
  { value: 1, label: 'Full', title: '100 %' },
] as const;

/** Natural sharpen's stops: a quarter, a half and the whole effect. Medium is the engine's default. */
export const SHARPEN_STOPS = [
  { value: 0.25, label: 'Light', title: '25 % of the effect' },
  { value: 0.5, label: 'Medium', title: '50 % of the effect' },
  { value: 1, label: 'Full', title: 'The whole effect' },
] as const;

/** An amount in percent with its limits: the popover shows a slider. */
export interface FinishAmount {
  param: 'strength' | 'size';
  name: string;
  min: number;
  max: number;
  step: number;
}

export interface FinishRow {
  id: FinishStep;
  label: string;
  title: string;
  tip?: string;
  tag: '' | 'Labs';
  /** The value is one of these stops (Dehalo, Natural sharpen). */
  choice?: RowChoice;
  /** The value is an amount (Film grain, Faces): `strength` as a percent. */
  amount?: FinishAmount;
  /** Film grain: a size in pixels and a Colour check beside the amount. */
  size?: FinishAmount;
  colour?: true;
}

interface FinishCopy {
  label: string;
  title: string;
  tip: string;
  tag: '' | 'Labs';
}

function dehaloStops(
  tr: Translator = translate,
): readonly { value: number; label: string; title: string }[] {
  return [
    { value: 0.4, label: tr('modelCatalog.variant.light'), title: '40 %' },
    { value: 0.7, label: tr('modelCatalog.variant.medium'), title: '70 %' },
    { value: 1, label: tr('enhance.fix.full'), title: '100 %' },
  ];
}

function sharpenStops(
  tr: Translator = translate,
): readonly { value: number; label: string; title: string }[] {
  return [
    {
      value: 0.25,
      label: tr('modelCatalog.variant.light'),
      title: tr('enhance.finish.sharpen.stopLightTitle'),
    },
    {
      value: 0.5,
      label: tr('modelCatalog.variant.medium'),
      title: tr('enhance.finish.sharpen.stopMediumTitle'),
    },
    {
      value: 1,
      label: tr('enhance.fix.full'),
      title: tr('enhance.finish.sharpen.stopFullTitle'),
    },
  ];
}

function finishCopy(
  step: FinishStep,
  media: 'image' | 'video',
  tr: Translator = translate,
): FinishCopy {
  switch (step) {
    case 'faces':
      return {
        label: tr('benchmark.role.faces'),
        title: tr('enhance.finish.faces.title'),
        tip: tr('enhance.finish.faces.tip'),
        tag: 'Labs',
      };
    case 'text':
      return {
        label: tr('modelCatalog.step.text'),
        title: tr('enhance.finish.text.title'),
        tip: tr('enhance.finish.text.tip', { model: 'HAT' }),
        tag: '',
      };
    case 'dehalo':
      return {
        label: tr('modelCatalog.step.dehalo'),
        title: tr('enhance.finish.dehalo.title'),
        tip: tr('enhance.finish.dehalo.tip'),
        tag: '',
      };
    case 'sharpen':
      return {
        label: tr('modelCatalog.step.sharpen'),
        title: tr('enhance.finish.sharpen.title'),
        tip: tr('enhance.finish.sharpen.tip'),
        tag: '',
      };
    case 'grain':
      return {
        label: tr('modelCatalog.step.grain'),
        title:
          media === 'video'
            ? tr('enhance.finish.grain.titleVideo')
            : tr('enhance.finish.grain.titlePhoto'),
        tip:
          media === 'video'
            ? tr('enhance.finish.grain.tipVideo')
            : tr('enhance.finish.grain.tipPhoto'),
        tag: '',
      };
  }
}

function isFinishStep(id: string): id is FinishStep {
  return (FINISH_STEPS as readonly string[]).includes(id);
}

/** Registry order: phase, then order, then id (the order of `fixRowOrder`). */
function finishOrder(steps: readonly StepDefinition[], phases: readonly string[]): string[] {
  const phaseIndex = (phase: string) => {
    const index = phases.indexOf(phase);
    return index === -1 ? Number.MAX_SAFE_INTEGER : index;
  };
  return [...steps]
    .filter((step) => isFinishStep(step.id))
    .sort(
      (left, right) =>
        phaseIndex(left.phase) - phaseIndex(right.phase) ||
        left.order - right.order ||
        left.id.localeCompare(right.id),
    )
    .map((step) => step.id);
}

/**
 * The Finish rows for this media kind and engine, in registry order. A step is offered when the
 * engine lists its feature (Faces also needs a catalog model: `modelled` names the steps that
 * have one); a step stored in `stored` keeps its row whatever the engine lists, so it can still
 * be unticked.
 */
export function finishRows(
  media: 'image' | 'video',
  features: readonly string[],
  stored: readonly string[] = [],
  modelled: readonly string[] = [],
  steps: readonly StepDefinition[] = STEPS,
  phases: readonly string[] = PHASES,
  tr: Translator = translate,
): FinishRow[] {
  const order = finishOrder(steps, phases);
  const rank = new Map(order.map((id, index) => [id, index]));
  const strengthName = tr('enhance.fix.strength');
  const amountName = tr('enhance.finish.amount');
  const sizeName = tr('modelLibrary.kv.size');
  const localizedDehaloStops = dehaloStops(tr);
  const localizedSharpenStops = sharpenStops(tr);
  return steps
    .filter(
      (step) =>
        isFinishStep(step.id) &&
        step.media.includes(media) &&
        ((Boolean(step.required_feature) &&
          features.includes(step.required_feature as string) &&
          (step.id !== FACES_STEP || modelled.includes(step.id))) ||
          stored.includes(step.id)),
    )
    .sort((left, right) => (rank.get(left.id) ?? 0) - (rank.get(right.id) ?? 0))
    .map((step) => {
      const id = step.id as FinishStep;
      const copy = finishCopy(id, media, tr);
      return {
        id,
        label: copy.label,
        title: copy.title,
        tip: copy.tip,
        tag: copy.tag,
        ...(id === DEHALO_STEP
          ? {
              choice: {
                param: 'strength' as const,
                name: strengthName,
                options: localizedDehaloStops,
                fallback: 1,
              },
            }
          : {}),
        ...(id === SHARPEN_STEP
          ? {
              choice: {
                param: 'strength' as const,
                name: strengthName,
                options: localizedSharpenStops,
                fallback: SHARPEN_DEFAULT,
              },
            }
          : {}),
        ...(id === GRAIN_STEP
          ? {
              amount: {
                param: 'strength' as const,
                name: amountName,
                min: 5,
                max: 100,
                step: 5,
              },
              size: {
                param: 'size' as const,
                name: sizeName,
                min: 1,
                max: 8,
                step: 0.5,
              },
              colour: true as const,
            }
          : {}),
        ...(id === FACES_STEP
          ? {
              amount: {
                param: 'strength' as const,
                name: strengthName,
                min: 10,
                max: 100,
                step: 5,
              },
            }
          : {}),
      };
    });
}

/** The entry a tick stores. The seed is never written (the engine's 0). */
export function finishDefault(step: FinishStep, model?: CatalogModel): StepStageSelection {
  switch (step) {
    case 'dehalo':
      return { step, params: { strength: 1 } };
    case 'sharpen':
      return { step, params: { strength: SHARPEN_DEFAULT } };
    case 'grain':
      return { step, params: { ...GRAIN_DEFAULT } };
    case 'faces':
      return {
        step,
        ...(model ? { model_id: model.model_id } : {}),
        params: { strength: FINISH_DEFAULT_FACES },
      };
    case 'text':
      return { step };
  }
}

type Entry = Partial<StepStageSelection> | undefined;

function numberParam(entry: Entry, name: string): number | undefined {
  const value = entry?.params?.[name];
  return typeof value === 'number' && Number.isFinite(value) ? value : undefined;
}

/** The stored strength of a 0..1 step (Dehalo, Natural sharpen, Faces), or the step's default. */
export function finishStrength(step: FinishStep, entry: Entry): number {
  const value = numberParam(entry, 'strength');
  const fallback =
    step === SHARPEN_STEP ? SHARPEN_DEFAULT : step === FACES_STEP ? FINISH_DEFAULT_FACES : 1;
  return value !== undefined && value >= 0 && value <= 1 ? value : fallback;
}

/** Film grain's amount in percent, 5 to 100; the default when none is stored. */
export function grainAmount(entry: Entry): number {
  const value = numberParam(entry, 'strength');
  return value !== undefined
    ? Math.min(100, Math.max(5, Math.round(value)))
    : GRAIN_DEFAULT.strength;
}

/** Film grain's size in pixels, 1 to 8. */
export function grainSize(entry: Entry): number {
  const value = numberParam(entry, 'size');
  return value !== undefined ? Math.min(8, Math.max(1, value)) : GRAIN_DEFAULT.size;
}

export function grainColour(entry: Entry): boolean {
  return entry?.params?.colour === true;
}

/** `1 px`, `2.5 px`. */
export function grainSizeLabel(size: number): string {
  return `${Number(size.toFixed(1))} px`;
}

/** Natural sharpen's stop for a value, or `55%` for an amount more than 0.005 from every stop. */
export function sharpenLabel(value: number, tr: Translator = translate): string {
  const stop = sharpenStops(tr).find((entry) => Math.abs(entry.value - value) <= 0.005);
  return stop ? stop.label : `${formatNumber(Math.round(value * 100), { useGrouping: false })}%`;
}

/** The Text row's value button label: `Check…` without strokes, `Edited` with them. */
export function textValue(strokes: number, tr: Translator = translate): string {
  return strokes > 0 ? tr('enhance.finish.edited') : tr('enhance.finish.checkEllipsis');
}

/** The Text row's value button `title`; with several photos it adds the queue sentence of `marksTitle`. */
export function textValueTitle(facts: MediaFacts, tr: Translator = translate): string {
  const own =
    facts.marks > 0
      ? tr('enhance.finish.text.valueTitleCorrected')
      : tr('enhance.finish.text.valueTitleDefault');
  if (facts.photos < 2) return own;
  const queue = tr('enhance.fix.queueMarks', {
    count: facts.marked,
    marked: formatNumber(facts.marked, { useGrouping: false }),
    photos: formatNumber(facts.photos, { useGrouping: false }),
  });
  return facts.marks > 0 ? `${own} ${queue}` : `${own}. ${queue}`;
}

/** What a ticked row's value button reads: the stop, `55%`, `25%`, `70%`; empty for Text. */
export function finishValue(
  row: Pick<FinishRow, 'id'>,
  entry: Entry,
  tr: Translator = translate,
): string {
  switch (row.id) {
    case 'dehalo':
      return strengthLabel(finishStrength('dehalo', entry), tr);
    case 'sharpen':
      return sharpenLabel(finishStrength('sharpen', entry), tr);
    case 'grain':
      return `${grainAmount(entry)}%`;
    case 'faces':
      return `${Math.round(finishStrength('faces', entry) * 100)}%`;
    case 'text':
      return '';
  }
}

/** The catalog model that serves the Faces step (purpose `face_recovery`). */
export function faceModel(
  models: readonly CatalogModel[],
  steps: readonly StepDefinition[] = STEPS,
): CatalogModel | undefined {
  const step = steps.find((candidate) => candidate.id === FACES_STEP);
  return step ? available(models).find((model) => servesStep(model, step)) : undefined;
}

/**
 * How Faces fits the device it runs on: its need is the measured memory of one batch of face
 * crops, so it runs or is too heavy (never `heavy`, as Low light's).
 */
export function faceFit(model: CatalogModel | undefined, device: DeviceInfo | undefined): Fit {
  if (!model || !device?.total_memory) return 'unknown';
  const fit = fitFor(model, device);
  return fit === 'heavy' ? 'runs' : fit;
}

/** Where Faces cannot run and what it needs there, for the row's title: `this Mac`, `about 3.4 GB`. */
export function faceNeed(
  model: CatalogModel | undefined,
  device: DeviceInfo | undefined,
  tr: Translator = translate,
): { where: string; need: string } {
  const kind =
    device?.type === 'cpu' || device?.type === 'mps'
      ? tr('enhance.fix.memoryKindSystem')
      : tr('enhance.fix.memoryKindGraphics');
  return {
    where:
      device?.type === 'mps'
        ? tr('modelLibrary.dereflect.whereMac')
        : tr('modelLibrary.device.thisDevice'),
    need: model?.vram_estimate_mb
      ? tr('enhance.finish.needAbout', {
          size: formatBytes(model.vram_estimate_mb * 1024 * 1024),
          kind,
        })
      : tr('enhance.finish.needMore', { kind }),
  };
}

/**
 * The files Faces' detector adds to the model's own download: the host fetches the model before
 * Start (the plan's size), the engine fetches the detector at the first job, so it is named
 * beside the model's size and not counted in it.
 */
export function faceDetectors(
  steps: readonly StepDefinition[] = STEPS,
): readonly { id: string; name: string; size_bytes: number }[] {
  return steps.find((step) => step.id === FACES_STEP)?.downloads ?? [];
}

export const HDR_PRESERVED_REASON = 'Not available while HDR is preserved.';
export const FINISH_ENGINE_REASON = 'This engine cannot do this. Update LocalSR.';
export const TEXT_NEEDS_ENLARGEMENT = 'Needs an enlargement: at Same size the text is not redrawn.';
export const FACES_HDR_REASON = 'Not for HDR video.';

export interface FinishContext {
  media: 'image' | 'video';
  /** HDR is preserved (`video_hdr_mode`): it says nothing about a photo. */
  preservingHdr: boolean;
  /** The result is larger than the photo: a scale above 1 or a target that enlarges. */
  enlarges: boolean;
  /** The open video has an HDR source. */
  hdrSource: boolean;
  /** The engine lists this row's feature. */
  listed?: boolean;
  /** Faces: the device cannot run its model (`faceFit`); the reason, or empty. */
  faceHeavy?: string;
}

/** Why a row cannot be ticked, or `''`. A stored row stays tickable off whatever the reason. */
export function finishBlock(
  row: Pick<FinishRow, 'id'>,
  context: FinishContext,
  tr: Translator = translate,
): string {
  if (context.listed === false) return tr('enhance.finish.engineReason');
  switch (row.id) {
    case 'dehalo':
    case 'sharpen':
    case 'grain':
      return context.media === 'video' && context.preservingHdr
        ? tr('enhance.finish.hdrPreservedReason')
        : '';
    case 'text':
      return context.enlarges ? '' : tr('enhance.finish.text.needsEnlargement');
    case 'faces':
      if (context.faceHeavy) return context.faceHeavy;
      return context.media === 'video' && context.hdrSource
        ? tr('enhance.finish.faces.hdrReason')
        : '';
  }
}

/**
 * Rows to show: with two or more unticked rows the list is one line until it is opened, and a
 * ticked row is never hidden. `hiddenCount` is what the link counts.
 */
export function splitFinishRows<T extends Pick<FinishRow, 'id'>>(
  rows: readonly T[],
  isTicked: (row: T) => boolean,
  expanded: boolean,
): { shown: T[]; hiddenCount: number } {
  const hiddenCount = rows.filter((row) => !isTicked(row)).length;
  if (hiddenCount < 2) return { shown: [...rows], hiddenCount: 0 };
  return { shown: expanded ? [...rows] : rows.filter(isTicked), hiddenCount };
}

function tipSentence(step: FinishStep, tr: Translator): string {
  switch (step) {
    case 'faces':
      return tr('enhance.finish.tip.faces');
    case 'text':
      return tr('enhance.finish.tip.text', { model: 'HAT' });
    case 'dehalo':
      return tr('enhance.finish.tip.dehalo');
    case 'sharpen':
      return tr('enhance.finish.tip.sharpen');
    case 'grain':
      return tr('enhance.finish.tip.grain');
  }
}

/** The Finish `?`: one sentence for each row that is offered, so it never names a missing step. */
export function finishTip(
  media: 'image' | 'video',
  offered: readonly FinishStep[],
  textMask = false,
  tr: Translator = translate,
): string {
  const lines = FINISH_STEPS.filter((step) => offered.includes(step)).map((step) =>
    step === TEXT_STEP && textMask
      ? `${tipSentence(step, tr)} ${tr('enhance.finish.tip.textMaskExtra')}`
      : tipSentence(step, tr),
  );
  const extra =
    media === 'video'
      ? [
          ...(offered.includes('grain') ? [tr('enhance.finish.tip.grainVideoExtra')] : []),
          tr('enhance.finish.tip.hdrVideoExtra'),
        ]
      : [];
  return [
    media === 'video' ? tr('enhance.finish.tip.introVideo') : tr('enhance.finish.tip.introPhoto'),
    ...lines,
    ...extra,
    tr('enhance.finish.tip.notSavedInRecipe'),
  ].join(' ');
}
