import { describe, expect, it } from 'vitest';
import { available } from './comingSoon';
import { demoSnapshot } from './demo';
import { chooseFixModel, fitsFix } from './fixStages';
import { CREATIVITY_PARAM } from './photoBundles';
import { NO_PICKS } from './picks';
import { choosePresetModel } from './plan';
import {
  buildEditRecipe,
  buildRecipe,
  isRestoreRecipe,
  picksOfRecipe,
  qualitySlot,
  recipeFixStages,
  recipeMatches,
  recipeSettingsPatch,
  sameFixStages,
  strengthParams,
} from './recipes';
import { recipeDetails, recipeMissingBytes, recipePlanLine } from './recipeList';
import type { Recipe, UiSettings } from './types';

describe('recipeFixStages and recipeMatches', () => {
  it('derives the fix chip for a photo Same size recipe saved without fixes', () => {
    const snapshot = demoSnapshot();
    const recipe: Recipe = {
      id: 'photo-restore-no-chip',
      name: 'Old denoise',
      task: 'denoise',
      quality: 'quick',
      model_id: 'denoise_realplksr_1x',
      output_scale: 1,
      tile_size: 256,
      halo: 8,
      precision: 'fp32',
      safe_memory: false,
      fixes: [],
      stages: [{ kind: 'restore', model_id: 'denoise_realplksr_1x' }],
    };
    expect(recipeFixStages(recipe, snapshot.catalog)).toEqual([
      { fix: 'noise', model_id: 'denoise_realplksr_1x' },
    ]);

    const current: UiSettings = {
      ...snapshot.settings,
      task: 'denoise',
      quality: 'quick',
      selected_model_id: 'denoise_realplksr_1x',
      output_scale: 1,
      tile_size: 256,
      halo: 8,
      precision: 'fp32',
      safe_memory: false,
      fixes: ['noise'],
      fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
    };
    expect(recipeMatches(recipe, current, snapshot.catalog)).toBe(true);

    // A recipe that recorded its output matches only that output; an older one any output.
    const withOutput: Recipe = { ...recipe, output_format: 'tif', output_bit_depth: 16 };
    expect(recipeMatches(withOutput, current, snapshot.catalog)).toBe(false);
    const tiff16: UiSettings = { ...current, output_format: 'tif', output_bit_depth: 16 };
    expect(recipeMatches(withOutput, tiff16, snapshot.catalog)).toBe(true);
    expect(recipeMatches(withOutput, { ...tiff16, output_bit_depth: 8 }, snapshot.catalog)).toBe(
      false,
    );
    expect(recipeMatches(recipe, tiff16, snapshot.catalog)).toBe(true);
  });

  it('keeps upscale recipes with fixes unchanged', () => {
    const snapshot = demoSnapshot();
    const recipe: Recipe = {
      id: 'up-fixes',
      name: 'Clean upscale',
      task: 'upscale',
      quality: 'best',
      model_id: 'realplksr_nomoswebphoto_x4',
      output_scale: 4,
      tile_size: 256,
      halo: 32,
      precision: 'fp16',
      safe_memory: true,
      fixes: ['blur', 'noise'],
      stages: [
        { kind: 'restore', model_id: 'nafnet_gopro_deblur', fix: 'blur' },
        { kind: 'restore', model_id: 'nafnet_sidd_width64', fix: 'noise' },
        { kind: 'upscale', model_id: 'realplksr_nomoswebphoto_x4' },
      ],
    };
    expect(recipeFixStages(recipe, snapshot.catalog)).toEqual([
      { fix: 'blur', model_id: 'nafnet_gopro_deblur' },
      { fix: 'noise', model_id: 'nafnet_sidd_width64' },
    ]);
  });

  it('preserves the stored Blur -> JPEG -> Noise stage order of an old saved recipe without rewriting it', () => {
    const snapshot = demoSnapshot();
    const oldRecipe: Recipe = {
      id: 'legacy-blur-jpeg-noise',
      name: 'Old default order',
      task: 'upscale',
      quality: 'best',
      model_id: 'realplksr_nomoswebphoto_x4',
      output_scale: 4,
      tile_size: 256,
      halo: 32,
      precision: 'fp16',
      safe_memory: true,
      fixes: ['blur', 'jpeg', 'noise'],
      stages: [
        { kind: 'restore', model_id: 'nafnet_gopro_deblur', fix: 'blur' },
        { kind: 'deblock', model_id: 'fbcnn_color', fix: 'jpeg' },
        { kind: 'restore', model_id: 'scunet_color_real_psnr', fix: 'noise' },
        { kind: 'upscale', model_id: 'realplksr_nomoswebphoto_x4' },
      ],
    };

    const expectedFixStages = [
      { fix: 'blur', model_id: 'nafnet_gopro_deblur' },
      { fix: 'jpeg', model_id: 'fbcnn_color' },
      { fix: 'noise', model_id: 'scunet_color_real_psnr' },
    ];
    expect(recipeFixStages(oldRecipe, snapshot.catalog)).toEqual(expectedFixStages);

    const patch = recipeSettingsPatch(oldRecipe, snapshot, snapshot.settings);
    expect(patch.fix_stages).toEqual(expectedFixStages);
    expect(patch.fixes).toEqual(['blur', 'jpeg', 'noise']);

    const applied: UiSettings = { ...snapshot.settings, ...patch };
    expect(recipeMatches(oldRecipe, applied, snapshot.catalog)).toBe(true);
    // Reordered to the new default does not match the old recipe's stored order.
    const reordered: UiSettings = {
      ...applied,
      fix_stages: [
        { fix: 'jpeg', model_id: 'fbcnn_color' },
        { fix: 'noise', model_id: 'scunet_color_real_psnr' },
        { fix: 'blur', model_id: 'nafnet_gopro_deblur' },
      ],
      fixes: ['jpeg', 'noise', 'blur'],
    };
    expect(recipeMatches(oldRecipe, reordered, snapshot.catalog)).toBe(false);
  });
});

