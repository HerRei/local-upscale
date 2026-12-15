import { describe, expect, it } from 'vitest';
import { demoSnapshot } from './demo';
import {
  backgroundModel,
  backgroundRemoved,
  backgroundRowShown,
  repairModel,
  startRepairStage,
  scanApplies,
  scanChoice,
  scanOptions,
  scanRate,
  scanRowShown,
  scanStage,
  deinterlaceName,
  sequenceRateOptions,
  SEQUENCE_INPUT_FEATURE,
  SCAN_FILM_FEATURE,
  STANDARD_STEP_MODEL,
  stepModels,
  stepModelSelection,
  stepModelValue,
  withStepStage,
  type ScanChoice,
} from './stepRows';
import type { StepStageSelection } from './types';

const grain: StepStageSelection = { step: 'grain', params: { strength: 40 } };
const cutout: StepStageSelection = { step: 'remove_background', model_id: 'birefnet_general' };

describe('stepRows', () => {
  it('withStepStage replaces in place, appends and removes', () => {
    const other: StepStageSelection = { step: 'deinterlace', params: { mode: 'field' } };
    const replaced = { step: 'remove_background', model_id: 'other' };
    expect(withStepStage([cutout, grain], 'remove_background', replaced)).toEqual([
      replaced,
      grain,
    ]);
    expect(withStepStage([grain], 'remove_background', cutout)).toEqual([grain, cutout]);
    expect(withStepStage([cutout, grain, other], 'remove_background', null)).toEqual([
      grain,
      other,
    ]);
    expect(withStepStage([grain], 'remove_background', null)).toEqual([grain]);
    expect(withStepStage(undefined, 'remove_background', cutout)).toEqual([cutout]);
    expect(withStepStage(undefined, 'remove_background', null)).toEqual([]);
  });

  it('backgroundModel finds the real catalog model, or nothing', () => {
    const { models } = demoSnapshot().catalog;
    expect(backgroundModel(models)?.model_id).toBe('birefnet_general');
    expect(backgroundModel(models.filter((model) => !model.purposes.includes('background')))).toBe(
      undefined,
    );
  });

  it('backgroundRemoved reads the stored step', () => {
    expect(backgroundRemoved({ step_stages: [grain, cutout] })).toBe(true);
    expect(backgroundRemoved({ step_stages: [grain] })).toBe(false);
    expect(backgroundRemoved({})).toBe(false);
  });

  it('backgroundRowShown follows the task, the feature and the model', () => {
    const model = backgroundModel(demoSnapshot().catalog.models);
    const base = { features: ['image_background_removal'], model, removed: false };
    expect(backgroundRowShown({ ...base, task: 'upscale' })).toBe(true);
    expect(backgroundRowShown({ ...base, task: 'denoise' })).toBe(true);
    for (const task of ['video', 'edit', ''] as const) {
      expect(backgroundRowShown({ ...base, task })).toBe(false);
    }
    expect(backgroundRowShown({ ...base, task: 'upscale', features: [] })).toBe(false);
    expect(backgroundRowShown({ ...base, task: 'upscale', model: undefined })).toBe(false);
    expect(backgroundRowShown({ ...base, task: 'upscale', features: [], removed: true })).toBe(
      true,
    );
  });
});

