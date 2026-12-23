import { describe, expect, it } from 'vitest';
import { demoSnapshot } from './demo';
import {
  areasTitle,
  areasValue,
  fillBlock,
  fixRowOrder,
  fixRows,
  isLowLightModel,
  LOWLIGHT_CPU_MEMORY,
  lowLightDevice,
  lowLightFit,
  lowLightFits,
  lowLightModel,
  lowLightNeed,
  lowLightName,
  lowLightPercent,
  lowLightStage,
  lowLightStrength,
  marksTitle,
  marksValue,
  paintedSteps,
  REMOVE_METHODS,
  removeMethodOf,
  shownFit,
  smoothingOf,
  smoothingStop,
  fixRowValue,
  fixRowValueParts,
  splitFixRows,
  strengthLabel,
  strengthOf,
  takesStrength,
  withStrength,
} from './fixRows';
import type { PlanStage } from './plan';
import { STEPS, type StepDefinition } from './steps';
import type { DeviceInfo, FixStageSelection, ModelDownloadStatus } from './types';

function extraStep(
  id: string,
  label: string,
  overrides: Partial<StepDefinition> = {},
): StepDefinition {
  return {
    id,
    media: ['image', 'video'],
    phase: 'cleanup',
    order: 50,
    needs_model: true,
    supports_mask: false,
    requires_mask: false,
    stage_kind: 'restore',
    role: 'fix',
    fix_kind: id,
    is_fix_stage: true,
    fix_chip_order: null,
    in_image_pipeline: true,
    in_recipe_stages: true,
    label,
    row_label: label,
    short_name: id,
    stage_label: '',
    required_feature: null,
    dev_only: false,
    model_task: null,
    output_alpha: false,
    parameters: [],
    ...overrides,
  };
}

describe('Remove objects rows', () => {
  const rows = (features: string[], stored: string[] = []) =>
    fixRows('image', features, undefined, undefined, stored);

  it('the row is offered for a photo with the feature, before Dust & scratches, never for a video', () => {
    const found = rows(['image_remove_objects', 'image_repair']);
    expect(found.map((row) => row.id)).toEqual([
      'remove',
      'repair',
      'jpeg',
      'noise',
      'blur',
      'colour',
    ]);
    const remove = found[0];
    expect(remove.label).toBe('Remove objects');
    expect(remove.title).toBe(
      'Takes out what you paint over, such as a person, a sign or a cable, and fills the place from its surroundings.',
    );
    expect(remove.source).toBe('step_stage');
    expect(remove.paints).toBe(true);
    expect(remove.tag).toBe('');
    expect(remove.common).toBe(false);
    expect(rows([]).some((row) => row.id === 'remove')).toBe(false);
    expect(fixRows('video', ['image_remove_objects']).some((row) => row.id === 'remove')).toBe(
      false,
    );
  });

  it('a stored step keeps its row without the feature', () => {
    expect(rows([], ['remove']).some((row) => row.id === 'remove')).toBe(true);
  });

  it('the value reads Paint…, 1 area, 3 areas', () => {
    expect(areasValue(0)).toBe('Paint…');
    expect(areasValue(1)).toBe('1 area');
    expect(areasValue(3)).toBe('3 areas');
  });

  it('the value title says what a click does, and counts the queue', () => {
    const facts = { marks: 0, marked: 0, photos: 1, open: true };
    expect(areasTitle(facts)).toBe('Paint over what should go');
    expect(areasTitle({ ...facts, marks: 3 })).toBe('3 areas on this photo. Click to change them.');
    expect(areasTitle({ ...facts, marks: 3, marked: 2, photos: 4 })).toBe(
      '3 areas on this photo. Click to change them. 2 of 4 photos have areas.',
    );
    expect(areasTitle({ ...facts, marked: 1, photos: 4 })).toBe(
      'Paint over what should go. 1 of 4 photos has areas.',
    );
  });

  it('lists the photo steps that have paint', () => {
    expect(paintedSteps({})).toEqual([]);
    expect(paintedSteps({ repair_marks: 2 })).toEqual(['repair']);
    expect(paintedSteps({ remove_marks: 1 })).toEqual(['remove']);
    expect(paintedSteps({ repair_marks: 2, remove_marks: 1 })).toEqual(['repair', 'remove']);
  });

  it('the Fill list has four methods, Automatic by default', () => {
    expect(REMOVE_METHODS.map((method) => method.label)).toEqual([
      'Automatic',
      'Classic',
      'MI-GAN',
      'Generative',
    ]);
    expect(removeMethodOf(undefined)).toBe('auto');
    expect(removeMethodOf({ params: { remove_method: 'gan' } })).toBe('gan');
    expect(removeMethodOf({ params: { remove_method: 'nope' } })).toBe('auto');
  });

  it('Generative is disabled without a fill model, with its reason; MI-GAN without its model', () => {
    const model = { model_id: 'migan' } as never;
    const all = ['image_remove_objects_model', 'image_remove_objects_generative'];
    const ctx = { features: all, ganModel: model, generativeInstalled: true };
    expect(fillBlock('auto', { ...ctx, features: [] })).toBe('');
    expect(fillBlock('classic', { ...ctx, features: [] })).toBe('');
    expect(fillBlock('gan', ctx)).toBe('');
    expect(fillBlock('gan', { ...ctx, ganModel: undefined })).toBe('Not available in this engine.');
    expect(fillBlock('gan', { ...ctx, features: [] })).toBe('Not available in this engine.');
    expect(fillBlock('generative', ctx)).toBe('');
    expect(fillBlock('generative', { ...ctx, generativeInstalled: false })).toBe(
      'Needs a fill model from the library.',
    );
    expect(fillBlock('generative', { ...ctx, features: [] })).toBe('Not available in this engine.');
  });
});