describe('recipes, strength', () => {
  const snapshot = demoSnapshot();
  const recipe = (strength?: unknown): Recipe => ({
    id: 'strength',
    name: 'Strength',
    task: 'upscale',
    quality: 'quick',
    model_id: 'localsr_quick_x4_v1',
    output_scale: 4,
    tile_size: 256,
    halo: 8,
    precision: 'fp32',
    safe_memory: false,
    fixes: ['noise'],
    stages: [
      {
        kind: 'restore',
        model_id: 'denoise_realplksr_1x',
        fix: 'noise',
        ...(strength === undefined ? {} : { params: { strength, other: 1 } }),
      },
      { kind: 'upscale', model_id: 'localsr_quick_x4_v1' },
    ],
  });

  it('copies a strength under 1 to the entry and nothing else', () => {
    expect(recipeFixStages(recipe(0.4), snapshot.catalog)).toEqual([
      { fix: 'noise', model_id: 'denoise_realplksr_1x', params: { strength: 0.4 } },
    ]);
    expect(recipeFixStages(recipe(1), snapshot.catalog)).toEqual([
      { fix: 'noise', model_id: 'denoise_realplksr_1x' },
    ]);
    expect(recipeFixStages(recipe(), snapshot.catalog)).toEqual([
      { fix: 'noise', model_id: 'denoise_realplksr_1x' },
    ]);
  });

  it('compares strengths: 0.4 differs from 0.7, absent equals 1', () => {
    const entry = (strength?: number) => ({
      fix: 'noise' as const,
      model_id: 'm',
      ...(strength === undefined ? {} : { params: { strength } }),
    });
    expect(sameFixStages([entry(0.4)], [entry(0.7)])).toBe(false);
    expect(sameFixStages([entry(0.4)], [entry(0.4)])).toBe(true);
    expect(sameFixStages([entry()], [entry(1)])).toBe(true);
  });
});

describe('slow motion in recipes', () => {
  const snapshot = demoSnapshot();
  const recipe: Recipe = {
    id: 'slow',
    name: 'Slow',
    task: 'video',
    quality: 'quick',
    model_id: 'localsr_quick_x4_v1',
    output_scale: 2,
    tile_size: 256,
    halo: 8,
    precision: 'fp32',
    safe_memory: false,
    fixes: [],
    video_interpolation: 'x2',
    video_interpolation_order: 'after_upscale',
    video_slow_motion: true,
  };

  it('applies the flag, and a recipe without it is normal speed', () => {
    expect(recipeSettingsPatch(recipe, snapshot, snapshot.settings).video_slow_motion).toBe(true);
    const { video_slow_motion: _flag, ...older } = recipe;
    expect(recipeSettingsPatch(older, snapshot, snapshot.settings).video_slow_motion).toBe(false);
  });

  it('matches only the settings that carry the same flag', () => {
    const current: UiSettings = {
      ...snapshot.settings,
      ...recipeSettingsPatch(recipe, snapshot, snapshot.settings),
    };
    expect(recipeMatches(recipe, current, snapshot.catalog)).toBe(true);
    expect(recipeMatches(recipe, { ...current, video_slow_motion: false }, snapshot.catalog)).toBe(
      false,
    );
  });
});