describe('stepRows, scan', () => {
  const six: ScanChoice[] = [
    'auto',
    'field:auto',
    'frame:tff',
    'field:tff',
    'frame:bff',
    'field:bff',
  ];

  it('scanChoice and scanStage round-trip every choice', () => {
    for (const choice of six) {
      const stage = scanStage(choice);
      expect(scanChoice({ step_stages: stage ? [grain, stage] : [grain] })).toBe(choice);
    }
    expect(scanStage('auto')).toBeNull();
    expect(scanStage('field:bff')).toEqual({
      step: 'deinterlace',
      params: { mode: 'field', parity: 'bff' },
    });
    expect(scanChoice({})).toBe('auto');
    expect(scanChoice({ step_stages: [{ step: 'deinterlace', params: { mode: 'field' } }] })).toBe(
      'field:auto',
    );
    expect(scanChoice({ step_stages: [{ step: 'deinterlace', params: { mode: 'frame' } }] })).toBe(
      'frame:auto',
    );
  });

  it('scanApplies is false only for auto parity on a progressive file', () => {
    expect(scanApplies('field:auto', 'progressive')).toBe(false);
    expect(scanApplies('frame:auto', 'progressive')).toBe(false);
    expect(scanApplies('field:tff', 'progressive')).toBe(true);
    expect(scanApplies('field:auto', 'bff')).toBe(true);
    expect(scanApplies('field:auto', undefined)).toBe(true);
    expect(scanApplies('auto', 'bff')).toBe(false);
  });

  it('scanRate doubles a field choice that applies', () => {
    expect(scanRate('field:auto', 'bff', 25)).toBe(50);
    expect(scanRate('field:auto', 'progressive', 25)).toBe(25);
    expect(scanRate('frame:tff', 'tff', 25)).toBe(25);
    expect(scanRate('field:bff', 'tff', 29.97)).toBe(59.94);
    expect(scanRate('auto', 'bff', 25)).toBe(25);
  });

  it('scanRowShown follows the file, the engine and a stored choice', () => {
    const base = {
      task: 'video' as const,
      usingTemporalVideo: false,
      features: ['video_deinterlace'],
      fieldOrder: 'bff' as string | undefined,
      choice: 'auto' as ScanChoice,
    };
    for (const fieldOrder of ['tff', 'bff', 'unknown']) {
      expect(scanRowShown({ ...base, fieldOrder })).toBe(true);
    }
    for (const fieldOrder of ['progressive', '', undefined]) {
      expect(scanRowShown({ ...base, fieldOrder })).toBe(false);
    }
    expect(scanRowShown({ ...base, usingTemporalVideo: true })).toBe(false);
    expect(scanRowShown({ ...base, task: 'upscale' })).toBe(false);
    expect(scanRowShown({ ...base, features: [] })).toBe(false);
    expect(scanRowShown({ ...base, fieldOrder: 'progressive', choice: 'field:tff' })).toBe(true);
    expect(scanRowShown({ ...base, features: [], choice: 'field:auto' })).toBe(true);
  });

  it('scanOptions writes the rates the Copy table names', () => {
    expect(scanOptions('bff', 25, 'auto').map((option) => option.label)).toEqual([
      'Automatic · interlaced',
      'Double rate · 50 fps',
      'Top field first · 25 fps',
      'Top field first · 50 fps',
      'Bottom field first · 25 fps',
      'Bottom field first · 50 fps',
    ]);
    expect(scanOptions('bff', 25, 'auto').map((option) => option.group)).toEqual([
      '',
      '',
      'hand',
      'hand',
      'hand',
      'hand',
    ]);
    expect(scanOptions('unknown', 25, 'auto')[0].label).toBe('Automatic');
    expect(scanOptions('progressive', 25, 'field:auto')[1].label).toBe('Double rate');
    expect(scanOptions('bff', 29.97, 'auto')[1].label).toBe('Double rate · 59.94 fps');
    expect(scanOptions('bff', 0, 'auto').map((option) => option.label)).toEqual([
      'Automatic · interlaced',
      'Double rate',
      'Top field first',
      'Top field first · double rate',
      'Bottom field first',
      'Bottom field first · double rate',
    ]);
    const stored = scanOptions('bff', 25, 'frame:auto');
    expect(stored).toHaveLength(7);
    expect(stored[6].label).toBe('Deinterlace · 25 fps');
  });
});