describe('fixRows', () => {
  it('returns photo rows in engine order with expected labels and no hidden link', () => {
    const rows = fixRows('image', []);
    expect(rows.map((row) => row.id)).toEqual(['jpeg', 'noise', 'blur', 'colour']);
    expect(rows.map((row) => row.label)).toEqual(['JPEG artifacts', 'Noise', 'Blur', 'Colour']);
    expect(rows.every((row) => row.tag === '')).toBe(true);
    expect(fixRowOrder()).toEqual([
      'stabilise',
      'raw_denoise',
      'remove',
      'repair',
      'dereflect',
      'lowlight',
      'temporal_denoise',
      'jpeg',
      'noise',
      'blur',
      'colour',
      'deflicker',
      'audio_denoise',
    ]);
    expect(rows.some((row) => ['face_restore', 'interpolate'].includes(row.id))).toBe(false);
  });

  describe('Temporal denoise', () => {
    const row = (media: 'image' | 'video', features: string[], stored: string[] = []) =>
      fixRows(media, features, undefined, undefined, stored).find(
        (entry) => entry.id === 'temporal_denoise',
      );

    it('the row is offered for a video with the feature and never for a photo', () => {
      expect(row('video', ['video_temporal_denoise'])).toBeDefined();
      expect(row('video', [])).toBeUndefined();
      expect(row('image', ['video_temporal_denoise'])).toBeUndefined();
      expect(row('image', ['video_temporal_denoise'], ['temporal_denoise'])).toBeUndefined();
    });

    it('a stored step keeps its row without the feature, so it can be unticked', () => {
      expect(row('video', [], ['temporal_denoise'])).toBeDefined();
    });

    it('is a step row with its own amount, no Labs tag and a place behind More fixes', () => {
      const found = row('video', ['video_temporal_denoise'])!;
      expect(found.source).toBe('step_stage');
      expect(found.label).toBe('Temporal denoise');
      expect(found.title).toBe(
        'Takes out noise that changes from frame to frame by comparing each frame with its neighbours.',
      );
      expect(found.tag).toBe('');
      expect(found.common).toBe(false);
      expect(found.amount).toEqual({
        param: 'strength',
        name: 'Strength',
        min: 5,
        max: 100,
        step: 5,
        fallback: 75,
        perUnit: 1,
      });
    });

    it('Low light keeps its fraction amount', () => {
      const found = fixRows(
        'image',
        ['image_lowlight'],
        undefined,
        undefined,
        [],
        ['lowlight'],
      ).find((entry) => entry.id === 'lowlight')!;
      expect(found.amount).toMatchObject({ param: 'lowlight_strength', min: 10, perUnit: 100 });
    });
  });

  it('returns video rows with Compression, De-flicker (Labs) and Audio noise last', () => {
    const rows = fixRows('video', []);
    expect(rows.map((row) => row.id)).toEqual([
      'jpeg',
      'noise',
      'blur',
      'colour',
      'deflicker',
      'audio_denoise',
    ]);
    expect(rows.map((row) => row.label)).toEqual([
      'Compression',
      'Noise',
      'Blur',
      'Colour',
      'De-flicker',
      'Audio noise',
    ]);
    expect(rows.find((row) => row.id === 'deflicker')?.tag).toBe('Labs');
    expect(rows.find((row) => row.id === 'deflicker')?.source).toBe('setting');
    expect(rows.find((row) => row.id === 'audio_denoise')?.source).toBe('setting');
    expect(rows.some((row) => ['face_restore', 'interpolate'].includes(row.id))).toBe(false);
  });

  it('gates rows by required_feature', () => {
    const custom = [...STEPS, extraStep('exposure', 'Exposure', { required_feature: 'x' })];
    expect(fixRows('image', [], custom).some((row) => row.id === 'exposure')).toBe(false);
    expect(fixRows('image', ['x'], custom).some((row) => row.id === 'exposure')).toBe(true);
  });

  it('hides non-common unticked rows behind More fixes only when 2+ would be hidden', () => {
    const commonOnly = STEPS.filter((step) => step.id !== 'colour');
    const oneAdded = fixRows('image', [], [...commonOnly, extraStep('dust', 'Dust')]);
    expect(splitFixRows(oneAdded, () => false, false)).toEqual({
      shown: oneAdded,
      hiddenCount: 0,
    });

    const twoAdded = fixRows(
      'image',
      [],
      [
        ...commonOnly,
        extraStep('dust', 'Dust', { order: 10 }),
        extraStep('scratches', 'Scratches', { order: 20 }),
      ],
    );
    const collapsed = splitFixRows(twoAdded, () => false, false);
    expect(collapsed.hiddenCount).toBe(2);
    expect(collapsed.shown.map((row) => row.id)).toEqual(['jpeg', 'noise', 'blur']);

    const oneTicked = splitFixRows(twoAdded, (row) => row.id === 'dust', false);
    expect(oneTicked.hiddenCount).toBe(0);
    expect(oneTicked.shown.map((row) => row.id)).toEqual([
      'dust',
      'scratches',
      'jpeg',
      'noise',
      'blur',
    ]);

    const expanded = splitFixRows(twoAdded, () => false, true);
    expect(expanded.hiddenCount).toBe(2);
    expect(expanded.shown.map((row) => row.id)).toEqual([
      'dust',
      'scratches',
      'jpeg',
      'noise',
      'blur',
    ]);
  });

  it('formats ticked-row values from the plan or settings fallback', () => {
    const snap = demoSnapshot();
    const noiseRow = fixRows('image', ['multi_fix', 'stage_params_and_masks', 'fix_strength']).find(
      (row) => row.id === 'noise',
    )!;
    const model = snap.catalog.models.find((m) => m.model_id === 'denoise_realplksr_1x')!;
    const settings = {
      ...snap.settings,
      fix_stages: [{ fix: 'noise' as const, model_id: 'denoise_realplksr_1x' }],
    };
    const emptyDownloads = new Map<string, ModelDownloadStatus>();

    expect(fixRowValue(noiseRow, [], settings, [model], emptyDownloads)).toBe('RealPLKSR Denoise');

    const missingStage: PlanStage = {
      kind: 'restore',
      role: 'fix',
      fix: 'noise',
      label: 'Fix noise',
      model,
      installed: false,
      canDownload: true,
      needsFile: false,
      sizeBytes: 28 * 1024 * 1024,
    };
    // A model that is not installed shows its name; the download size is in the list, the cost line and Start.
    expect(fixRowValue(noiseRow, [missingStage], settings, [model], emptyDownloads)).toBe(
      'RealPLKSR Denoise',
    );

    const downloading = new Map<string, ModelDownloadStatus>([
      [
        'denoise_realplksr_1x',
        {
          model_id: 'denoise_realplksr_1x',
          status: 'downloading',
          progress: 42.4,
          downloaded_bytes: 12,
          total_bytes: 28,
        },
      ],
    ]);
    expect(fixRowValue(noiseRow, [missingStage], settings, [model], downloading)).toBe(
      'RealPLKSR Denoise',
    );

    const queued = new Map<string, ModelDownloadStatus>([
      [
        'denoise_realplksr_1x',
        {
          model_id: 'denoise_realplksr_1x',
          status: 'queued',
          progress: 0,
          downloaded_bytes: 0,
          total_bytes: 28,
        },
      ],
    ]);
    expect(fixRowValue(noiseRow, [missingStage], settings, [model], queued)).toBe(
      'RealPLKSR Denoise',
    );

    expect(
      fixRowValue(
        noiseRow,
        [{ ...missingStage, canDownload: false, needsFile: true }],
        settings,
        [model],
        emptyDownloads,
      ),
    ).toBe('Needs your file');

    expect(
      fixRowValue(
        noiseRow,
        [{ ...missingStage, model: undefined, missing: true }],
        settings,
        [model],
        emptyDownloads,
      ),
    ).toBe('No model for this fix');
  });

  describe('strength', () => {
    it('strengthOf reads a number from 0 to 1 and falls back to 1', () => {
      expect(strengthOf(undefined)).toBe(1);
      expect(strengthOf({})).toBe(1);
      expect(strengthOf({ params: { strength: 'low' } })).toBe(1);
      expect(strengthOf({ params: { strength: -1 } })).toBe(1);
      expect(strengthOf({ params: { strength: 2 } })).toBe(1);
      expect(strengthOf({ params: { strength: 0.4 } })).toBe(0.4);
    });

    it('withStrength sets the key and drops it, and an empty params, at 1', () => {
      const entry: FixStageSelection = { fix: 'noise', model_id: 'm' };
      expect(withStrength(entry, 0.4)).toEqual({
        fix: 'noise',
        model_id: 'm',
        params: { strength: 0.4 },
      });
      expect(withStrength({ params: { strength: 0.4 } }, 1)).toEqual({});
      expect(withStrength({ params: { strength: 0.4, other: 'x' } }, 1)).toEqual({
        params: { other: 'x' },
      });
      expect(withStrength({ params: { other: 'x' } }, 0.7)).toEqual({
        params: { other: 'x', strength: 0.7 },
      });
    });

    it('strengthLabel names the stops and prints other amounts', () => {
      expect(strengthLabel(0.4)).toBe('Light');
      expect(strengthLabel(0.7)).toBe('Medium');
      expect(strengthLabel(1)).toBe('Full');
      expect(strengthLabel(0.55)).toBe('55%');
    });

    it('the registry gives Blur, JPEG and Noise the choice, not Colour or De-flicker', () => {
      const rows = fixRows('video', ['multi_fix', 'stage_params_and_masks', 'fix_strength']);
      const withChoice = rows.filter((row) => row.choice).map((row) => row.id);
      expect(withChoice.sort()).toEqual(['blur', 'jpeg', 'noise']);
      expect(takesStrength('colour')).toBe(false);
      expect(takesStrength('deflicker')).toBe(false);
      expect(takesStrength('noise')).toBe(true);
    });

    describe('fixRowValue with the strength engine on', () => {
      const snap = demoSnapshot();
      const model = snap.catalog.models.find((m) => m.model_id === 'denoise_realplksr_1x')!;
      const rows = fixRows('image', ['multi_fix', 'stage_params_and_masks', 'fix_strength']);
      const row = rows.find((entry) => entry.id === 'noise')!;
      const colour = rows.find((entry) => entry.id === 'colour')!;
      const withStrength = (params?: Record<string, unknown>) => ({
        ...snap.settings,
        fix_stages: [
          {
            fix: 'noise' as const,
            model_id: 'denoise_realplksr_1x',
            ...(params ? { params } : {}),
          },
        ],
      });
      const none = new Map<string, ModelDownloadStatus>();
      const stage: PlanStage = {
        kind: 'restore',
        role: 'fix',
        fix: 'noise',
        label: 'Fix noise',
        model,
        installed: false,
        canDownload: true,
        needsFile: false,
        sizeBytes: 28 * 1024 * 1024,
      };

      it('gives the model name at Full, from the plan and from the settings', () => {
        const settings = withStrength();
        expect(fixRowValue(row, [stage], settings, [model], none, true)).toBe('RealPLKSR Denoise');
        expect(fixRowValue(row, [], settings, [model], none, true)).toBe('RealPLKSR Denoise');
        expect(fixRowValue(row, [stage], withStrength({ strength: 1 }), [model], none, true)).toBe(
          'RealPLKSR Denoise',
        );
      });

      it('names the strength after the model when it is not Full', () => {
        const light = withStrength({ strength: 0.4 });
        expect(fixRowValue(row, [stage], light, [model], none, true)).toBe(
          'RealPLKSR Denoise · Light',
        );
        expect(fixRowValue(row, [], light, [model], none, true)).toBe('RealPLKSR Denoise · Light');
        expect(
          fixRowValue(row, [stage], withStrength({ strength: 0.7 }), [model], none, true),
        ).toBe('RealPLKSR Denoise · Medium');
        expect(
          fixRowValue(row, [stage], withStrength({ strength: 0.55 }), [model], none, true),
        ).toBe('RealPLKSR Denoise · 55%');
        expect(fixRowValueParts(row, [stage], light, [model], none, true)).toEqual({
          name: 'RealPLKSR Denoise',
          strength: 'Light',
          text: 'RealPLKSR Denoise · Light',
        });
      });

      it('adds no suffix for a stored strength that rounds to the Full stop', () => {
        const near = withStrength({ strength: 0.997 });
        expect(fixRowValue(row, [stage], near, [model], none, true)).toBe('RealPLKSR Denoise');
        expect(fixRowValueParts(row, [stage], near, [model], none, true).strength).toBe('');
      });

      it('has no download size, and no strength where the engine does not offer it', () => {
        const light = withStrength({ strength: 0.4 });
        expect(fixRowValue(row, [stage], light, [model], none, true)).not.toMatch(/MB|GB/);
        expect(fixRowValue(row, [stage], light, [model], none, false)).toBe('RealPLKSR Denoise');
      });

      it('keeps Needs your file and No model for this fix', () => {
        const light = withStrength({ strength: 0.4 });
        expect(
          fixRowValue(
            row,
            [{ ...stage, canDownload: false, needsFile: true }],
            light,
            [model],
            none,
            true,
          ),
        ).toBe('Needs your file');
        expect(
          fixRowValue(
            row,
            [{ ...stage, model: undefined, missing: true }],
            light,
            [model],
            none,
            true,
          ),
        ).toBe('No model for this fix');
      });

      it('shows no strength on a fix that takes none', () => {
        expect(
          fixRowValue(
            colour,
            [{ ...stage, fix: 'colour' }],
            withStrength({ strength: 0.4 }),
            [model],
            none,
            true,
          ),
        ).toBe('RealPLKSR Denoise');
      });
    });
  });
});

