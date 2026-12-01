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
