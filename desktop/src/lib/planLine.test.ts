import { describe, expect, it } from 'vitest';
import type { PlanStage } from './plan';
import { multiFramePhotoNote, planLine, unpaintedStepsNote, withAutoDeinterlace } from './planLine';
import type { MediaItem, UiSettings } from './types';

function stage(overrides: Partial<PlanStage>): PlanStage {
  return {
    kind: 'upscale',
    role: 'primary',
    label: 'Upscale ×4',
    installed: true,
    canDownload: false,
    needsFile: false,
    sizeBytes: 0,
    ...overrides,
  };
}

const baseSettings: Pick<
  UiSettings,
  'task' | 'output_scale' | 'video_target_resolution' | 'video_interpolation'
> = {
  task: 'upscale',
  output_scale: 4,
  video_target_resolution: 0,
  video_interpolation: 'off',
};

const photo: Pick<MediaItem, 'kind'> = { kind: 'image' };
const video: Pick<MediaItem, 'kind'> = { kind: 'video' };

describe('planLine with SDR to HDR', () => {
  it('the plan line ends with SDR to HDR', () => {
    const settings = { ...baseSettings, task: 'video' as const, output_scale: 2 };
    const stages: PlanStage[] = [
      stage({ kind: 'restore', role: 'fix', fix: 'noise', label: 'Fix noise' }),
      stage({ kind: 'upscale', role: 'primary', label: 'Upscale ×2' }),
      stage({ kind: 'sdr_to_hdr', role: 'step', label: 'SDR to HDR' }),
    ];
    expect(planLine(stages, settings, video)).toEqual(['Noise', 'Upscale 2×', 'SDR to HDR']);
  });
});

