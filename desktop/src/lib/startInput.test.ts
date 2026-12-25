import { describe, expect, it } from 'vitest';
import { demoSnapshot } from './demo';
import * as startInput from './startInput';
import { buildStartInput } from './startInput';
import type { MediaItem, UiSettings } from './types';

const settings = (): UiSettings => ({ ...demoSnapshot().settings, task: 'video' });

it.each(['upscale', 'video'] as const)('carries automatic hardware into a %s job', (task) => {
  const choice = { ...settings(), task, device_id: 'directml:0', automatic_device: true };
  const options = { mediaIds: ['source'], task, batchMode: false };
  expect(buildStartInput(choice, options)).toMatchObject({
    device: 'directml:0',
    automatic_device: true,
  });
  expect(buildStartInput({ ...choice, automatic_device: false }, options)).not.toHaveProperty(
    'automatic_device',
  );
});

describe('the frame range of a start', () => {
  it('Start sends none', () => {
    const input = buildStartInput(settings(), {
      mediaIds: ['clip'],
      task: 'video',
      batchMode: false,
    });
    expect('video_range' in input).toBe(false);
    const empty = buildStartInput(settings(), {
      mediaIds: ['clip'],
      task: 'video',
      batchMode: false,
      videoRange: null,
    });
    expect('video_range' in empty).toBe(false);
  });

  it('the section preview sends the frames of the bar and nothing else changes', () => {
    const plain = buildStartInput(settings(), {
      mediaIds: ['clip'],
      task: 'video',
      batchMode: false,
    });
    const section = buildStartInput(settings(), {
      mediaIds: ['clip'],
      task: 'video',
      batchMode: false,
      videoRange: { start_frame: 310, end_frame: 435 },
    });
    expect(section.video_range).toEqual({ start_frame: 310, end_frame: 435 });
    const { video_range: _range, ...rest } = section;
    expect(rest).toEqual(plain);
    expect(section.media_ids).toEqual(['clip']);
    expect(section.batch_mode).toBe(false);
  });
});

describe('the bit depth of a video start', () => {
  const start = (patch: Partial<UiSettings>) =>
    buildStartInput(
      { ...settings(), selected_video_model_id: 'frame_by_frame', ...patch },
      { mediaIds: ['clip'], task: 'video', batchMode: false },
    );

  it('sends the 10-bit chosen under Output', () => {
    expect(start({ video_codec: 'hevc', video_bit_depth: 10 }).video_bit_depth).toBe(10);
    expect(start({ video_codec: 'av1', video_bit_depth: 10 }).video_bit_depth).toBe(10);
    expect(start({ video_codec: 'hevc', video_bit_depth: 8 }).video_bit_depth).toBe(8);
  });

  it('sends 8 where 10-bit does not apply', () => {
    expect(start({ video_codec: 'h264', video_bit_depth: 10 }).video_bit_depth).toBe(8);
    expect(start({ video_codec: 'prores', video_bit_depth: 10 }).video_bit_depth).toBe(8);
    const frameByFrame = start({ video_codec: 'hevc', video_bit_depth: 10 });
    const flash = buildStartInput(
      {
        ...settings(),
        selected_video_model_id: 'flashvsr',
        video_codec: 'hevc',
        video_bit_depth: 10,
      },
      { mediaIds: ['clip'], task: 'video', batchMode: false },
    );
    expect(frameByFrame.video_bit_depth).toBe(10);
    expect(flash.video_bit_depth).toBe(8);
  });
});

describe('the photo bit depth of a photo start', () => {
  const start = (patch: Partial<UiSettings>) =>
    buildStartInput(
      { ...demoSnapshot().settings, task: 'upscale', output_format: 'tif', ...patch },
      { mediaIds: ['photo'], task: 'upscale', batchMode: false },
    );

  it('sends photo_bit_depth when explicitly 8 or 16 and omits it for auto', () => {
    expect('photo_bit_depth' in start({ photo_bit_depth: 'auto' })).toBe(false);
    expect('photo_bit_depth' in start({ photo_bit_depth: undefined })).toBe(false);
    expect(start({ photo_bit_depth: '8' }).photo_bit_depth).toBe('8');
    expect(start({ photo_bit_depth: '16' }).photo_bit_depth).toBe('16');
  });
});

