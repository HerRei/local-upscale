import { describe, expect, it } from 'vitest';
import {
  PATCH_SIZE,
  frameOnScreen,
  matchedSteps,
  movePatch,
  openingZoom,
  patchAnswer,
  patchCentrePan,
  patchChips,
  patchPanBounds,
  patchStepDone,
  resultZoom,
  viewInsideFrame,
  patchPlanEntries,
  patchRequestKey,
  pickPatchRegion,
  placeRegion,
  runningText,
  shownStep,
  sideComplete,
  sideMark,
  snapRegion,
} from './previewPatch';
import { demoSnapshot } from './demo';
import { resolvePlan } from './plan';
import type { PatchState, PatchStep } from './types';

function step(partial: Partial<PatchStep>): PatchStep {
  return {
    kind: 'restore',
    fix: '',
    model_id: 'm',
    state: 'waiting',
    url: '',
    width: 0,
    height: 0,
    seconds: 0,
    note: '',
    ...partial,
  };
}

function state(steps: PatchStep[]): PatchState {
  return {
    state: 'running',
    media_id: 'p1',
    region: null,
    estimate_seconds: 0,
    error: '',
    steps,
  };
}

function checker(width: number, height: number, cell: { x: number; y: number; size: number }) {
  const data = new Uint8ClampedArray(width * height * 4).fill(128);
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const inside = x >= cell.x && x < cell.x + cell.size && y >= cell.y && y < cell.y + cell.size;
      if (inside && (x + y) % 2 === 0) {
        const i = 4 * (y * width + x);
        data[i] = data[i + 1] = data[i + 2] = 255;
      }
    }
  }
  return { width, height, data };
}