describe('fixRows, stabilise', () => {
  const features = ['video_stabilise'];

  it('is the first video row, a common step_stage row with the Smoothing choice and no Labs tag', () => {
    const rows = fixRows('video', features);
    expect(rows.map((row) => row.id)).toEqual([
      'stabilise',
      'jpeg',
      'noise',
      'blur',
      'colour',
      'deflicker',
      'audio_denoise',
    ]);
    const row = rows[0];
    expect(row).toMatchObject({
      label: 'Stabilise',
      source: 'step_stage',
      tag: '',
      common: true,
    });
    expect(row.choice).toMatchObject({
      param: 'smoothing',
      name: 'Smoothing',
      fallback: 'medium',
    });
    expect(row.choice?.options.map((option) => option.label)).toEqual([
      'Light',
      'Medium',
      'Strong',
    ]);
    expect(row.choice?.options.map((option) => option.value)).toEqual([
      'light',
      'medium',
      'strong',
    ]);
    expect(row.choice?.options[1].title).toBe(
      "Evens out the camera's path over one second · cuts 5 % off each edge",
    );
    expect(splitFixRows(rows, () => false, false).hiddenCount).toBe(0);
  });

  it('has no row on a photo or without the feature, unless the step is stored', () => {
    expect(fixRows('image', features).some((row) => row.id === 'stabilise')).toBe(false);
    expect(fixRows('video', []).some((row) => row.id === 'stabilise')).toBe(false);
    expect(fixRows('video', [], STEPS, undefined, ['stabilise'])[0].id).toBe('stabilise');
    expect(fixRows('image', [], STEPS, undefined, ['stabilise']).length).toBe(4);
  });

  it('reads the smoothing, Medium for anything unknown, with the engine crop', () => {
    expect(smoothingOf(undefined)).toBe('medium');
    expect(smoothingOf({ params: { smoothing: 'strong' } })).toBe('strong');
    expect(smoothingOf({ params: { smoothing: 'huge' } })).toBe('medium');
    expect([
      smoothingStop('light').crop,
      smoothingStop('medium').crop,
      smoothingStop('strong').crop,
    ]).toEqual([0.03, 0.05, 0.08]);
  });
});

