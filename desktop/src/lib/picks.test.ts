import { describe, expect, it } from 'vitest';
import { demoSnapshot } from './demo';
import { chooseFixModel } from './fixStages';
import {
  NO_PICKS,
  changedPicks,
  clearedOn,
  pinsFor,
  withPick,
  withoutPick,
  type SessionPicks,
} from './picks';
import { choosePresetModel, resolvePlan } from './plan';
import type { UiSettings } from './types';

const snapshot = demoSnapshot();
const options = { usingTemporalVideo: false };

function settingsWith(patch: Partial<UiSettings>): UiSettings {
  return {
    ...snapshot.settings,
    task: 'upscale',
    content: 'photo',
    quality: 'quick',
    output_scale: 4,
    preset_pins: {},
    ...patch,
  };
}

// The models Quick and Best use for Noise and for the Photo upscaler, and others to pick.
const quickNoise = chooseFixModel(snapshot, 'noise', 'quick')!.model_id;
const bestNoise = chooseFixModel(snapshot, 'noise', 'best')!.model_id;
// Best noise defaults to SCUNet on every device (GD-3 b1 + 13 Dec real-photo check),
// so NAFNet SIDD is the third, hand-picked noise model.
const otherNoise = 'nafnet_sidd_width64';
const quickPhoto = choosePresetModel(snapshot, 'upscale', 'quick', 'photo')!.model_id;
const otherPhoto = snapshot.catalog.models.find(
  (model) =>
    model.model_id !== quickPhoto &&
    model.native_scale === 4 &&
    model.purposes.includes('photo') &&
    model.commercial_use_allowed === true,
)!.model_id;

/** The plan the resolver would build once the picks are laid over the pins. */
function planFor(settings: UiSettings, picks: SessionPicks) {
  const pins = pinsFor(settings, picks);
  const fixes = settings.fix_stages.map((stage) => ({
    ...stage,
    model_id: chooseFixModel(snapshot, stage.fix, 'quick', pins)?.model_id ?? '',
  }));
  const primary = choosePresetModel(snapshot, 'upscale', 'quick', settings.content, pins);
  return resolvePlan(
    snapshot,
    { ...settings, fix_stages: fixes, selected_model_id: primary!.model_id },
    options,
  );
}

describe('the models differ, so the tests can tell them apart', () => {
  it('has distinct Quick and Best models for Noise and another model to pick', () => {
    expect(quickNoise).not.toBe(bestNoise);
    expect([quickNoise, bestNoise]).not.toContain(otherNoise);
    expect(otherPhoto).toBeTruthy();
    expect(otherPhoto).not.toBe(quickPhoto);
  });
});

describe('pinsFor', () => {
  it("a fix pick is laid over the pressed quality's slot only", () => {
    const settings = settingsWith({
      quality: 'quick',
      preset_pins: { 'fix/noise/best': 'my_saved_best', 'fix/blur/quick': 'my_saved_blur' },
    });
    const pins = pinsFor(settings, withPick(NO_PICKS, 'noise', otherNoise));
    expect(pins).toEqual({
      'fix/noise/best': 'my_saved_best',
      'fix/blur/quick': 'my_saved_blur',
      'fix/noise/quick': otherNoise,
    });
    // The settings' own pins are not touched.
    expect(settings.preset_pins).toEqual({
      'fix/noise/best': 'my_saved_best',
      'fix/blur/quick': 'my_saved_blur',
    });
    expect(
      pinsFor(settingsWith({ quality: 'best' }), withPick(NO_PICKS, 'noise', otherNoise)),
    ).toEqual({ 'fix/noise/best': otherNoise });
  });

  it("an upscaler pick uses this task and content's slot", () => {
    const picks = withPick(NO_PICKS, 'upscaler', otherPhoto);
    expect(pinsFor(settingsWith({ quality: 'quick', content: 'photo' }), picks)).toEqual({
      'upscale/photo/quick': otherPhoto,
    });
    expect(pinsFor(settingsWith({ quality: 'best', content: 'illustration' }), picks)).toEqual({
      'upscale/illustration/best': otherPhoto,
    });
    // Same size has no upscaler: the pick has no slot there.
    expect(pinsFor(settingsWith({ task: 'denoise', quality: 'quick' }), picks)).toEqual({});
  });

  it('no pick under custom', () => {
    const settings = settingsWith({ quality: 'custom', preset_pins: { 'fix/noise/quick': 'x' } });
    const picks = withPick(withPick(NO_PICKS, 'noise', otherNoise), 'upscaler', otherPhoto);
    expect(pinsFor(settings, picks)).toBe(settings.preset_pins);
    expect(pinsFor(settingsWith({ quality: '' }), picks)).toEqual({});
  });
});