describe('previewPatch', () => {
  it('pickPatchRegion finds the textured cell off-centre', () => {
    const image = { width: 3200, height: 2400 };
    // The preview is 1/8 of the picture; the patch is 48 preview px wide.
    const preview = checker(400, 300, { x: 40, y: 200, size: 48 });
    const region = pickPatchRegion(preview, image);
    expect(region.width).toBe(PATCH_SIZE);
    expect(Math.abs(region.x - 320)).toBeLessThanOrEqual(96);
    expect(Math.abs(region.y - 1600)).toBeLessThanOrEqual(96);
  });

  it('pickPatchRegion takes the centre on a flat picture or without a preview', () => {
    const image = { width: 3200, height: 2400 };
    const flat = { width: 400, height: 300, data: new Uint8ClampedArray(400 * 300 * 4).fill(90) };
    const centre = { x: 1408, y: 1008, width: 384, height: 384 };
    expect(pickPatchRegion(flat, image)).toEqual(centre);
    expect(pickPatchRegion(null, image)).toEqual(centre);
  });

  it('snapRegion snaps to 16 and stays inside the picture', () => {
    const image = { width: 1600, height: 1067 };
    const region = snapRegion({ x: 1001, y: 2000 }, image);
    expect(region.x % 16).toBe(0);
    expect(region.y % 16).toBe(0);
    expect(region.x + region.width).toBeLessThanOrEqual(1600);
    expect(region.y + region.height).toBeLessThanOrEqual(1067);
    expect(snapRegion({ x: -50, y: -9 }, image)).toMatchObject({ x: 0, y: 0 });
  });

  it('snapRegion gives a 300 x 200 picture a 200 x 200 region', () => {
    const region = snapRegion({ x: 90, y: 0 }, { width: 300, height: 200 });
    expect(region).toMatchObject({ width: 200, height: 200, y: 0 });
    expect(region.x % 16).toBe(0);
    expect(region.x + 200).toBeLessThanOrEqual(300);
  });

  it('movePatch moves 32 px, 128 px with Shift, and clamps', () => {
    const image = { width: 1600, height: 1067 };
    const start = { x: 512, y: 256, width: 384, height: 384 };
    expect(movePatch(start, 'ArrowRight', false, image).x).toBe(544);
    expect(movePatch(start, 'ArrowRight', true, image).x).toBe(640);
    expect(movePatch(start, 'ArrowUp', true, image).y).toBe(128);
    expect(movePatch(start, 'ArrowLeft', true, image).x).toBe(384);
    const edge = { x: 1216, y: 0, width: 384, height: 384 };
    expect(movePatch(edge, 'ArrowRight', true, image).x).toBe(1216);
    expect(movePatch(edge, 'ArrowUp', true, image).y).toBe(0);
  });

  it('patchChips for a plan with a missing second model', () => {
    const chips = patchChips(
      state([
        step({ fix: 'jpeg', state: 'done', seconds: 0.8 }),
        step({ fix: 'noise', state: 'missing' }),
        step({ kind: 'upscale', state: 'waiting' }),
      ]),
      [{ name: 'JPEG' }, { name: 'Noise', modelName: 'RealPLKSR Denoise' }, { name: '4×' }],
    );
    expect(chips.map((chip) => chip.label)).toEqual(['Original', 'JPEG', '↓ Noise', '4×']);
    expect(chips.map((chip) => chip.state)).toEqual(['original', 'done', 'missing', 'waiting']);
    expect(chips[1].title).toBe('After JPEG · 0.8 s');
    expect(chips[2].title).toBe('RealPLKSR Denoise is not downloaded.');
  });

  it('patchChips disables a skipped step and uses its note', () => {
    const chips = patchChips(
      state([step({ fix: 'noise', state: 'skipped', note: 'Too small.' })]),
      [{ name: 'Noise' }],
    );
    expect(chips[1]).toMatchObject({ disabled: true, title: 'Too small.' });
  });

  it('shownStep follows the newest done step, a pick, and falls back when the pick leaves', () => {
    const steps = [
      step({ fix: 'jpeg', state: 'done' }),
      step({ fix: 'noise', state: 'done' }),
      step({ kind: 'upscale', state: 'running' }),
    ];
    expect(shownStep(steps, null)).toBe(1);
    expect(shownStep(steps, 'jpeg')).toBe(0);
    expect(shownStep(steps.slice(1), 'jpeg')).toBe(0);
    expect(shownStep([steps[0], steps[2]], 'noise')).toBe(0);
    expect(shownStep([step({ state: 'waiting' })], null)).toBe(-1);
  });

  it('a step of another model does not give its picture to the chip', () => {
    // The Noise model was changed: the host's picture is the old model's.
    const chips = patchChips(
      state([
        step({ fix: 'jpeg', model_id: 'fbcnn', state: 'done', url: 'a.png', seconds: 1 }),
        step({ fix: 'noise', model_id: 'old_denoiser', state: 'done', url: 'b.png', seconds: 1 }),
      ]),
      [
        { name: 'JPEG', key: 'jpeg', modelId: 'fbcnn' },
        { name: 'Noise', key: 'noise', modelId: 'new_denoiser' },
      ],
    );
    expect(chips.map((chip) => chip.state)).toEqual(['original', 'done', 'waiting']);
    expect(chips[2].title).toBe('');
    const steps = matchedSteps(
      state([step({ fix: 'noise', model_id: 'old_denoiser', state: 'done', url: 'b.png' })]),
      [{ name: 'Noise', key: 'noise', modelId: 'new_denoiser' }],
    );
    expect(steps[0].url).toBe('');
    expect(steps[0].state).toBe('waiting');
  });

  it('a removed fix leaves no picture under the next chip', () => {
    // The plan was JPEG, Noise, 4×; JPEG was unticked and the answer is still the old one.
    const old = state([
      step({ fix: 'jpeg', model_id: 'j', state: 'done', url: 'j.png', seconds: 1 }),
      step({ fix: 'noise', model_id: 'n', state: 'done', url: 'n.png', seconds: 1 }),
      step({ kind: 'upscale', model_id: 'u', state: 'done', url: 'u.png', seconds: 1 }),
    ]);
    const plan = [
      { name: 'Noise', key: 'noise', modelId: 'n' },
      { name: '4×', key: 'upscale', modelId: 'u' },
    ];
    const chips = patchChips(old, plan);
    expect(chips.map((chip) => chip.state)).toEqual(['original', 'waiting', 'waiting']);
    expect(chips.map((chip) => chip.id)).toEqual(['original', 'noise', 'upscale']);
    const steps = matchedSteps(old, plan);
    expect(steps.map((entry) => entry.url)).toEqual(['', '']);
    expect(shownStep(steps, null)).toBe(-1);
  });

  it('a step without a known key or model still counts, as before', () => {
    const chips = patchChips(
      state([step({ fix: 'noise', model_id: 'n', state: 'done', seconds: 1 })]),
      [{ name: 'Noise' }],
    );
    expect(chips[1].state).toBe('done');
  });

  it('shownStep keeps the last picture of a step that waits for its new one', () => {
    const steps = [
      step({ fix: 'noise', state: 'done', url: 'n.png' }),
      step({ kind: 'upscale', state: 'waiting', url: 'u-old.png' }),
    ];
    // The 4× picture of the earlier settings stays on the square, dashed, until the new one lands.
    expect(shownStep(steps, null)).toBe(1);
    expect(shownStep([step({ kind: 'upscale', state: 'waiting', url: '' })], null)).toBe(-1);
  });

  it('shownStep keeps showing a step the host mixes again with its last picture', () => {
    const steps = [
      step({ kind: 'lowlight', state: 'running', url: 'preview://old.png' }),
      step({ kind: 'upscale', state: 'waiting' }),
    ];
    expect(shownStep(steps, null)).toBe(0);
    // The pick of a step that lost its picture falls back to it.
    expect(shownStep(steps, 'upscale')).toBe(0);
    expect(shownStep(steps, 'lowlight')).toBe(0);
    // A running step without a picture has nothing to show.
    expect(shownStep([step({ kind: 'lowlight', state: 'running' })], null)).toBe(-1);
  });

  it('patchRequestKey changes with the plan and the position, not with unrelated fields', () => {
    const region = { x: 0, y: 0, width: 384, height: 384 };
    const input = { fix_stages: [], output_scale: 4, device: 'cpu' } as never;
    const key = (r = region, i = input) =>
      patchRequestKey({ mediaId: 'p1', slot: 'a', region: r, input: i });
    expect(key()).toBe(key());
    expect(key({ ...region, x: 16 })).not.toBe(key());
    expect(key(region, { fix_stages: [], output_scale: 2, device: 'cpu' } as never)).not.toBe(
      key(),
    );
    expect(key(region, { ...(input as object), output_directory: '/x' } as never)).toBe(key());
  });

  it('patchRequestKey changes when the photo is painted again', () => {
    const request = {
      mediaId: 'p1',
      slot: 'a' as const,
      region: { x: 0, y: 0, width: 384, height: 384 },
      input: { step_stages: [{ step: 'repair' }], output_scale: 1 } as never,
    };
    expect(patchRequestKey({ ...request, repairRev: 0 })).toBe(patchRequestKey(request));
    expect(patchRequestKey({ ...request, repairRev: 2 })).not.toBe(
      patchRequestKey({ ...request, repairRev: 1 }),
    );
  });

  it('new Remove paint is a new request key', () => {
    const request = {
      mediaId: 'p1',
      slot: 'a' as const,
      region: { x: 0, y: 0, width: 384, height: 384 },
      input: { step_stages: [{ step: 'remove' }], output_scale: 1 } as never,
    };
    expect(patchRequestKey({ ...request, removeRev: 0 })).toBe(patchRequestKey(request));
    expect(patchRequestKey({ ...request, removeRev: 2 })).not.toBe(
      patchRequestKey({ ...request, removeRev: 1 }),
    );
  });

  it('a done step with a note has the note as title and stays enabled', () => {
    const chips = patchChips(
      state([step({ kind: 'remove', state: 'done', note: 'No paint in this square.' })]),
      [{ name: 'Remove objects', key: 'remove' }],
    );
    expect(chips[1]).toMatchObject({
      state: 'done',
      disabled: false,
      title: 'No paint in this square.',
    });
  });

  it('the running text reads Remove objects 2/5 · 4 s and drops the count at one window', () => {
    expect(
      runningText(
        step({ kind: 'remove', state: 'running', done: 2, total: 5 }),
        'Remove objects',
        4,
      ),
    ).toBe('Remove objects 2/5 · 4 s');
    expect(
      runningText(
        step({ kind: 'remove', state: 'running', done: 1, total: 1 }),
        'Remove objects',
        4,
      ),
    ).toBe('Remove objects · 4 s');
    expect(runningText(undefined, 'Noise', 2)).toBe('Noise · 2 s');
  });

  it('a skipped Remove objects chip keeps the engine’s note', () => {
    const note = 'The Generative fill shows in the result, not in the preview.';
    const chips = patchChips(state([step({ kind: 'remove', state: 'skipped', note })]), [
      { name: 'Remove objects', key: 'remove' },
    ]);
    expect(chips[1]).toMatchObject({ state: 'skipped', disabled: true, title: note });
  });
});