describe('stepRows, scan: Film and Find out when it starts', () => {
  const features = [SCAN_FILM_FEATURE];
  const labels = (fps: number, choice: ScanChoice = 'auto', listed: readonly string[] = features) =>
    scanOptions('bff', fps, choice, listed)
      .filter((option) => option.group === '')
      .map((option) => option.label);

  it('the feature of the engine is one constant', () => {
    expect(SCAN_FILM_FEATURE).toBe('video_inverse_telecine');
  });

  it('Film is listed at 29.97 fps with the feature and not at 25', () => {
    expect(labels(29.97)).toEqual([
      'Automatic · interlaced',
      'Double rate · 59.94 fps',
      'Film · 23.976 fps',
      'Find out when it starts',
    ]);
    expect(labels(30)).toContain('Film · 24 fps');
    expect(labels(25)).not.toContain('Film · 20 fps');
    expect(labels(25).some((label) => label.startsWith('Film'))).toBe(false);
    expect(labels(25)).toContain('Find out when it starts');
    // No rate known: no Film either, so it never promises a rate.
    expect(labels(0).some((label) => label.startsWith('Film'))).toBe(false);
  });

  it('is not listed without the feature, before Field order by hand', () => {
    expect(labels(29.97, 'auto', [])).toEqual([
      'Automatic · interlaced',
      'Double rate · 59.94 fps',
    ]);
    const all = scanOptions('bff', 29.97, 'auto', features);
    expect(all.map((option) => option.group)).toEqual([
      '',
      '',
      '',
      '',
      'hand',
      'hand',
      'hand',
      'hand',
    ]);
  });

  it('it stores mode film, and Find out when it starts stores mode detect', () => {
    expect(scanStage('film:auto')).toEqual({
      step: 'deinterlace',
      params: { mode: 'film', parity: 'auto' },
    });
    expect(scanStage('detect:auto')).toEqual({
      step: 'deinterlace',
      params: { mode: 'detect', parity: 'auto' },
    });
    for (const choice of ['film:auto', 'detect:auto'] as const) {
      expect(scanChoice({ step_stages: [scanStage(choice)!] })).toBe(choice);
    }
    expect(
      scanOptions('bff', 29.97, 'auto', features).find(
        (option) => option.label === 'Film · 23.976 fps',
      )?.value,
    ).toBe('film:auto');
    expect(
      scanOptions('bff', 29.97, 'auto', features).find(
        (option) => option.label === 'Find out when it starts',
      )?.value,
    ).toBe('detect:auto');
  });

  it('the rate after Film is 23.976', () => {
    expect(scanRate('film:auto', 'bff', 29.97)).toBeCloseTo(23.976, 3);
    expect(scanRate('film:auto', 'progressive', 30)).toBe(24);
    // Film always runs, whatever the file says; Find out when it starts is not known before the job.
    expect(scanRate('detect:auto', 'bff', 29.97)).toBe(29.97);
    expect(scanApplies('film:auto', 'progressive')).toBe(true);
    expect(scanApplies('detect:auto', 'progressive')).toBe(true);
  });

  it('a stored film choice stays listed without the feature, or at another rate', () => {
    expect(labels(29.97, 'film:auto', [])).toContain('Film · 23.976 fps');
    expect(labels(25, 'film:auto', [])).toContain('Film');
    expect(labels(29.97, 'detect:auto', [])).toContain('Find out when it starts');
  });

  it('the plan line reads Inverse telecine', () => {
    expect(deinterlaceName('film:auto', 29.97)).toBe('Inverse telecine');
    expect(deinterlaceName('detect:auto', 29.97)).toBe('Deinterlace');
    expect(deinterlaceName('frame:auto', 25)).toBe('Deinterlace');
    expect(deinterlaceName('field:auto', 25)).toBe('Deinterlace to 50 fps');
  });
});

describe('stepRows, the source rate of an image sequence', () => {
  const labels = (fps: number, override: number | null = null) =>
    sequenceRateOptions(fps, override).map((option) => option.label);

  it('the feature of the engine is one constant', () => {
    expect(SEQUENCE_INPUT_FEATURE).toBe('video_sequence_input');
  });

  it('lists From the sequence with its own rate, then the usual rates', () => {
    expect(labels(24)).toEqual([
      'From the sequence · 24 fps',
      '23.976 fps',
      '24 fps',
      '25 fps',
      '29.97 fps',
      '30 fps',
      '50 fps',
      '59.94 fps',
      '60 fps',
    ]);
    expect(labels(29.97)[0]).toBe('From the sequence · 29.97 fps');
  });

  it('From the sequence sends null and 25 sends 25', () => {
    const options = sequenceRateOptions(24, null);
    expect(options[0].value).toBeNull();
    expect(options.find((option) => option.label === '25 fps')?.value).toBe(25);
    expect(options.find((option) => option.label === '23.976 fps')?.value).toBe(23.976);
  });

  it('a stored 18 fps is listed as itself, in order', () => {
    const options = sequenceRateOptions(18, 18);
    expect(options.map((option) => option.label)).toEqual([
      'From the sequence',
      '18 fps',
      '23.976 fps',
      '24 fps',
      '25 fps',
      '29.97 fps',
      '30 fps',
      '50 fps',
      '59.94 fps',
      '60 fps',
    ]);
    expect(options[1].value).toBe(18);
  });

  it('a stored rate from the list is not listed twice, and its first option names no rate', () => {
    const options = sequenceRateOptions(25, 25);
    expect(options.filter((option) => option.label === '25 fps')).toHaveLength(1);
    expect(options[0].label).toBe('From the sequence');
  });

  it('with no rate known the first option names none', () => {
    expect(labels(0)[0]).toBe('From the sequence');
  });
});

