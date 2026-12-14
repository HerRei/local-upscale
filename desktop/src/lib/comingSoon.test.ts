import { describe, expect, it } from 'vitest';
import {
  COMING_SOON_TIP,
  available,
  comingSoon,
  isComingSoon,
  withStoredModels,
} from './comingSoon';
import { demoSnapshot } from './demo';

describe('comingSoon helpers', () => {
  it('a model without the field is available', () => {
    expect(isComingSoon({})).toBe(false);
    expect(isComingSoon(undefined)).toBe(false);
    expect(isComingSoon({ availability: 'available' })).toBe(false);
    expect(isComingSoon({ availability: 'coming_soon' })).toBe(true);
  });

  it('splits available and comingSoon entries while preserving order', () => {
    const items = [
      { id: 'a' },
      { id: 'b', availability: 'coming_soon' as const },
      { id: 'c', availability: 'available' as const },
      { id: 'd', availability: 'coming_soon' as const },
    ];
    expect(available(items).map((item) => item.id)).toEqual(['a', 'c']);
    expect(comingSoon(items).map((item) => item.id)).toEqual(['b', 'd']);
  });

  it('exposes the W-01 tooltip copy', () => {
    expect(COMING_SOON_TIP).toBe(
      'These models are still being trained or tested. Each one ships in an update when it does better than what LocalSR uses today in a blind test. Until then LocalSR works as it does now.',
    );
  });

  it('withStoredModels treats stored stand-in ids as missing', () => {
    const snap = demoSnapshot();
    const standInPhoto = comingSoon(snap.catalog.models)[0];
    const standInVideo = comingSoon(snap.catalog.video_models)[0];
    const standInFix = comingSoon(snap.catalog.models).find((m) => m.fixes?.includes('colour'))!;
    const standInFace = comingSoon(snap.catalog.models).find((m) =>
      m.purposes.includes('face_recovery'),
    )!;

    const cleaned = withStoredModels(
      {
        ...snap.settings,
        selected_model_id: standInPhoto.model_id,
        selected_video_model_id: standInVideo.model_id,
        fix_stages: [{ fix: 'colour', model_id: standInFix.model_id }],
        step_stages: [{ step: 'faces', model_id: standInFace.model_id }],
        preset_pins: {
          'upscale/photo/best': standInPhoto.model_id,
          'upscale/photo/quick': 'span_photo_x4',
        },
      },
      snap.catalog,
      snap.edit,
    );

    expect(cleaned.selected_model_id).toBe('');
    expect(cleaned.selected_video_model_id).toBe('frame_by_frame');
    expect(cleaned.fix_stages).toEqual([{ fix: 'colour', model_id: '' }]);
    expect(cleaned.step_stages).toEqual([{ step: 'faces' }]);
    expect(cleaned.preset_pins).toEqual({ 'upscale/photo/quick': 'span_photo_x4' });
  });
});