describe('fixRows, Dust & scratches', () => {
  const features = ['image_repair'];

  it('is the first photo row, a common step_stage row that paints', () => {
    const rows = fixRows('image', features);
    expect(rows.map((row) => row.id)).toEqual(['repair', 'jpeg', 'noise', 'blur', 'colour']);
    expect(rows[0]).toMatchObject({
      id: 'repair',
      label: 'Dust & scratches',
      title: 'Repairs small marks that you paint over: dust, scratches, spots.',
      source: 'step_stage',
      tag: '',
      common: true,
      paints: true,
    });
    expect(rows[0].choice).toBeUndefined();
    expect(rows.slice(1).some((row) => row.paints)).toBe(false);
    expect(splitFixRows(rows, () => false, false).hiddenCount).toBe(0);
  });

  it('names the model in its title only when one serves the row', () => {
    const title = (modelled?: string[]) =>
      fixRows('image', features, STEPS, undefined, [], modelled).find((row) => row.id === 'repair')
        ?.title;
    expect(title()).toBe('Repairs small marks that you paint over: dust, scratches, spots.');
    expect(title([])).toBe('Repairs small marks that you paint over: dust, scratches, spots.');
    expect(title(['repair'])).toBe(
      'Repairs marks that you paint over: dust, scratches, spots, stains.',
    );
  });

  it('has no row on a video or without the feature, unless the step is stored', () => {
    expect(fixRows('video', features).some((row) => row.id === 'repair')).toBe(false);
    expect(fixRows('image', []).some((row) => row.id === 'repair')).toBe(false);
    expect(fixRows('image', [], STEPS, undefined, ['repair'])[0].id).toBe('repair');
    expect(
      fixRows('video', [], STEPS, undefined, ['repair']).some((row) => row.id === 'repair'),
    ).toBe(false);
  });

  it('values and titles count the marks of the open photo and of the queue', () => {
    expect([marksValue(0), marksValue(1), marksValue(3)]).toEqual([
      'Nothing to fix',
      '1 mark',
      '3 marks',
    ]);
    const facts = { marks: 0, marked: 0, photos: 1, open: true };
    expect(marksTitle(facts)).toBe('Paint over the marks on this photo');
    expect(marksTitle({ ...facts, marks: 3, marked: 1 })).toBe(
      '3 marks on this photo. Click to change them.',
    );
    expect(marksTitle({ ...facts, marks: 3, marked: 5, photos: 30 })).toBe(
      '3 marks on this photo. Click to change them. 5 of 30 photos have marks.',
    );
    expect(marksTitle({ ...facts, marked: 1, photos: 3 })).toBe(
      'Paint over the marks on this photo. 1 of 3 photos has marks.',
    );
  });
});

