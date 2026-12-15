import { describe, expect, it } from 'vitest';
import { demoSnapshot } from './demo';
import { buildStartInput } from './startInput';
import type { UiSettings } from './types';

const settings = (): UiSettings => ({ ...demoSnapshot().settings, task: 'video' });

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