describe('Patch, background', () => {
  it('keeps the background step as an entry named Background', () => {
    const stage = (kind: string, role: string, label: string) =>
      ({ kind, role, label, installed: true }) as never;
    const entries = patchPlanEntries(
      [
        stage('remove_background', 'step', 'Remove background'),
        stage('upscale', 'primary', 'Upscale ×4'),
      ],
      { task: 'upscale', output_scale: 4, video_target_resolution: 0, video_interpolation: 'off' },
    );
    expect(entries.map((entry) => entry.name)).toEqual(['Background', '4×']);
  });

  it('leaves a deinterlace stage out: one decoded frame has no field order to show', () => {
    const stage = (kind: string, role: string, label: string) =>
      ({ kind, role, label, installed: true }) as never;
    const entries = patchPlanEntries(
      [stage('deinterlace', 'step', 'Deinterlace'), stage('upscale', 'primary', 'Upscale ×4')],
      { task: 'upscale', output_scale: 4, video_target_resolution: 0, video_interpolation: 'off' },
    );
    expect(entries.map((entry) => entry.name)).toEqual(['4×']);
  });

  it('leaves a stabilise stage out: one frame cannot show movement', () => {
    const stage = (kind: string, role: string, label: string) =>
      ({ kind, role, label, installed: true }) as never;
    const entries = patchPlanEntries(
      [stage('stabilise', 'step', 'Stabilise'), stage('upscale', 'primary', 'Upscale ×4')],
      { task: 'upscale', output_scale: 4, video_target_resolution: 0, video_interpolation: 'off' },
    );
    expect(entries.map((entry) => entry.name)).toEqual(['4×']);
  });

  it('leaves an SDR to HDR stage out: the patch shows SDR pictures', () => {
    const stage = (kind: string, role: string, label: string) =>
      ({ kind, role, label, installed: true }) as never;
    const entries = patchPlanEntries(
      [stage('upscale', 'primary', 'Upscale ×4'), stage('sdr_to_hdr', 'step', 'SDR to HDR')],
      { task: 'upscale', output_scale: 4, video_target_resolution: 0, video_interpolation: 'off' },
    );
    expect(entries.map((entry) => entry.name)).toEqual(['4×']);
  });
});