describe('fixRows, low light', () => {
  const features = ['image_repair', 'image_lowlight'];
  const catalog = demoSnapshot().catalog.models;
  const model = lowLightModel(catalog)!;

  it('is the second photo row after Dust & scratches, a common Labs step_stage row with a slider', () => {
    const rows = fixRows('image', features, STEPS, undefined, [], ['repair', 'lowlight']);
    expect(rows.map((row) => row.id)).toEqual([
      'repair',
      'lowlight',
      'jpeg',
      'noise',
      'blur',
      'colour',
    ]);
    expect(rows[1]).toMatchObject({
      id: 'lowlight',
      label: 'Low light',
      title:
        'Brightens photos taken in too little light. A photo that is already bright changes little.',
      source: 'step_stage',
      tag: 'Labs',
      common: true,
      amount: {
        param: 'lowlight_strength',
        name: 'Strength',
        min: 10,
        max: 100,
        step: 5,
        fallback: 0.5,
      },
    });
    expect(rows[1].choice).toBeUndefined();
    expect(rows.filter((row) => row.amount)).toHaveLength(1);
    expect(splitFixRows(rows, () => false, false).hiddenCount).toBe(0);
  });

  it('has no row on a video, without the feature or without a catalog model, unless stored', () => {
    const modelled = ['lowlight'];
    expect(
      fixRows('video', features, STEPS, undefined, [], modelled).some(
        (row) => row.id === 'lowlight',
      ),
    ).toBe(false);
    expect(
      fixRows('image', [], STEPS, undefined, [], modelled).some((row) => row.id === 'lowlight'),
    ).toBe(false);
    expect(fixRows('image', ['image_lowlight']).some((row) => row.id === 'lowlight')).toBe(false);
    // Stored: the row stays whatever the engine and the catalog list.
    expect(
      fixRows('image', [], STEPS, undefined, ['lowlight']).some((row) => row.id === 'lowlight'),
    ).toBe(true);
    expect(
      fixRows('video', [], STEPS, undefined, ['lowlight']).some((row) => row.id === 'lowlight'),
    ).toBe(false);
  });

  it('lowLightModel finds the catalog model that serves the step', () => {
    expect(model.model_id).toBe('cidnet_lowlight');
    expect(
      lowLightModel(catalog.filter((entry) => entry.model_id !== 'cidnet_lowlight')),
    ).toBeUndefined();
  });

  it('lowLightStrength reads a number from 0 to 1 and falls back to 0.5', () => {
    expect(lowLightStrength(undefined)).toBe(0.5);
    expect(lowLightStrength({})).toBe(0.5);
    expect(lowLightStrength({ params: { lowlight_strength: '0.8' } })).toBe(0.5);
    expect(lowLightStrength({ params: { lowlight_strength: -1 } })).toBe(0.5);
    expect(lowLightStrength({ params: { lowlight_strength: 2 } })).toBe(0.5);
    expect(lowLightStrength({ params: { lowlight_strength: 0.8 } })).toBe(0.8);
  });

  it('lowLightStage always writes the model and the parameter', () => {
    expect(lowLightStage(model, 0.8)).toEqual({
      step: 'lowlight',
      model_id: 'cidnet_lowlight',
      params: { lowlight_strength: 0.8 },
    });
  });

  it('prints the percent and names the plan line', () => {
    expect(lowLightPercent(0.5)).toBe('50%');
    expect(lowLightName(0.5)).toBe('Low light');
    expect(lowLightPercent(0.8)).toBe('80%');
    expect(lowLightName(0.8)).toBe('Low light (80%)');
    expect(lowLightName(0.503)).toBe('Low light');
  });

  it('fits unless the catalog need is above the device total', () => {
    const device = (gib: number) =>
      ({ total_memory: gib * 1024 ** 3 }) as Parameters<typeof lowLightFits>[1];
    expect(model.vram_estimate_mb).toBe(7450);
    expect(lowLightFits(model, device(4))).toBe(false);
    expect(lowLightFits(model, device(5.3))).toBe(false);
    expect(lowLightFits(model, device(8))).toBe(true);
    expect(lowLightFits(model, device(16))).toBe(true);
    expect(lowLightFits(model, undefined)).toBe(true);
    expect(lowLightFits(model, device(0))).toBe(true);
    expect(lowLightFits({ ...model, vram_estimate_mb: 0 }, device(4))).toBe(true);
    expect(lowLightFits(undefined, device(4))).toBe(true);
  });

  /** A device of ``type`` with ``gib`` GiB; the CPU entry's memory is the system's. */
  const unit = (id: string, type: string, gib: number): DeviceInfo => ({
    id,
    type,
    name: id.toUpperCase(),
    total_memory: gib * 1024 ** 3,
    free_memory: gib * 1024 ** 3,
    supports_fp16: type !== 'cpu',
    is_integrated: false,
    recommended_tile_sizes: [256],
  });

  it('runs on the CPU for DirectML, OpenVINO and NPU devices', () => {
    const cpu = unit('cpu', 'cpu', 16);
    for (const id of ['directml:1', 'openvino:GPU', 'qnn:0']) {
      const accelerator = unit(id, id.split(':')[0], 6);
      expect(lowLightDevice(accelerator, [accelerator, cpu])).toBe(cpu);
    }
    const cuda = unit('cuda:0', 'cuda', 6);
    expect(lowLightDevice(cuda, [cuda, cpu])).toBe(cuda);
    expect(lowLightDevice(undefined, [cpu])).toBeUndefined();
  });

  it('a CPU route needs about 8 GB of system memory; CUDA/ROCm 6 GB runs lighter; 8 GB Mac stays too heavy', () => {
    expect(LOWLIGHT_CPU_MEMORY).toBe(8 * 1024 ** 3);
    // A 6 GiB DirectML card on a PC with 16 GiB runs it on the CPU; an 8 GiB PC can run lighter analysis.
    const directml = unit('directml:1', 'directml', 6);
    expect(lowLightFits(model, lowLightDevice(directml, [directml, unit('cpu', 'cpu', 16)]))).toBe(
      true,
    );
    expect(lowLightFits(model, lowLightDevice(directml, [directml, unit('cpu', 'cpu', 8)]))).toBe(
      true,
    );
    expect(lowLightFits(model, unit('cpu', 'cpu', 8))).toBe(true);
    expect(lowLightFits(model, unit('cpu', 'cpu', 10))).toBe(true);
    // Busy 16 GiB CPU host with only 3 GiB free cannot run Low light right now.
    expect(lowLightFit(model, { ...unit('cpu', 'cpu', 16), free_memory: 3 * 1024 ** 3 })).toBe(
      'too_heavy',
    );
    // Discrete CUDA and ROCm 6 GiB cards run Low light (lighter analysis); 4 GiB does not.
    expect(lowLightFit(model, unit('cuda:0', 'cuda', 6))).toBe('runs');
    expect(lowLightFit(model, unit('cuda:0', 'rocm', 6))).toBe('runs');
    expect(lowLightFit(model, unit('cuda:0', 'cuda', 4))).toBe('too_heavy');
    // Exact boundary on discrete CUDA: 5 GiB (4.5 GiB / 0.90) runs; 1 byte below is too heavy.
    const exactFloor = 5 * 1024 ** 3;
    expect(
      lowLightFit(model, {
        ...unit('cuda:0', 'cuda', 5),
        total_memory: exactFloor,
        free_memory: exactFloor,
      }),
    ).toBe('runs');
    expect(
      lowLightFit(model, {
        ...unit('cuda:0', 'cuda', 5),
        total_memory: exactFloor - 1,
        free_memory: exactFloor - 1,
      }),
    ).toBe('too_heavy');
    // Busy 6 GiB CUDA card with only 3 GiB free is blocked.
    expect(lowLightFit(model, { ...unit('cuda:0', 'cuda', 6), free_memory: 3 * 1024 ** 3 })).toBe(
      'too_heavy',
    );
    // 8 GB Mac (~5.33 GiB Metal working set) stays too heavy (vram_estimate_mb = 7450 preserved).
    expect(lowLightFit(model, unit('mps', 'mps', 5.33))).toBe('too_heavy');
    expect(lowLightFit(model, unit('mps', 'mps', 11.84))).toBe('runs');
    // XPU stays on its own tested GPU rule (7450 MiB).
    expect(lowLightFit(model, unit('xpu:0', 'xpu', 6))).toBe('too_heavy');
    expect(lowLightFit(model, unit('xpu:0', 'xpu', 8))).toBe('runs');
    // Never heavy: 7.8 GB of 10 GiB is more than two thirds, and it runs.
    expect(lowLightFit(model, unit('cuda:0', 'cuda', 10))).toBe('runs');
    expect(lowLightFit(model, unit('cpu', 'cpu', 0))).toBe('unknown');
  });

  it('the Plan sheet and the library mark only a Low light model that is too heavy', () => {
    const cpu = unit('cpu', 'cpu', 16);
    const cuda = unit('cuda:0', 'cuda', 10);
    expect(isLowLightModel(model)).toBe(true);
    expect(shownFit(model, cuda, [cuda, cpu])).toBe('runs');
    expect(shownFit(model, unit('cuda:0', 'cuda', 4), [cpu])).toBe('too_heavy');
    // Another model keeps its heavy mark.
    const other = { ...model, model_id: 'other', purposes: ['upscale'] };
    expect(shownFit(other, cuda, [cuda, cpu])).toBe('heavy');
    // On a DirectML card it is the CPU's fit.
    const directml = unit('directml:1', 'directml', 6);
    expect(shownFit(model, directml, [directml, cpu])).toBe('runs');
    expect(shownFit(model, directml, [directml, unit('cpu', 'cpu', 8)])).toBe('runs');
  });

  it('says what it needs: 16 GB on a Mac, 6 GB on CUDA/ROCm, catalog need on XPU, memory on CPU', () => {
    expect(lowLightNeed(model, unit('mps', 'mps', 5.3))).toEqual({
      where: 'this Mac',
      need: '16 GB of memory',
    });
    expect(lowLightNeed(model, unit('cuda:0', 'cuda', 4))).toEqual({
      where: 'this device',
      need: '6 GB of graphics memory',
    });
    expect(lowLightNeed(model, unit('cuda:0', 'rocm', 4))).toEqual({
      where: 'this device',
      need: '6 GB of graphics memory',
    });
    expect(lowLightNeed(model, unit('xpu:0', 'xpu', 6))).toEqual({
      where: 'this device',
      need: 'about 7.8 GB of graphics memory',
    });
    expect(lowLightNeed(model, unit('cpu', 'cpu', 8))).toEqual({
      where: 'this device',
      need: 'about 8 GB of memory',
    });
  });

  it('names free memory when the memory is installed but not free', () => {
    const busy = (id: string, type: string, gib: number, freeGib: number): DeviceInfo => ({
      ...unit(id, type, gib),
      free_memory: freeGib * 1024 ** 3,
    });
    expect(lowLightFit(model, busy('mps', 'mps', 32, 3))).toBe('too_heavy');
    expect(lowLightNeed(model, busy('mps', 'mps', 32, 3))).toEqual({
      where: 'this Mac',
      need: 'about 4.5 GB of free memory',
    });
    expect(lowLightNeed(model, busy('cuda:0', 'cuda', 12, 3))).toEqual({
      where: 'this device',
      need: 'about 5 GB of free graphics memory',
    });
    expect(lowLightNeed(model, busy('cpu', 'cpu', 16, 2))).toEqual({
      where: 'this device',
      need: 'about 4 GB of free memory',
    });
  });

  it('agrees with core/lowlight.py on thresholds, lighter analysis, blocked copy, and Fix row gating', async () => {
    const fs = await import('node:fs');
    const path = await import('node:path');
    const {
      LOWLIGHT_CPU_PEAK_BYTES,
      LOWLIGHT_DISCRETE_GPU_MEMORY,
      LOWLIGHT_FULL_ANALYSIS_BUDGET,
      LOWLIGHT_LIGHT_GPU_BYTES,
      LOWLIGHT_LIGHTER_DETAIL,
      LOWLIGHT_LIGHTER_LABEL,
      fixRowBlockedReason,
      fixRowFits,
      lowLightBlockedReason,
      lowLightUsesLighterAnalysis,
    } = await import('./fixRows');

    const py = fs.readFileSync(
      path.resolve(__dirname, '../../../src/localsr/core/lowlight.py'),
      'utf-8',
    );
    expect(py).toContain('FULL_ANALYSIS_BUDGET = 7 * 10**9');
    expect(py).toContain('LIGHT_ANALYSIS_GPU_BYTES = int(4.5 * 1024**3)');
    expect(py).toContain('CPU_LIGHT_PEAK_BYTES = 4 * 1024**3');
    expect(LOWLIGHT_FULL_ANALYSIS_BUDGET).toBe(7e9);
    expect(LOWLIGHT_LIGHT_GPU_BYTES).toBe(4.5 * 1024 ** 3);
    expect(LOWLIGHT_DISCRETE_GPU_MEMORY).toBe(5 * 1024 ** 3);
    expect(LOWLIGHT_CPU_PEAK_BYTES).toBe(4 * 1024 ** 3);

    // Lighter analysis applies on 6 GB CUDA/ROCm and 12 GB CPU, full analysis on 8 GB CUDA and 16 GB Mac/CPU.
    expect(lowLightUsesLighterAnalysis(unit('cuda:0', 'cuda', 6))).toBe(true);
    expect(lowLightUsesLighterAnalysis(unit('cuda:0', 'rocm', 6))).toBe(true);
    expect(lowLightUsesLighterAnalysis(unit('cuda:0', 'cuda', 8))).toBe(false);
    expect(lowLightUsesLighterAnalysis(unit('mps', 'mps', 11.84))).toBe(false);
    expect(lowLightUsesLighterAnalysis(unit('cpu', 'cpu', 12))).toBe(true);
    expect(lowLightUsesLighterAnalysis(unit('cpu', 'cpu', 16))).toBe(false);
    expect(LOWLIGHT_LIGHTER_LABEL).toBe('Low light · lighter analysis');
    expect(LOWLIGHT_LIGHTER_DETAIL).toBe(
      'Checks a smaller copy and applies the result at full size.',
    );

    // Exact refusal copy from SPEC §10.
    expect(lowLightBlockedReason(unit('cpu', 'cpu', 8))).toBe(
      'Low light needs more RAM. Continue without Low light.',
    );
    expect(lowLightBlockedReason(unit('mps', 'mps', 5.33))).toBe(
      'Low light needs 16 GB of memory on this Mac. Continue without Low light.',
    );
    expect(lowLightBlockedReason(unit('cuda:0', 'cuda', 4))).toBe(
      'Low light needs more GPU memory. Continue without Low light.',
    );

    // FBCNN now has a measured 1500 MiB allowance, so both 2 and 3 GB cards fit.
    const catalog = demoSnapshot().catalog.models;
    expect(fixRowFits('jpeg', catalog, unit('cuda:0', 'cuda', 1))).toBe(false);
    expect(fixRowFits('jpeg', catalog, unit('cuda:0', 'cuda', 2))).toBe(true);
    expect(fixRowFits('jpeg', catalog, unit('cuda:0', 'cuda', 3))).toBe(true);
    expect(fixRowFits('noise', catalog, unit('cuda:0', 'cuda', 2))).toBe(true);
    expect(fixRowBlockedReason('jpeg', unit('cuda:0', 'cuda', 1))).toBe(
      'JPEG artifacts needs more GPU memory. Continue without JPEG artifacts.',
    );
  });
});

