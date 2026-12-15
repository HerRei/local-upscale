import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import * as api from './api';
import { demoSnapshot } from './demo';
import { PreviewSquare, type PatchSlot, type PatchWanted } from './previewSquare';
import { buildStartInput } from './startInput';
import type { PatchState } from './types';

vi.mock('./api', () => ({
  isTauri: () => true,
  requestPatchPreview: vi.fn(),
  cancelPatchPreview: vi.fn(),
}));

const requestPatchPreview = vi.mocked(api.requestPatchPreview);
const region = { x: 0, y: 0, width: 384, height: 384 };

function request(slot: PatchSlot, modelId: string, stageLimit?: number): PatchWanted {
  const input = buildStartInput(demoSnapshot().settings, {
    mediaIds: ['photo'],
    task: 'upscale',
    batchMode: false,
  });
  return { mediaId: 'photo', slot, region, input: { ...input, model_id: modelId }, stageLimit };
}

function setup(before?: PatchState) {
  const setPending = vi.fn<(value: Record<PatchSlot, boolean>) => void>();
  const setErrors = vi.fn<(value: Record<PatchSlot, string>) => void>();
  const square = new PreviewSquare({
    isOpen: () => true,
    patchState: () => before,
    setPending,
    setErrors,
    onWantedKeyChange: () => {},
    onAnsweredKeyChange: () => {},
    onSettleTimersChange: () => {},
  });
  return { square, setPending, setErrors };
}

function deferAnswer() {
  let resolve!: () => void;
  let reject!: (error: Error) => void;
  const answer = new Promise<void>((resolveAnswer, rejectAnswer) => {
    resolve = resolveAnswer;
    reject = rejectAnswer;
  });
  requestPatchPreview.mockReturnValueOnce(answer);
  return { resolve, reject };
}

describe('PreviewSquare requests', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(1000);
    requestPatchPreview.mockReset().mockResolvedValue(undefined);
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('drops superseded answers and keeps each slot pending independently', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    const { square, setPending, setErrors } = setup();
    const firstA = deferAnswer();
    const firstB = deferAnswer();
    const latestA = deferAnswer();
    square.syncPatch('a', request('a', 'first'), '');
    square.syncPatch('b', request('b', 'first'), '');
    square.syncPatch('a', { ...request('a', 'latest'), region: { ...region, x: 16 } }, '');
    expect(requestPatchPreview).toHaveBeenCalledTimes(3);
    expect(setPending).toHaveBeenLastCalledWith({ a: true, b: true });

    firstA.reject(new Error('Superseded request'));
    firstB.resolve();
    await vi.advanceTimersByTimeAsync(0);
    expect(setErrors).not.toHaveBeenCalled();
    expect(setPending).toHaveBeenLastCalledWith({ a: true, b: false });

    latestA.resolve();
    await vi.advanceTimersByTimeAsync(0);
    expect(setPending).toHaveBeenLastCalledWith({ a: false, b: false });
  });

  it('keeps the old picture pending for 300 ms after the host answers', async () => {
    const { square, setPending } = setup({
      state: 'ready',
      media_id: 'photo',
      region,
      estimate_seconds: 0,
      error: '',
      steps: [
        {
          kind: 'upscale',
          fix: 'upscale',
          model_id: 'old',
          state: 'done',
          url: 'old.png',
          width: 384,
          height: 384,
          seconds: 0,
          note: '',
        },
      ],
    });
    const answer = deferAnswer();
    square.syncPatch('a', request('a', 'new'), '');
    await vi.advanceTimersByTimeAsync(500);
    answer.resolve();
    await vi.advanceTimersByTimeAsync(299);
    expect(setPending).toHaveBeenCalledExactlyOnceWith({ a: true, b: false });
    await vi.advanceTimersByTimeAsync(1);
    expect(setPending).toHaveBeenLastCalledWith({ a: false, b: false });
  });

  it('throttles slider requests to 100 ms and sends the latest value at the interval', async () => {
    const { square } = setup();
    square.syncPatch('a', request('a', 'first', 1), '', false, true);
    await vi.advanceTimersByTimeAsync(25);
    square.syncPatch('a', request('a', 'second', 1), '', false, true);
    await vi.advanceTimersByTimeAsync(25);
    square.syncPatch('a', request('a', 'latest', 1), '', false, true);
    await vi.advanceTimersByTimeAsync(49);
    expect(requestPatchPreview).toHaveBeenCalledTimes(1);
    expect(requestPatchPreview).toHaveBeenLastCalledWith(
      expect.objectContaining({ input: expect.objectContaining({ model_id: 'first' }) }),
    );
    await vi.advanceTimersByTimeAsync(1);
    expect(requestPatchPreview).toHaveBeenCalledTimes(2);
    expect(requestPatchPreview).toHaveBeenLastCalledWith(
      expect.objectContaining({
        input: expect.objectContaining({ model_id: 'latest' }),
        stageLimit: 1,
        force: false,
      }),
    );
  });

  it.each([true, false])('immediately redoes a held request with force=%s', async (force) => {
    const { square, setPending } = setup();
    square.syncPatch('a', request('a', 'initial'), '');
    await vi.advanceTimersByTimeAsync(0);

    const oldAnswer = deferAnswer();
    const latest = request('a', 'new');
    square.syncPatch('a', latest, '', force);
    await vi.advanceTimersByTimeAsync(force ? 0 : 400);
    expect(requestPatchPreview).toHaveBeenCalledTimes(2);
    expect(requestPatchPreview).toHaveBeenLastCalledWith(expect.objectContaining({ force }));

    square.holdPatch('a');
    square.holdPatch('a');
    oldAnswer.resolve();
    await vi.advanceTimersByTimeAsync(0);
    expect(setPending).toHaveBeenLastCalledWith({ a: true, b: false });
    expect(requestPatchPreview).toHaveBeenCalledTimes(2);

    square.syncPatch('a', latest, '');
    expect(requestPatchPreview).toHaveBeenCalledTimes(3);
    expect(requestPatchPreview).toHaveBeenLastCalledWith(
      expect.objectContaining({ input: latest.input, force }),
    );
    await vi.advanceTimersByTimeAsync(0);
    expect(setPending).toHaveBeenLastCalledWith({ a: false, b: false });
  });
});
