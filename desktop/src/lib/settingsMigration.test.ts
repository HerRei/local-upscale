import { describe, expect, it } from 'vitest';
import { demoSnapshot } from './demo';
import { available } from './comingSoon';
import { chooseFixModel, fitsFix } from './fixStages';
import { choosePresetModel, photoModelRunsAt1x } from './plan';
import { normalizedSettingsPatch } from './settingsMigration';
import type { AppSnapshot, UiSettings } from './types';

function snapshotWith(patch: Partial<UiSettings>): AppSnapshot {
  const base = demoSnapshot();
  return {
    ...base,
    settings: {
      ...base.settings,
      ...patch,
    },
  };
}

describe('normalizedSettingsPatch', () => {
  it('returns null when settings need no migration', () => {
    const snap = snapshotWith({
      task: 'upscale',
      quality: 'quick',
      selected_model_id: 'localsr_quick_x4_v1',
      output_scale: 4,
      fixes: ['noise'],
      fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
    });
    expect(normalizedSettingsPatch(snap)).toBeNull();
  });

  it('scrubs coming-soon stand-ins across stored model fields without mutating the input snapshot', () => {
    const base = demoSnapshot();
    const soonModel = base.catalog.models.find((m) => m.availability === 'coming_soon')!;
    const soonVideo = base.catalog.video_models.find((m) => m.availability === 'coming_soon')!;
    const soonAudio = (base.catalog.audio_models ?? []).find(
      (m) => m.availability === 'coming_soon',
    )!;
    const soonEdit = base.edit.models.find((m) => m.availability === 'coming_soon')!;

    const snap = snapshotWith({
      task: 'upscale',
      output_scale: 4,
      selected_model_id: soonModel.model_id,
      selected_video_model_id: soonVideo.model_id,
      video_audio_model: soonAudio.model_id,
      edit_model_id: soonEdit.model_id,
      fix_stages: [{ fix: 'noise', model_id: soonModel.model_id }],
      step_stages: [{ step: 'repair', model_id: soonModel.model_id }],
      preset_pins: { 'upscale:photo:best': soonModel.model_id, 'upscale:photo:quick': 'kept' },
    });

    const patch = normalizedSettingsPatch(snap);
    expect(patch).toEqual({
      selected_model_id: '',
      selected_video_model_id: 'frame_by_frame',
      video_audio_model: '',
      edit_model_id: '',
      fix_stages: [{ fix: 'noise', model_id: '' }],
      step_stages: [{ step: 'repair' }],
      preset_pins: { 'upscale:photo:quick': 'kept' },
    });
    // Input snapshot stays untouched (R3).
    expect(snap.settings.selected_model_id).toBe(soonModel.model_id);
  });

  it('drops the legacy faces chip while keeping remaining fixes', () => {
    const snap = snapshotWith({
      task: 'upscale',
      output_scale: 4,
      selected_model_id: 'localsr_quick_x4_v1',
      fixes: ['faces', 'noise'],
    });
    expect(normalizedSettingsPatch(snap)).toEqual({
      fixes: ['noise'],
    });
  });

  it('migrates photo upscale at 1x with fix stages to denoise and replaces non-fitting fix models', () => {
    const base = demoSnapshot();
    const expectedBlur = chooseFixModel(base, 'blur', 'best', {})!;
    const noiseModel = available(base.catalog.models).find((m) => fitsFix(m, 'noise'))!;
    const snap = snapshotWith({
      task: 'upscale',
      quality: 'custom',
      output_scale: 1,
      selected_model_id: 'localsr_quick_x4_v1',
      fixes: ['noise', 'blur'],
      fix_stages: [
        { fix: 'noise', model_id: noiseModel.model_id },
        { fix: 'blur', model_id: 'localsr_quick_x4_v1' },
      ],
    });

    const patch = normalizedSettingsPatch(snap);
    expect(patch).toEqual({
      task: 'denoise',
      output_scale: 1,
      fix_stages: [
        { fix: 'noise', model_id: noiseModel.model_id },
        { fix: 'blur', model_id: expectedBlur.model_id },
      ],
      fixes: ['noise', 'blur'],
      selected_model_id: expectedBlur.model_id,
      halo: expectedBlur.recommended_halo,
    });
  });

  it('migrates photo upscale at 1x with no fix stages by falling back to a 1x denoise model when current model is not 1x', () => {
    const base = demoSnapshot();
    const fallback = choosePresetModel(base, 'denoise', 'quick', 'photo', {})!;
    const snap = snapshotWith({
      task: 'upscale',
      quality: 'quick',
      content: 'photo',
      output_scale: 1,
      selected_model_id: 'localsr_quick_x4_v1',
      fix_stages: [],
      fixes: [],
    });

    const patch = normalizedSettingsPatch(snap);
    expect(patch).toEqual({
      task: 'denoise',
      output_scale: 1,
      fix_stages: [],
      fixes: [],
      selected_model_id: fallback.model_id,
      halo: fallback.recommended_halo,
    });
  });

  it('keeps an existing 1x model when migrating photo upscale 1x with no fix stages', () => {
    const oneX = available(demoSnapshot().catalog.models).find((m) => m.native_scale === 1)!;
    const snap = snapshotWith({
      task: 'upscale',
      quality: 'quick',
      output_scale: 1,
      selected_model_id: oneX.model_id,
      fix_stages: [],
      fixes: [],
    });

    const patch = normalizedSettingsPatch(snap);
    expect(patch).toEqual({
      task: 'denoise',
      output_scale: 1,
      fix_stages: [],
      fixes: [],
    });
  });

  it('keeps photo upscale at 1x for a photo bundle that supports 1x', () => {
    const base = demoSnapshot();
    const bundle1x = available(base.catalog.photo_models ?? []).find((m) => photoModelRunsAt1x(m));
    expect(bundle1x).toBeDefined();
    const snap = snapshotWith({
      task: 'upscale',
      output_scale: 1,
      selected_model_id: bundle1x!.model_id,
      fix_stages: [],
      fixes: [],
    });
    expect(normalizedSettingsPatch(snap)).toBeNull();
  });

  it('migrates frame-by-frame video upscale at 1x to video denoise', () => {
    const base = demoSnapshot();
    const expectedNoise = chooseFixModel(base, 'noise', 'quick', {})!;
    const snap = snapshotWith({
      task: 'video',
      video_task: 'upscale',
      selected_video_model_id: 'frame_by_frame',
      quality: 'quick',
      output_scale: 1,
      fix_stages: [{ fix: 'noise', model_id: 'localsr_quick_x4_v1' }],
      fixes: ['noise'],
    });

    const patch = normalizedSettingsPatch(snap);
    expect(patch).toEqual({
      video_task: 'denoise',
      selected_video_model_id: 'frame_by_frame',
      output_scale: 1,
      fix_stages: [{ fix: 'noise', model_id: expectedNoise.model_id }],
      fixes: ['noise'],
      selected_model_id: expectedNoise.model_id,
      halo: expectedNoise.recommended_halo,
    });
  });

  it('leaves temporal video upscale at 1x alone when a target resolution is set', () => {
    const videoModel = available(demoSnapshot().catalog.video_models).find(
      (m) => m.model_id !== 'frame_by_frame',
    )!;
    const snap = snapshotWith({
      task: 'video',
      video_task: 'upscale',
      selected_video_model_id: videoModel.model_id,
      output_scale: 1,
      video_target_resolution: 1080,
      fix_stages: [],
      fixes: [],
    });
    expect(normalizedSettingsPatch(snap)).toBeNull();
  });

  it('populates fix_stages for photo denoise when a fitting model is selected without stages', () => {
    const noiseModel = available(demoSnapshot().catalog.models).find((m) => fitsFix(m, 'noise'))!;
    const snap = snapshotWith({
      task: 'denoise',
      selected_model_id: noiseModel.model_id,
      fix_stages: [],
      fixes: [],
    });

    expect(normalizedSettingsPatch(snap)).toEqual({
      fix_stages: [{ fix: 'noise', model_id: noiseModel.model_id }],
      fixes: ['noise'],
      halo: noiseModel.recommended_halo,
    });
  });

  it('clears selected_model_id for photo denoise when the model fits no fix, and skips __custom__', () => {
    const nonFix = snapshotWith({
      task: 'denoise',
      selected_model_id: 'localsr_quick_x4_v1',
      fix_stages: [],
      fixes: [],
    });
    expect(normalizedSettingsPatch(nonFix)).toEqual({ selected_model_id: '' });

    const custom = snapshotWith({
      task: 'denoise',
      selected_model_id: '__custom__',
      fix_stages: [],
      fixes: [],
    });
    expect(normalizedSettingsPatch(custom)).toBeNull();
  });

  it('migrates no-chip video denoise: picks noise fallback when no video option is active, and skips when one is', () => {
    const base = demoSnapshot();
    const expectedNoise = chooseFixModel(base, 'noise', 'quick', {})!;

    const bare = snapshotWith({
      task: 'video',
      video_task: 'denoise',
      quality: 'quick',
      selected_model_id: '',
      fix_stages: [],
      fixes: [],
      deflicker: false,
      video_interpolation: 'off',
      video_clean_audio: false,
    });
    expect(normalizedSettingsPatch(bare)).toEqual({
      fix_stages: [{ fix: 'noise', model_id: expectedNoise.model_id }],
      fixes: ['noise'],
      selected_model_id: expectedNoise.model_id,
      halo: expectedNoise.recommended_halo,
    });

    const withDeflicker = snapshotWith({
      task: 'video',
      video_task: 'denoise',
      quality: 'quick',
      selected_model_id: '',
      fix_stages: [],
      fixes: [],
      deflicker: true,
      video_interpolation: 'off',
      video_clean_audio: false,
    });
    expect(normalizedSettingsPatch(withDeflicker)).toBeNull();
  });
});