describe('fixRows, reflections', () => {
  const features = ['image_repair', 'image_lowlight', 'image_dereflect'];
  const modelled = ['repair', 'dereflect', 'lowlight'];

  it('is the second photo row, after Dust & scratches, a common Labs step_stage row with sizes', () => {
    const rows = fixRows('image', features, STEPS, undefined, [], modelled);
    expect(rows.map((row) => row.id)).toEqual([
      'repair',
      'dereflect',
      'lowlight',
      'jpeg',
      'noise',
      'blur',
      'colour',
    ]);
    expect(rows[1]).toMatchObject({
      id: 'dereflect',
      label: 'Reflections',
      title:
        'Removes reflections from a photo taken through glass: a shop window, a car window, a museum case, a picture frame.',
      source: 'step_stage',
      tag: 'Labs',
      common: true,
      sizes: true,
    });
    expect(rows.filter((row) => row.sizes)).toHaveLength(1);
    expect(rows[1].choice).toBeUndefined();
    expect(rows[1].amount).toBeUndefined();
    expect(splitFixRows(rows, () => false, false).hiddenCount).toBe(0);
  });

  it('has no row on a video, without the feature or without sizes, unless stored', () => {
    const has = (rows: ReturnType<typeof fixRows>) => rows.some((row) => row.id === 'dereflect');
    expect(has(fixRows('video', features, STEPS, undefined, [], modelled))).toBe(false);
    expect(has(fixRows('image', [], STEPS, undefined, [], modelled))).toBe(false);
    expect(has(fixRows('image', features, STEPS, undefined, [], []))).toBe(false);
    // Stored: the row stays whatever the engine and the catalog list, on a photo only.
    expect(has(fixRows('image', [], STEPS, undefined, ['dereflect']))).toBe(true);
    expect(has(fixRows('video', [], STEPS, undefined, ['dereflect']))).toBe(false);
  });

  it('lowLightModel skips a coming-soon low-light model entry', () => {
    const models = demoSnapshot().catalog.models;
    expect(lowLightModel(models)).toBeDefined();
    const masked = models.map((model) =>
      model.purposes.includes('lowlight')
        ? { ...model, availability: 'coming_soon' as const }
        : model,
    );
    expect(lowLightModel(masked)).toBeUndefined();
  });
});