describe('Patch, Dust & scratches model', () => {
  it('names MI-GAN on the repair entry, and a missing one gives the download chip', () => {
    const snapshot = demoSnapshot();
    const settings = {
      ...snapshot.settings,
      task: 'upscale' as const,
      selected_model_id: 'span_photo_x4',
      output_scale: 4,
      fix_stages: [],
      step_stages: [{ step: 'repair' }],
    };
    const plan = resolvePlan(snapshot, settings, {
      usingTemporalVideo: false,
      maskedSteps: ['repair'],
      features: ['image_repair', 'image_repair_model'],
    });
    const entries = patchPlanEntries(plan, settings);
    expect(entries.map((entry) => entry.name)).toEqual(['Dust & scratches', '4×']);
    expect(entries[0].modelName).toBe('MI-GAN');
    const chips = patchChips(
      state([step({ kind: 'repair', model_id: 'migan', state: 'missing' }), step({})]),
      entries,
    );
    expect(chips[1].label).toBe('↓ Dust & scratches');
    expect(chips[1].title).toBe('MI-GAN is not downloaded.');
    // The other steps still show.
    expect(chips[2].label).toBe('4×');
    expect(chips[2].state).toBe('waiting');
  });
});

describe('Patch, Reflections', () => {
  const snapshot = demoSnapshot();
  const settings = {
    ...snapshot.settings,
    task: 'upscale' as const,
    selected_model_id: 'span_photo_x4',
    output_scale: 4,
    fix_stages: [],
    step_stages: [{ step: 'dereflect', model_id: 'windowseat_q4' }],
  };
  const entries = patchPlanEntries(
    resolvePlan(snapshot, settings, {
      usingTemporalVideo: false,
      stepModels: snapshot.edit.step_models,
    }),
    settings,
  );

  it('is a chip named Reflections with WindowSeat, and a missing size gives the download chip', () => {
    expect(entries.map((entry) => entry.name)).toEqual(['Reflections', '4×']);
    expect(entries[0].modelName).toBe('WindowSeat');
    const chips = patchChips(
      state([step({ kind: 'dereflect', model_id: 'windowseat_q4', state: 'missing' }), step({})]),
      entries,
    );
    expect(chips[1].label).toBe('↓ Reflections');
    expect(chips[1].title).toBe('WindowSeat is not downloaded.');
    expect(chips[2].state).toBe('waiting');
    const done = patchChips(
      state([
        step({ kind: 'dereflect', model_id: 'windowseat_q4', state: 'done', seconds: 12 }),
        step({}),
      ]),
      entries,
    );
    expect(done[1].title).toBe('After Reflections · 12 s');
  });
});

describe('Patch, Low light', () => {
  const snapshot = demoSnapshot();
  const settings = {
    ...snapshot.settings,
    task: 'upscale' as const,
    selected_model_id: 'span_photo_x4',
    output_scale: 4,
    fix_stages: [],
    step_stages: [
      { step: 'lowlight', model_id: 'cidnet_lowlight', params: { lowlight_strength: 0.8 } },
    ],
  };
  const entries = patchPlanEntries(
    resolvePlan(snapshot, settings, { usingTemporalVideo: false }),
    settings,
  );

  it('is a chip named Low light with HVI-CIDNet, and a missing model gives the download chip', () => {
    expect(entries.map((entry) => entry.name)).toEqual(['Low light', '4×']);
    expect(entries[0].modelName).toBe('HVI-CIDNet');
    const chips = patchChips(
      state([step({ kind: 'lowlight', model_id: 'cidnet_lowlight', state: 'missing' }), step({})]),
      entries,
    );
    expect(chips[1].label).toBe('↓ Low light');
    expect(chips[1].title).toBe('HVI-CIDNet is not downloaded.');
    const done = patchChips(
      state([
        step({ kind: 'lowlight', model_id: 'cidnet_lowlight', state: 'done', seconds: 1.1 }),
        step({}),
      ]),
      entries,
    );
    expect(done[1].title).toBe('After Low light · 1.1 s');
  });

  it('the request key differs for two strengths and for a stage limit', () => {
    const request = (strength: number, stageLimit?: number) => ({
      mediaId: 'p1',
      slot: 'a' as const,
      region: { x: 0, y: 0, width: 384, height: 384 },
      input: {
        step_stages: [
          {
            step: 'lowlight',
            model_id: 'cidnet_lowlight',
            params: { lowlight_strength: strength },
          },
        ],
        output_scale: 1,
      } as never,
      stageLimit,
    });
    expect(patchRequestKey(request(0.5))).not.toBe(patchRequestKey(request(0.7)));
    expect(patchRequestKey(request(0.5, 1))).not.toBe(patchRequestKey(request(0.5)));
    expect(patchRequestKey(request(0.5, 1))).toBe(patchRequestKey(request(0.5, 1)));
  });
});