describe('planLine', () => {
  it('returns an empty list for an empty plan', () => {
    expect(planLine([], baseSettings, photo)).toEqual([]);
  });

  it('formats fix stages and preserves a moved order', () => {
    const stages: PlanStage[] = [
      stage({ kind: 'restore', role: 'fix', fix: 'noise', label: 'Fix noise' }),
      stage({ kind: 'restore', role: 'fix', fix: 'blur', label: 'Fix blur' }),
      stage({ kind: 'deblock', role: 'fix', fix: 'jpeg', label: 'Fix JPEG' }),
      stage({ kind: 'restore', role: 'fix', fix: 'colour', label: 'Colour' }),
      stage({ kind: 'upscale', role: 'primary', label: 'Upscale ×4' }),
    ];
    expect(planLine(stages, baseSettings, photo)).toEqual([
      'Noise',
      'Blur',
      'JPEG',
      'Colour',
      'Upscale 4×',
    ]);
  });

  it('names jpeg Compression on video and uses primary fix label when restoring', () => {
    const stages: PlanStage[] = [
      stage({ kind: 'deblock', role: 'primary', fix: 'jpeg', label: 'Fix JPEG' }),
    ];
    expect(planLine(stages, { ...baseSettings, task: 'video', output_scale: 1 }, video)).toEqual([
      'Compression',
    ]);
  });

  it('formats upscale with output_scale and video_target_resolution', () => {
    expect(
      planLine(
        [stage({ kind: 'upscale', role: 'primary', label: 'Upscale ×2' })],
        { ...baseSettings, output_scale: 2 },
        photo,
      ),
    ).toEqual(['Upscale 2×']);

    expect(
      planLine(
        [stage({ kind: 'video', role: 'primary', label: 'Upscale' })],
        { ...baseSettings, task: 'video', video_target_resolution: 1080 },
        video,
      ),
    ).toEqual(['Upscale to 1080 px']);
  });

  it('formats own-file restore without a fix as Fix', () => {
    expect(
      planLine(
        [stage({ kind: 'restore', role: 'primary', label: 'Fix', custom: '/mine.safetensors' })],
        { ...baseSettings, task: 'denoise', output_scale: 1 },
        photo,
      ),
    ).toEqual(['Fix']);
  });

  it('formats edit, deflicker, interpolate targets, audio_denoise, and unknown kinds', () => {
    expect(
      planLine(
        [
          stage({ kind: 'audio_denoise', role: 'audio_denoise', label: 'Clean up audio' }),
          stage({ kind: 'edit', role: 'primary', label: 'Edit' }),
          stage({ kind: 'deflicker', role: 'step', label: 'De-flicker' }),
          stage({
            kind: 'future_step' as PlanStage['kind'],
            role: 'step',
            label: 'Future step',
          }),
        ],
        baseSettings,
        video,
      ),
    ).toEqual(['Audio noise', 'Edit', 'De-flicker', 'Future step']);

    for (const [target, expected] of [
      ['x2', '2× frames'],
      ['x4', '4× frames'],
      ['fps60', '60 fps'],
      ['fps120', '120 fps'],
    ] as const) {
      expect(
        planLine(
          [stage({ kind: 'interpolate', role: 'interpolate', label: 'Interpolate' })],
          { ...baseSettings, task: 'video', video_interpolation: target },
          video,
        ),
      ).toEqual([expected]);
    }
  });

  it('names slow motion, and only with 2x or 4x added frames', () => {
    const interpolate = [stage({ kind: 'interpolate', role: 'interpolate', label: 'Interpolate' })];
    for (const [target, expected] of [
      ['x2', 'Slow motion 2×'],
      ['x4', 'Slow motion 4×'],
      ['fps60', '60 fps'],
    ] as const) {
      expect(
        planLine(
          interpolate,
          { ...baseSettings, task: 'video', video_interpolation: target, video_slow_motion: true },
          video,
        ),
      ).toEqual([expected]);
    }
    expect(
      planLine(
        interpolate,
        { ...baseSettings, task: 'video', video_interpolation: 'x2', video_slow_motion: false },
        video,
      ),
    ).toEqual(['2× frames']);
  });

  it('names the background step Background', () => {
    expect(
      planLine(
        [stage({ kind: 'remove_background', role: 'step', label: 'Remove background' })],
        baseSettings,
        photo,
      ),
    ).toEqual(['Background']);
  });

  it('names the deinterlace step from the Scan choice and the rate', () => {
    const scan = (choice: [string, string], fps: number) =>
      planLine(
        [stage({ kind: 'deinterlace', role: 'step', label: 'Deinterlace' })],
        {
          ...baseSettings,
          task: 'video',
          step_stages: [{ step: 'deinterlace', params: { mode: choice[0], parity: choice[1] } }],
        },
        { kind: 'video', fps },
      );
    expect(scan(['field', 'auto'], 25)).toEqual(['Deinterlace to 50 fps']);
    expect(scan(['field', 'auto'], 29.97)).toEqual(['Deinterlace to 59.94 fps']);
    expect(scan(['field', 'auto'], 0)).toEqual(['Deinterlace 2×']);
    expect(scan(['frame', 'tff'], 25)).toEqual(['Deinterlace']);
  });

  it('adds Deinterlace to the display plan for Automatic · interlaced right after audio cleanup', () => {
    const audio = stage({ kind: 'audio_denoise', role: 'audio_denoise', label: 'Clean up audio' });
    const upscale = stage({ kind: 'upscale', role: 'primary', label: 'Upscale ×2' });
    const videoSettings = { ...baseSettings, task: 'video' as const, output_scale: 2 };
    const tff = { kind: 'video' as const, field_order: 'tff' as const };
    const prog = { kind: 'video' as const, field_order: 'progressive' as const };

    expect(
      planLine(withAutoDeinterlace([upscale], videoSettings, tff, false), videoSettings, tff),
    ).toEqual(['Deinterlace', 'Upscale 2×']);
    expect(
      planLine(
        withAutoDeinterlace([audio, upscale], videoSettings, tff, false),
        videoSettings,
        tff,
      ),
    ).toEqual(['Audio noise', 'Deinterlace', 'Upscale 2×']);
    expect(
      planLine(withAutoDeinterlace([upscale], videoSettings, prog, false), videoSettings, prog),
    ).toEqual(['Upscale 2×']);
    expect(
      planLine(withAutoDeinterlace([upscale], videoSettings, tff, true), videoSettings, tff),
    ).toEqual(['Upscale 2×']);
  });
});

describe('planLine, stabilise', () => {
  it('names the step Stabilise after Deinterlace', () => {
    expect(
      planLine(
        [
          stage({ kind: 'deinterlace', role: 'step', label: 'Deinterlace' }),
          stage({ kind: 'stabilise', role: 'step', label: 'Stabilise' }),
        ],
        { ...baseSettings, task: 'video' },
        { kind: 'video', fps: 25 },
      ),
    ).toEqual(['Deinterlace', 'Stabilise']);
  });
});

describe('planLine, Dust & scratches', () => {
  it('names the repair step Dust & scratches ahead of the fixes', () => {
    expect(
      planLine(
        [
          stage({ kind: 'repair', role: 'step', label: 'Repairing marks' }),
          stage({ kind: 'restore', role: 'fix', fix: 'noise', label: 'Noise' }),
        ],
        baseSettings,
        { kind: 'image' },
      ),
    ).toEqual(['Dust & scratches', 'Noise']);
  });
});

