import { describe, expect, it } from 'vitest';
import {
  DEFAULT_FIX_ORDER,
  FIX_LABELS,
  FIX_NAMES,
  FIX_ROW_LABELS,
  MULTI_FIX_FEATURE,
  PHASES,
  STAGE_LABELS,
  STAGE_PARAMS_FEATURE,
  STEP_LIMITS,
  STEPS,
  fixDefaultStageKind,
  isFixStageKind,
  isVideoOrUpscalePrimaryKind,
  stepFeature,
  stepStage,
  validateStageParams,
  validateStepParams,
  type StepDefinition,
} from './steps';
import type { PlanStage } from './plan';
import type { FixKind, RecipeStage, StageKind } from './types';

describe('step registry', () => {
  it('derives fix ordering, labels, stage kinds and feature gates from steps.json', () => {
    expect(PHASES.length).toBeGreaterThan(0);
    expect(DEFAULT_FIX_ORDER).toEqual(['jpeg', 'noise', 'blur', 'colour']);
    expect(FIX_LABELS).toEqual({
      noise: 'Noise',
      jpeg: 'JPEG artifacts',
      blur: 'Blur',
      colour: 'Colour',
    });
    expect(FIX_ROW_LABELS).toEqual({
      noise: 'Fix noise',
      jpeg: 'Fix JPEG',
      blur: 'Fix blur',
      colour: 'Colour',
    });
    expect(FIX_NAMES).toEqual({
      blur: 'blur',
      jpeg: 'JPEG',
      noise: 'noise',
      colour: 'colour',
    });
    expect(STAGE_LABELS).toEqual({
      deblock: 'Removing JPEG artifacts',
      restore: 'Restoring',
      upscale: 'Upscaling',
      edit: 'Preparing edit',
    });
    expect(MULTI_FIX_FEATURE).toBe('image_multi_fix');
    expect(stepFeature('edit')).toBe('image_edit');
    expect(stepFeature('interpolate')).toBe('video_interpolation');
    expect(stepFeature('audio_denoise')).toBe('video_audio_denoise');
    expect(STEP_LIMITS.max_fix_stages).toBe(4);
    expect(STEP_LIMITS.max_fix_chips).toBe(4);
    expect(STEP_LIMITS.max_recipe_stages).toBe(5);
    expect(fixDefaultStageKind('jpeg')).toBe('deblock');
    expect(fixDefaultStageKind('blur')).toBe('restore');
    expect(isFixStageKind('deblock')).toBe(true);
    expect(isFixStageKind('restore')).toBe(true);
    expect(isFixStageKind('upscale')).toBe(false);
    expect(isVideoOrUpscalePrimaryKind('upscale')).toBe(true);
    expect(isVideoOrUpscalePrimaryKind('video')).toBe(true);
    expect(isVideoOrUpscalePrimaryKind('restore')).toBe(false);
  });

  it('keeps TypeScript union types aligned with the exported registry', () => {
    const fixKinds = STEPS.map((step) => step.fix_kind).filter(
      (fix): fix is FixKind => fix !== null,
    );
    expect(new Set(fixKinds)).toEqual(new Set(['noise', 'jpeg', 'blur', 'colour']));

    const imageStages = STEPS.filter((step) => step.in_image_pipeline && step.stage_kind !== null)
      .map((step) => step.stage_kind)
      .filter((kind): kind is StageKind => kind !== null);
    expect(new Set(imageStages)).toEqual(new Set(['deblock', 'restore', 'upscale']));

    const recipeStages = STEPS.filter((step) => step.in_recipe_stages && step.stage_kind !== null)
      .map((step) => step.stage_kind)
      .filter((kind): kind is RecipeStage['kind'] => kind !== null);
    expect(new Set(recipeStages)).toEqual(new Set(['deblock', 'restore', 'upscale', 'video']));

    const planStages = STEPS.map((step) => step.stage_kind).filter(
      (kind): kind is PlanStage['kind'] => kind !== null,
    );
    expect(new Set(planStages)).toEqual(
      new Set(['deblock', 'restore', 'upscale', 'video', 'edit', 'interpolate', 'audio_denoise']),
    );
  });

  it('names faces a model step a job adds by id, after the main model, on photos and videos', () => {
    const faces = stepStage('faces')!;
    expect(faces.placement).toBe('after_primary');
    expect(faces.step.media).toEqual(['image', 'video']);
    expect(faces.step.model_task).toBe('face_recovery');
    expect(faces.step.required_feature).toBe('image_faces');
    expect(faces.step.dev_only).toBe(false);
    expect(validateStageParams('faces', { strength: 0.6 })).toBeNull();
    expect(validateStageParams('faces', { strength: 1.5 })).not.toBeNull();
    expect(validateStageParams('faces', { creativity: 2 })).not.toBeNull();
  });

  it('lists the detectors a step fetches for itself, with their sizes', () => {
    const downloads = (id: string) => STEPS.find((step) => step.id === id)?.downloads ?? [];
    expect(downloads('faces')).toEqual([
      { id: 'face_landmarker_bundle', name: 'Face Landmarker bundle', size_bytes: 3_758_596 },
    ]);
    expect(downloads('text').map((file) => file.size_bytes)).toEqual([4_745_517]);
    expect(downloads('dehalo')).toEqual([]);
  });

  it('names grain a step a job adds by id, after the main model, for photos and video', () => {
    expect(stepStage('grain')).toEqual({
      step: STEPS.find((step) => step.id === 'grain'),
      placement: 'after_primary',
    });
    const grain = stepStage('grain')!.step;
    expect(grain.dev_only).toBe(false);
    expect(grain.media).toEqual(['image', 'video']);
    expect(grain.supports_mask).toBe(true);
    expect(grain.required_feature).toBe('film_grain');
    expect(STEPS.filter((step) => step.dev_only)).toEqual([]);
    // grain, temporal denoise, deinterlace, stabilise, raw_denoise, remove, repair, dereflect,
    // lowlight, remove_background, dehalo, sharpen, sdr_to_hdr, text and faces.
    expect(STEP_LIMITS.max_step_stages).toBe(15);
    expect(stepStage('temporal_denoise')!.placement).toBe('before_fixes');
    expect(stepStage('temporal_denoise')!.step.media).toEqual(['video']);
    for (const id of ['upscale', 'noise', 'face_restore', 'deflicker', 'edit', 'missing']) {
      expect(stepStage(id)).toBeUndefined();
    }
    // RAW denoise runs before every other step stage, brings its own model task and takes an ISO.
    const raw = stepStage('raw_denoise')!;
    expect(raw.placement).toBe('before_fixes');
    expect(raw.step.model_task).toBe('rawdenoise');
    expect(raw.step.required_feature).toBe('image_raw_denoise');
    expect(validateStageParams('raw_denoise', { iso: 6400 })).toBeNull();
    for (const bad of [{ iso: 0 }, { iso: 1_000_001 }, { iso: 2.5 }, { gain: 1 }]) {
      expect(validateStageParams('raw_denoise', bad)).not.toBeNull();
    }
    expect(validateStageParams('grain', { strength: 100, seed: 2147483647 })).toBeNull();
    expect(validateStageParams('grain', { size: 8, colour: true })).toBeNull();
    for (const bad of [
      { strength: 101 },
      { strength: -1 },
      { strength: 2.5 },
      { seed: -1 },
      { size: 0.5 },
      { size: 8.5 },
      { colour: 'yes' },
    ]) {
      expect(validateStageParams('grain', bad)).not.toBeNull();
    }
    expect(validateStageParams('temporal_denoise', { strength: 100 })).toBeNull();
    expect(validateStageParams('temporal_denoise', { strength: 101 })).not.toBeNull();
  });

  it('names Dehalo and Natural sharpen model-less steps after the main model, on photos and video', () => {
    for (const [id, label, feature] of [
      ['dehalo', 'Dehalo', 'image_dehalo'],
      ['sharpen', 'Natural sharpen', 'image_sharpen'],
    ] as const) {
      const placed = stepStage(id);
      expect(placed?.placement).toBe('after_primary');
      const step = placed!.step;
      expect(step.label).toBe(label);
      expect(step.required_feature).toBe(feature);
      expect(step.media).toEqual(['image', 'video']);
      expect(step.needs_model || step.dev_only).toBe(false);
      // The area of the step can be painted.
      expect(step.supports_mask && !step.requires_mask && !step.mask_edits_detection).toBe(true);
      expect(validateStageParams(id, { strength: 0.5 })).toBeNull();
      for (const bad of [{ strength: 1.5 }, { strength: -0.1 }, { radius: 2 }]) {
        expect(validateStageParams(id, bad)).not.toBeNull();
      }
    }
    const order = (id: string) => STEPS.find((step) => step.id === id)!.order;
    expect(order('dehalo')).toBeLessThan(order('sharpen'));
    expect(order('sharpen')).toBeLessThan(order('grain'));
  });

  it('places a step by its phase and ignores steps outside the stage list', () => {
    const base = STEPS.find((step) => step.id === 'grain')!;
    const level: StepDefinition = { ...base, id: 'level', phase: 'geometry' };
    const besideFace: StepDefinition = { ...base, id: 'beside_face', phase: 'face' };
    const notListed: StepDefinition = { ...base, id: 'not_listed', in_image_pipeline: false };
    const steps = [level, besideFace, notListed];
    expect(stepStage('level', steps)?.placement).toBe('before_fixes');
    expect(stepStage('beside_face', steps)).toBeUndefined();
    expect(stepStage('not_listed', steps)).toBeUndefined();
  });

  it('takes a step with a model only when it names the catalog task of its models', () => {
    const base = STEPS.find((step) => step.id === 'grain')!;
    const withTask: StepDefinition = {
      ...base,
      id: 'with_task',
      phase: 'cleanup',
      needs_model: true,
      model_task: 'matte',
      output_alpha: true,
    };
    const withoutTask: StepDefinition = { ...withTask, id: 'without_task', model_task: null };
    const fix: StepDefinition = { ...withTask, id: 'fix_with_task', is_fix_stage: true };
    const steps = [withTask, withoutTask, fix];
    expect(stepStage('with_task', steps)).toEqual({ step: withTask, placement: 'before_fixes' });
    expect(stepStage('without_task', steps)).toBeUndefined();
    expect(stepStage('fix_with_task', steps)).toBeUndefined();
    const background = stepStage('remove_background');
    expect(background?.placement).toBe('before_fixes');
    expect(background?.step.model_task).toBe('background');
    expect(background?.step.output_alpha).toBe(true);
  });

  it('validates stage params generically from a step definition', () => {
    expect(STAGE_PARAMS_FEATURE).toBe('stage_params_and_masks');
    const fixtureStep: StepDefinition = {
      id: 'test_tint',
      media: ['image'],
      phase: 'grade',
      order: 10,
      needs_model: false,
      supports_mask: true,
      requires_mask: false,
      stage_kind: 'test_tint',
      role: null,
      fix_kind: null,
      is_fix_stage: false,
      fix_chip_order: null,
      in_image_pipeline: true,
      in_recipe_stages: false,
      label: 'Test tint',
      row_label: '',
      short_name: '',
      stage_label: '',
      required_feature: null,
      dev_only: false,
      model_task: null,
      output_alpha: false,
      parameters: [
        {
          name: 'amount',
          kind: 'number',
          default: null,
          minimum: 0,
          maximum: 1,
          choices: [],
          int_choices: [],
          ui_minimum: null,
          ui_maximum: null,
          ui_default: null,
          nullable: false,
          required: true,
        },
        {
          name: 'passes',
          kind: 'int',
          default: 1,
          minimum: 1,
          maximum: 4,
          choices: [],
          int_choices: [],
          ui_minimum: null,
          ui_maximum: null,
          ui_default: null,
          nullable: false,
          required: false,
        },
        {
          name: 'mode',
          kind: 'choice',
          default: 'add',
          minimum: null,
          maximum: null,
          choices: ['add', 'multiply'],
          int_choices: [],
          ui_minimum: null,
          ui_maximum: null,
          ui_default: null,
          nullable: false,
          required: false,
        },
        {
          name: 'bucket',
          kind: 'int_choice',
          default: 16,
          minimum: null,
          maximum: null,
          choices: [],
          int_choices: [8, 16, 32],
          ui_minimum: null,
          ui_maximum: null,
          ui_default: null,
          nullable: false,
          required: false,
        },
        {
          name: 'clamp',
          kind: 'bool',
          default: true,
          minimum: null,
          maximum: null,
          choices: [],
          int_choices: [],
          ui_minimum: null,
          ui_maximum: null,
          ui_default: null,
          nullable: false,
          required: false,
        },
        {
          name: 'label',
          kind: 'str',
          default: null,
          minimum: null,
          maximum: null,
          choices: [],
          int_choices: [],
          ui_minimum: null,
          ui_maximum: null,
          ui_default: null,
          nullable: true,
          required: false,
        },
      ],
    };

    expect(
      validateStepParams(fixtureStep, {
        amount: 0.5,
        passes: 2,
        mode: 'multiply',
        bucket: 32,
        clamp: false,
        label: null,
      }),
    ).toBeNull();

    expect(validateStageParams('test_tint', { amount: 0.5 }, [fixtureStep])).toBeNull();
    expect(validateStageParams('missing_step', {}, [fixtureStep])).not.toBeNull();

    for (const bad of [
      undefined,
      null,
      {},
      { amount: null },
      { amount: -0.1 },
      { amount: 1.1 },
      { amount: Number.NaN },
      { amount: true },
      { amount: '0.5' },
      { amount: 0.5, passes: 0 },
      { amount: 0.5, passes: 5 },
      { amount: 0.5, passes: 1.5 },
      { amount: 0.5, mode: 'screen' },
      { amount: 0.5, bucket: 12 },
      { amount: 0.5, clamp: 'yes' },
      { amount: 0.5, label: 42 },
      { amount: 0.5, unknown: 1 },
    ]) {
      expect(validateStepParams(fixtureStep, bad as Record<string, unknown>)).not.toBeNull();
    }
  });
});