describe('Patch, video', () => {
  it('names a frame-by-frame video plan without De-flicker, added frames and audio', () => {
    const stage = (kind: string, role: string, label: string, fix?: string) =>
      ({ kind, role, label, fix, installed: true }) as never;
    const entries = patchPlanEntries(
      [
        stage('audio_denoise', 'audio_denoise', 'Clean up audio'),
        stage('restore', 'fix', 'Noise', 'noise'),
        stage('upscale', 'primary', 'Upscale ×2'),
        stage('deflicker', 'step', 'De-flicker'),
        stage('interpolate', 'interpolate', 'Interpolate 2×'),
      ],
      {
        task: 'video',
        output_scale: 2,
        video_target_resolution: 0,
        video_interpolation: 'x2',
      },
    );
    expect(entries.map((entry) => entry.name)).toEqual(['Noise', '2×']);
  });

  it("the preview's chips leave Temporal denoise out: it needs the frames around one frame", () => {
    const stage = (kind: string, role: string, label: string, fix?: string) =>
      ({ kind, role, label, fix, installed: true }) as never;
    const entries = patchPlanEntries(
      [
        stage('temporal_denoise', 'step', 'Temporal denoise'),
        stage('restore', 'fix', 'Noise', 'noise'),
        stage('upscale', 'primary', 'Upscale ×2'),
      ],
      { task: 'video', output_scale: 2, video_target_resolution: 0, video_interpolation: 'off' },
    );
    expect(entries.map((entry) => entry.name)).toEqual(['Noise', '2×']);
  });
});

describe('Patch, strength', () => {
  it('keeps the chip names bare and changes the request key with the strength', () => {
    const stages = [
      { kind: 'restore', role: 'fix', label: 'Noise', fix: 'noise', installed: true },
      { kind: 'upscale', role: 'primary', label: 'Upscale ×4', installed: true },
    ] as never;
    const settings = {
      task: 'upscale' as const,
      output_scale: 4,
      video_target_resolution: 0,
      video_interpolation: 'off' as const,
      fix_stages: [{ fix: 'noise', model_id: 'm', params: { strength: 0.4 } }],
    };
    expect(patchPlanEntries(stages, settings).map((entry) => entry.name)).toEqual(['Noise', '4×']);

    const region = { x: 0, y: 0, width: 384, height: 384 };
    const key = (strength: number) =>
      patchRequestKey({
        mediaId: 'p1',
        slot: 'a',
        region,
        input: { fix_stages: [{ fix: 'noise', params: { strength } }], output_scale: 4 } as never,
      });
    expect(key(0.4)).not.toBe(key(0.7));
  });

  it('names a photo bundle stage Enhance at the same size and by its model', () => {
    const entries = patchPlanEntries(
      [
        {
          kind: 'upscale',
          role: 'primary',
          label: 'Upscale ×1',
          installed: false,
          photoModel: { name: 'Kandinsky ImageSR 2.0 Q8 — Labs' },
        } as never,
      ],
      { task: 'upscale', output_scale: 1, video_target_resolution: 0, video_interpolation: 'off' },
    );
    expect(entries).toEqual([
      expect.objectContaining({ name: 'Enhance', modelName: 'Kandinsky ImageSR 2.0 Q8' }),
    ]);
  });

  it('asks again for another creativity and not for the same one', () => {
    const request = (primary_params?: Record<string, number>) => ({
      mediaId: 'photo',
      slot: 'a' as const,
      region: { x: 0, y: 0, width: 384, height: 384 },
      input: { task: 'upscale' as const, model_id: 'kandinsky_imagesr_2_q8', primary_params },
    });
    expect(patchRequestKey(request({ creativity: 8 }))).not.toBe(
      patchRequestKey(request({ creativity: 0 })),
    );
    expect(patchRequestKey(request({ creativity: 8 }))).toBe(
      patchRequestKey(request({ creativity: 8 })),
    );
  });
});