describe('planLine, Low light', () => {
  const lowlight = stage({ kind: 'lowlight', role: 'step', label: 'Low light' });
  const withStrength = (strength: number) => ({
    ...baseSettings,
    step_stages: [
      { step: 'lowlight', model_id: 'cidnet_lowlight', params: { lowlight_strength: strength } },
    ],
  });

  it('names the step Low light, with its strength when it is not 50%', () => {
    expect(planLine([lowlight], withStrength(0.5), photo)).toEqual(['Low light']);
    expect(planLine([lowlight], withStrength(0.8), photo)).toEqual(['Low light (80%)']);
    expect(planLine([lowlight], baseSettings, photo)).toEqual(['Low light']);
  });

  it('leaves the amount out when amounts is false', () => {
    expect(planLine([lowlight], withStrength(0.8), photo, { amounts: false })).toEqual([
      'Low light',
    ]);
  });
});

describe('planLine, strength', () => {
  const entry = (fix: 'noise' | 'jpeg', strength?: number) => ({
    fix,
    model_id: 'm',
    ...(strength === undefined ? {} : { params: { strength } }),
  });

  it('adds the strength in lower case, and nothing at Full', () => {
    const stages: PlanStage[] = [
      stage({ kind: 'restore', role: 'fix', fix: 'noise', label: 'Fix noise' }),
      stage({ kind: 'upscale', role: 'primary', label: 'Upscale ×4' }),
    ];
    const line = (fixStages: ReturnType<typeof entry>[]) =>
      planLine(stages, { ...baseSettings, fix_stages: fixStages }, photo);
    expect(line([entry('noise', 0.4)])).toEqual(['Noise (light)', 'Upscale 4×']);
    expect(line([entry('noise', 0.55)])).toEqual(['Noise (55%)', 'Upscale 4×']);
    expect(line([entry('noise')])).toEqual(['Noise', 'Upscale 4×']);
    expect(line([entry('noise', 1)])).toEqual(['Noise', 'Upscale 4×']);
  });

  it('names Compression (medium) on video and drops amounts on request', () => {
    const stages: PlanStage[] = [
      stage({ kind: 'deblock', role: 'fix', fix: 'jpeg', label: 'Fix JPEG' }),
    ];
    const settings = {
      ...baseSettings,
      task: 'video' as const,
      fix_stages: [entry('jpeg', 0.7)],
    };
    expect(planLine(stages, settings, video)).toEqual(['Compression (medium)']);
    expect(planLine(stages, settings, video, { amounts: false })).toEqual(['Compression']);
  });
});

describe('planLine, Reflections', () => {
  it('names the step Reflections, between Dust & scratches and Low light', () => {
    expect(
      planLine(
        [
          stage({ kind: 'repair', role: 'step', label: 'Repairing marks' }),
          stage({ kind: 'dereflect', role: 'step', label: 'Reflections' }),
          stage({ kind: 'lowlight', role: 'step', label: 'Low light' }),
        ],
        baseSettings,
        photo,
      ),
    ).toEqual(['Dust & scratches', 'Reflections', 'Low light']);
  });
});

describe('planLine, Kandinsky ImageSR', () => {
  const bundle = { model_id: 'kandinsky_imagesr_2_q8', name: 'Kandinsky ImageSR 2.0 Q8 — Labs' };
  const kandinsky = stage({ photoModel: bundle as never });
  const line = (output_scale: number, primary_params?: Record<string, number>, amounts = true) =>
    planLine([kandinsky], { ...baseSettings, output_scale, primary_params }, photo, { amounts });

  it('names the upscale by its size, the same size Enhance, and a level other than Balanced', () => {
    expect(line(4)).toEqual(['Upscale 4×']);
    expect(line(4, { creativity: 4 })).toEqual(['Upscale 4×']);
    expect(line(4, { creativity: 8 })).toEqual(['Upscale 4× (Creative)']);
    expect(line(1)).toEqual(['Enhance']);
    expect(line(1, { creativity: 0 })).toEqual(['Enhance (Faithful)']);
    expect(line(2, { creativity: 6 })).toEqual(['Upscale 2× (creativity 6)']);
  });

  it('adds no bracket without amounts, nor for an image model with a stale creativity', () => {
    expect(line(4, { creativity: 8 }, false)).toEqual(['Upscale 4×']);
    expect(
      planLine([stage({})], { ...baseSettings, primary_params: { creativity: 8 } }, photo),
    ).toEqual(['Upscale 4×']);
    expect(
      planLine(
        [stage({})],
        { ...baseSettings, output_scale: 1, primary_params: { creativity: 8 } },
        photo,
      ),
    ).toEqual(['Upscale 1×']);
  });
});

