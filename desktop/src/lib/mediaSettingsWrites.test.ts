import { describe, expect, it, vi } from 'vitest';
import { createMediaSettingsWriter } from './mediaSettingsWrites';
import type { EnhanceSettings, MediaItem } from './types';

function own(scale: number): EnhanceSettings {
  return {
    quality: 'quick',
    content: 'photo',
    fixes: [],
    preset_pins: {},
    selected_model_id: 'localsr_quick_x4_v1',
    selected_video_model_id: 'frame_by_frame',
    fix_stages: [],
    step_stages: [],
    output_scale: scale,
    target_size: null,
  };
}

function mediaItem(id: string, ownSettings: EnhanceSettings | null = null): MediaItem {
  return {
    id,
    path: `/tmp/${id}.png`,
    name: `${id}.png`,
    kind: 'image',
    width: 1000,
    height: 800,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: '',
    probe_status: 'ready',
    error: '',
    selected: false,
    own_settings: ownSettings,
  };
}

function deferred<T = void>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

describe('createMediaSettingsWriter', () => {
  it('chains writes per media ID, coalesces superseded intermediates, and preserves reset to null', async () => {
    const calls: Array<{
      id: string;
      value: EnhanceSettings | null;
      gate: ReturnType<typeof deferred<void>>;
    }> = [];
    const writer = createMediaSettingsWriter({
      write: (id, value) => {
        const gate = deferred<void>();
        calls.push({ id, value, gate });
        return gate.promise;
      },
    });

    writer.enqueue('p1', own(2));
    writer.enqueue('p1', own(3));
    writer.enqueue('p1', own(4));
    expect(calls).toHaveLength(1);
    expect(calls[0].value?.output_scale).toBe(2);

    calls[0].gate.resolve();
    await vi.waitFor(() => expect(calls).toHaveLength(2));
    expect(calls[1].value?.output_scale).toBe(4);

    writer.enqueue('p1', null);
    expect(calls).toHaveLength(2);

    calls[1].gate.resolve();
    await vi.waitFor(() => expect(calls).toHaveLength(3));
    expect(calls[2].value).toBeNull();

    let settled = false;
    const settling = writer.settle(['p1']).then((result) => {
      settled = true;
      return result;
    });
    await Promise.resolve();
    expect(settled).toBe(false);

    calls[2].gate.resolve();
    expect(await settling).toEqual({ ok: true });
  });

  it('does not globally serialize unrelated photos', async () => {
    const p1Gate = deferred<void>();
    const p2Gate = deferred<void>();
    const write = vi.fn((id: string) => (id === 'p1' ? p1Gate.promise : p2Gate.promise));
    const writer = createMediaSettingsWriter({ write });

    writer.enqueue('p1', own(4));
    writer.enqueue('p2', own(2));
    expect(write).toHaveBeenCalledTimes(2);

    p2Gate.resolve();
    expect(await writer.settle(['p2'])).toEqual({ ok: true });

    let p1Settled = false;
    const p1Promise = writer.settle(['p1']).then((result) => {
      p1Settled = true;
      return result;
    });
    await Promise.resolve();
    expect(p1Settled).toBe(false);

    p1Gate.resolve();
    expect(await p1Promise).toEqual({ ok: true });
  });

  it('keeps the latest local overlay during refreshes started before acknowledgement', async () => {
    const first = deferred<void>();
    const second = deferred<void>();
    const write = vi
      .fn<(id: string, settings: EnhanceSettings | null) => Promise<void>>()
      .mockReturnValueOnce(first.promise)
      .mockReturnValueOnce(second.promise);
    const writer = createMediaSettingsWriter({ write });

    writer.enqueue('p1', own(2));
    writer.enqueue('p1', own(4));

    const staleBeforeAck = writer.beginRefresh();
    first.resolve();
    await vi.waitFor(() => expect(write).toHaveBeenCalledTimes(2));

    // Refresh started while 2x/4x were unacked must keep 4x even after 4x finishes later.
    const refreshMid = writer.beginRefresh();
    second.resolve();
    await expect(writer.settle(['p1'])).resolves.toEqual({ ok: true });

    const staleMedia = [mediaItem('p1', own(2)), mediaItem('p2', own(3))];
    const overlaid1 = writer.applyRefresh(staleMedia, staleBeforeAck);
    expect(overlaid1[0].own_settings?.output_scale).toBe(4);
    expect(overlaid1[1].own_settings?.output_scale).toBe(3);

    const overlaid2 = writer.applyRefresh(staleMedia, refreshMid);
    expect(overlaid2[0].own_settings?.output_scale).toBe(4);

    // A refresh started AFTER acknowledgement accepts the host's snapshot.
    const freshAfterAck = writer.beginRefresh();
    const freshMedia = [mediaItem('p1', own(4)), mediaItem('p2', null)];
    expect(writer.applyRefresh(freshMedia, freshAfterAck)).toBe(freshMedia);
  });

  it('continues to a newer write if an earlier superseded write fails', async () => {
    const first = deferred<void>();
    const second = deferred<void>();
    const onError = vi.fn();
    const write = vi
      .fn<(id: string, settings: EnhanceSettings | null) => Promise<void>>()
      .mockReturnValueOnce(first.promise)
      .mockReturnValueOnce(second.promise);
    const writer = createMediaSettingsWriter({ write, onError });

    writer.enqueue('p1', own(2));
    writer.enqueue('p1', own(4));
    const settling = writer.settle(['p1']);

    first.reject(new Error('transient'));
    await vi.waitFor(() => expect(write).toHaveBeenCalledTimes(2));
    expect(onError).not.toHaveBeenCalled();

    second.resolve();
    expect(await settling).toEqual({ ok: true });
  });

  it('reports failed latest write at settle and retries on a later settle', async () => {
    const first = deferred<void>();
    const onError = vi.fn();
    const write = vi
      .fn<(id: string, settings: EnhanceSettings | null) => Promise<void>>()
      .mockReturnValueOnce(first.promise)
      .mockResolvedValueOnce(undefined);
    const writer = createMediaSettingsWriter({ write, onError });

    writer.enqueue('p1', own(4));
    const settling = writer.settle(['p1']);
    const boom = new Error('SQLite busy');
    first.reject(boom);

    expect(await settling).toEqual({ ok: false, mediaId: 'p1', error: boom });
    expect(onError).toHaveBeenCalledTimes(1);
    expect(onError).toHaveBeenCalledWith(boom, 'p1');

    // Unrelated photo is unaffected by p1's failed write.
    expect(await writer.settle(['p2'])).toEqual({ ok: true });

    // Retrying p1 persists the unsaved 4x overlay and succeeds.
    expect(await writer.settle(['p1'])).toEqual({ ok: true });
    expect(write).toHaveBeenCalledTimes(2);
    expect(write).toHaveBeenLastCalledWith('p1', expect.objectContaining({ output_scale: 4 }));
  });

  it('blocks the first settle when a write already failed before admission, then retries on the next settle', async () => {
    const boom = new Error('Disk full');
    const onError = vi.fn();
    const write = vi
      .fn<(id: string, settings: EnhanceSettings | null) => Promise<void>>()
      .mockRejectedValueOnce(boom)
      .mockResolvedValueOnce(undefined);
    const writer = createMediaSettingsWriter({ write, onError });

    writer.enqueue('p1', own(4));
    await vi.waitFor(() => expect(onError).toHaveBeenCalledTimes(1));

    // First settle sees the unacknowledged failure instead of silently retrying immediately.
    expect(await writer.settle(['p1'])).toEqual({ ok: false, mediaId: 'p1', error: boom });
    expect(write).toHaveBeenCalledTimes(1);

    // Explicit second settle retries the dirty 4x write and succeeds.
    expect(await writer.settle(['p1'])).toEqual({ ok: true });
    expect(write).toHaveBeenCalledTimes(2);
    expect(write).toHaveBeenLastCalledWith('p1', expect.objectContaining({ output_scale: 4 }));
  });

  it('ignores late errors for forgotten items and stops after dispose', async () => {
    const gate = deferred<void>();
    const onError = vi.fn();
    const write = vi.fn().mockReturnValueOnce(gate.promise);
    const writer = createMediaSettingsWriter({ write, onError });

    writer.enqueue('p1', own(4));
    writer.forget('p1');
    gate.reject(new Error('that file is no longer in the queue'));
    await Promise.resolve();
    await Promise.resolve();

    expect(onError).not.toHaveBeenCalled();
    expect(await writer.settle(['p1'])).toEqual({ ok: true });

    writer.dispose();
    writer.enqueue('p2', own(2));
    expect(write).toHaveBeenCalledTimes(1);
  });
});