describe('openingZoom', () => {
  const photo = { width: 6000, height: 4000 };
  // The viewer fits the photo into the canvas; 768 × 512 is its fitted size here.
  const fitted = { width: 768, height: 512 };

  it('is the 1:1 zoom when the whole square fits, not 1', () => {
    // 6000 source pixels over 768 screen pixels: one source pixel per screen pixel is 7.8 times Fit.
    const zoom = openingZoom(photo, fitted, { width: 824, height: 739 }, 384);
    expect(zoom).toBeCloseTo(6000 / 768, 5);
    expect(zoom).toBeGreaterThan(7.8);
    expect(zoom).toBeLessThan(7.82);
  });

  it('is lower when the canvas`s shorter side minus 120 px is smaller than the square', () => {
    const zoom = openingZoom(photo, fitted, { width: 748, height: 487 }, 384);
    // The square then takes 367 screen pixels: 487 − 120.
    expect(zoom).toBeCloseTo((367 * 6000) / (384 * 768), 5);
    expect(zoom).toBeLessThan(6000 / 768);
    const screenSide = (384 * zoom * fitted.width) / photo.width;
    expect(screenSide).toBeCloseTo(367, 3);
  });

  it('puts the whole square inside the canvas with 60 px to spare on each side', () => {
    for (const canvas of [
      { width: 320, height: 500 },
      { width: 748, height: 487 },
      { width: 1200, height: 600 },
    ]) {
      const zoom = openingZoom(photo, fitted, canvas, 384);
      const screenSide = (384 * zoom * fitted.width) / photo.width;
      expect(screenSide).toBeLessThanOrEqual(Math.min(canvas.width, canvas.height) - 120 + 0.001);
    }
  });

  it('is never above 1:1, also for a canvas with room to spare', () => {
    const zoom = openingZoom(photo, fitted, { width: 4000, height: 4000 }, 384);
    expect(zoom).toBeCloseTo(6000 / 768, 5);
  });

  it('never exceeds the viewer`s maximum zoom', () => {
    // 300000 source pixels over 768: 1:1 would be 390 times Fit, the viewer stops at 64.
    const huge = openingZoom(
      { width: 300000, height: 200000 },
      fitted,
      { width: 4000, height: 4000 },
      384,
    );
    expect(huge).toBe(64);
  });

  it('opens a small photo at 1:1, which is below Fit', () => {
    // 640 × 480 shown at 744 px: Fit enlarges it, 1:1 is 0.86 of Fit and stays reachable.
    const zoom = openingZoom(
      { width: 640, height: 480 },
      { width: 744, height: 558 },
      { width: 800, height: 600 },
      384,
    );
    expect(zoom).toBeCloseTo(640 / 744, 5);
  });

  it('stops at the lowest zoom the viewer has for a small photo', () => {
    const zoom = openingZoom(
      { width: 300, height: 300 },
      { width: 600, height: 600 },
      { width: 400, height: 300 },
      300,
    );
    // 180 px of room would ask for 0.3, but the viewer goes no lower than 1:1 (0.5 of Fit) here.
    expect(zoom).toBeCloseTo(0.5, 5);
  });
});

describe('placeRegion', () => {
  const image = { width: 2000, height: 1400 };

  it('centres the square on the point', () => {
    // 1008 − 192 = 816 and 704 − 192 = 512, both on the 16 px grid already.
    expect(placeRegion({ x: 1008, y: 704 }, image)).toEqual({
      x: 816,
      y: 512,
      width: 384,
      height: 384,
    });
  });

  it('snaps to 16 px', () => {
    // 1010 − 192 = 818 is 2 past 816; 700 − 192 = 508 is 4 short of 512.
    expect(placeRegion({ x: 1010, y: 700 }, image)).toMatchObject({ x: 816, y: 512 });
    expect(placeRegion({ x: 1017, y: 705 }, image)).toMatchObject({ x: 832, y: 512 });
  });

  it('stays inside the picture at every edge and corner', () => {
    const last = { x: 1616, y: 1008 }; // the last 16 px step that keeps 384 px inside
    const cases: [number, number, { x: number; y: number }][] = [
      [0, 0, { x: 0, y: 0 }],
      [1000, 0, { x: 816, y: 0 }],
      [2000, 0, { x: last.x, y: 0 }],
      [0, 700, { x: 0, y: 512 }],
      [2000, 700, { x: last.x, y: 512 }],
      [0, 1400, { x: 0, y: last.y }],
      [1000, 1400, { x: 816, y: last.y }],
      [2000, 1400, last],
      [-50, 1500, { x: 0, y: last.y }],
    ];
    for (const [x, y, expected] of cases) {
      const region = placeRegion({ x, y }, image);
      expect(region, `${x},${y}`).toMatchObject(expected);
      expect(region.x + region.width).toBeLessThanOrEqual(image.width);
      expect(region.y + region.height).toBeLessThanOrEqual(image.height);
    }
  });

  it('uses the picture`s shorter side for a small picture', () => {
    expect(placeRegion({ x: 100, y: 100 }, { width: 300, height: 200 })).toEqual({
      x: 0,
      y: 0,
      width: 200,
      height: 200,
    });
  });
});

