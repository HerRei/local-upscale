import { get } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createStartEstimate, type StartWanted } from './startEstimate';
import type { StartBatchInput } from './types';

const wanted = (scale: number, stamp = 's'): StartWanted => ({
  mediaIds: ['m'],
  input: { output_scale: scale } as StartBatchInput,
  stamp,
});

describe('createStartEstimate', () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it('asks once for a run of changes, after the delay, with the last one', async () => {
    const fetcher = vi.fn(async () => 40);
    const { seconds, want } = createStartEstimate(fetcher, 400);
    want(wanted(2));
    await vi.advanceTimersByTimeAsync(200);
    want(wanted(3));
    await vi.advanceTimersByTimeAsync(200);
    want(wanted(4));
    expect(fetcher).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(400);
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(fetcher).toHaveBeenCalledWith(['m'], { output_scale: 4 });
    expect(get(seconds)).toBe(40);
  });

  it('does not ask again for the same request', async () => {
    const fetcher = vi.fn(async () => 40);
    const { want } = createStartEstimate(fetcher, 400);
    want(wanted(2));
    await vi.advanceTimersByTimeAsync(500);
    want(wanted(2));
    await vi.advanceTimersByTimeAsync(500);
    expect(fetcher).toHaveBeenCalledTimes(1);
    want(wanted(2, 'a new measured run'));
    await vi.advanceTimersByTimeAsync(500);
    expect(fetcher).toHaveBeenCalledTimes(2);
  });

  it('shows nothing for no estimate, an error or a nonsense number', async () => {
    for (const result of [null, 0, Number.NaN, -3]) {
      const { seconds, want } = createStartEstimate(async () => result, 10);
      want(wanted(2));
      await vi.advanceTimersByTimeAsync(20);
      expect(get(seconds)).toBeNull();
    }
    const failing = createStartEstimate(async () => Promise.reject(new Error('refused')), 10);
    failing.want(wanted(2));
    await vi.advanceTimersByTimeAsync(20);
    expect(get(failing.seconds)).toBeNull();
  });

  it('says when an answer is on its way, so the Time row can keep its place', async () => {
    let answer: (value: number) => void = () => {};
    const fetcher = vi.fn(() => new Promise<number>((resolve) => (answer = resolve)));
    const { pending, want } = createStartEstimate(fetcher, 400);
    expect(get(pending)).toBe(false);
    want(wanted(2));
    expect(get(pending)).toBe(true);
    await vi.advanceTimersByTimeAsync(400);
    expect(get(pending)).toBe(true);
    answer(40);
    await vi.advanceTimersByTimeAsync(0);
    expect(get(pending)).toBe(false);
    // The same request again is not a new wait.
    want(wanted(2));
    expect(get(pending)).toBe(false);
    // Nothing wanted is no wait either, and a failure ends the wait.
    want(wanted(3));
    expect(get(pending)).toBe(true);
    want(null);
    expect(get(pending)).toBe(false);
    const failing = createStartEstimate(async () => Promise.reject(new Error('refused')), 10);
    failing.want(wanted(2));
    expect(get(failing.pending)).toBe(true);
    await vi.advanceTimersByTimeAsync(20);
    expect(get(failing.pending)).toBe(false);
  });

  it('clears the time and cancels the pending call when nothing is wanted', async () => {
    const fetcher = vi.fn(async () => 40);
    const { seconds, want } = createStartEstimate(fetcher, 400);
    want(wanted(2));
    await vi.advanceTimersByTimeAsync(500);
    expect(get(seconds)).toBe(40);
    want(wanted(3));
    want(null);
    expect(get(seconds)).toBeNull();
    await vi.advanceTimersByTimeAsync(500);
    expect(fetcher).toHaveBeenCalledTimes(1);
  });

  it('drops the answer of a request that was replaced while it ran', async () => {
    let finishFirst: (value: number) => void = () => {};
    const fetcher = vi
      .fn<() => Promise<number>>()
      .mockImplementationOnce(() => new Promise((resolve) => (finishFirst = resolve)))
      .mockResolvedValueOnce(12);
    const { seconds, want } = createStartEstimate(fetcher, 10);
    want(wanted(2));
    await vi.advanceTimersByTimeAsync(20);
    want(wanted(3));
    await vi.advanceTimersByTimeAsync(20);
    expect(get(seconds)).toBe(12);
    finishFirst(99);
    await vi.advanceTimersByTimeAsync(0);
    expect(get(seconds)).toBe(12);
  });
  it('dispose cancels a request still waiting and drops an answer still on its way', async () => {
    const fetcher = vi.fn(async () => 40);
    const waiting = createStartEstimate(fetcher, 400);
    waiting.want(wanted(2));
    waiting.dispose();
    await vi.advanceTimersByTimeAsync(1000);
    expect(fetcher).not.toHaveBeenCalled();

    let finish: (value: number) => void = () => undefined;
    const slow = vi.fn(() => new Promise<number>((resolve) => (finish = resolve)));
    const flying = createStartEstimate(slow, 10);
    flying.want(wanted(2));
    await vi.advanceTimersByTimeAsync(20);
    expect(slow).toHaveBeenCalledTimes(1);
    flying.dispose();
    finish(99);
    await vi.advanceTimersByTimeAsync(0);
    expect(get(flying.seconds)).toBeNull();
  });

  it('clears pending if the host estimate request stalls past its timeout (T30)', async () => {
    const never = vi.fn(() => new Promise<number | null>(() => {}));
    const { pending, seconds, want } = createStartEstimate(never, 400);
    want(wanted(2));
    expect(get(pending)).toBe(true);
    await vi.advanceTimersByTimeAsync(400);
    expect(never).toHaveBeenCalledTimes(1);
    expect(get(pending)).toBe(true);
    await vi.advanceTimersByTimeAsync(6000);
    expect(get(pending)).toBe(false);
    expect(get(seconds)).toBeNull();
  });
});