describe('Edit recipes, rules', () => {
  const editRecipe = (overrides: Partial<Recipe> = {}): Recipe => ({
    id: 'colourise',
    name: 'Colourise prints',
    task: 'edit',
    model_id: '',
    output_scale: 1,
    tile_size: 0,
    halo: 0,
    precision: '',
    safe_memory: false,
    edit_prompt: 'Add natural colour to this black-and-white photo.',
    edit_model_id: 'qwen_edit_2511_q2_k',
    edit_speed: 'lightning',
    edit_steps: 0,
    edit_max_dimension: 768,
    edit_seed: 7,
    ...overrides,
  });

  it('sets the task, the model and the four values, and Quality only when stored', () => {
    const snapshot = demoSnapshot();
    const patch = recipeSettingsPatch(editRecipe(), snapshot, snapshot.settings);
    expect(patch).toEqual({
      task: 'edit',
      edit_model_id: 'qwen_edit_2511_q2_k',
      edit_steps: 0,
      edit_max_dimension: 768,
      edit_seed: 7,
      edit_speed: 'lightning',
    });
    for (const key of [
      'edit_text_encoder',
      'edit_vae',
      'edit_vram_limit_mb',
      'edit_allow_any_size',
      'edit_allow_over_minimum',
      'output_directory',
      'device_id',
    ]) {
      expect(patch).not.toHaveProperty(key);
    }
    const best = recipeSettingsPatch(
      editRecipe({ edit_speed: undefined }),
      snapshot,
      snapshot.settings,
    );
    expect(best).not.toHaveProperty('edit_speed');
  });

  it('leaves the model as it is for a bundle this LocalSR does not list', () => {
    const snapshot = demoSnapshot();
    const patch = recipeSettingsPatch(
      editRecipe({ edit_model_id: 'qwen_edit_2509_q4' }),
      snapshot,
      snapshot.settings,
    );
    expect(patch).not.toHaveProperty('edit_model_id');
    expect(patch).toMatchObject({ task: 'edit', edit_seed: 7, edit_max_dimension: 768 });
    // Your own files are a model while they are set up.
    const own = editRecipe({ edit_model_id: '__custom__', edit_speed: undefined });
    expect(recipeSettingsPatch(own, snapshot, snapshot.settings)).not.toHaveProperty(
      'edit_model_id',
    );
    snapshot.edit.custom_model = { ...snapshot.edit.models[0], model_id: '__custom__' };
    expect(recipeSettingsPatch(own, snapshot, snapshot.settings)).toHaveProperty(
      'edit_model_id',
      '__custom__',
    );
  });

  it('matches after applying and not after one more word, another seed, model or Quality', () => {
    const snapshot = demoSnapshot();
    const recipe = editRecipe();
    const applied = {
      ...snapshot.settings,
      ...recipeSettingsPatch(recipe, snapshot, snapshot.settings),
    };
    const prompt = '  Add natural colour to this black-and-white photo. ';
    expect(recipeMatches(recipe, applied, snapshot.catalog, prompt)).toBe(true);
    expect(recipeMatches(recipe, applied, snapshot.catalog, `${prompt} Now.`)).toBe(false);
    expect(recipeMatches(recipe, { ...applied, edit_seed: 8 }, snapshot.catalog, prompt)).toBe(
      false,
    );
    expect(
      recipeMatches(
        recipe,
        { ...applied, edit_model_id: 'qwen_edit_2511_q4_k_m' },
        snapshot.catalog,
        prompt,
      ),
    ).toBe(false);
    expect(
      recipeMatches(recipe, { ...applied, edit_speed: 'full' }, snapshot.catalog, prompt),
    ).toBe(false);
    expect(recipeMatches(recipe, { ...applied, task: 'upscale' }, snapshot.catalog, prompt)).toBe(
      false,
    );
    // A model without the Quality row stored none: either value matches.
    const noRow = editRecipe({ edit_speed: undefined });
    expect(recipeMatches(noRow, { ...applied, edit_speed: 'full' }, snapshot.catalog, prompt)).toBe(
      true,
    );
  });

  it('leaves an Enhance recipe to its own rules whatever the instruction', () => {
    const snapshot = demoSnapshot();
    const enhance: Recipe = {
      id: 'phone',
      name: 'Phone photos',
      task: 'upscale',
      model_id: 'localsr_quick_x4_v1',
      output_scale: 4,
      tile_size: 256,
      halo: 32,
      precision: 'fp16',
      safe_memory: false,
    };
    const settings = {
      ...snapshot.settings,
      ...recipeSettingsPatch(enhance, snapshot, snapshot.settings),
    };
    expect(recipeMatches(enhance, settings, snapshot.catalog)).toBe(true);
    expect(recipeMatches(enhance, settings, snapshot.catalog, 'Remove the date stamp')).toBe(true);
  });
});

describe('recipes with Kandinsky ImageSR', () => {
  const snapshot = demoSnapshot();
  const recipe = (output_scale: number, creativity?: number): Recipe => ({
    id: 'k',
    name: 'Lively',
    task: 'upscale',
    quality: 'custom',
    model_id: 'kandinsky_imagesr_2_q8',
    output_scale,
    tile_size: 256,
    halo: 8,
    precision: 'fp16',
    safe_memory: false,
    fixes: [],
    stages: [
      {
        kind: 'upscale',
        model_id: 'kandinsky_imagesr_2_q8',
        ...(creativity === undefined ? {} : { params: { creativity } }),
      },
    ],
  });
  const current = (primary_params?: Record<string, number>, output_scale = 4): UiSettings => ({
    ...snapshot.settings,
    task: 'upscale',
    quality: 'custom',
    selected_model_id: 'kandinsky_imagesr_2_q8',
    output_scale,
    tile_size: 256,
    halo: 8,
    precision: 'fp16',
    safe_memory: false,
    fixes: [],
    fix_stages: [],
    primary_params,
  });

  it('is no restore recipe at 1×, as an image model there is', () => {
    expect(isRestoreRecipe(recipe(1), snapshot.catalog)).toBe(false);
    expect(isRestoreRecipe({ ...recipe(1), model_id: 'span_photo_x4' }, snapshot.catalog)).toBe(
      true,
    );
    expect(isRestoreRecipe(recipe(1))).toBe(true);
  });

  it('applies its creativity into primary_params and leaves the other keys', () => {
    const patch = recipeSettingsPatch(recipe(1, 8), snapshot, current({ other: 1 }));
    expect(patch).toMatchObject({
      task: 'upscale',
      output_scale: 1,
      selected_model_id: 'kandinsky_imagesr_2_q8',
      primary_params: { other: 1, creativity: 8 },
    });
    expect(recipeSettingsPatch(recipe(4), snapshot, current({ creativity: 2 }))).not.toHaveProperty(
      'primary_params',
    );
    // Not a whole number from 0 to 8: ignored.
    for (const bad of [9, 2.5, -1]) {
      expect(recipeSettingsPatch(recipe(4, bad), snapshot, current())).not.toHaveProperty(
        'primary_params',
      );
    }
  });

  it('loses its tick at another creativity and has it back at the saved one', () => {
    expect(recipeMatches(recipe(4, 4), current({ creativity: 4 }), snapshot.catalog)).toBe(true);
    expect(recipeMatches(recipe(4, 4), current({ creativity: 6 }), snapshot.catalog)).toBe(false);
    expect(recipeMatches(recipe(4, 6), current({ creativity: 6 }), snapshot.catalog)).toBe(true);
    expect(recipeMatches(recipe(4), current(), snapshot.catalog)).toBe(true);
    expect(recipeMatches(recipe(1, 0), current({ creativity: 0 }, 1), snapshot.catalog)).toBe(true);
  });

  it('ignores primary_params for a recipe of an image model', () => {
    const image: Recipe = {
      ...recipe(4),
      model_id: 'span_photo_x4',
      stages: [{ kind: 'upscale', model_id: 'span_photo_x4' }],
    };
    expect(
      recipeMatches(
        image,
        { ...current({ creativity: 8 }), selected_model_id: 'span_photo_x4' },
        snapshot.catalog,
      ),
    ).toBe(true);
  });
});