describe('W-13 batch edit and chained upscale start input', () => {
  const photo = (id: string, extra: Partial<MediaItem> = {}): MediaItem => ({
    id,
    path: `/photos/${id}.jpg`,
    name: `${id}.jpg`,
    kind: 'image',
    width: 1600,
    height: 1200,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: '',
    probe_status: 'ready',
    error: '',
    selected: id === 'a',
    ...extra,
  });

  it("Edit all sends each photo's own mask and none for the unpainted", () => {
    const mod = startInput as unknown as Record<string, (...args: unknown[]) => unknown>;
    expect(typeof mod.editMaskedPhotoIds).toBe('function');
    expect(typeof mod.buildEditStartInput).toBe('function');
    expect(typeof mod.buildChainedUpscaleInput).toBe('function');

    const media = [
      photo('a', { step_areas: { edit: 2 }, remove_marks: 1 }),
      photo('b', { remove_marks: 3, repair_marks: 2, step_areas: { text: 1 } }),
      photo('c', { step_areas: { edit: 1 } }),
    ];
    expect(mod.editMaskedPhotoIds(media)).toEqual(['a', 'c']);

    const snap = demoSnapshot();
    const baseSettings: UiSettings = {
      ...snap.settings,
      task: 'edit',
      edit_model_id: 'qwen_edit_2511_q2_k',
      edit_seed: 42,
      then_upscale: true,
      then_scale: 3,
      selected_model_id: 'hat_s_x4',
      output_scale: 4,
      target_size: { kind: 'long_edge', pixels: 4000 },
      fix_stages: [{ fix: 'noise', model_id: 'scunet_color_real_psnr', mask_path: '/tmp/n.png' }],
      step_stages: [
        { step: 'remove', params: { remove_method: 'migan' }, mask_path: '/tmp/rm.png' },
        { step: 'repair', mask_path: '/tmp/rp.png' },
        { step: 'text', mask_path: '/tmp/txt.png' },
        { step: 'sharpen', params: { amount: 0.4 }, mask_path: '/tmp/sh.png' },
      ],
    };

    const editPayload = mod.buildEditStartInput(baseSettings, {
      mediaIds: ['a', 'b', 'c'],
      modelId: 'qwen_edit_2511_q2_k',
      prompt: 'Remove the cable',
      runtimePath: '/fixture/sd-cli',
      deviceId: 'mps',
      maxDimension: 512,
      steps: 4,
      speed: 'lightning',
      acceptedTerms: true,
    }) as Record<string, unknown>;
    expect(editPayload).toMatchObject({
      media_id: 'a',
      media_ids: ['a', 'b', 'c'],
      then_upscale: true,
      then_scale: 3,
    });

    const plainPayload = mod.buildEditStartInput(
      { ...baseSettings, then_upscale: false },
      {
        mediaIds: ['a', 'b', 'c'],
        modelId: 'qwen_edit_2511_q2_k',
        prompt: 'Remove the cable',
        runtimePath: '/fixture/sd-cli',
        deviceId: 'mps',
        maxDimension: 512,
        steps: 4,
        speed: 'lightning',
        acceptedTerms: true,
      },
    ) as Record<string, unknown>;
    expect(plainPayload.then_upscale).toBeFalsy();
    expect(plainPayload.then_scale).toBeUndefined();

    // Chained upscale uses stored Enhance settings except Size, and drops source photo masks.
    const chained = mod.buildChainedUpscaleInput(baseSettings, {
      mediaIds: ['a', 'b', 'c'],
      batchMode: true,
      catalog: snap.catalog,
      capabilities: snap.capabilities,
    }) as Record<string, unknown>;
    expect(chained.task).toBe('upscale');
    expect(chained.output_scale).toBe(3);
    expect('target_size' in chained).toBe(false);
    expect(chained.fix_stages).toEqual([{ fix: 'noise', model_id: 'scunet_color_real_psnr' }]);
    const stepNames = ((chained.step_stages as { step: string; mask_path?: string }[]) ?? []).map(
      (s) => s.step,
    );
    expect(stepNames).not.toContain('remove');
    expect(stepNames).not.toContain('repair');
    expect(stepNames).toContain('sharpen');
    for (const stage of (chained.step_stages as { mask_path?: string }[]) ?? []) {
      expect(stage.mask_path).toBeUndefined();
    }
  });
});