describe('unpaintedStepsNote', () => {
  it('names each ticked mask-requiring step that has no painted area yet', () => {
    expect(
      unpaintedStepsNote({ task: 'upscale', step_stages: [{ step: 'repair' }] }, false, []),
    ).toBe('Dust & scratches needs a painted area and is skipped without one.');
    expect(
      unpaintedStepsNote({ task: 'upscale', step_stages: [{ step: 'remove' }] }, false, []),
    ).toBe('Remove objects needs a painted area and is skipped without one.');
    expect(
      unpaintedStepsNote(
        { task: 'upscale', step_stages: [{ step: 'repair' }, { step: 'remove' }] },
        false,
        [],
      ),
    ).toBe('Remove objects and Dust & scratches need a painted area and are skipped without one.');
  });

  it('clears once painted, or for steps that do not need paint, or on video', () => {
    expect(
      unpaintedStepsNote({ task: 'upscale', step_stages: [{ step: 'repair' }] }, false, ['repair']),
    ).toBe('');
    expect(
      unpaintedStepsNote(
        { task: 'upscale', step_stages: [{ step: 'repair' }, { step: 'remove' }] },
        false,
        ['repair'],
      ),
    ).toBe('Remove objects needs a painted area and is skipped without one.');
    expect(
      unpaintedStepsNote({ task: 'upscale', step_stages: [{ step: 'lowlight' }] }, false, []),
    ).toBe('');
    expect(
      unpaintedStepsNote({ task: 'video', step_stages: [{ step: 'repair' }] }, false, []),
    ).toBe('');
  });
});

describe('multiFramePhotoNote', () => {
  it('warns before Start when a ready photo has multiple frames or pages', () => {
    expect(
      multiFramePhotoNote({
        kind: 'image',
        name: 'animated.gif',
        frame_count: 6,
        probe_status: 'ready',
      }),
    ).toBe('animated.gif has 6 frames or pages; only the first one is used.');
    expect(
      multiFramePhotoNote({
        kind: 'image',
        name: 'animated.webp',
        frame_count: 4,
        probe_status: 'ready',
      }),
    ).toBe('animated.webp has 4 frames or pages; only the first one is used.');
  });

  it('stays silent for single-frame photos, unready probes, videos, or missing media', () => {
    expect(multiFramePhotoNote(undefined)).toBe('');
    expect(
      multiFramePhotoNote({
        kind: 'image',
        name: 'still.png',
        frame_count: 1,
        probe_status: 'ready',
      }),
    ).toBe('');
    expect(
      multiFramePhotoNote({
        kind: 'image',
        name: 'legacy.jpg',
        frame_count: 0,
        probe_status: 'ready',
      }),
    ).toBe('');
    expect(
      multiFramePhotoNote({
        kind: 'image',
        name: 'animated.gif',
        frame_count: 6,
        probe_status: 'pending',
      }),
    ).toBe('');
    expect(
      multiFramePhotoNote({
        kind: 'video',
        name: 'clip.mp4',
        frame_count: 240,
        probe_status: 'ready',
      }),
    ).toBe('');
  });
});

describe('W-22: plan line video smalls', () => {
  it('an interlaced clip under Automatic lists Deinterlace', () => {
    const upscale = stage({ kind: 'upscale', role: 'primary', label: 'Upscale ×2' });
    const videoSettings = { ...baseSettings, task: 'video' as const, output_scale: 2 };
    const interlaced = { kind: 'video' as const, field_order: 'tff' as const };
    expect(
      planLine(
        withAutoDeinterlace([upscale], videoSettings, interlaced, false),
        videoSettings,
        interlaced,
      ),
    ).toEqual(['Deinterlace', 'Upscale 2×']);
  });

  it('Audio noise is named when it is on, and is off for a new video', async () => {
    const { demoSnapshot } = await import('./demo');
    const { resolvePlan } = await import('./plan');
    const snap = demoSnapshot();
    expect(snap.settings.video_clean_audio).toBe(false);
    const defaultVideoSettings = { ...snap.settings, task: 'video' as const, output_scale: 2 };
    const offPlan = resolvePlan(snap, defaultVideoSettings, {
      usingTemporalVideo: false,
      hasAudio: true,
    });
    expect(planLine(offPlan, defaultVideoSettings, video)).not.toContain('Audio noise');

    const onSettings = { ...defaultVideoSettings, video_clean_audio: true };
    const onPlan = resolvePlan(snap, onSettings, { usingTemporalVideo: false, hasAudio: true });
    expect(planLine(onPlan, onSettings, video)).toContain('Audio noise');
  });
});