describe('a recipe saved with the old Faces step', () => {
  // The old fused Faces stage left the window: what an older recipe stored for it is read and
  // dropped, and the recipe still applies and runs without it.
  const snapshot = demoSnapshot();
  const old = {
    id: 'portrait',
    name: 'Portrait',
    task: 'upscale',
    quality: 'custom',
    model_id: 'hat_s_x4',
    output_scale: 4,
    tile_size: 256,
    halo: 32,
    precision: 'fp32',
    safe_memory: true,
    enable_face_model: true,
    face_fidelity: 70,
    fixes: ['noise', 'faces'],
    stages: [
      { kind: 'restore', model_id: 'denoise_realplksr_1x', fix: 'noise' },
      { kind: 'upscale', model_id: 'hat_s_x4' },
      { kind: 'face_restore', model_id: 'a_face_model', fidelity: 0.7 },
    ],
  } as unknown as Recipe;

  it('still loads and runs without it', () => {
    const patch = recipeSettingsPatch(old, snapshot, snapshot.settings);
    expect(patch.fix_stages).toEqual([{ fix: 'noise', model_id: 'denoise_realplksr_1x' }]);
    expect(patch.fixes).toEqual(['noise']);
    expect(patch.selected_model_id).toBe('hat_s_x4');
    expect(patch).not.toHaveProperty('enable_face_model');
    expect(patch).not.toHaveProperty('face_fidelity');
    // What the recipe stores for Faces does not keep it from matching the settings it makes.
    const applied = { ...snapshot.settings, ...patch } as UiSettings;
    expect(recipeMatches(old, applied, snapshot.catalog)).toBe(true);
  });

  it('shows no Faces stage in its plan line and details', () => {
    const line = recipePlanLine(old, snapshot.catalog);
    expect(line).not.toMatch(/Faces/);
    expect(line).toBe('Noise → Upscale 4×');
    const details = recipeDetails(old, snapshot, snapshot.settings);
    expect(details.steps.map((step) => step.name)).not.toContain('Faces');
    expect(details.steps).toHaveLength(2);
  });

  it('keeps active step_stages out of recipeDetails and recipeMissingBytes', () => {
    const plain: Recipe = {
      id: 'plain-4x',
      name: 'Plain 4x',
      task: 'upscale',
      quality: 'quick',
      model_id: 'localsr_quick_x4_v1',
      output_scale: 4,
      tile_size: 256,
      halo: 32,
      precision: 'fp16',
      safe_memory: false,
      output_format: 'jpg',
      fixes: [],
      stages: [{ kind: 'upscale', model_id: 'localsr_quick_x4_v1' }],
    };
    const withSteps: UiSettings = {
      ...snapshot.settings,
      step_stages: [
        { step: 'lowlight', model_id: 'cidnet_lowlight', params: { lowlight_strength: 0.5 } },
        { step: 'remove_background', model_id: 'birefnet_general' },
        { step: 'grain', params: { strength: 25, size: 1, colour: false } },
      ],
    };
    const details = recipeDetails(plain, snapshot, withSteps);
    expect(details.steps.map((step) => step.name)).toEqual(['Upscale 4×']);
    expect(details.output).not.toContain('transparent');
    expect(recipeMissingBytes(plain, snapshot, withSteps)).toBe(
      recipeMissingBytes(plain, snapshot, snapshot.settings),
    );
  });
});