describe('resultZoom', () => {
  const photo = { width: 6000, height: 4000 };
  const fitted = { width: 768, height: 512 };

  it('is the zoom at which one pixel of the result is one screen pixel', () => {
    // 1:1 of the source is 7.8 times Fit; at 2× the result's pixels are twice that.
    expect(resultZoom(photo, fitted, 2)).toBeCloseTo((6000 / 768) * 2, 5);
  });

  it('never exceeds the viewer`s maximum', () => {
    // A 6000 px photo: the viewer goes to twice its source pixels, 15.6 times Fit.
    expect(resultZoom(photo, fitted, 4)).toBeCloseTo(2 * (6000 / 768), 5);
    expect(resultZoom({ width: 300000, height: 200000 }, fitted, 4)).toBe(64);
  });

  it('is null for a picture the size of the source, which 1:1 already shows', () => {
    expect(resultZoom(photo, fitted, 1)).toBeNull();
    expect(resultZoom(photo, fitted, 0.5)).toBeNull();
  });
});

describe('frameOnScreen and viewInsideFrame', () => {
  const image = { width: 2000, height: 1000 };
  const stage = { width: 744, height: 372 };
  const canvas = { width: 800, height: 600 };
  const region = { x: 816, y: 304, width: 384, height: 384 };

  it('places the square on the canvas for a zoom and a pan', () => {
    const rect = frameOnScreen(region, image, stage, 1, { x: 0, y: 0 }, canvas);
    // 384 of 2000 source pixels over 744 screen pixels; the stage is centred on (400, 300).
    expect(rect.right - rect.left).toBeCloseTo(384 * (744 / 2000), 5);
    expect(rect.left).toBeCloseTo(400 + (816 / 2000 - 0.5) * 744, 5);
    expect(rect.top).toBeCloseTo(300 + (304 / 1000 - 0.5) * 372, 5);
    const zoomed = frameOnScreen(region, image, stage, 2, { x: 10, y: -20 }, canvas);
    expect(zoomed.right - zoomed.left).toBeCloseTo(2 * 384 * (744 / 2000), 5);
    expect(zoomed.left).toBeCloseTo(400 + 10 + (816 / 2000 - 0.5) * 744 * 2, 5);
  });

  it('is inside only while no edge of the frame is in the canvas', () => {
    const covers = { left: -50, top: -40, right: 900, bottom: 700 };
    expect(viewInsideFrame(covers, canvas)).toBe(true);
    // Any edge in view: not inside.
    expect(viewInsideFrame({ ...covers, left: 10 }, canvas)).toBe(false);
    expect(viewInsideFrame({ ...covers, right: 790 }, canvas)).toBe(false);
    expect(viewInsideFrame({ ...covers, top: 5 }, canvas)).toBe(false);
    expect(viewInsideFrame({ ...covers, bottom: 590 }, canvas)).toBe(false);
    // A frame beside the canvas is not "inside" either.
    expect(viewInsideFrame({ left: 1000, top: 0, right: 1400, bottom: 400 }, canvas)).toBe(false);
  });
});

