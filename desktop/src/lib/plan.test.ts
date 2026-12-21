import { describe, expect, it } from 'vitest';
import { demoSnapshot } from './demo';
import type { CatalogModel, Recipe, UiSettings } from './types';
import { applyWorkerEnvelope } from './workerEvents';
import { chooseFixModel } from './fixStages';
import {
  choosePresetModel,
  displayName,
  fitFor,
  frameRateChange,
  isSlowMotionResult,
  resultFps,
  interpolationLabel,
  isStepModel,
  libraryModelsForTask,
  NOT_RAW_FORMAT,
  outputBitDepthFor,
  modelsAvailableBeyondSelection,
  modelsForTask,
  pendingDownloads,
  photoModel,
  photoModelRunsAt1x,
  presetDownload,
  resolvePlan,
  stepStagesReady,
  skipsUpscaleModel,
  supportsHdrPreservation,
  withKeptBytes,
} from './plan';
import { recipeFixStages, recipeMatches } from './recipes';
import { buildStartInput } from './startInput';

describe('isSlowMotionResult', () => {
  it('takes a finished result at least 1.5 times as long as its original', () => {
    const original = { duration_seconds: 10 };
    expect(isSlowMotionResult({ output_duration_seconds: 20 }, original)).toBe(true);
    expect(isSlowMotionResult({ output_duration_seconds: 15 }, original)).toBe(true);
    expect(isSlowMotionResult({ output_duration_seconds: 14.9 }, original)).toBe(false);
    expect(isSlowMotionResult({ output_duration_seconds: 20, partial: true }, original)).toBe(
      false,
    );
    expect(isSlowMotionResult({ output_duration_seconds: 20 }, { duration_seconds: 0 })).toBe(
      false,
    );
    expect(isSlowMotionResult(undefined, original)).toBe(false);
  });
});

describe('step models', () => {
  it('keeps the background and Dust & scratches models out of every model choice', () => {
    const snapshot = demoSnapshot();
    const byId = (id: string) => snapshot.catalog.models.find((model) => model.model_id === id)!;
    expect(isStepModel(byId('birefnet_general'))).toBe(true);
    expect(isStepModel(byId('migan'))).toBe(true);
    expect(isStepModel(byId('fbcnn_color'))).toBe(false);
    const ids = (models: { model_id: string }[]) => models.map((model) => model.model_id);
    for (const task of ['denoise', 'upscale'] as const) {
      expect(ids(modelsForTask(snapshot, task))).not.toContain('migan');
      expect(ids(libraryModelsForTask(snapshot.catalog.models, task, 'photo'))).not.toContain(
        'migan',
      );
    }
    expect(ids(modelsForTask(snapshot, 'denoise'))).toContain('fbcnn_color');
    expect(choosePresetModel(snapshot, 'denoise', 'best')?.model_id).not.toBe('migan');
  });
});

describe('Low light in the plan', () => {
  const lowStep = {
    step: 'lowlight',
    model_id: 'cidnet_lowlight',
    params: { lowlight_strength: 0.5 },
  };
  function lowSnapshot(installed: boolean) {
    // The demo's catalog objects are shared: work on a copy.
    const snapshot = structuredClone(demoSnapshot());
    snapshot.catalog.models.forEach((model) => (model.installed = true));
    snapshot.catalog.models.find((model) => model.model_id === 'cidnet_lowlight')!.installed =
      installed;
    return snapshot;
  }
  const settingsWith = (
    snapshot: ReturnType<typeof demoSnapshot>,
    steps: UiSettings['step_stages'],
  ): UiSettings => ({
    ...snapshot.settings,
    task: 'upscale',
    selected_model_id: 'span_photo_x4',
    output_scale: 4,
    fix_stages: [],
    step_stages: steps,
  });
  const options = { usingTemporalVideo: false, maskedSteps: ['repair'] };

  it('is a step model: in no choice and no Restore candidate list', () => {
    const snapshot = lowSnapshot(true);
    const model = snapshot.catalog.models.find((entry) => entry.model_id === 'cidnet_lowlight')!;
    expect(isStepModel(model)).toBe(true);
    const ids = (models: { model_id: string }[]) => models.map((entry) => entry.model_id);
    for (const task of ['denoise', 'upscale'] as const) {
      expect(ids(modelsForTask(snapshot, task))).not.toContain('cidnet_lowlight');
      expect(ids(libraryModelsForTask(snapshot.catalog.models, task, 'photo'))).not.toContain(
        'cidnet_lowlight',
      );
    }
  });

  it('treats the Faces model as a step model too', () => {
    const snapshot = lowSnapshot(true);
    const model = snapshot.catalog.models.find((entry) => entry.model_id === 'cidnet_lowlight')!;
    const faces = { ...model, model_id: 'face_stand_in', purposes: ['face_recovery'] };
    expect(isStepModel(faces)).toBe(true);
    expect(isStepModel({ ...faces, purposes: ['face'] })).toBe(false);
  });

  it('puts the stage after repair and before the background, with the model and its bytes', () => {
    const snapshot = lowSnapshot(false);
    const settings = settingsWith(snapshot, [
      { step: 'remove_background', model_id: 'birefnet_general' },
      lowStep,
      { step: 'repair' },
    ]);
    const plan = resolvePlan(snapshot, settings, options);
    expect(plan.slice(0, 3).map((stage) => stage.kind)).toEqual([
      'repair',
      'lowlight',
      'remove_background',
    ]);
    const low = plan[1];
    expect(low.role).toBe('step');
    expect(low.model?.model_id).toBe('cidnet_lowlight');
    expect(low.installed).toBe(false);
    expect(low.sizeBytes).toBe(7_920_332);
    expect(stepStagesReady(plan)).toBe(false);
    expect(pendingDownloads(plan).stages.map((stage) => stage.kind)).toContain('lowlight');
    expect(pendingDownloads(plan).left.cidnet_lowlight).toBe(7_920_332);
  });

  it('is ready once installed and counts no download', () => {
    const snapshot = lowSnapshot(true);
    const plan = resolvePlan(snapshot, settingsWith(snapshot, [lowStep]), options);
    expect(plan[0].kind).toBe('lowlight');
    expect(plan[0].installed).toBe(true);
    expect(stepStagesReady(plan)).toBe(true);
  });
});

