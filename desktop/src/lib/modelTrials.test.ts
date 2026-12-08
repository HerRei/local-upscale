import { describe, expect, it } from 'vitest';
import { demoSnapshot } from './demo';
import { keptTrialSettings, trialIncompatibility, trialTime } from './modelTrials';

describe('model trials', () => {
  it('gives a total only when every model was measured', () => {
    expect(
      trialTime([
        { model_id: 'a', model_label: 'A', seconds: 20 },
        { model_id: 'b', model_label: 'B', seconds: 40 },
      ]),
    ).toBe('≈ 1:00 in total');
    expect(
      trialTime([
        { model_id: 'a', model_label: 'A', seconds: 20 },
        { model_id: 'b', model_label: 'B', seconds: null },
      ]),
    ).toBe('≈ 20 s measured · not yet measured for B');
    expect(trialTime([{ model_id: 'b', model_label: 'B', seconds: null }])).toBe(
      'Time not yet measured for B',
    );
  });

  it('refuses models that cannot keep the shown scale, fix or Faces', () => {
    const snapshot = demoSnapshot();
    const models = snapshot.catalog.models.map((model) => ({ ...model, installed: true }));
    const settings = { ...snapshot.settings, task: 'upscale' as const, output_scale: 4 };
    const two = models.find((m) => m.native_scale === 2 && !m.purposes.includes('face'));
    const four = models.find((m) => m.native_scale === 4 && !m.purposes.includes('face'));
    expect(two && trialIncompatibility(two, settings)).toBe('Cannot keep 4×');
    expect(four && trialIncompatibility(four, settings)).toBe('');
    expect(four && trialIncompatibility({ ...four, installed: false }, settings)).toBe(
      'Not installed',
    );
    const restore = {
      ...settings,
      task: 'denoise' as const,
      fixes: ['blur' as const],
      fix_stages: [{ fix: 'blur' as const, model_id: 'x' }],
    };
    const denoiser = models.find(
      (m) =>
        m.native_scale === 1 && m.purposes.includes('denoise') && !m.purposes.includes('deblur'),
    );
    if (denoiser && !denoiser.fixes?.includes('blur'))
      expect(trialIncompatibility(denoiser, restore)).toBe('Does not fix Blur');
    // With several fixes the last one is Restore's own: a candidate must fix that one.
    const several = {
      ...restore,
      fixes: ['jpeg' as const, 'blur' as const],
      fix_stages: [
        { fix: 'jpeg' as const, model_id: 'a' },
        { fix: 'blur' as const, model_id: 'b' },
      ],
    };
    if (denoiser && !denoiser.fixes?.includes('blur'))
      expect(trialIncompatibility(denoiser, several)).toBe('Does not fix Blur');
    // The old Faces chip of a stored setting is not a fix of the job any more.
    expect(keptTrialSettings({ ...settings, fixes: ['jpeg', 'faces'] })).toBe(
      '4×, JPEG artifacts fix, ' + settings.output_format.toUpperCase(),
    );
  });

  it('allows 2x upscalers and names the target size when target_size is set in Upscale', () => {
    const snapshot = demoSnapshot();
    const models = snapshot.catalog.models.map((model) => ({ ...model, installed: true }));
    const two = models.find((m) => m.native_scale === 2 && !m.purposes.includes('face'))!;
    const targeted = {
      ...snapshot.settings,
      task: 'upscale' as const,
      output_scale: 4,
      output_format: 'png' as const,
      target_size: { kind: 'long_edge' as const, pixels: 1800 },
      fixes: [],
    };
    expect(trialIncompatibility(two, targeted)).toBe('');
    expect(keptTrialSettings(targeted)).toBe('1800 px, PNG');
  });

  it('refuses models that require license confirmation', () => {
    const snapshot = demoSnapshot();
    const models = snapshot.catalog.models.map((model) => ({ ...model, installed: true }));
    const settings = { ...snapshot.settings, task: 'upscale' as const, output_scale: 4 };
    const four = models.find((m) => m.native_scale === 4 && !m.purposes.includes('face'))!;
    expect(trialIncompatibility({ ...four, terms_acceptance_required: true }, settings)).toBe(
      'Requires license confirmation',
    );
  });
});
