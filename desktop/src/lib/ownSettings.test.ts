import { describe, expect, it } from 'vitest';
import { demoSnapshot } from './demo';
import {
  effectiveSettings,
  enhancePart,
  incompatibleOwnSettingsError,
  incompatibleOwnSettingsReason,
  scopeLabel,
  showScopeSwitch,
} from './ownSettings';
import type { EnhanceSettings, MediaItem } from './types';

function makePhoto(id: string, own?: EnhanceSettings | null): MediaItem {
  return {
    id,
    path: `/photos/${id}.jpg`,
    name: `${id}.jpg`,
    kind: 'image',
    width: 4032,
    height: 3024,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: '',
    probe_status: 'ready',
    error: '',
    selected: false,
    own_settings: own,
  };
}

describe('ownSettings', () => {
  it('a photo with its own settings reads them, another reads the shared ones', () => {
    const shared = {
      ...demoSnapshot().settings,
      quality: 'quick' as const,
      content: 'photo' as const,
      output_scale: 4,
      fixes: ['noise' as const],
      fix_stages: [{ fix: 'noise' as const, model_id: 'denoise_realplksr_1x' }],
      step_stages: [{ step: 'sharpen', params: { strength: 0.5 } }],
      selected_model_id: 'localsr_quick_x4_v1',
      output_directory: '/shared/out',
      output_format: 'png' as const,
      device_id: 'mps',
      tile_size: 256,
    };
    const own: EnhanceSettings = {
      quality: 'best',
      content: 'illustration',
      fixes: ['blur'],
      preset_pins: { 'upscale/illustration/best': 'localsr_illustration_s_x4_v1' },
      selected_model_id: 'localsr_illustration_s_x4_v1',
      selected_video_model_id: 'frame_by_frame',
      fix_stages: [{ fix: 'blur', model_id: 'nafnet_gopro_width64' }],
      step_stages: [{ step: 'lowlight', params: { strength: 0.6 } }],
      primary_params: { creativity: 0.4 },
      output_scale: 2,
      target_size: { kind: 'long_edge', pixels: 2400 },
    };
    const withOwn = makePhoto('market', own);
    const withoutOwn = makePhoto('bridge', null);

    const effOwn = effectiveSettings(shared, withOwn);
    expect(effOwn.quality).toBe('best');
    expect(effOwn.content).toBe('illustration');
    expect(effOwn.output_scale).toBe(2);
    expect(effOwn.fixes).toEqual(['blur']);
    expect(effOwn.fix_stages).toEqual(own.fix_stages);
    expect(effOwn.step_stages).toEqual(own.step_stages);
    expect(effOwn.selected_model_id).toBe('localsr_illustration_s_x4_v1');
    expect(effOwn.primary_params).toEqual({ creativity: 0.4 });
    expect(effOwn.target_size).toEqual({ kind: 'long_edge', pixels: 2400 });
    // Shared output and hardware settings stay shared.
    expect(effOwn.output_directory).toBe('/shared/out');
    expect(effOwn.output_format).toBe('png');
    expect(effOwn.device_id).toBe('mps');
    expect(effOwn.tile_size).toBe(256);

    const effShared = effectiveSettings(shared, withoutOwn);
    expect(effShared).toBe(shared);
  });

  it('enhancePart leaves out output and hardware', () => {
    const shared = {
      ...demoSnapshot().settings,
      task: 'upscale' as const,
      quality: 'best' as const,
      content: 'film' as const,
      output_scale: 2,
      fixes: ['noise' as const],
      fix_stages: [{ fix: 'noise' as const, model_id: 'scunet_color_real_psnr' }],
      step_stages: [{ step: 'grain', params: { strength: 0.3 } }],
      preset_pins: { 'upscale/film/best': 'hat_s_x4' },
      selected_model_id: 'hat_s_x4',
      selected_video_model_id: 'frame_by_frame',
      primary_params: { creativity: 0.5 },
      target_size: { kind: 'width' as const, pixels: 1920 },
      output_directory: '/Users/test/Desktop',
      output_format: 'jpg' as const,
      jpeg_quality: 92,
      device_id: 'mps',
      tile_size: 512,
      halo: 32,
      precision: 'fp16',
      safe_memory: true,
      low_priority: true,
    };

    const part = enhancePart(shared);
    expect(part).toEqual({
      quality: 'best',
      content: 'film',
      fixes: ['noise'],
      preset_pins: { 'upscale/film/best': 'hat_s_x4' },
      selected_model_id: 'hat_s_x4',
      selected_video_model_id: 'frame_by_frame',
      fix_stages: [{ fix: 'noise', model_id: 'scunet_color_real_psnr' }],
      step_stages: [{ step: 'grain', params: { strength: 0.3 } }],
      primary_params: { creativity: 0.5 },
      output_scale: 2,
      target_size: { kind: 'width', pixels: 1920 },
    });
    const record = part as unknown as Record<string, unknown>;
    expect(record.output_directory).toBeUndefined();
    expect(record.output_format).toBeUndefined();
    expect(record.jpeg_quality).toBeUndefined();
    expect(record.device_id).toBeUndefined();
    expect(record.tile_size).toBeUndefined();
    expect(record.halo).toBeUndefined();
    expect(record.precision).toBeUndefined();
    expect(record.safe_memory).toBeUndefined();
    expect(record.low_priority).toBeUndefined();
    expect(record.task).toBeUndefined();
  });

  it('scopeLabel names photos, videos, and mixed lists', () => {
    expect(scopeLabel('image', false)).toMatchObject({ all: 'All photos', one: 'This photo' });
    expect(scopeLabel('video', false)).toMatchObject({ all: 'All videos', one: 'This video' });
    expect(scopeLabel('image', true)).toMatchObject({ all: 'All files', one: 'This file' });
    expect(scopeLabel('video', true)).toMatchObject({ all: 'All files', one: 'This file' });
  });

  it('showScopeSwitch shows only in Upscale & restore with 2+ items of the open kind', () => {
    const p1 = makePhoto('p1');
    const p2 = makePhoto('p2');
    const v1: MediaItem = { ...makePhoto('v1'), kind: 'video', name: 'clip.mp4' };

    expect(showScopeSwitch('upscale', [p1], p1)).toBe(false);
    expect(showScopeSwitch('upscale', [p1, v1], p1)).toBe(false);
    expect(showScopeSwitch('upscale', [p1, p2], p1)).toBe(true);
    expect(showScopeSwitch('denoise', [p1, p2], p1)).toBe(true);
    expect(showScopeSwitch('edit', [p1, p2], p1)).toBe(false);
    expect(showScopeSwitch('video', [v1, { ...v1, id: 'v2' }], v1)).toBe(true);
  });

  it('rejects incompatible custom-path, task, video-task, and target-resolution patches in item scope', () => {
    const shared = {
      ...demoSnapshot().settings,
      task: 'upscale' as const,
      video_task: 'upscale' as const,
      selected_model_id: 'localsr_quick_x4_v1',
      custom_model_path: '/models/a.safetensors',
      video_target_resolution: 0,
    };
    const own = enhancePart(shared);
    const photo = makePhoto('p1', own);
    const sharedPhoto = makePhoto('p2', null);

    // Shared scope never rejects.
    expect(
      incompatibleOwnSettingsReason(shared, sharedPhoto, {
        selected_model_id: '__custom__',
        custom_model_path: '/models/b.safetensors',
      }),
    ).toBeNull();

    // Custom checkpoint path mismatch vs matching shared checkpoint vs catalog model.
    expect(
      incompatibleOwnSettingsReason(shared, photo, {
        selected_model_id: '__custom__',
        custom_model_path: '/models/b.safetensors',
      }),
    ).toBe('custom_model');
    expect(
      incompatibleOwnSettingsReason(shared, photo, {
        selected_model_id: '__custom__',
        custom_model_path: '/models/a.safetensors',
      }),
    ).toBeNull();
    expect(
      incompatibleOwnSettingsReason(shared, photo, {
        selected_model_id: 'localsr_quick_x4_v1',
        custom_model_path: '',
      }),
    ).toBeNull();
    expect(
      incompatibleOwnSettingsReason({ ...shared, custom_model_path: '' }, photo, {
        selected_model_id: '__custom__',
        custom_model_path: '/models/b.safetensors',
      }),
    ).toBe('custom_model');

    // Task changes are rejected; same task is allowed.
    expect(incompatibleOwnSettingsReason(shared, photo, { task: 'denoise' })).toBe('task');
    expect(incompatibleOwnSettingsReason(shared, photo, { task: 'edit' })).toBe('task');
    expect(
      incompatibleOwnSettingsReason(shared, photo, { task: 'upscale', output_scale: 4 }),
    ).toBeNull();

    // Video task and target-resolution changes are rejected in video item scope.
    const videoShared = {
      ...shared,
      task: 'video' as const,
      video_task: 'denoise' as const,
      output_scale: 1,
      video_target_resolution: 1080,
    };
    const restoreClip: MediaItem = {
      ...makePhoto('v1', enhancePart(videoShared)),
      kind: 'video',
    };
    const upscaleClip: MediaItem = {
      ...makePhoto('v2', enhancePart({ ...videoShared, video_task: 'upscale', output_scale: 4 })),
      kind: 'video',
    };
    expect(
      incompatibleOwnSettingsReason(videoShared, restoreClip, {
        video_task: 'upscale',
        selected_video_model_id: 'seedvr2_7b_fp8',
      }),
    ).toBe('video_task');
    expect(
      incompatibleOwnSettingsReason({ ...videoShared, video_task: 'upscale' }, upscaleClip, {
        output_scale: 3,
        video_target_resolution: 0,
      }),
    ).toBe('video_target_resolution');
    expect(
      incompatibleOwnSettingsReason(
        { ...videoShared, video_task: 'upscale', video_target_resolution: 0 },
        upscaleClip,
        { output_scale: 3, video_target_resolution: 0 },
      ),
    ).toBeNull();

    // User-facing errors name the matching shared scope label.
    expect(incompatibleOwnSettingsError('custom_model', scopeLabel('image', false))).toEqual({
      title: 'Requires All photos',
      message:
        'Choosing a different custom checkpoint is shared. Switch to All photos first, then choose it.',
    });
    expect(
      incompatibleOwnSettingsError('video_target_resolution', scopeLabel('video', false)),
    ).toEqual({
      title: 'Requires All videos',
      message:
        'Switching between a target resolution and a scale factor is shared. Switch to All videos first.',
    });
  });

  it('derives item-level task and video_task from own_settings even when shared switches Same <-> 2x/4x, and blocks shared video option mutations', () => {
    const base = demoSnapshot().settings;
    const upscaleOwn: EnhanceSettings = {
      ...enhancePart({ ...base, task: 'upscale', output_scale: 4 }),
      selected_model_id: 'localsr_quick_x4_v1',
      output_scale: 4,
    };
    const restoreOwn: EnhanceSettings = {
      ...enhancePart({ ...base, task: 'denoise', output_scale: 1 }),
      selected_model_id: 'denoise_realplksr_1x',
      fixes: ['noise'],
      fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
      output_scale: 1,
    };
    const kandinsky1xOwn: EnhanceSettings = {
      ...upscaleOwn,
      selected_model_id: 'kandinsky_imagesr_2_q8',
      output_scale: 1,
    };

    // Shared flips to denoise (1x), yet the 4x own_settings photo and 1x Kandinsky photo stay upscale.
    const sharedDenoise = { ...base, task: 'denoise' as const, output_scale: 1 };
    expect(effectiveSettings(sharedDenoise, makePhoto('u', upscaleOwn)).task).toBe('upscale');
    expect(effectiveSettings(sharedDenoise, makePhoto('k', kandinsky1xOwn)).task).toBe('upscale');

    // Shared flips to upscale (4x), yet the 1x own_settings photo stays denoise.
    const sharedUpscale = { ...base, task: 'upscale' as const, output_scale: 4 };
    expect(effectiveSettings(sharedUpscale, makePhoto('r', restoreOwn)).task).toBe('denoise');

    // Same derivation for videos: 1x frame-by-frame stays denoise while 2x or temporal stays upscale.
    const videoUpscaleShared = {
      ...base,
      task: 'video' as const,
      video_task: 'upscale' as const,
      output_scale: 2,
      video_target_resolution: 1080,
      deflicker: false,
      video_interpolation: 'off' as const,
      video_clean_audio: false,
    };
    const videoRestoreClip: MediaItem = {
      ...makePhoto('vr', { ...restoreOwn, selected_video_model_id: 'frame_by_frame' }),
      kind: 'video',
    };
    const effVideoRestore = effectiveSettings(videoUpscaleShared, videoRestoreClip);
    expect(effVideoRestore.video_task).toBe('denoise');
    expect(effVideoRestore.video_target_resolution).toBe(0);

    // Shared-only video toggles (deflicker, Frames, Clean up audio) are rejected under own_settings.
    const videoUpscaleClip: MediaItem = {
      ...makePhoto('vu', { ...upscaleOwn, selected_video_model_id: 'frame_by_frame' }),
      kind: 'video',
    };
    expect(
      incompatibleOwnSettingsReason(videoUpscaleShared, videoUpscaleClip, { deflicker: true }),
    ).not.toBeNull();
    expect(
      incompatibleOwnSettingsReason(videoUpscaleShared, videoUpscaleClip, {
        video_clean_audio: true,
      }),
    ).not.toBeNull();
    expect(
      incompatibleOwnSettingsReason(videoUpscaleShared, videoUpscaleClip, {
        video_interpolation: 'x2',
      }),
    ).not.toBeNull();
  });
});