describe('W-04 Astro and W-06 VHS clean-up rows', () => {
  it('with Astro content Blur and Noise take the astro models', async () => {
    const { chooseFixModel } = await import('./fixStages');
    const snapshot = demoSnapshot();
    const base = snapshot.catalog.models[0];
    const astroBlur = {
      ...structuredClone(base),
      model_id: 'localsr_astro_deconv_x1',
      name: 'AstroDeconv',
      display_name: 'AstroDeconv',
      native_scale: 1,
      purposes: ['deblur'],
      fixes: ['blur' as const],
      content: ['astro' as const],
      parameters: ['amount'],
      preset_eligible: false,
      commercial_use_allowed: true,
      availability: 'available' as const,
      installed: true,
    };
    const astroNoise = {
      ...structuredClone(base),
      model_id: 'localsr_astro_denoise_x1',
      name: 'AstroDenoise',
      display_name: 'AstroDenoise',
      native_scale: 1,
      purposes: ['denoise'],
      fixes: ['noise' as const],
      content: ['astro' as const],
      preset_eligible: false,
      commercial_use_allowed: true,
      availability: 'available' as const,
      installed: true,
    };
    snapshot.catalog.models.push(astroBlur, astroNoise);

    expect(chooseFixModel(snapshot, 'blur', 'best', {}, undefined, 'astro')?.model_id).toBe(
      'localsr_astro_deconv_x1',
    );
    expect(chooseFixModel(snapshot, 'noise', 'best', {}, undefined, 'astro')?.model_id).toBe(
      'localsr_astro_denoise_x1',
    );
    // Non-astro content never defaults to astro-only models.
    expect(chooseFixModel(snapshot, 'blur', 'best', {}, undefined, 'photo')?.model_id).not.toBe(
      'localsr_astro_deconv_x1',
    );
    expect(chooseFixModel(snapshot, 'noise', 'best', {}, undefined, 'photo')?.model_id).not.toBe(
      'localsr_astro_denoise_x1',
    );

    const astroRows = fixRows('image', [], STEPS, undefined, [], [], 'astro');
    const blur = astroRows.find((row) => row.id === 'blur')!;
    const noise = astroRows.find((row) => row.id === 'noise')!;
    expect(blur.title).toBe('Sharpens stars and fine detail blurred by the air and by tracking.');
    expect(blur.tip).toBe(
      'Takes out the blur of the atmosphere and of tracking errors, so stars get smaller and rounder. High amounts can ring around bright stars.',
    );
    expect(noise.title).toBe('Removes the grain of a stacked picture and keeps faint stars.');
  });

  it('VHS clean-up is a row only with an available model', () => {
    const without = fixRows('video', ['video_temporal_denoise'], STEPS, undefined, [], []);
    expect(without.some((row) => row.id === 'analog_cleanup')).toBe(false);

    const withModel = fixRows(
      'video',
      ['video_temporal_denoise'],
      STEPS,
      undefined,
      [],
      ['analog_cleanup'],
    );
    const ids = withModel.map((row) => row.id);
    const vhsIndex = ids.indexOf('analog_cleanup');
    const temporalIndex = ids.indexOf('temporal_denoise');
    expect(vhsIndex).toBeGreaterThan(temporalIndex);
    const vhs = withModel[vhsIndex];
    expect(vhs).toMatchObject({
      id: 'analog_cleanup',
      source: 'step_stage',
      label: 'VHS clean-up',
      title:
        'Cleans up video from tape and DVD: colour bleeding, drop-out lines, ringing and tape noise.',
      tip: 'For captures from VHS, Video8 and old DVDs. Reads several frames at once, before the upscaler. Clean digital video needs none of it.',
    });
    expect(vhs.choice?.options.map((o) => [o.label, o.value])).toEqual([
      ['Light', 0.4],
      ['Medium', 0.7],
      ['Full', 1],
    ]);

    // Never offered for photos.
    const photo = fixRows('image', [], STEPS, undefined, [], ['analog_cleanup']);
    expect(photo.some((row) => row.id === 'analog_cleanup')).toBe(false);
  });
});