describe('saved recipes preserve ticked step_stages and their options', () => {
  const snapshot = demoSnapshot();

  const photoBase = (): Recipe => ({
    id: 'step-photo',
    name: 'Step photo',
    task: 'upscale',
    quality: 'quick',
    model_id: 'localsr_quick_x4_v1',
    output_scale: 2,
    tile_size: 256,
    halo: 32,
    precision: 'fp16',
    safe_memory: false,
    output_format: 'png',
    fixes: [],
    stages: [{ kind: 'upscale', model_id: 'localsr_quick_x4_v1' }],
  });

  const videoBase = (): Recipe => ({
    ...photoBase(),
    id: 'step-video',
    name: 'Step video',
    task: 'video',
    video_task: 'upscale',
    video_model_id: 'frame_by_frame',
    stages: [{ kind: 'video', model_id: 'localsr_quick_x4_v1' }],
  });

  const stepCases: {
    label: string;
    task: 'photo' | 'video';
    stage: NonNullable<UiSettings['step_stages']>[number];
    changedParams?: Record<string, unknown>;
    planToken: string;
  }[] = [
    {
      label: 'Faces',
      task: 'photo',
      stage: { step: 'faces', model_id: 'codeformer_v0_1_0', params: { strength: 0.6 } },
      changedParams: { strength: 0.9 },
      planToken: 'Faces',
    },
    {
      label: 'Low light',
      task: 'photo',
      stage: { step: 'lowlight', model_id: 'cidnet_lowlight', params: { lowlight_strength: 0.8 } },
      changedParams: { lowlight_strength: 0.3 },
      planToken: 'Low light (80%)',
    },
    {
      label: 'Reflections',
      task: 'photo',
      stage: { step: 'dereflect', model_id: 'windowseat_q4' },
      planToken: 'Reflections',
    },
    {
      label: 'Remove background',
      task: 'photo',
      stage: { step: 'remove_background', model_id: 'birefnet_general' },
      planToken: 'Background',
    },
    {
      label: 'Dust & scratches',
      task: 'photo',
      stage: { step: 'repair' },
      planToken: 'Dust & scratches',
    },
    {
      label: 'Remove objects',
      task: 'photo',
      stage: { step: 'remove', params: { remove_method: 'gan' } },
      changedParams: { remove_method: 'classic' },
      planToken: 'Remove objects',
    },
    {
      label: 'Text',
      task: 'photo',
      stage: { step: 'text', params: { text_strength: 0.8, text_sensitivity: 0.6, text_grow: 4 } },
      changedParams: { text_strength: 0.5, text_sensitivity: 0.6, text_grow: 4 },
      planToken: 'Text',
    },
    {
      label: 'Dehalo',
      task: 'photo',
      stage: { step: 'dehalo', params: { strength: 0.7 } },
      changedParams: { strength: 0.4 },
      planToken: 'Dehalo',
    },
    {
      label: 'Natural sharpen',
      task: 'photo',
      stage: { step: 'sharpen', params: { strength: 0.25 } },
      changedParams: { strength: 1.0 },
      planToken: 'Natural sharpen',
    },
    {
      label: 'Film grain',
      task: 'photo',
      stage: { step: 'grain', params: { strength: 40, size: 2, colour: true } },
      changedParams: { strength: 15, size: 2, colour: true },
      planToken: 'Film grain',
    },
    {
      label: 'Deinterlace',
      task: 'video',
      stage: { step: 'deinterlace', params: { mode: 'field', parity: 'tff' } },
      changedParams: { mode: 'frame', parity: 'auto' },
      planToken: 'Deinterlace',
    },
    {
      label: 'Stabilise',
      task: 'video',
      stage: { step: 'stabilise', params: { smoothing: 'strong' } },
      changedParams: { smoothing: 'light' },
      planToken: 'Stabilise',
    },
    {
      label: 'Temporal denoise',
      task: 'video',
      stage: { step: 'temporal_denoise', params: { strength: 60 } },
      changedParams: { strength: 30 },
      planToken: 'Temporal denoise',
    },
    {
      label: 'SDR to HDR',
      task: 'video',
      stage: { step: 'sdr_to_hdr', params: { format: 'hlg', strength: 0.8 } },
      changedParams: { format: 'pq', strength: 0.8 },
      planToken: 'SDR to HDR',
    },
  ];

  for (const entry of stepCases) {
    it(`preserves ${entry.label} (${entry.stage.step}) through patch, match, plan line, and details`, () => {
      const base = entry.task === 'video' ? videoBase() : photoBase();
      const recipe: Recipe = { ...base, step_stages: [entry.stage] } as Recipe;
      const unticked: UiSettings = {
        ...snapshot.settings,
        task: base.task,
        output_scale: 4,
        step_stages: [],
      };
      const patch = recipeSettingsPatch(recipe, snapshot, unticked);
      expect(patch.step_stages).toEqual([entry.stage]);

      const applied: UiSettings = { ...unticked, ...patch };
      expect(recipeMatches(recipe, applied, snapshot.catalog)).toBe(true);
      expect(recipeMatches(recipe, { ...applied, step_stages: [] }, snapshot.catalog)).toBe(false);
      if (entry.changedParams) {
        expect(
          recipeMatches(
            recipe,
            { ...applied, step_stages: [{ ...entry.stage, params: entry.changedParams }] },
            snapshot.catalog,
          ),
        ).toBe(false);
      }

      const line = recipePlanLine(recipe, snapshot.catalog);
      expect(line).toContain(entry.planToken);

      const details = recipeDetails(recipe, snapshot, unticked);
      expect(details.steps.some((step) => step.name.includes(entry.planToken))).toBe(true);
    });
  }

  it('clears coming-soon stand-ins in recipeSettingsPatch and never matches them in recipeMatches', () => {
    const snapshot = demoSnapshot();
    const standIn = snapshot.catalog.models.find((model) => model.availability === 'coming_soon')!;
    const standInVideo = snapshot.catalog.video_models.find(
      (model) => model.availability === 'coming_soon',
    )!;
    const recipe: Recipe = {
      ...photoBase(),
      task: 'video',
      video_task: 'upscale',
      model_id: standIn.model_id,
      video_model_id: standInVideo.model_id,
    } as Recipe;

    const patch = recipeSettingsPatch(recipe, snapshot, snapshot.settings);
    expect(patch.selected_model_id).toBe('');
    expect(patch.selected_video_model_id).toBe('frame_by_frame');

    const polluted: UiSettings = {
      ...snapshot.settings,
      ...patch,
      task: 'video',
      selected_model_id: standIn.model_id,
      selected_video_model_id: standInVideo.model_id,
    };
    expect(recipeMatches(recipe, polluted, snapshot.catalog)).toBe(false);
  });

  it('strips coming-soon step_stages model_ids in recipeSettingsPatch and refuses to match them', () => {
    const snapshot = demoSnapshot();
    const standIn = snapshot.catalog.models.find((model) => model.model_id === 'localsr_text_v3')!;
    const recipe: Recipe = {
      ...photoBase(),
      task: 'upscale',
      step_stages: [{ step: 'text', model_id: standIn.model_id }],
    } as Recipe;

    const patch = recipeSettingsPatch(recipe, snapshot, snapshot.settings);
    expect(patch.step_stages).toEqual([{ step: 'text' }]);
    expect(
      recipeMatches(
        recipe,
        {
          ...snapshot.settings,
          task: 'upscale',
          step_stages: [{ step: 'text', model_id: standIn.model_id }],
        },
        snapshot.catalog,
      ),
    ).toBe(false);
  });
});