describe('Dust & scratches model', () => {
  const { models } = demoSnapshot().catalog;
  const features = ['image_repair', 'image_repair_model'];
  const migan = () => structuredClone(models.find((model) => model.model_id === 'migan')!);

  it('repairModel finds migan with the feature, and nothing without the feature or the entry', () => {
    expect(repairModel(models, features)?.model_id).toBe('migan');
    expect(repairModel(models, ['image_repair'])).toBeUndefined();
    expect(repairModel(models, [])).toBeUndefined();
    expect(
      repairModel(
        models.filter((model) => model.model_id !== 'migan'),
        features,
      ),
    ).toBe(undefined);
  });

  it('startRepairStage asks for the download when another photo of the start has marks', () => {
    const missing = { ...migan(), installed: false };
    const ask = (o: Partial<Parameters<typeof startRepairStage>[0]> = {}) =>
      startRepairStage({
        model: missing,
        ticked: true,
        startMarked: true,
        plan: [],
        ...o,
      });
    expect(ask()).toMatchObject({
      kind: 'repair',
      role: 'step',
      label: 'Dust & scratches',
      installed: false,
      canDownload: true,
      sizeBytes: 28_079_181,
    });
    expect(ask()?.model?.model_id).toBe('migan');
    expect(ask({ startMarked: false })).toBeUndefined();
    expect(ask({ ticked: false })).toBeUndefined();
    expect(ask({ model: undefined })).toBeUndefined();
    expect(ask({ model: { ...missing, installed: true } })).toBeUndefined();
    // The open photo's own plan already holds the step.
    expect(
      ask({ plan: [{ kind: 'repair', role: 'step', label: 'x', installed: false } as never] }),
    ).toBeUndefined();
  });

  it('skips coming-soon step models for repairModel and backgroundModel', () => {
    const snapshot = demoSnapshot();
    const repair = repairModel(snapshot.catalog.models, features);
    const bg = backgroundModel(snapshot.catalog.models);
    expect(repair).toBeDefined();
    expect(bg).toBeDefined();
    const masked = snapshot.catalog.models.map((model) =>
      model.model_id === repair!.model_id || model.model_id === bg!.model_id
        ? { ...model, availability: 'coming_soon' as const }
        : model,
    );
    expect(repairModel(masked, features)).toBeUndefined();
    expect(backgroundModel(masked)).toBeUndefined();
  });

  it('stepModels, stepModelValue, and stepModelSelection order models and handle defaults', () => {
    const base = demoSnapshot().catalog.models[0];
    const mk = (id: string, patch: Partial<typeof base> = {}) => ({
      ...structuredClone(base),
      model_id: id,
      name: id,
      display_name: id,
      purposes: ['flicker'],
      preset_eligible: false,
      availability: 'available' as const,
      ...patch,
    });
    const list = [
      mk('soon_b', { display_name: 'Zeta', availability: 'coming_soon' }),
      mk('avail_b', { display_name: 'Beta' }),
      mk('avail_a', { display_name: 'Alpha' }),
      mk('soon_a', { display_name: 'Aardvark', availability: 'coming_soon' }),
    ];

    expect(stepModels('deflicker', list).map((m) => m.model_id)).toEqual([
      'avail_a',
      'avail_b',
      'soon_a',
      'soon_b',
    ]);
    expect(stepModelValue({}, 'deflicker', list)).toBe('');
    expect(
      stepModelValue(
        { step_stages: [{ step: 'deflicker', model_id: 'soon_a' }] },
        'deflicker',
        list,
      ),
    ).toBe('');
    expect(
      stepModelSelection(
        { step_stages: [{ step: 'deflicker', model_id: 'avail_a' }] },
        'deflicker',
        '',
        list,
      ),
    ).toEqual([]);

    const withDefault = list.map((m) =>
      m.model_id === 'avail_b' ? { ...m, preset_eligible: true } : m,
    );
    expect(stepModelValue({}, 'deflicker', withDefault)).toBe('avail_b');
    expect(stepModelSelection({}, 'deflicker', '', withDefault)).toEqual([
      { step: 'deflicker', model_id: STANDARD_STEP_MODEL },
    ]);
    expect(
      stepModelValue(
        { step_stages: [{ step: 'deflicker', model_id: STANDARD_STEP_MODEL }] },
        'deflicker',
        withDefault,
      ),
    ).toBe('');
  });
});