describe('Reflections in the plan', () => {
  const entry = { step: 'dereflect', model_id: 'windowseat_q3' };
  function snapshotWith(installed: string[]) {
    const snapshot = structuredClone(demoSnapshot());
    snapshot.catalog.models.forEach((model) => (model.installed = true));
    for (const model of snapshot.edit.step_models!) {
      model.installed = installed.includes(model.model_id);
    }
    return snapshot;
  }
  const settingsWith = (
    snapshot: ReturnType<typeof demoSnapshot>,
    steps: UiSettings['step_stages'],
    patch: Partial<UiSettings> = {},
  ): UiSettings => ({
    ...snapshot.settings,
    task: 'upscale',
    selected_model_id: 'span_photo_x4',
    output_scale: 4,
    fix_stages: [],
    step_stages: steps,
    ...patch,
  });
  const optionsFor = (snapshot: ReturnType<typeof demoSnapshot>) => ({
    usingTemporalVideo: false,
    maskedSteps: ['repair'],
    features: ['image_repair', 'image_lowlight', 'image_dereflect'],
    stepModels: snapshot.edit.step_models,
  });

  it('puts the stage after repair and before Low light, with the size bundle and its bytes', () => {
    const snapshot = snapshotWith([]);
    const settings = settingsWith(snapshot, [
      { step: 'lowlight', model_id: 'cidnet_lowlight', params: { lowlight_strength: 0.5 } },
      entry,
      { step: 'repair' },
    ]);
    const plan = resolvePlan(snapshot, settings, optionsFor(snapshot));
    expect(plan.slice(0, 3).map((stage) => stage.kind)).toEqual([
      'repair',
      'dereflect',
      'lowlight',
    ]);
    const reflections = plan[1];
    expect(reflections.role).toBe('step');
    expect(reflections.label).toBe('Reflections');
    expect(reflections.editModel?.model_id).toBe('windowseat_q3');
    expect(reflections.installed).toBe(false);
    expect(reflections.canDownload).toBe(true);
    expect(reflections.sizeBytes).toBe(reflections.editModel!.total_size_bytes);
    expect(stepStagesReady(plan)).toBe(false);
  });

  it('counts the download once, and none once installed', () => {
    const snapshot = snapshotWith([]);
    const plan = resolvePlan(snapshot, settingsWith(snapshot, [entry]), optionsFor(snapshot));
    const pending = pendingDownloads(plan);
    expect(pending.stages.map((stage) => stage.kind)).toEqual(['dereflect']);
    expect(pending.bytes).toBe(plan[0].editModel!.total_size_bytes);
    const ready = snapshotWith(['windowseat_q3']);
    const done = resolvePlan(ready, settingsWith(ready, [entry]), optionsFor(ready));
    expect(done[0].installed).toBe(true);
    expect(stepStagesReady(done)).toBe(true);
    expect(pendingDownloads(done).stages).toEqual([]);
  });

  it('is a missing stage when the catalog has lost the size, and Start waits', () => {
    const snapshot = snapshotWith([]);
    const plan = resolvePlan(
      snapshot,
      settingsWith(snapshot, [{ step: 'dereflect', model_id: 'windowseat_gone' }]),
      optionsFor(snapshot),
    );
    expect(plan[0]).toMatchObject({ kind: 'dereflect', missing: true, installed: false });
    expect(stepStagesReady(plan)).toBe(false);
  });

  it('runs alone at Same size', () => {
    const snapshot = snapshotWith([]);
    const plan = resolvePlan(
      snapshot,
      settingsWith(snapshot, [entry], { output_scale: 1, task: 'denoise' }),
      optionsFor(snapshot),
    );
    expect(plan.map((stage) => stage.kind)).toEqual(['dereflect']);
  });
});

describe('Kandinsky ImageSR in the plan', () => {
  function kandinskySnapshot(installed: boolean) {
    const snapshot = structuredClone(demoSnapshot());
    for (const model of snapshot.catalog.photo_models ?? []) model.installed = installed;
    return snapshot;
  }
  const settingsFor = (
    snapshot: ReturnType<typeof demoSnapshot>,
    patch: Partial<UiSettings> = {},
  ): UiSettings => ({
    ...snapshot.settings,
    task: 'upscale',
    selected_model_id: 'kandinsky_imagesr_2_q8',
    output_scale: 2,
    fixes: [],
    fix_stages: [],
    ...patch,
  });
  const options = { usingTemporalVideo: false };

  it('lists both variants as photo bundles that run at the same size too', () => {
    const snapshot = kandinskySnapshot(false);
    const q8 = photoModel(snapshot, 'kandinsky_imagesr_2_q8')!;
    expect(q8.scales).toEqual([1, 2, 4]);
    expect(q8.parameters).toEqual(['creativity', 'fast_preview_decoder']);
    expect(q8.licenses?.map((part) => part.license_name)).toEqual(['MIT', 'Apache-2.0']);
    expect(photoModelRunsAt1x(q8)).toBe(true);
    expect(photoModel(snapshot, 'span_photo_x4')).toBeUndefined();
    expect(photoModelRunsAt1x(undefined)).toBe(false);
  });

  it('plans the bundle as the main row and downloads all of its files', () => {
    const snapshot = kandinskySnapshot(false);
    const plan = resolvePlan(snapshot, settingsFor(snapshot), options);
    expect(plan).toHaveLength(1);
    expect(plan[0]).toEqual(
      expect.objectContaining({ kind: 'upscale', role: 'primary', label: 'Upscale ×2' }),
    );
    expect(plan[0].photoModel?.model_id).toBe('kandinsky_imagesr_2_q8');
    expect(plan[0].sizeBytes).toBe(4_243_504_000 + 167_666_902);
    expect(pendingDownloads(plan).left).toEqual({
      kandinsky_imagesr_2_q8: 4_243_504_000 + 167_666_902,
    });
  });

  it('is ready once installed, also at 1×', () => {
    const snapshot = kandinskySnapshot(true);
    const plan = resolvePlan(snapshot, settingsFor(snapshot, { output_scale: 1 }), options);
    expect(plan[0]).toEqual(
      expect.objectContaining({ label: 'Upscale ×1', installed: true, sizeBytes: 0 }),
    );
    expect(pendingDownloads(plan).stages).toEqual([]);
  });

  it('sends its creativity in Upscale only', () => {
    const snapshot = kandinskySnapshot(true);
    const start = (patch: Partial<UiSettings>) =>
      buildStartInput(settingsFor(snapshot, patch), {
        mediaIds: ['m'],
        task: (patch.task ?? 'upscale') as 'upscale',
        batchMode: false,
        hasAudio: true,
      });
    expect(start({ primary_params: { creativity: 6 } }).primary_params).toEqual({ creativity: 6 });
    expect(start({}).primary_params).toBeUndefined();
    expect(start({ primary_params: {} }).primary_params).toBeUndefined();
    expect(
      start({ task: 'denoise', primary_params: { creativity: 6 } }).primary_params,
    ).toBeUndefined();
  });
});

describe('DNG output in the plan', () => {
  it('is 16-bit, whatever the setting says, and stays 16-bit when a step turns it into a PNG', () => {
    expect(outputBitDepthFor('dng', 'dng', 8)).toBe(16);
    expect(outputBitDepthFor('dng', 'dng', 16)).toBe(16);
    expect(outputBitDepthFor('dng', 'png', 16)).toBe(16);
    expect(outputBitDepthFor('dng', 'png', 8)).toBe(16);
    expect(outputBitDepthFor('tif', 'tif', 16)).toBe(16);
    expect(outputBitDepthFor('png', 'png', 8)).toBe(8);
    expect(NOT_RAW_FORMAT).toBe('tif');
  });

  it('sends a DNG at 16 bits and leaves every other format at the chosen depth', () => {
    const snapshot = structuredClone(demoSnapshot());
    const start = (output_format: UiSettings['output_format'], depth: 8 | 16 = 8) =>
      buildStartInput(
        { ...snapshot.settings, task: 'upscale', output_format, output_bit_depth: depth },
        { mediaIds: ['m'], task: 'upscale', batchMode: false, hasAudio: true },
      );
    expect(start('dng')).toMatchObject({ output_format: 'dng', output_bit_depth: 16 });
    expect(start('png')).toMatchObject({ output_format: 'png', output_bit_depth: 8 });
    expect(start('tif', 16)).toMatchObject({ output_format: 'tif', output_bit_depth: 16 });
  });
});