describe('sideComplete, sideMark and alternative request key (W3.8)', () => {
  const region = { x: 0, y: 0, width: 384, height: 384 };

  it('a ready slot with every step done or skipped and not pending is complete', () => {
    const ready: PatchState = {
      state: 'ready',
      media_id: 'p1',
      region,
      estimate_seconds: 0,
      error: '',
      steps: [step({ state: 'skipped' }), step({ state: 'done' })],
    };
    expect(sideComplete(ready, 'p1', region, false)).toBe(true);
    expect(sideMark(ready, false)).toBe('');
    expect(sideComplete(ready, 'p1', region, true)).toBe(false);
    expect(sideMark(ready, true)).toBe('Made with earlier settings.');
    expect(sideComplete(ready, 'other', region, false)).toBe(false);
    expect(sideComplete(ready, 'p1', { ...region, x: 16 }, false)).toBe(false);
  });

  it('a side with a missing step is not complete and its mark names the model', () => {
    const missing: PatchState = {
      state: 'ready',
      media_id: 'p1',
      region,
      estimate_seconds: 0,
      error: '',
      steps: [
        step({ state: 'missing', model_id: 'nafnet_sidd_width64' }),
        step({ state: 'waiting' }),
      ],
    };
    expect(sideComplete(missing, 'p1', region, false)).toBe(false);
    expect(
      sideMark(missing, false, (id) => (id === 'nafnet_sidd_width64' ? 'NAFNet SIDD Width64' : id)),
    ).toBe('NAFNet SIDD Width64 is not downloaded.');
  });

  it('a running side has no mark and is not complete', () => {
    const running: PatchState = {
      state: 'running',
      media_id: 'p1',
      region,
      estimate_seconds: 0,
      error: '',
      steps: [step({ state: 'running' })],
    };
    expect(sideComplete(running, 'p1', region, false)).toBe(false);
    expect(sideMark(running, false)).toBe('');
    expect(sideMark(running, true)).toBe('');
  });

  it('stale reads Waits for Update preview. and failed reads The preview failed.', () => {
    const stale: PatchState = {
      state: 'stale',
      media_id: 'p1',
      region,
      estimate_seconds: 12,
      error: '',
      steps: [step({ state: 'waiting' })],
    };
    expect(sideComplete(stale, 'p1', region, false)).toBe(false);
    expect(sideMark(stale, false)).toBe('Waits for Update preview.');
    expect(sideMark({ ...stale, state: 'failed', error: 'oom' }, false)).toBe(
      'The preview failed.',
    );
    expect(sideMark({ ...stale, state: 'busy' }, false)).toBe('');
    expect(sideMark({ ...stale, state: 'idle' }, true)).toBe('');
  });

  it('patchRequestKey changes with alternative', () => {
    const base = {
      mediaId: 'p1',
      slot: 'b' as const,
      region,
      input: { task: 'upscale' as const, output_scale: 4 },
    };
    expect(patchRequestKey({ ...base, alternative: 'ap-1' })).not.toBe(patchRequestKey(base));
    expect(patchRequestKey({ ...base, alternative: 'ap-1' })).not.toBe(
      patchRequestKey({ ...base, alternative: 'ap-2' }),
    );
  });

  it('patchPanBounds allows top headroom for the bar without freeing bottom or sides', () => {
    const canvas = { width: 800, height: 600 };
    const fitted = { width: 744, height: 496 };
    // At 2× Fit, scaled height is 992: normal half-excess is 196. With 90 px top inset, maxY reaches 286.
    const bounds = patchPanBounds(canvas, fitted, 2, 90);
    expect(bounds.x).toBeCloseTo((744 * 2 - 800) / 2, 5);
    expect(bounds.minY).toBeCloseTo(-196, 5);
    expect(bounds.maxY).toBeCloseTo(286, 5);
    expect(patchPanBounds(canvas, fitted, 2, 0)).toEqual({
      x: bounds.x,
      minY: -196,
      maxY: 196,
    });
  });

  it('patchCentrePan places a top-edge square cleanly below the preview bar', () => {
    const image = { width: 1600, height: 1067 };
    const canvas = { width: 880, height: 780 };
    const fitted = { width: 824, height: 549.5 };
    const topInset = 90;
    const zoom = openingZoom(image, fitted, canvas, 384, topInset);
    const topLeft = { x: 0, y: 0, width: 384, height: 384 };
    const pan = patchCentrePan(topLeft, image, fitted, zoom, canvas, topInset);
    const frame = frameOnScreen(topLeft, image, fitted, zoom, pan, canvas);
    expect(frame.top).toBeCloseTo(topInset, 1);
  });

  it('openingZoom shrinks when a tall wrapped bar leaves less height than the square', () => {
    const photo = { width: 6000, height: 4000 };
    const fitted = { width: 768, height: 512 };
    const canvas = { width: 800, height: 460 };
    const zoom = openingZoom(photo, fitted, canvas, 384, 120);
    const screenSide = (384 * zoom * fitted.width) / photo.width;
    expect(screenSide).toBeLessThanOrEqual(460 - 120 - 32 + 0.001);
  });
});

describe('patchAnswer and patchStepDone', () => {
  const region = { x: 16, y: 32, width: 384, height: 384 };

  it('returns a failed PatchState when the host refused a request for a media item', () => {
    const existing: PatchState = {
      state: 'ready',
      media_id: 'p1',
      region,
      estimate_seconds: 1.5,
      error: '',
      steps: [step({ state: 'done', url: 'old.png' })],
    };
    expect(patchAnswer(existing, 'GPU busy', 'p1', region)).toEqual({
      state: 'failed',
      media_id: 'p1',
      region,
      estimate_seconds: 0,
      error: 'GPU busy',
      steps: [],
    });
    expect(patchAnswer(existing, 'GPU busy', undefined, region)).toBe(existing);
    expect(patchAnswer(existing, '', 'p1', region)).toBe(existing);
    expect(patchAnswer(undefined, '', 'p1', region)).toBeNull();
  });

  it('checks whether the stage at stageLimit is done for the same media and position', () => {
    const ready: PatchState = {
      state: 'ready',
      media_id: 'p1',
      region,
      estimate_seconds: 0,
      error: '',
      steps: [
        step({ kind: 'lowlight', state: 'done' }),
        step({ kind: 'upscale', state: 'running' }),
      ],
    };
    expect(patchStepDone(ready, 'p1', region, 1)).toBe(true);
    expect(patchStepDone(ready, 'p1', region, 2)).toBe(false);
    expect(patchStepDone(ready, 'p1', region, 3)).toBe(false);
    expect(patchStepDone(ready, 'other', region, 1)).toBe(false);
    expect(patchStepDone(ready, 'p1', { ...region, x: 0 }, 1)).toBe(false);
    expect(patchStepDone(ready, 'p1', { ...region, y: 0 }, 1)).toBe(false);
    expect(patchStepDone({ ...ready, region: null }, 'p1', region, 1)).toBe(false);
    expect(patchStepDone(undefined, 'p1', region, 1)).toBe(false);
  });
});