it('keeps only a strength below Full in a recipe stage', () => {
  const stage = { fix: 'noise' as const, model_id: 'denoise' };
  expect(strengthParams(stage)).toEqual({});
  expect(strengthParams({ ...stage, params: { strength: 1 } })).toEqual({});
  expect(strengthParams({ ...stage, params: { strength: 0.4, other: 'value' } })).toEqual({
    params: { strength: 0.4 },
  });
});

describe('buildRecipe', () => {
  it('returns undefined when no task is active and builds edit recipes', () => {
    const snapshot = demoSnapshot();
    expect(
      buildRecipe({
        id: 'empty',
        name: 'Empty',
        settings: { ...snapshot.settings, task: '' },
        catalog: snapshot.catalog,
        videoTask: 'upscale',
        restoring: false,
        usingTemporalVideo: false,
        imageFixes: [],
        activeQuality: 'quick',
        noRestoreModel: false,
      }),
    ).toBeUndefined();

    expect(
      buildRecipe({
        id: 'edit-1',
        name: 'My edit',
        settings: {
          ...snapshot.settings,
          task: 'edit',
          edit_model_id: 'flux2_klein_4b_q4_0',
          edit_steps: 6,
          edit_max_dimension: 768,
          edit_seed: 42,
        },
        catalog: snapshot.catalog,
        videoTask: 'upscale',
        restoring: false,
        usingTemporalVideo: false,
        imageFixes: [],
        activeQuality: 'quick',
        noRestoreModel: false,
        editPrompt: '  brighten sky  ',
        editSpeedNow: 'lightning',
      }),
    ).toEqual({
      id: 'edit-1',
      name: 'My edit',
      task: 'edit',
      model_id: '',
      output_scale: 4,
      tile_size: 256,
      halo: 32,
      precision: 'fp32',
      safe_memory: false,
      output_format: 'png',
      edit_prompt: 'brighten sky',
      edit_model_id: 'flux2_klein_4b_q4_0',
      edit_speed: 'lightning',
      edit_steps: 6,
      edit_max_dimension: 768,
      edit_seed: 42,
    });
  });

  it('builds a photo upscale recipe with fix prefix, cloned step stages, target size, creativity, and custom safetensors path', () => {
    const snapshot = demoSnapshot();
    const photoBundle = available(snapshot.catalog.photo_models ?? [])[0];
    const stepParams = { amount: 0.6 };
    const settings: UiSettings = {
      ...snapshot.settings,
      task: 'upscale',
      selected_model_id: '__custom__',
      custom_model_path: '/models/my-upscaler.safetensors',
      output_scale: 4,
      target_size: { kind: 'long_edge', pixels: 2400 },
      fixes: ['faces', 'noise'],
      fix_stages: [
        { fix: 'noise', model_id: 'denoise_realplksr_1x', params: { strength: 0.5 } },
        { fix: 'blur', model_id: '' },
      ],
      step_stages: [{ step: 'sharpen', params: stepParams }],
      primary_params: { [CREATIVITY_PARAM]: 5 },
    };

    const recipe = buildRecipe({
      id: 'r1',
      name: 'Custom Photo',
      settings,
      catalog: snapshot.catalog,
      videoTask: 'upscale',
      restoring: false,
      usingTemporalVideo: false,
      imageFixes: settings.fix_stages,
      activeQuality: 'best',
      noRestoreModel: false,
      chosenPhotoModel: photoBundle,
    })!;

    expect(recipe.id).toBe('r1');
    expect(recipe.name).toBe('Custom Photo');
    expect(recipe.task).toBe('upscale');
    expect(recipe.target_size).toEqual({ kind: 'long_edge', pixels: 2400 });
    expect(recipe.custom_model_path).toBe('/models/my-upscaler.safetensors');
    expect(recipe.fixes).toEqual(['noise']);
    expect(recipe.step_stages).toEqual([{ step: 'sharpen', params: { amount: 0.6 } }]);
    expect(recipe.step_stages?.[0].params).not.toBe(stepParams);
    expect(recipe.stages).toEqual([
      {
        kind: 'restore',
        model_id: 'denoise_realplksr_1x',
        fix: 'noise',
        params: { strength: 0.5 },
      },
      {
        kind: 'upscale',
        model_id: '__custom__',
        params: { [CREATIVITY_PARAM]: 5 },
      },
    ]);

    // Non-safetensors custom model paths are omitted from saved recipes.
    const unsafeCustom = buildRecipe({
      id: 'r2',
      name: 'Unsafe',
      settings: { ...settings, custom_model_path: '/models/legacy.pth' },
      catalog: snapshot.catalog,
      videoTask: 'upscale',
      restoring: false,
      usingTemporalVideo: false,
      imageFixes: [],
      activeQuality: 'custom',
      noRestoreModel: false,
    })!;
    expect(unsafeCustom.custom_model_path).toBe('');
  });

  it('builds a restore recipe with last fix as the restore stage and empty stages when noRestoreModel is true', () => {
    const snapshot = demoSnapshot();
    const fixes = [
      { fix: 'blur' as const, model_id: 'nafnet_gopro_deblur' },
      { fix: 'noise' as const, model_id: 'denoise_realplksr_1x', params: { strength: 0.4 } },
    ];
    const settings: UiSettings = {
      ...snapshot.settings,
      task: 'denoise',
      selected_model_id: 'denoise_realplksr_1x',
      output_scale: 4,
      target_size: { kind: 'long_edge', pixels: 2000 },
      fixes: ['blur', 'noise'],
      fix_stages: fixes,
    };

    const recipe = buildRecipe({
      id: 'restore-1',
      name: 'Restore two fixes',
      settings,
      catalog: snapshot.catalog,
      videoTask: 'upscale',
      restoring: true,
      usingTemporalVideo: false,
      imageFixes: fixes,
      activeQuality: 'best',
      noRestoreModel: false,
    })!;

    expect(recipe.output_scale).toBe(1);
    expect(recipe.target_size).toBeUndefined();
    expect(recipe.stages).toEqual([
      { kind: 'restore', model_id: 'nafnet_gopro_deblur', fix: 'blur' },
      {
        kind: 'restore',
        model_id: 'denoise_realplksr_1x',
        fix: 'noise',
        params: { strength: 0.4 },
      },
    ]);

    const emptyRestore = buildRecipe({
      id: 'restore-empty',
      name: 'Empty restore',
      settings: { ...settings, fix_stages: [], fixes: [] },
      catalog: snapshot.catalog,
      videoTask: 'upscale',
      restoring: true,
      usingTemporalVideo: false,
      imageFixes: [],
      activeQuality: 'quick',
      noRestoreModel: true,
    })!;
    expect(emptyRestore.stages).toEqual([]);
  });

  it('builds a temporal video recipe with video_task, video primary model, and computed slow motion', () => {
    const snapshot = demoSnapshot();
    const videoModel = available(snapshot.catalog.video_models).find(
      (m) => m.model_id !== 'frame_by_frame',
    )!;
    const settings: UiSettings = {
      ...snapshot.settings,
      task: 'video',
      video_task: 'upscale',
      selected_model_id: 'localsr_quick_x4_v1',
      selected_video_model_id: videoModel.model_id,
      output_scale: 2,
      video_interpolation: 'x2',
      video_slow_motion: true,
      fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
    };

    const temporal = buildRecipe({
      id: 'vid-1',
      name: 'Temporal',
      settings,
      catalog: snapshot.catalog,
      videoTask: 'upscale',
      restoring: false,
      usingTemporalVideo: true,
      imageFixes: settings.fix_stages,
      activeQuality: 'best',
      noRestoreModel: false,
    })!;

    expect(temporal.video_task).toBe('upscale');
    expect(temporal.video_slow_motion).toBe(false);
    expect(temporal.stages).toEqual([{ kind: 'video', model_id: videoModel.model_id }]);

    const frameByFrame = buildRecipe({
      id: 'vid-2',
      name: 'Frame by frame',
      settings: { ...settings, selected_video_model_id: 'frame_by_frame' },
      catalog: snapshot.catalog,
      videoTask: 'upscale',
      restoring: false,
      usingTemporalVideo: false,
      imageFixes: [],
      activeQuality: 'quick',
      noRestoreModel: false,
    })!;
    expect(frameByFrame.video_slow_motion).toBe(true);
    expect(frameByFrame.stages).toEqual([{ kind: 'video', model_id: 'localsr_quick_x4_v1' }]);
  });
});