describe('model library resolution', () => {
  it('resolves Quick and Best by content and honours a pinned slot', () => {
    const snapshot = demoSnapshot();
    expect(choosePresetModel(snapshot, 'upscale', 'best', 'illustration')?.model_id).toBe(
      'esrgan_hfa2k_x4',
    );
    expect(choosePresetModel(snapshot, 'upscale', 'quick', 'illustration')?.model_id).toBe(
      'realesrgan_x4plus_anime_6b',
    );
    // Film S/M and Old Video S/M are held back until their blind tests: both use the photo models.
    for (const content of ['film', 'old_video'] as const) {
      for (const quality of ['quick', 'best'] as const) {
        expect(choosePresetModel(snapshot, 'upscale', quality, content)?.model_id).toBe(
          choosePresetModel(snapshot, 'upscale', quality, 'photo')?.model_id,
        );
      }
    }
    expect(
      choosePresetModel(snapshot, 'upscale', 'best', 'illustration', {
        'upscale/illustration/best': 'realplksr_hfa2k_anime_x4',
      })?.model_id,
    ).toBe('realplksr_hfa2k_anime_x4');
    expect(
      choosePresetModel(snapshot, 'upscale', 'best', 'photo', {
        'upscale/photo/best': 'hat_l_x4_imagenet',
      })?.model_id,
    ).toBe('hat_l_x4_imagenet');
    // A pin naming a model that is not a candidate for the task is ignored.
    expect(
      choosePresetModel(snapshot, 'upscale', 'best', 'photo', {
        'upscale/photo/best': 'fbcnn_color',
      })?.model_id,
    ).toBe('realplksr_nomoswebphoto_x4');
  });

  it('never lets Quick or Best pick a checkpoint with unresolved rights', () => {
    const snapshot = demoSnapshot();
    const best = snapshot.catalog.models.find(
      (model) => model.model_id === 'realplksr_nomoswebphoto_x4',
    )!;
    snapshot.catalog.models.push({
      ...best,
      model_id: 'tempting_unverified_x4',
      quality_tier: 4,
      size_bytes: best.size_bytes + 1,
      commercial_use_allowed: null,
      rights_status: 'unresolved',
      support_tier: 'labs',
    });
    expect(choosePresetModel(snapshot, 'upscale', 'best')?.model_id).toBe(
      'realplksr_nomoswebphoto_x4',
    );
  });

  it('maps fix chips to restoration checkpoints by quality', () => {
    const snapshot = demoSnapshot();
    expect(chooseFixModel(snapshot, 'jpeg', 'best')?.model_id).toBe('fbcnn_color');
    expect(chooseFixModel(snapshot, 'blur', 'quick')?.model_id).toBe('nafnet_gopro_deblur');
    expect(chooseFixModel(snapshot, 'blur', 'best')?.model_id).toBe('nafnet_gopro_deblur');
    expect(chooseFixModel(snapshot, 'noise', 'quick')?.model_id).toBe('denoise_realplksr_1x');
    // Best noise picks SCUNet on every device (GD-3 b1 + 13 Dec real-photo check).
    expect(chooseFixModel(snapshot, 'noise', 'best')?.model_id).toBe('scunet_color_real_psnr');
  });

  it('reads a remembered fix model first, but only one that fits that problem', () => {
    const snapshot = demoSnapshot();
    const pins = { 'fix/noise/best': 'nafnet_sidd_width64' };
    expect(chooseFixModel(snapshot, 'noise', 'best', pins)?.model_id).toBe('nafnet_sidd_width64');
    // Quick keeps its own default; the choice was made for Best.
    expect(chooseFixModel(snapshot, 'noise', 'quick', pins)?.model_id).toBe('denoise_realplksr_1x');
    // A pin naming no model, a model for another problem, or an upscaler falls back.
    for (const id of ['gone', 'fbcnn_color', 'span_photo_x4']) {
      expect(chooseFixModel(snapshot, 'noise', 'best', { 'fix/noise/best': id })?.model_id).toBe(
        'scunet_color_real_psnr',
      );
    }
    const nafnet = snapshot.catalog.models.find(
      (model) => model.model_id === 'nafnet_sidd_width64',
    )!;
    nafnet.commercial_use_allowed = false;
    expect(chooseFixModel(snapshot, 'noise', 'best', pins)?.model_id).toBe(
      'scunet_color_real_psnr',
    );
    // Kept out of the automatic choice, but the user chose it.
    nafnet.commercial_use_allowed = true;
    nafnet.preset_eligible = false;
    expect(chooseFixModel(snapshot, 'noise', 'best', pins)?.model_id).toBe('nafnet_sidd_width64');
  });

  it('every fix chip has a model in the bundled catalog for Quick and Best', () => {
    // The plan has no row for a fix without a model, so the catalog must never lose one.
    const snapshot = demoSnapshot();
    for (const fix of ['noise', 'jpeg', 'blur', 'colour'] as const) {
      for (const quality of ['quick', 'best'] as const) {
        expect(chooseFixModel(snapshot, fix, quality)).toBeTruthy();
      }
    }
  });

  it('picks the expected bundled defaults for every fix in Quick and Best', () => {
    const snapshot = demoSnapshot();
    expect(chooseFixModel(snapshot, 'noise', 'quick')?.model_id).toBe('denoise_realplksr_1x');
    // Best noise picks SCUNet on every device (GD-3 b1 + 13 Dec real-photo check).
    expect(chooseFixModel(snapshot, 'noise', 'best')?.model_id).toBe('scunet_color_real_psnr');
    for (const quality of ['quick', 'best'] as const) {
      expect(chooseFixModel(snapshot, 'blur', quality)?.model_id).toBe('nafnet_gopro_deblur');
      expect(
        chooseFixModel(snapshot, 'blur', quality, {
          [`fix/blur/${quality}`]: 'nafnet_reds_deblur',
        })?.model_id,
      ).toBe('nafnet_reds_deblur');
      expect(chooseFixModel(snapshot, 'jpeg', quality)?.model_id).toBe('fbcnn_color');
      expect(chooseFixModel(snapshot, 'colour', quality)?.model_id).toBe('ddcolor_modelscope');
    }
  });

  it('no fix model needs a licence acceptance or the library would offer no way to accept it', () => {
    const snapshot = demoSnapshot();
    const gated = snapshot.catalog.models.filter(
      (model) =>
        model.terms_acceptance_required &&
        (model.native_scale === 1 || model.automated_download_allowed),
    );
    expect(gated.map((model) => model.model_id)).toEqual([]);
  });

  it('names the fix row after the problem and marks a remembered choice', () => {
    const snapshot = demoSnapshot();
    const settings = {
      ...snapshot.settings,
      task: 'upscale' as const,
      quality: 'best' as const,
      fixes: ['noise' as const],
      selected_model_id: 'span_photo_x4',
      fix_stages: [{ fix: 'noise' as const, model_id: 'scunet_color_real_psnr' }],
      preset_pins: {},
    };
    const options = { usingTemporalVideo: false };
    let [fix, upscale] = resolvePlan(snapshot, settings, options);
    expect([fix.role, fix.fix, fix.label, fix.remembered]).toEqual([
      'fix',
      'noise',
      'Fix noise',
      false,
    ]);
    expect(upscale.role).toBe('primary');
    [fix] = resolvePlan(
      snapshot,
      { ...settings, preset_pins: { 'fix/noise/best': 'scunet_color_real_psnr' } },
      options,
    );
    expect(fix.remembered).toBe(true);
    // The pin is for Quick, this job is Best: not this job's remembered choice.
    [fix] = resolvePlan(
      snapshot,
      { ...settings, preset_pins: { 'fix/noise/quick': 'scunet_color_real_psnr' } },
      options,
    );
    expect(fix.remembered).toBe(false);
    // A recipe saved before chips existed: the model fixes one problem, so that is the label.
    [fix] = resolvePlan(
      snapshot,
      { ...settings, fixes: [], fix_stages: [{ fix: 'jpeg' as const, model_id: 'fbcnn_color' }] },
      options,
    );
    expect([fix.fix, fix.label]).toEqual(['jpeg', 'Fix JPEG']);
    // At Same size the primary row is named after its last fix; the active chip marks it remembered.
    const [restore] = resolvePlan(
      snapshot,
      {
        ...settings,
        task: 'denoise',
        selected_model_id: 'scunet_color_real_psnr',
        fix_stages: [{ fix: 'noise', model_id: 'scunet_color_real_psnr' }],
        preset_pins: { 'fix/noise/best': 'scunet_color_real_psnr' },
      },
      options,
    );
    expect([restore.role, restore.fix, restore.label, restore.remembered]).toEqual([
      'primary',
      'noise',
      'Fix noise',
      true,
    ]);
  });

  it('counts fix downloads in presetDownload and drops the hidden default at Same size', () => {
    const snapshot = demoSnapshot();
    const ui: UiSettings = {
      ...snapshot.settings,
      task: 'upscale',
      content: 'photo',
      output_scale: 4,
      fix_stages: [
        { fix: 'noise', model_id: 'denoise_realplksr_1x' },
        { fix: 'blur', model_id: 'nafnet_gopro_deblur' },
      ],
      fixes: ['noise', 'blur'],
      preset_pins: {},
    };
    expect(presetDownload('quick', snapshot, ui)).toBe('304 MB download');

    snapshot.catalog.models.find((m) => m.model_id === 'localsr_quick_x4_v1')!.installed = true;
    expect(presetDownload('quick', snapshot, ui)).toBe('301 MB download');
    // Best noise defaults to SCUNet (72 MB) instead of NAFNet SIDD (464 MB).
    expect(presetDownload('best', snapshot, ui)).toBe('373 MB download');

    const sameSize = { ...ui, task: 'denoise' as const, output_scale: 1 };
    expect(presetDownload('quick', snapshot, sameSize)).toBe('301 MB download');
    expect(presetDownload('best', snapshot, sameSize)).toBe('344 MB download');

    const noFixSameSize = { ...sameSize, fix_stages: [], fixes: [] };
    expect(presetDownload('quick', snapshot, noFixSameSize)).toBe('');
    expect(presetDownload('best', snapshot, noFixSameSize)).toBe('');

    const pinnedNoise = {
      ...sameSize,
      fix_stages: [{ fix: 'noise' as const, model_id: 'nafnet_sidd_width64' }],
      fixes: ['noise' as const],
      preset_pins: { 'fix/noise/quick': 'nafnet_sidd_width64' },
    };
    expect(presetDownload('quick', snapshot, pinnedNoise)).toBe('464 MB download');
    expect(presetDownload('best', snapshot, pinnedNoise)).toBe('72 MB download');
  });

  it('labels Same size plan rows by fix, Fix for own file, Colour for colour, and omits a catalog primary without fixes', () => {
    const snapshot = demoSnapshot();
    const options = { usingTemporalVideo: false };
    const twoFixes = resolvePlan(
      snapshot,
      {
        ...snapshot.settings,
        task: 'denoise',
        output_scale: 1,
        selected_model_id: 'denoise_realplksr_1x',
        fix_stages: [
          { fix: 'blur', model_id: 'nafnet_gopro_deblur' },
          { fix: 'noise', model_id: 'denoise_realplksr_1x' },
        ],
        fixes: ['blur', 'noise'],
      },
      options,
    );
    expect(twoFixes.map((s) => [s.label, s.role, s.kind])).toEqual([
      ['Fix blur', 'fix', 'restore'],
      ['Fix noise', 'primary', 'restore'],
    ]);
    expect(twoFixes.some((s) => s.label === 'Restore')).toBe(false);

    const ownFile = resolvePlan(
      snapshot,
      {
        ...snapshot.settings,
        task: 'denoise',
        output_scale: 1,
        selected_model_id: '__custom__',
        custom_model_path: '/models/own.safetensors',
        fix_stages: [],
        fixes: [],
      },
      options,
    );
    expect(ownFile.map((s) => [s.label, s.role, s.kind])).toEqual([['Fix', 'primary', 'restore']]);

    const noFixCatalog = resolvePlan(
      snapshot,
      {
        ...snapshot.settings,
        task: 'denoise',
        output_scale: 1,
        selected_model_id: 'denoise_realplksr_1x',
        fix_stages: [],
        fixes: [],
      },
      options,
    );
    expect(noFixCatalog).toEqual([]);

    const colourLast = resolvePlan(
      snapshot,
      {
        ...snapshot.settings,
        task: 'denoise',
        output_scale: 1,
        selected_model_id: 'ddcolor_modelscope',
        fix_stages: [{ fix: 'colour', model_id: 'ddcolor_modelscope' }],
        fixes: ['colour'],
      },
      options,
    );
    expect(colourLast.map((s) => [s.label, s.role])).toEqual([['Colour', 'primary']]);
  });

  it("keeps a finished job's note, such as a skipped fix, on the status line", () => {
    let snapshot = demoSnapshot();
    snapshot = applyWorkerEnvelope(snapshot, {
      type: 'job_completed',
      data: {
        job_id: 'job',
        output_path: '/out.png',
        notes: 'The fix before upscaling was skipped.',
      },
    });
    expect(snapshot.runtime.status_title).toBe('Complete');
    expect(snapshot.runtime.status_detail).toBe('The fix before upscaling was skipped.');
    snapshot = applyWorkerEnvelope(snapshot, {
      type: 'job_completed',
      data: { job_id: 'job', output_path: '/out.png' },
    });
    expect(snapshot.runtime.status_detail).toBe('Saved.');
  });

  it('never picks a fix model that is kept out of the presets', () => {
    const snapshot = demoSnapshot();
    snapshot.catalog.models.find((model) => model.model_id === 'fbcnn_color')!.preset_eligible =
      false;
    expect(chooseFixModel(snapshot, 'jpeg', 'best')?.model_id).not.toBe('fbcnn_color');
  });

  it('lists the stages a job will run and what still needs downloading', () => {
    const snapshot = demoSnapshot();
    snapshot.settings.task = 'upscale';
    snapshot.settings.fix_stages = [{ fix: 'jpeg' as const, model_id: 'fbcnn_color' }];
    snapshot.settings.selected_model_id = 'realplksr_nomoswebphoto_x4';
    snapshot.catalog.models.find(
      (model) => model.model_id === 'realplksr_nomoswebphoto_x4',
    )!.installed = true;
    const plan = resolvePlan(snapshot, snapshot.settings, { usingTemporalVideo: false });
    expect(plan.map((stage) => stage.kind)).toEqual(['deblock', 'upscale']);
    expect(plan[0].canDownload).toBe(true);
    expect(plan[1].installed).toBe(true);
    const pending = pendingDownloads(plan);
    expect(pending.stages.map((stage) => stage.model?.model_id)).toEqual(['fbcnn_color']);
    expect(pending.bytes).toBe(plan[0].model!.size_bytes);
  });

  it('adds frame interpolation to a frame-by-frame video plan in the order it runs', () => {
    const snapshot = demoSnapshot();
    const settings = {
      ...snapshot.settings,
      task: 'video' as const,
      selected_model_id: 'span_photo_x4',
      video_interpolation: 'fps60' as const,
      video_interpolation_order: 'after_upscale' as const,
    };
    const options = { usingTemporalVideo: false };
    let plan = resolvePlan(snapshot, settings, options);
    expect(plan.map((stage) => stage.kind)).toEqual(['upscale', 'interpolate']);
    const interpolate = plan[1];
    expect(interpolate.label).toBe('Interpolate to 60 fps');
    expect(interpolate.interpolationModel?.model_id).toBe('rife_4_26');
    expect(interpolate.canDownload).toBe(true);
    expect(interpolate.sizeBytes).toBe(24_636_301);
    expect(pendingDownloads(plan).stages).toContain(interpolate);

    plan = resolvePlan(
      snapshot,
      { ...settings, video_interpolation_order: 'before_upscale' },
      options,
    );
    expect(plan.map((stage) => stage.kind)).toEqual(['interpolate', 'upscale']);
    for (const changed of [
      { video_interpolation: 'off' as const },
      { video_interpolation: undefined },
      { task: 'upscale' as const },
    ]) {
      expect(
        resolvePlan(snapshot, { ...settings, ...changed }, options).map((s) => s.kind),
      ).toEqual(['upscale']);
    }
    expect(
      resolvePlan(snapshot, settings, { ...options, usingTemporalVideo: true }).some(
        (stage) => stage.kind === 'interpolate',
      ),
    ).toBe(false);
  });

  it('names interpolation targets and the frame rate they produce', () => {
    expect(interpolationLabel('x2')).toBe('Interpolate 2×');
    expect(interpolationLabel('x4')).toBe('Interpolate 4×');
    expect(interpolationLabel('fps120')).toBe('Interpolate to 120 fps');
    expect(resultFps('x2', 24)).toBe(48);
    expect(resultFps('fps60', 59.94)).toBe(59.94);
    expect(resultFps('fps60', 0)).toBeNull();
    expect(frameRateChange('x2', 29.97)).toBe('29.97 → 59.94 fps');
    expect(frameRateChange('fps60', 23.976)).toBe('23.976 → 60 fps');
    expect(frameRateChange('fps60', 59.94)).toBe('Already 59.94 fps · kept as it is');
    expect(frameRateChange('fps60', 0)).toBe('');
  });

  it('leaves Clean up audio out of the plan and the start input for slow motion', () => {
    const snapshot = demoSnapshot();
    const settings: UiSettings = {
      ...snapshot.settings,
      task: 'video',
      selected_model_id: 'span_photo_x4',
      selected_video_model_id: 'frame_by_frame',
      video_interpolation: 'x2',
      video_slow_motion: true,
      video_clean_audio: true,
    };
    const options = { usingTemporalVideo: false, hasAudio: true };
    const start = { mediaIds: ['m'], task: 'video' as const, batchMode: false };
    expect(resolvePlan(snapshot, settings, options).map((stage) => stage.kind)).toEqual([
      'upscale',
      'interpolate',
    ]);
    const input = buildStartInput(settings, start);
    expect(input.video_slow_motion).toBe(true);
    expect(input.video_clean_audio).toBe(false);

    // Only 2x and 4x count; any other target runs at normal speed with its sound.
    const sixty = { ...settings, video_interpolation: 'fps60' as const };
    expect(resolvePlan(snapshot, sixty, options).map((stage) => stage.kind)).toEqual([
      'audio_denoise',
      'upscale',
      'interpolate',
    ]);
    expect(buildStartInput(sixty, start).video_slow_motion).toBe(false);
    expect(buildStartInput(sixty, start).video_clean_audio).toBe(true);
    expect(
      buildStartInput({ ...settings, video_slow_motion: false }, start).video_clean_audio,
    ).toBe(true);
  });

  it('adds Clean up audio with its pending download only for videos with audio', () => {
    const snapshot = demoSnapshot();
    const audioModel = snapshot.catalog.audio_models?.[0];
    expect(audioModel?.model_id).toBe('deepfilternet3');
    if (audioModel) audioModel.installed = false;
    const upscaler = snapshot.catalog.models.find((m) => m.model_id === 'span_photo_x4');
    if (upscaler) upscaler.installed = true;
    const settings: UiSettings = {
      ...snapshot.settings,
      task: 'video',
      selected_model_id: 'span_photo_x4',
      selected_video_model_id: 'frame_by_frame',
      video_clean_audio: true,
    };
    const options = { usingTemporalVideo: false, hasAudio: true };

    const plan = resolvePlan(snapshot, settings, options);
    expect(plan.map((stage) => stage.kind)).toEqual(['audio_denoise', 'upscale']);
    const audioStage = plan[0];
    expect(audioStage.audioModel?.model_id).toBe('deepfilternet3');
    expect(audioStage.canDownload).toBe(true);
    expect(audioStage.sizeBytes).toBe(7_983_136);
    expect(pendingDownloads(plan).stages).toEqual([audioStage]);

    expect(
      resolvePlan(snapshot, settings, { ...options, hasAudio: false }).map((s) => s.kind),
    ).toEqual(['upscale']);
    expect(
      resolvePlan(snapshot, { ...settings, video_clean_audio: false }, options).map((s) => s.kind),
    ).toEqual(['upscale']);
    expect(
      resolvePlan(snapshot, { ...settings, task: 'upscale' }, options).map((s) => s.kind),
    ).toEqual(['upscale']);

    // Selecting DPDFNet drives the audio_denoise stage and its pending download.
    const dpdf = snapshot.catalog.audio_models?.find((m) => m.model_id === 'dpdfnet8_48khz_hr');
    expect(dpdf).toBeDefined();
    if (dpdf) dpdf.installed = false;
    const dpdfPlan = resolvePlan(
      snapshot,
      { ...settings, video_audio_model: 'dpdfnet8_48khz_hr' },
      options,
    );
    expect(dpdfPlan[0].audioModel?.model_id).toBe('dpdfnet8_48khz_hr');
    expect(dpdfPlan[0].sizeBytes).toBe(14_857_107);
    expect(pendingDownloads(dpdfPlan).stages).toEqual([dpdfPlan[0]]);

    // Unknown ids fall back to the catalog default.
    expect(
      resolvePlan(snapshot, { ...settings, video_audio_model: 'unknown_id' }, options)[0].audioModel
        ?.model_id,
    ).toBe('deepfilternet3');
  });

  it('judges hardware fit against the device memory', () => {
    const device = {
      id: 'mps',
      type: 'mps',
      name: 'Apple GPU',
      total_memory: 8 * 1024 ** 3,
      free_memory: 4 * 1024 ** 3,
      supports_fp16: true,
      is_integrated: true,
      recommended_tile_sizes: [64],
    };
    expect(fitFor({ vram_estimate_mb: 1200 }, device)).toBe('runs');
    expect(fitFor({ vram_estimate_mb: 6000 }, device)).toBe('heavy');
    expect(fitFor({ vram_estimate_mb: 9000 }, device)).toBe('too_heavy');
    expect(fitFor({ vram_estimate_mb: 0 }, device)).toBe('unknown');
    expect(fitFor({ vram_estimate_mb: 1200 }, undefined)).toBe('unknown');
  });

  it('shortens catalog names for the library rows', () => {
    expect(displayName({ name: 'RealPLKSR 4x NomosWebPhoto — Best' })).toBe(
      'RealPLKSR ×4 NomosWebPhoto',
    );
    expect(displayName({ name: 'HAT-L ×4 ImageNet — Large' })).toBe('HAT-L ×4 ImageNet');
    expect(displayName({ name: 'x', display_name: 'Given' })).toBe('Given');
  });

  it('includes the Colour fix for video Restore and Restore first', () => {
    const snapshot = demoSnapshot();
    const settings = {
      ...snapshot.settings,
      task: 'video' as const,
      video_task: 'denoise' as const,
      selected_video_model_id: 'frame_by_frame',
      selected_model_id: 'ddcolor_modelscope',
      fix_stages: [{ fix: 'colour' as const, model_id: 'ddcolor_modelscope' }],
      fixes: ['colour' as const],
    };
    const options = { usingTemporalVideo: false };
    const recipe: Recipe = {
      id: 'colour-video',
      name: 'Colour video',
      task: 'video',
      video_task: 'denoise',
      quality: 'custom',
      model_id: 'ddcolor_modelscope',
      video_model_id: 'frame_by_frame',
      output_scale: 1,
      fixes: ['colour'],
      stages: [{ kind: 'restore', model_id: 'ddcolor_modelscope', fix: 'colour' }],
    } as Recipe;
    expect(recipeFixStages(recipe, snapshot.catalog)).toEqual(settings.fix_stages);
    expect(resolvePlan(snapshot, settings, options).some((stage) => stage.fix === 'colour')).toBe(
      true,
    );
    expect(
      resolvePlan(
        snapshot,
        { ...settings, video_task: 'upscale', selected_model_id: 'span_photo_x4' },
        options,
      ).some((stage) => stage.fix === 'colour'),
    ).toBe(true);
  });

  it('resolves video restore, video fix-first stages, and video recipes', () => {
    const snapshot = demoSnapshot();
    const restoreSettings = {
      ...snapshot.settings,
      task: 'video' as const,
      video_task: 'denoise' as const,
      selected_video_model_id: 'frame_by_frame',
      output_scale: 1,
      halo: 16,
      precision: 'fp32' as const,
      safe_memory: true,
      enable_face_model: false,
      quality: 'custom' as const,
      selected_model_id: 'scunet_color_real_psnr',
      fix_stages: [
        { fix: 'jpeg' as const, model_id: 'fbcnn_color' },
        { fix: 'noise' as const, model_id: 'scunet_color_real_psnr' },
      ],
      fixes: ['jpeg' as const, 'noise' as const],
    };
    const options = { usingTemporalVideo: false };
    const plan = resolvePlan(snapshot, restoreSettings, options);
    expect(plan.map((s) => [s.kind, s.role, s.model?.model_id])).toEqual([
      ['deblock', 'fix', 'fbcnn_color'],
      ['restore', 'primary', 'scunet_color_real_psnr'],
    ]);
    expect(supportsHdrPreservation(restoreSettings, snapshot.catalog)).toBe(false);

    const upscaleWithFixes = {
      ...snapshot.settings,
      task: 'video' as const,
      video_task: 'upscale' as const,
      selected_model_id: 'span_photo_x4',
      fix_stages: [{ fix: 'blur' as const, model_id: 'nafnet_gopro_deblur' }],
      fixes: ['blur' as const],
      video_interpolation: 'x2' as const,
      video_interpolation_order: 'after_upscale' as const,
    };
    expect(resolvePlan(snapshot, upscaleWithFixes, options).map((s) => s.kind)).toEqual([
      'restore',
      'upscale',
      'interpolate',
    ]);

    const videoModel = snapshot.catalog.video_models.find((m) => m.model_id === 'flashvsr_v11')!;
    const temporalSettings = {
      ...snapshot.settings,
      task: 'video' as const,
      video_task: 'upscale' as const,
      selected_video_model_id: videoModel.model_id,
      output_scale: 4,
      video_target_resolution: 0,
      fix_stages: [{ fix: 'blur' as const, model_id: 'nafnet_gopro_deblur' }],
      fixes: ['blur' as const],
    };
    const temporalPlan = resolvePlan(snapshot, temporalSettings, {
      usingTemporalVideo: true,
      selectedVideoModel: videoModel,
    });
    expect(temporalPlan.map((s) => [s.kind, s.role, s.label])).toEqual([
      ['video', 'primary', 'Upscale ×4'],
    ]);
    expect(
      resolvePlan(
        snapshot,
        { ...temporalSettings, video_target_resolution: 720 },
        { usingTemporalVideo: true, selectedVideoModel: videoModel },
      ).map((s) => [s.kind, s.role, s.label]),
    ).toEqual([['video', 'primary', 'Upscale']]);

    const restoreRecipe: Recipe = {
      id: 'vr1',
      name: 'Clean video',
      task: 'video' as const,
      video_task: 'denoise' as const,
      quality: 'custom' as const,
      model_id: 'scunet_color_real_psnr',
      video_model_id: 'frame_by_frame',
      output_scale: 1,
      tile_size: restoreSettings.tile_size,
      halo: 16,
      precision: 'fp32' as const,
      safe_memory: true,
      fixes: ['jpeg' as const, 'noise' as const],
      stages: [
        { kind: 'deblock', model_id: 'fbcnn_color', fix: 'jpeg' as const },
        { kind: 'restore', model_id: 'scunet_color_real_psnr', fix: 'noise' as const },
      ],
      output_format: 'png',
    };
    expect(recipeFixStages(restoreRecipe, snapshot.catalog)).toEqual([
      { fix: 'jpeg', model_id: 'fbcnn_color' },
      { fix: 'noise', model_id: 'scunet_color_real_psnr' },
    ]);
    expect(recipeMatches(restoreRecipe, restoreSettings, snapshot.catalog)).toBe(true);
    // A non-Restore recipe saved at 1× is treated as Restore.
    expect(
      recipeMatches({ ...restoreRecipe, video_task: 'upscale' }, restoreSettings, snapshot.catalog),
    ).toBe(true);
    expect(
      recipeMatches(
        { ...restoreRecipe, video_task: 'upscale', output_scale: 4 },
        restoreSettings,
        snapshot.catalog,
      ),
    ).toBe(false);
    // A recipe saved with the old Faces step (fixes, stage and its fields) still matches when
    // applied without it.
    expect(
      recipeMatches(
        {
          id: 'r-face',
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
          fixes: ['faces'],
          stages: [
            { kind: 'upscale', model_id: 'hat_s_x4' },
            { kind: 'face_restore', model_id: 'a_face_model', fidelity: 0.7 },
          ],
        } as unknown as Recipe,
        {
          ...snapshot.settings,
          task: 'upscale',
          quality: 'custom',
          selected_model_id: 'hat_s_x4',
          output_scale: 4,
          tile_size: 256,
          halo: 32,
          precision: 'fp32',
          safe_memory: true,
          fixes: [],
          fix_stages: [],
        },
        snapshot.catalog,
      ),
    ).toBe(true);
  });

  it('omits the restore stage in no-chip video Restore and removes 1× from Upscale', () => {
    const snapshot = demoSnapshot();
    const upscaleAt1: UiSettings = {
      ...snapshot.settings,
      task: 'video',
      video_task: 'upscale',
      selected_video_model_id: 'frame_by_frame',
      selected_model_id: 'hat_l_x4_imagenet',
      output_scale: 1,
    };
    expect(skipsUpscaleModel(upscaleAt1)).toBe(false);

    const noChipVideoRestore: UiSettings = {
      ...snapshot.settings,
      task: 'video',
      video_task: 'denoise',
      selected_video_model_id: 'frame_by_frame',
      selected_model_id: '',
      output_scale: 1,
      fix_stages: [],
      fixes: [],
      deflicker: true,
      video_interpolation: 'x2',
      video_clean_audio: true,
    };
    expect(choosePresetModel(snapshot, 'video', 'quick', 'photo', {}, 'denoise')).toBeUndefined();
    expect(choosePresetModel(snapshot, 'denoise', 'quick', 'photo')).toBeTruthy();

    const plan = resolvePlan(snapshot, noChipVideoRestore, {
      usingTemporalVideo: false,
      hasAudio: true,
    });
    expect(plan.map((stage) => stage.kind)).toEqual(['audio_denoise', 'deflicker', 'interpolate']);
  });

  it('places the deflicker stage after primary and before after-upscale interpolation, and omits it on SeedVR2 or photos', () => {
    const snapshot = demoSnapshot();
    const baseVideo: UiSettings = {
      ...snapshot.settings,
      task: 'video',
      video_task: 'upscale',
      selected_video_model_id: 'frame_by_frame',
      selected_model_id: 'span_photo_x4',
      output_scale: 4,
      deflicker: true,
      video_interpolation: 'x2',
      video_interpolation_order: 'after_upscale',
    };
    const options = { usingTemporalVideo: false };
    const afterPlan = resolvePlan(snapshot, baseVideo, options);
    expect(afterPlan.map((stage) => stage.kind)).toEqual(['upscale', 'deflicker', 'interpolate']);
    expect(afterPlan[1]).toEqual({
      kind: 'deflicker',
      role: 'step',
      label: 'De-flicker',
      installed: true,
      canDownload: false,
      needsFile: false,
      sizeBytes: 0,
    });
    expect(pendingDownloads(afterPlan).stages.some((stage) => stage.kind === 'deflicker')).toBe(
      false,
    );

    const beforePlan = resolvePlan(
      snapshot,
      { ...baseVideo, video_interpolation_order: 'before_upscale' },
      options,
    );
    expect(beforePlan.map((stage) => stage.kind)).toEqual(['interpolate', 'upscale', 'deflicker']);

    const seedvr2 = snapshot.catalog.video_models.find((m) => m.model_id === 'seedvr2_3b')!;
    const temporalPlan = resolvePlan(
      snapshot,
      { ...baseVideo, selected_video_model_id: 'seedvr2_3b' },
      { usingTemporalVideo: true, selectedVideoModel: seedvr2 },
    );
    expect(temporalPlan.some((stage) => stage.kind === 'deflicker')).toBe(false);

    const photoPlan = resolvePlan(snapshot, { ...baseVideo, task: 'upscale' }, options);
    expect(photoPlan.some((stage) => stage.kind === 'deflicker')).toBe(false);
  });
});