describe('batch admission original-format handoff', () => {
  const removeBackground = [{ step: 'remove_background', model_id: 'birefnet_general' }];

  it('preserves chosen output format and depth when preserveOutputFormat is set, leaving single start unchanged', () => {
    const snap = demoSnapshot();
    const base: UiSettings = {
      ...snap.settings,
      task: 'upscale',
      output_format: 'jpg',
      output_bit_depth: 8,
      step_stages: removeBackground,
    };

    const single = buildStartInput(base, {
      mediaIds: ['a'],
      task: 'upscale',
      batchMode: false,
    });
    expect(single.output_format).toBe('png');
    expect(single.output_bit_depth).toBe(8);

    const batch = buildStartInput(base, {
      mediaIds: ['a', 'b'],
      task: 'upscale',
      batchMode: true,
      preserveOutputFormat: true,
    });
    expect(batch.output_format).toBe('jpg');
    expect(batch.output_bit_depth).toBe(8);

    const dngSingle = buildStartInput(
      { ...base, output_format: 'dng', output_bit_depth: 8 },
      { mediaIds: ['a'], task: 'upscale', batchMode: false },
    );
    expect(dngSingle.output_format).toBe('png');
    expect(dngSingle.output_bit_depth).toBe(16);

    const dngBatch = buildStartInput(
      { ...base, output_format: 'dng', output_bit_depth: 8 },
      { mediaIds: ['a', 'b'], task: 'upscale', batchMode: true, preserveOutputFormat: true },
    );
    expect(dngBatch.output_format).toBe('dng');
    expect(dngBatch.output_bit_depth).toBe(16);

    const heicBatch = buildStartInput(
      { ...base, output_format: 'heic', output_bit_depth: 8 },
      { mediaIds: ['a', 'b'], task: 'upscale', batchMode: true, preserveOutputFormat: true },
    );
    expect(heicBatch.output_format).toBe('heic');
    expect(heicBatch.output_bit_depth).toBe(8);
  });
});

describe('the speed of a start', () => {
  const options = { mediaIds: ['source'], task: 'upscale' as const, batchMode: false };
  const photo = (): UiSettings => ({
    ...demoSnapshot().settings,
    task: 'upscale',
    device_id: 'mps',
  });

  it('leaves Balanced out, so a Balanced start input is the same as before', () => {
    const before = buildStartInput(photo(), options);
    expect('speed_mode' in before).toBe(false);
    expect(buildStartInput({ ...photo(), speed_mode: 'balanced' }, options)).toEqual(before);
  });

  it.each(['faster', 'finest'] as const)('sends %s where the device runs it', (mode) => {
    expect(buildStartInput({ ...photo(), speed_mode: mode }, options).speed_mode).toBe(mode);
    expect(
      buildStartInput(
        { ...settings(), device_id: 'mps', speed_mode: mode },
        { ...options, task: 'video' },
      ).speed_mode,
    ).toBe(mode);
  });

  it('leaves a saved Faster or Finest out whenever Speed is fixed to Balanced on the device', () => {
    const base = demoSnapshot().capabilities;
    const capabilities = {
      ...base,
      devices: [
        ...base.devices,
        { ...base.devices[0], id: 'npu:0', type: 'npu', name: 'Test NPU' },
        {
          ...base.devices[0],
          id: 'xpu:0',
          type: 'xpu',
          name: 'Intel Arc A770 (Intel XPU, discrete)',
          speed_modes: { faster: false, finest: false },
        },
        {
          ...base.devices[0],
          id: 'cuda:0',
          type: 'cuda',
          name: 'NVIDIA GeForce RTX 4070',
          speed_modes: { faster: false, finest: true },
        },
      ],
    };
    for (const device_id of ['cpu', 'directml:0', 'openvino:8680', 'qnn:0']) {
      for (const speed_mode of ['faster', 'finest'] as const) {
        const input = buildStartInput({ ...photo(), device_id, speed_mode }, options);
        expect('speed_mode' in input, `${device_id} ${speed_mode}`).toBe(false);
      }
    }
    for (const device_id of ['npu:0', 'xpu:0']) {
      for (const speed_mode of ['faster', 'finest'] as const) {
        const input = buildStartInput(
          { ...photo(), device_id, speed_mode },
          { ...options, capabilities },
        );
        expect('speed_mode' in input, `${device_id} ${speed_mode}`).toBe(false);
      }
    }
    expect(
      'speed_mode' in
        buildStartInput(
          { ...photo(), device_id: 'cuda:0', speed_mode: 'faster' },
          { ...options, capabilities },
        ),
    ).toBe(false);
    expect(
      buildStartInput(
        { ...photo(), device_id: 'cuda:0', speed_mode: 'finest' },
        { ...options, capabilities },
      ).speed_mode,
    ).toBe('finest');
  });
});