describe('picksOfRecipe', () => {
  it('returns NO_PICKS for custom quality, empty task, or edit task', () => {
    const snapshot = demoSnapshot();
    expect(
      picksOfRecipe({
        applied: { ...snapshot.settings, task: 'upscale', quality: 'custom' },
        snapshot,
      }),
    ).toBe(NO_PICKS);
    expect(
      picksOfRecipe({
        applied: { ...snapshot.settings, task: '', quality: 'best' },
        snapshot,
      }),
    ).toBe(NO_PICKS);
    expect(
      picksOfRecipe({
        applied: { ...snapshot.settings, task: 'edit', quality: 'best' },
        snapshot,
      }),
    ).toBe(NO_PICKS);
  });

  it('records only models that differ from what quality chooses for fixes and upscaler', () => {
    const snapshot = demoSnapshot();
    const defaultNoise = chooseFixModel(snapshot, 'noise', 'quick', {})!;
    const otherNoise = available(snapshot.catalog.models).find(
      (m) => fitsFix(m, 'noise') && m.model_id !== defaultNoise.model_id,
    )!;
    const defaultUpscaler = choosePresetModel(snapshot, 'upscale', 'quick', 'photo', {})!;
    const otherUpscaler = available(snapshot.catalog.models).find(
      (m) => m.native_scale > 1 && m.model_id !== defaultUpscaler.model_id,
    )!;

    const matching: UiSettings = {
      ...snapshot.settings,
      task: 'upscale',
      quality: 'quick',
      content: 'photo',
      selected_model_id: defaultUpscaler.model_id,
      fix_stages: [{ fix: 'noise', model_id: defaultNoise.model_id }],
    };
    expect(picksOfRecipe({ applied: matching, snapshot })).toEqual(NO_PICKS);

    const differing: UiSettings = {
      ...matching,
      selected_model_id: otherUpscaler.model_id,
      fix_stages: [{ fix: 'noise', model_id: otherNoise.model_id }],
    };
    expect(picksOfRecipe({ applied: differing, snapshot })).toEqual({
      fixes: { noise: otherNoise.model_id },
      upscaler: otherUpscaler.model_id,
    });

    // Restore tasks never record an upscaler pick.
    const restoreDiffering: UiSettings = {
      ...differing,
      task: 'denoise',
    };
    expect(picksOfRecipe({ applied: restoreDiffering, snapshot })).toEqual({
      fixes: { noise: otherNoise.model_id },
    });
  });
});