describe('the Quick add-on stage of an Edit', () => {
  const edit = (installedAddon: boolean, speed?: 'full' | 'lightning') => {
    const snapshot = demoSnapshot();
    const model = snapshot.edit.models.find((entry) => entry.model_id === 'qwen_edit_2511_q2_k')!;
    const addon = snapshot.edit.addons![0];
    addon.installed = installedAddon;
    const settings: UiSettings = {
      ...snapshot.settings,
      task: 'edit',
      edit_model_id: model.model_id,
      edit_speed: speed,
    };
    return {
      model,
      addon,
      stages: resolvePlan(snapshot, settings, {
        usingTemporalVideo: false,
        editModel: model,
        editAddon: addon,
      }),
    };
  };

  it('adds a second stage in Quick that the download total counts', () => {
    const { model, addon, stages } = edit(false, 'lightning');
    expect(stages.map((stage) => stage.kind)).toEqual(['edit', 'edit_addon']);
    expect(stages[1]).toMatchObject({
      role: 'step',
      label: 'Quick',
      installed: false,
      canDownload: true,
      sizeBytes: addon.total_size_bytes,
    });
    const pending = pendingDownloads(stages);
    expect(pending.bytes).toBe(model.total_size_bytes + addon.total_size_bytes);
    expect(Object.keys(pending.left).sort()).toEqual([model.model_id, addon.model_id].sort());
  });

  it('has one stage in Best, and none to download once the file is there', () => {
    expect(edit(false, 'full').stages.map((stage) => stage.kind)).toEqual(['edit']);
    const installed = edit(true, 'lightning');
    expect(installed.stages[1].sizeBytes).toBe(0);
    expect(pendingDownloads(installed.stages).bytes).toBe(installed.model.total_size_bytes);
  });

  it('skips coming-soon models across choosePresetModel and resolvePlan', () => {
    const snapshot = demoSnapshot();
    const standIn = snapshot.catalog.models.find((model) => model.availability === 'coming_soon')!;
    expect(standIn).toBeDefined();

    for (const quality of ['quick', 'best'] as const) {
      for (const content of ['photo', 'illustration'] as const) {
        const picked = choosePresetModel(snapshot, 'upscale', quality, content, {
          [`upscale/${content}/${quality}`]: standIn.model_id,
        });
        expect(picked?.availability).not.toBe('coming_soon');
      }
    }

    const planned = resolvePlan(
      snapshot,
      {
        ...snapshot.settings,
        task: 'upscale',
        selected_model_id: standIn.model_id,
        fix_stages: [{ fix: 'noise', model_id: standIn.model_id }],
      },
      { usingTemporalVideo: false },
    );
    expect(planned.every((stage) => stage.model?.availability !== 'coming_soon')).toBe(true);
    expect(planned.find((stage) => stage.role === 'primary')?.model).toBeUndefined();
  });

  it('never counts coming-soon stand-ins in modelsAvailableBeyondSelection', () => {
    const snapshot = demoSnapshot();
    const first = snapshot.catalog.models.find((m) => m.availability !== 'coming_soon')!;
    const second = snapshot.catalog.models.find(
      (m) => m.availability !== 'coming_soon' && m.model_id !== first.model_id,
    )!;
    const standIn = snapshot.catalog.models.find((m) => m.availability === 'coming_soon')!;
    expect(
      modelsAvailableBeyondSelection(
        [{ ...first, installed: true }, { ...second, installed: false }, standIn],
        first.model_id,
      ),
    ).toBe(1);
  });

  it('includes a chosen not-downloaded step model in resolvePlan and pendingDownloads', () => {
    const base = demoSnapshot();
    const sample = base.catalog.models[0];
    const vdModel = {
      ...structuredClone(sample),
      model_id: 'vid_denoise_26m',
      name: 'LocalSR Video Denoise',
      display_name: 'LocalSR Video Denoise',
      purposes: ['video_denoise'],
      native_scale: 1,
      installed: false,
      automated_download_allowed: true,
      size_bytes: 26_000_000,
      preset_eligible: false,
      availability: 'available' as const,
    };
    const flickerModel = {
      ...structuredClone(sample),
      model_id: 'flicker_12m',
      name: 'LocalSR Flicker',
      display_name: 'LocalSR Flicker',
      purposes: ['flicker'],
      native_scale: 1,
      installed: false,
      automated_download_allowed: true,
      size_bytes: 12_000_000,
      preset_eligible: false,
      availability: 'available' as const,
    };
    const snapshot = {
      ...base,
      catalog: {
        ...base.catalog,
        models: [
          ...base.catalog.models.map((m) => ({ ...m, installed: true })),
          vdModel,
          flickerModel,
        ],
      },
    };
    const primary = snapshot.catalog.models.find((m) => m.native_scale === 4 && m.installed)!;
    const stages = resolvePlan(
      snapshot,
      {
        ...snapshot.settings,
        task: 'video',
        video_task: 'upscale',
        selected_model_id: primary.model_id,
        selected_video_model_id: 'frame_by_frame',
        deflicker: true,
        step_stages: [
          { step: 'temporal_denoise', params: { strength: 75 }, model_id: vdModel.model_id },
          { step: 'deflicker', model_id: flickerModel.model_id },
        ],
      },
      { usingTemporalVideo: false, features: ['video_temporal_denoise'] },
    );
    expect(stages.find((stage) => stage.kind === 'temporal_denoise')?.model?.model_id).toBe(
      vdModel.model_id,
    );
    expect(stages.find((stage) => stage.kind === 'deflicker')?.model?.model_id).toBe(
      flickerModel.model_id,
    );
    expect(pendingDownloads(stages).bytes).toBe(38_000_000);
  });

  it('Temporal denoise has a detail', () => {
    const base = demoSnapshot();
    const template = base.catalog.models[0];
    const vdModel: CatalogModel = {
      ...structuredClone(template),
      model_id: 'localsr_video_denoise',
      name: 'LocalSR Video Denoise — Labs',
      display_name: 'LocalSR Video Denoise',
      purposes: ['video_denoise'],
      preset_eligible: false,
      installed: true,
    };
    const snapshot = {
      ...base,
      catalog: {
        ...base.catalog,
        models: [...base.catalog.models, vdModel],
      },
    };
    const primary = snapshot.catalog.models.find((m) => m.native_scale === 4)!;
    const standardStages = resolvePlan(
      snapshot,
      {
        ...snapshot.settings,
        task: 'video',
        video_task: 'upscale',
        selected_model_id: primary.model_id,
        selected_video_model_id: 'frame_by_frame',
        step_stages: [{ step: 'temporal_denoise', params: { strength: 60 } }],
      },
      { usingTemporalVideo: false, features: ['video_temporal_denoise'] },
    );
    expect(standardStages.find((stage) => stage.kind === 'temporal_denoise')?.detail).toBe(
      '60% · Standard',
    );

    const modelStages = resolvePlan(
      snapshot,
      {
        ...snapshot.settings,
        task: 'video',
        video_task: 'upscale',
        selected_model_id: primary.model_id,
        selected_video_model_id: 'frame_by_frame',
        step_stages: [
          { step: 'temporal_denoise', params: { strength: 75 }, model_id: vdModel.model_id },
        ],
      },
      { usingTemporalVideo: false, features: ['video_temporal_denoise'] },
    );
    expect(modelStages.find((stage) => stage.kind === 'temporal_denoise')?.detail).toBe(
      '75% · LocalSR Video Denoise',
    );
  });

  it('ignores an impossible upscaler pin on a 2 GB GPU while keeping it for larger machines', () => {
    const snapshot = demoSnapshot();
    const gpu2 = {
      id: 'cuda:0',
      type: 'cuda',
      name: 'GPU 2 GB',
      total_memory: 2 * 1024 ** 3,
      free_memory: Math.round(1.5 * 1024 ** 3),
      supports_fp16: true,
      is_integrated: false,
      recommended_tile_sizes: [256],
    };
    const gpu16 = { ...gpu2, name: 'GPU 16 GB', total_memory: 16 * 1024 ** 3 };
    const pins = { 'upscale/photo/best': 'hat_l_x4_imagenet' };

    const picked2 = choosePresetModel(snapshot, 'upscale', 'best', 'photo', pins, 'upscale', gpu2);
    expect(picked2?.model_id).not.toBe('hat_l_x4_imagenet');
    expect(picked2!.vram_estimate_mb * 1024 * 1024).toBeLessThanOrEqual(gpu2.total_memory);
    expect(pins['upscale/photo/best']).toBe('hat_l_x4_imagenet');
    expect(
      choosePresetModel(snapshot, 'upscale', 'best', 'photo', pins, 'upscale', gpu16)?.model_id,
    ).toBe('hat_l_x4_imagenet');
  });

  it('uses missing_size_bytes for partial bundle installs and total_size_bytes for fresh installs', () => {
    const snapshot = demoSnapshot();
    const seed3bQ4 = snapshot.catalog.video_models.find((m) => m.model_id === 'seedvr2_3b_q4')!;
    const seed7bQ4 = snapshot.catalog.video_models.find((m) => m.model_id === 'seedvr2_7b_q4')!;
    expect(seed3bQ4.total_size_bytes).toBe(1_995_344_224 + 501_324_814);
    expect(seed7bQ4.total_size_bytes).toBe(4_758_306_592 + 501_324_814);

    // Fresh install (missing_size_bytes omitted or equal to total_size_bytes): quotes full bundle.
    const freshPlan = resolvePlan(
      snapshot,
      { ...snapshot.settings, task: 'video', selected_video_model_id: 'seedvr2_3b_q4' },
      { usingTemporalVideo: true, selectedVideoModel: { ...seed3bQ4, installed: false } },
    );
    expect(freshPlan[0].sizeBytes).toBe(1_995_344_224 + 501_324_814);

    // Partial install (VAE already present in seedvr2_3b): quotes only the missing DiT bytes.
    const partialPlan = resolvePlan(
      snapshot,
      { ...snapshot.settings, task: 'video', selected_video_model_id: 'seedvr2_3b_q4' },
      {
        usingTemporalVideo: true,
        selectedVideoModel: {
          ...seed3bQ4,
          installed: false,
          missing_size_bytes: 1_995_344_224,
        },
      },
    );
    expect(partialPlan[0].sizeBytes).toBe(1_995_344_224);
  });

  it('subtracts only partial kept bytes when missing_size_bytes already excludes completed bundle files', () => {
    const snapshot = demoSnapshot();
    const flash = snapshot.catalog.video_models.find((m) => m.model_id === 'flashvsr_v11')!;
    expect(flash).toBeTruthy();
    const [dit, lq, tcd] = flash.files;
    const partialOfLq = 300_000_000;
    const keptAfterCancel = withKeptBytes({}, flash.model_id, dit.size_bytes + partialOfLq);
    const reallyLeft = lq.size_bytes - partialOfLq + tcd.size_bytes;

    // After snapshot refresh: missing_size_bytes already excludes the finished DiT file.
    const refreshedPlan = resolvePlan(
      snapshot,
      { ...snapshot.settings, task: 'video', selected_video_model_id: flash.model_id },
      {
        usingTemporalVideo: true,
        selectedVideoModel: {
          ...flash,
          installed: false,
          missing_size_bytes: lq.size_bytes + tcd.size_bytes,
        },
      },
    );
    expect(pendingDownloads(refreshedPlan, keptAfterCancel).bytes).toBe(reallyLeft);

    // Before snapshot refresh: missing_size_bytes is still the full bundle size.
    const stalePlan = resolvePlan(
      snapshot,
      { ...snapshot.settings, task: 'video', selected_video_model_id: flash.model_id },
      {
        usingTemporalVideo: true,
        selectedVideoModel: {
          ...flash,
          installed: false,
          missing_size_bytes: flash.total_size_bytes,
        },
      },
    );
    expect(pendingDownloads(stalePlan, keptAfterCancel).bytes).toBe(reallyLeft);

    // Cancelled right after DiT finished (no partial of LQ yet): quotes LQ + TCDecoder.
    const keptCompleteOnly = withKeptBytes({}, flash.model_id, dit.size_bytes);
    expect(pendingDownloads(refreshedPlan, keptCompleteOnly).bytes).toBe(
      lq.size_bytes + tcd.size_bytes,
    );
  });
});