describe('changedPicks', () => {
  const noiseOn = [{ fix: 'noise' as const, model_id: '' }];

  it('counts a fix pick and an upscaler pick that the plan uses', () => {
    const settings = settingsWith({ fix_stages: noiseOn, fixes: ['noise'] });
    const picks = withPick(withPick(NO_PICKS, 'noise', otherNoise), 'upscaler', otherPhoto);
    const plan = planFor(settings, picks);
    const changed = changedPicks(snapshot, settings, plan, picks);
    expect(
      changed.map((entry) => [entry.key, entry.model.model_id, entry.preset?.model_id]),
    ).toEqual([
      ['noise', otherNoise, quickNoise],
      ['upscaler', otherPhoto, quickPhoto],
    ]);
  });

  it("a pick equal to the preset's model is not counted", () => {
    const settings = settingsWith({ fix_stages: noiseOn, fixes: ['noise'] });
    const picks = withPick(withPick(NO_PICKS, 'noise', quickNoise), 'upscaler', quickPhoto);
    const plan = planFor(settings, picks);
    expect(changedPicks(snapshot, settings, plan, picks)).toEqual([]);
  });

  it('a saved pin alone is not counted', () => {
    const settings = settingsWith({
      fix_stages: noiseOn,
      fixes: ['noise'],
      preset_pins: { 'fix/noise/quick': otherNoise, 'upscale/photo/quick': otherPhoto },
    });
    const plan = planFor(settings, NO_PICKS);
    expect(plan.find((stage) => stage.fix === 'noise')?.model?.model_id).toBe(otherNoise);
    expect(changedPicks(snapshot, settings, plan, NO_PICKS)).toEqual([]);
    // A pick that is also what the saved pin gives is the preset's model too.
    const same = withPick(NO_PICKS, 'noise', otherNoise);
    expect(changedPicks(snapshot, settings, planFor(settings, same), same)).toEqual([]);
  });

  it('leaves out a pick whose fix is not in the plan or that the plan did not use', () => {
    const settings = settingsWith({ fix_stages: [], fixes: [] });
    const picks = withPick(NO_PICKS, 'noise', otherNoise);
    expect(changedPicks(snapshot, settings, planFor(settings, picks), picks)).toEqual([]);
    const ticked = settingsWith({ fix_stages: noiseOn, fixes: ['noise'] });
    // The plan was built without the pick (the resolver refused it): not counted.
    expect(changedPicks(snapshot, ticked, planFor(ticked, NO_PICKS), picks)).toEqual([]);
  });

  it('counts nothing under custom, in Edit or without a task', () => {
    const picks = withPick(NO_PICKS, 'upscaler', otherPhoto);
    const settings = settingsWith({});
    const plan = planFor(settings, picks);
    expect(changedPicks(snapshot, { ...settings, quality: 'custom' }, plan, picks)).toEqual([]);
    expect(changedPicks(snapshot, { ...settings, task: 'edit' }, plan, picks)).toEqual([]);
    expect(changedPicks(snapshot, { ...settings, task: '' }, plan, picks)).toEqual([]);
  });
});

describe('what ends a pick', () => {
  const all = withPick(
    withPick(withPick(NO_PICKS, 'noise', otherNoise), 'blur', 'b'),
    'upscaler',
    'u',
  );

  it('unticking, a Quality press, Reset and a Content change clear what the spec says', () => {
    expect(clearedOn(all, { type: 'unticked', fix: 'noise' })).toEqual({
      fixes: { blur: 'b' },
      upscaler: 'u',
    });
    expect(clearedOn(all, { type: 'content' })).toEqual({
      fixes: { noise: otherNoise, blur: 'b' },
    });
    expect(clearedOn(all, { type: 'quality' })).toEqual(NO_PICKS);
    expect(clearedOn(all, { type: 'reset' })).toEqual(NO_PICKS);
  });

  it('removes one pick without touching the others or the original', () => {
    expect(withoutPick(all, 'upscaler')).toEqual({ fixes: { noise: otherNoise, blur: 'b' } });
    expect(withoutPick(all, 'blur')).toEqual({ fixes: { noise: otherNoise }, upscaler: 'u' });
    expect(all).toEqual({ fixes: { noise: otherNoise, blur: 'b' }, upscaler: 'u' });
    expect(withoutPick(NO_PICKS, 'noise')).toEqual(NO_PICKS);
    expect(NO_PICKS).toEqual({ fixes: {} });
  });
});