describe('buildEditRecipe', () => {
  it('captures the six picture-deciding edit fields, omits speed when null, and excludes expert/hardware', () => {
    const snapshot = demoSnapshot();
    const settings: UiSettings = {
      ...snapshot.settings,
      task: 'edit',
      device_id: 'cuda:0',
      output_directory: '/tmp/out',
      edit_model_id: 'qwen_image_edit_2511_q4_k_m',
      edit_steps: 20,
      edit_max_dimension: 1024,
      edit_seed: 99,
      edit_text_encoder: 'cpu',
      edit_vae: 'cpu',
      edit_vram_limit_mb: 8192,
      edit_allow_any_size: true,
      edit_allow_over_minimum: true,
    };

    const withSpeed = buildEditRecipe({
      id: 'er-1',
      name: 'Sunset grade',
      settings,
      editPrompt: '\n warm evening light \t',
      editSpeedNow: 'full',
    });
    expect(withSpeed).toEqual({
      id: 'er-1',
      name: 'Sunset grade',
      task: 'edit',
      model_id: '',
      output_scale: 4,
      tile_size: 256,
      halo: 32,
      precision: 'fp32',
      safe_memory: false,
      output_format: 'png',
      edit_prompt: 'warm evening light',
      edit_model_id: 'qwen_image_edit_2511_q4_k_m',
      edit_speed: 'full',
      edit_steps: 20,
      edit_max_dimension: 1024,
      edit_seed: 99,
    });
    expect('edit_text_encoder' in withSpeed).toBe(false);
    expect('output_directory' in withSpeed).toBe(false);
    expect('device_id' in withSpeed).toBe(false);

    const withoutSpeed = buildEditRecipe({
      id: 'er-2',
      name: 'No addon',
      settings,
      editPrompt: 'clean dust',
      editSpeedNow: null,
    });
    expect('edit_speed' in withoutSpeed).toBe(false);
  });
});

describe('qualitySlot', () => {
  it('returns quick or best as-is and maps custom, empty, or undefined to best', () => {
    expect(qualitySlot('quick')).toBe('quick');
    expect(qualitySlot('best')).toBe('best');
    expect(qualitySlot('custom')).toBe('best');
    expect(qualitySlot('')).toBe('best');
    expect(qualitySlot(undefined)).toBe('best');
  });
});

describe('photo bit depth in recipes (W-07)', () => {
  it("an old recipe's output_bit_depth 16 reads as 16-bit", () => {
    const snapshot = demoSnapshot();
    const old16: Recipe = {
      id: 'legacy-16',
      name: 'Archive TIFF',
      task: 'upscale',
      quality: 'best',
      model_id: 'realplksr_nomoswebphoto_x4',
      output_scale: 4,
      tile_size: 256,
      halo: 32,
      precision: 'fp32',
      safe_memory: false,
      output_format: 'tif',
      output_bit_depth: 16,
      fixes: [],
      stages: [{ kind: 'upscale', model_id: 'realplksr_nomoswebphoto_x4' }],
    };

    const patch = recipeSettingsPatch(old16, snapshot, snapshot.settings);
    expect(patch.photo_bit_depth).toBe('16');
    const applied: UiSettings = { ...snapshot.settings, ...patch };
    expect(recipeMatches(old16, applied, snapshot.catalog)).toBe(true);
    expect(recipeMatches(old16, { ...applied, photo_bit_depth: 'auto' }, snapshot.catalog)).toBe(
      false,
    );
    expect(recipeMatches(old16, { ...applied, photo_bit_depth: '8' }, snapshot.catalog)).toBe(
      false,
    );
    expect(recipeDetails(old16, snapshot, snapshot.settings).output).toBe('TIFF · 16-bit');

    // buildRecipe stores photo_bit_depth only when it is not auto.
    const autoBuilt = buildRecipe({
      id: 'auto-1',
      name: 'Auto PNG',
      settings: {
        ...snapshot.settings,
        task: 'upscale',
        output_format: 'png',
        photo_bit_depth: 'auto',
      },
      catalog: snapshot.catalog,
      videoTask: 'upscale',
      restoring: false,
      usingTemporalVideo: false,
      imageFixes: [],
      activeQuality: 'quick',
      noRestoreModel: false,
    })!;
    expect(autoBuilt.photo_bit_depth).toBeUndefined();

    const eightBuilt = buildRecipe({
      id: 'eight-1',
      name: '8-bit TIFF',
      settings: {
        ...snapshot.settings,
        task: 'upscale',
        output_format: 'tif',
        photo_bit_depth: '8',
      },
      catalog: snapshot.catalog,
      videoTask: 'upscale',
      restoring: false,
      usingTemporalVideo: false,
      imageFixes: [],
      activeQuality: 'quick',
      noRestoreModel: false,
    })!;
    expect(eightBuilt.photo_bit_depth).toBe('8');

    const sixteenBuilt = buildRecipe({
      id: 'sixteen-1',
      name: '16-bit TIFF',
      settings: {
        ...snapshot.settings,
        task: 'upscale',
        output_format: 'tif',
        photo_bit_depth: '16',
      },
      catalog: snapshot.catalog,
      videoTask: 'upscale',
      restoring: false,
      usingTemporalVideo: false,
      imageFixes: [],
      activeQuality: 'quick',
      noRestoreModel: false,
    })!;
    expect(sixteenBuilt.photo_bit_depth).toBe('16');
  });
});
