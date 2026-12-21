import { describe, expect, it } from 'vitest';
import {
  createHistory,
  describeChange,
  pruneMedia,
  push,
  redo,
  undo,
  type SettingsScope,
} from './settingsHistory';
import type { EnhanceSettings } from './types';

function base(patch: Partial<EnhanceSettings> = {}): EnhanceSettings {
  return {
    quality: 'quick',
    content: 'photo',
    fixes: [],
    preset_pins: {},
    selected_model_id: 'localsr_quick_x4_v1',
    selected_video_model_id: 'frame_by_frame',
    fix_stages: [],
    step_stages: [],
    primary_params: undefined,
    output_scale: 4,
    target_size: null,
    ...patch,
  };
}

describe('settingsHistory', () => {
  it('undo returns the settings before the last change', () => {
    const s0 = base();
    const s1 = base({ output_scale: 2 });
    const history = push(createHistory(), s0, s1, { now: 1000 });

    const undone = undo(history);
    expect(undone).not.toBeNull();
    expect(undone!.settings).toEqual(s0);
    expect(undone!.label).toBe('Size');
    expect(undone!.scope).toEqual({ kind: 'shared' });

    const redone = redo(undone!.history);
    expect(redone).not.toBeNull();
    expect(redone!.settings).toEqual(s1);
    expect(redone!.label).toBe('Size');
  });

  it('a slider drag is one entry', () => {
    const s0 = base({ step_stages: [{ step: 'lowlight', params: { strength: 0.2 } }] });
    const s1 = base({ step_stages: [{ step: 'lowlight', params: { strength: 0.4 } }] });
    const s2 = base({ step_stages: [{ step: 'lowlight', params: { strength: 0.6 } }] });
    const s3 = base({ step_stages: [{ step: 'lowlight', params: { strength: 0.8 } }] });

    let history = createHistory();
    history = push(history, s0, s1, { now: 1000 });
    history = push(history, s1, s2, { now: 1150 });
    history = push(history, s2, s3, { now: 1400 });

    expect(history.past).toHaveLength(1);
    const undone = undo(history);
    expect(undone?.settings).toEqual(s0);
    expect(undone?.label).toBe('Low light');
    expect(undo(undone!.history)).toBeNull();

    // After 500 ms the next change is a new entry.
    const s4 = base({ step_stages: [{ step: 'lowlight', params: { strength: 0.9 } }] });
    const separated = push(history, s3, s4, { now: 2001 });
    expect(separated.past).toHaveLength(2);
  });

  it('a change after undo drops redo', () => {
    const s0 = base({ output_scale: 4 });
    const s1 = base({ output_scale: 2 });
    const s2 = base({ output_scale: 3 });

    let history = push(createHistory(), s0, s1, { now: 1000 });
    const undone = undo(history)!;
    expect(undone.history.future).toHaveLength(1);

    history = push(undone.history, s0, s2, { now: 2000 });
    expect(history.future).toHaveLength(0);
    expect(redo(history)).toBeNull();
  });

  it('describeChange names the row', () => {
    const s0 = base();
    const withNoise = base({
      fixes: ['noise'],
      fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
    });
    expect(describeChange(s0, withNoise)).toBe('Noise');

    const withSize = base({ output_scale: 2 });
    expect(describeChange(s0, withSize)).toBe('Size');

    const withContent = base({
      content: 'illustration',
      selected_model_id: 'localsr_illustration_s_x4_v1',
    });
    expect(describeChange(s0, withContent)).toBe('Content');

    const withSeveral = base({
      output_scale: 2,
      fixes: ['noise'],
      fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
    });
    expect(describeChange(s0, withSeveral)).toBe('settings');
  });

  it('restores item-scoped and shared entries to their own scope', () => {
    const shared0 = base({ output_scale: 4 });
    const shared1 = base({
      output_scale: 4,
      fixes: ['noise'],
      fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
    });
    const item0 = { ...shared1 };
    const item1 = { ...shared1, output_scale: 2 };
    const itemScope: SettingsScope = { kind: 'item', mediaId: 'photo-a' };

    let history = push(createHistory(), shared0, shared1, {
      scope: { kind: 'shared' },
      now: 1000,
    });
    history = push(history, item0, item1, { scope: itemScope, now: 2000 });

    const u1 = undo(history)!;
    expect(u1.scope).toEqual(itemScope);
    expect(u1.settings).toEqual(item0);
    expect(u1.label).toBe('Size');

    const u2 = undo(u1.history)!;
    expect(u2.scope).toEqual({ kind: 'shared' });
    expect(u2.settings).toEqual(shared0);
    expect(u2.label).toBe('Noise');

    const r1 = redo(u2.history)!;
    expect(r1.scope).toEqual({ kind: 'shared' });
    expect(r1.settings).toEqual(shared1);

    const r2 = redo(r1.history)!;
    expect(r2.scope).toEqual(itemScope);
    expect(r2.settings).toEqual(item1);
  });

  it('undo restores into the scope the change was made in', () => {
    const shared0 = base({ output_scale: 2 });
    const shared1 = base({ output_scale: 4 });
    const own0 = base({ output_scale: 4 });
    const own1 = base({
      output_scale: 4,
      fixes: ['noise'],
      fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
    });
    const photoA: SettingsScope = { kind: 'item', mediaId: 'photo-a' };
    const photoB: SettingsScope = { kind: 'item', mediaId: 'photo-b' };

    let history = createHistory();
    history = push(history, shared0, shared1, { scope: { kind: 'shared' }, now: 1000 });
    history = push(history, own0, own1, { scope: photoA, now: 2000 });
    history = push(history, own0, base({ output_scale: 3 }), { scope: photoB, now: 3000 });

    // Removing photo-b drops its entries while keeping photo-a and shared intact.
    history = pruneMedia(history, 'photo-b');
    const firstUndo = undo(history)!;
    expect(firstUndo.scope).toEqual(photoA);
    expect(firstUndo.settings).toEqual(own0);
    const secondUndo = undo(firstUndo.history)!;
    expect(secondUndo.scope).toEqual({ kind: 'shared' });
    expect(secondUndo.settings).toEqual(shared0);
  });

  it('keeps at most the last 30 entries', () => {
    let history = createHistory();
    for (let i = 0; i < 35; i += 1) {
      const before = base({ output_scale: (i % 4) + 1 });
      const after = base({ output_scale: ((i + 1) % 4) + 1 });
      history = push(history, before, after, { now: (i + 1) * 1000 });
    }
    expect(history.past).toHaveLength(30);
  });

  it('preserves task and video_task metadata for shared entries and coalesces preset fills', () => {
    const restore = base({
      output_scale: 1,
      selected_model_id: 'denoise_realplksr_1x',
      fixes: ['noise'],
      fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
    });
    const transitionalUpscale = base({
      output_scale: 4,
      selected_model_id: '',
      fixes: ['noise'],
      fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
    });
    const resolvedUpscale = base({
      output_scale: 4,
      selected_model_id: 'span_photo_x4',
      fixes: ['noise'],
      fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
    });

    let history = push(createHistory(), restore, transitionalUpscale, {
      scope: { kind: 'shared' },
      now: 1000,
      beforeTask: { task: 'denoise' },
      afterTask: { task: 'upscale' },
    });
    history = push(history, transitionalUpscale, resolvedUpscale, {
      scope: { kind: 'shared' },
      now: 1000,
      beforeTask: { task: 'upscale' },
      afterTask: { task: 'upscale' },
      coalesce: true,
    });

    expect(history.past).toHaveLength(1);
    const undone = undo(history)!;
    expect(undone.settings).toEqual(restore);
    expect(undone.task).toEqual({ task: 'denoise' });

    const redone = redo(undone.history)!;
    expect(redone.settings).toEqual(resolvedUpscale);
    expect(redone.task).toEqual({ task: 'upscale' });
  });

  it('records task-only shared transitions and omits task metadata when unchanged', () => {
    const same = base({ output_scale: 1, selected_model_id: 'bundle_1x' });
    const history = push(createHistory(), same, same, {
      scope: { kind: 'shared' },
      now: 1000,
      beforeTask: { task: 'video', video_task: 'denoise' },
      afterTask: { task: 'video', video_task: 'upscale' },
    });

    expect(history.past).toHaveLength(1);
    const undone = undo(history)!;
    expect(undone.task).toEqual({ task: 'video', video_task: 'denoise' });
    const redone = redo(undone.history)!;
    expect(redone.task).toEqual({ task: 'video', video_task: 'upscale' });

    const unchangedTask = push(
      createHistory(),
      base({ output_scale: 4 }),
      base({ output_scale: 2 }),
      {
        scope: { kind: 'shared' },
        now: 2000,
        beforeTask: { task: 'upscale' },
        afterTask: { task: 'upscale' },
      },
    );
    expect(undo(unchangedTask)!.task).toBeUndefined();
    expect(redo(undo(unchangedTask)!.history)!.task).toBeUndefined();
  });

  it('cancels out a shared task transition reverted within the coalesce window', () => {
    const restore = base({ output_scale: 1, selected_model_id: 'denoise_realplksr_1x' });
    const upscale = base({ output_scale: 4, selected_model_id: 'span_photo_x4' });

    let history = push(createHistory(), restore, upscale, {
      scope: { kind: 'shared' },
      now: 1000,
      beforeTask: { task: 'denoise' },
      afterTask: { task: 'upscale' },
    });
    history = push(history, upscale, restore, {
      scope: { kind: 'shared' },
      now: 1200,
      beforeTask: { task: 'upscale' },
      afterTask: { task: 'denoise' },
    });

    expect(history.past).toHaveLength(0);
    expect(undo(history)).toBeNull();
  });

  it('strips task metadata from item-scoped entries', () => {
    const s0 = base({ output_scale: 4 });
    const s1 = base({ output_scale: 2 });
    const history = push(createHistory(), s0, s1, {
      scope: { kind: 'item', mediaId: 'photo-a' },
      now: 1000,
      beforeTask: { task: 'denoise' },
      afterTask: { task: 'upscale' },
    });

    expect(history.past[0].beforeTask).toBeUndefined();
    expect(history.past[0].afterTask).toBeUndefined();
    const undone = undo(history)!;
    expect(undone.task).toBeUndefined();
    expect(redo(undone.history)!.task).toBeUndefined();
  });
});
