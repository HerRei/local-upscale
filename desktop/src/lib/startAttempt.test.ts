import { describe, expect, it } from 'vitest';
import { demoSnapshot } from './demo';
import {
  beginAttemptSubmission,
  cancelStartAttempt,
  captureStartIntent,
  claimAttemptCancelForward,
  completeAttemptSubmission,
  createStartAttempt,
  failAttemptSubmission,
  isAttemptSettling,
  markAttemptCancelHandled,
  validateStartIntent,
} from './startAttempt';
import type { MediaItem } from './types';

function makeMedia(id: string, selected = false): MediaItem {
  return {
    id,
    name: `${id}.png`,
    path: `/in/${id}.png`,
    kind: 'image',
    width: 1200,
    height: 800,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: '',
    probe_status: 'ready',
    error: '',
    selected,
  };
}

describe('startAttempt intent capture and validation', () => {
  it('detects single-photo target change, batch membership change, and batch reorder', () => {
    const snap = demoSnapshot();
    const a = makeMedia('a', true);
    const b = makeMedia('b', false);
    const c = makeMedia('c', false);

    const oneA = captureStartIntent({
      batch: false,
      targetIds: ['a'],
      sharedSettings: snap.settings,
      selectedMedia: a,
      media: [a, b],
    });
    const oneB = captureStartIntent({
      batch: false,
      targetIds: ['b'],
      sharedSettings: snap.settings,
      selectedMedia: b,
      media: [a, b],
    });
    expect(validateStartIntent(oneA, oneB)).toBe('targets');

    const batchAB = captureStartIntent({
      batch: true,
      targetIds: ['a', 'b'],
      sharedSettings: snap.settings,
      selectedMedia: a,
      media: [a, b],
    });
    const batchABC = captureStartIntent({
      batch: true,
      targetIds: ['a', 'b', 'c'],
      sharedSettings: snap.settings,
      selectedMedia: a,
      media: [a, b, c],
    });
    const batchBA = captureStartIntent({
      batch: true,
      targetIds: ['b', 'a'],
      sharedSettings: snap.settings,
      selectedMedia: a,
      media: [b, a],
    });
    expect(validateStartIntent(batchAB, batchABC)).toBe('targets');
    expect(validateStartIntent(batchAB, batchBA)).toBe('targets');
  });

  it('ignores batch_mode updates and Ask output_directory updates while detecting real setting changes', () => {
    const snap = demoSnapshot();
    snap.settings.output_location = 'ask';
    snap.settings.output_directory = '/prev';
    snap.settings.batch_mode = true;
    const a = makeMedia('a', true);

    const captured = captureStartIntent({
      batch: false,
      targetIds: ['a'],
      sharedSettings: snap.settings,
      selectedMedia: a,
      media: [a],
    });

    const afterScopeAndPick = {
      ...snap.settings,
      batch_mode: false,
      output_directory: '/picked-now',
    };
    expect(
      validateStartIntent(
        captured,
        captureStartIntent({
          batch: false,
          targetIds: ['a'],
          sharedSettings: afterScopeAndPick,
          selectedMedia: a,
          media: [a],
        }),
      ),
    ).toBeNull();

    const afterScaleChange = { ...afterScopeAndPick, output_scale: 2 };
    expect(
      validateStartIntent(
        captured,
        captureStartIntent({
          batch: false,
          targetIds: ['a'],
          sharedSettings: afterScaleChange,
          selectedMedia: a,
          media: [a],
        }),
      ),
    ).toBe('settings');
  });

  it('detects Edit prompt and model changes', () => {
    const snap = demoSnapshot();
    snap.settings.task = 'edit';
    const a = makeMedia('a', true);
    const baseEdit = {
      modelId: 'qwen_edit_2511_q3_k_s',
      prompt: 'Make the sky warm',
      maxDimension: 512,
      speed: 'full' as const,
      steps: 40,
      seed: 42,
      thenUpscale: false,
      thenScale: null,
      referenceIds: [],
      textEncoder: 'auto' as const,
      vae: 'auto' as const,
      vramLimitMb: 0,
      allowAnySize: false,
      allowOverMinimum: false,
    };

    const captured = captureStartIntent({
      batch: false,
      targetIds: ['a'],
      sharedSettings: snap.settings,
      selectedMedia: a,
      media: [a],
      edit: baseEdit,
    });
    const changedPrompt = captureStartIntent({
      batch: false,
      targetIds: ['a'],
      sharedSettings: snap.settings,
      selectedMedia: a,
      media: [a],
      edit: { ...baseEdit, prompt: 'Make the sky stormy' },
    });
    expect(validateStartIntent(captured, changedPrompt)).toBe('settings');
  });
});

describe('startAttempt cancellation lifecycle', () => {
  it('blocks submission when cancelled before IPC starts', () => {
    const attempt = createStartAttempt(1, null);
    expect(cancelStartAttempt(attempt)).toBe(false);
    expect(beginAttemptSubmission(attempt)).toBe(false);
    expect(claimAttemptCancelForward(attempt)).toBe(false);
    expect(isAttemptSettling(attempt)).toBe(false);
  });

  it('forwards host cancellation exactly once when cancelled during in-flight IPC', () => {
    const attempt = createStartAttempt(1, null);
    expect(beginAttemptSubmission(attempt)).toBe(true);
    expect(isAttemptSettling(attempt)).toBe(true);

    // Cancel arrives while IPC is still in flight: wait for IPC resolution.
    expect(cancelStartAttempt(attempt)).toBe(false);
    expect(isAttemptSettling(attempt)).toBe(true);

    // IPC succeeds: request forwarding exactly once.
    expect(completeAttemptSubmission(attempt)).toBe(true);
    expect(isAttemptSettling(attempt)).toBe(true);
    expect(claimAttemptCancelForward(attempt)).toBe(true);
    expect(claimAttemptCancelForward(attempt)).toBe(false);
    expect(isAttemptSettling(attempt)).toBe(false);
  });

  it('does not forward host cancellation if in-flight IPC rejects', () => {
    const attempt = createStartAttempt(1, null);
    expect(beginAttemptSubmission(attempt)).toBe(true);
    expect(cancelStartAttempt(attempt)).toBe(false);
    failAttemptSubmission(attempt);
    expect(claimAttemptCancelForward(attempt)).toBe(false);
    expect(isAttemptSettling(attempt)).toBe(false);
  });

  it('forwards cancellation immediately when cancelled after IPC resolved, unless already handled', () => {
    const a1 = createStartAttempt(1, null);
    beginAttemptSubmission(a1);
    expect(completeAttemptSubmission(a1)).toBe(false);
    expect(cancelStartAttempt(a1)).toBe(true);
    expect(claimAttemptCancelForward(a1)).toBe(true);
    expect(claimAttemptCancelForward(a1)).toBe(false);

    const a2 = createStartAttempt(1, null);
    beginAttemptSubmission(a2);
    markAttemptCancelHandled(a2);
    expect(cancelStartAttempt(a2)).toBe(false);
    expect(completeAttemptSubmission(a2)).toBe(false);
    expect(claimAttemptCancelForward(a2)).toBe(false);
  });
});
