// @vitest-environment jsdom
import { fireEvent, render, screen } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { claimHoldMHint, resetHoldMHint, resetPatchKeysHint } from './lib/holdMHint';
import { setLocalePreference, translate } from './lib/i18n';
import PreviewPatch from './PreviewPatch.svelte';
import type { PatchState } from './lib/types';

const REGION = { x: 256, y: 256, width: 256, height: 256 };
const PLAN = [
  { key: 'upscale', name: 'Upscale 4×', kind: 'upscale', modelId: 'localsr_quick_x4_v1' },
];

function donePatch(): PatchState {
  return {
    media_id: 'm1',
    state: 'ready',
    region: REGION,
    estimate_seconds: 0,
    error: '',
    steps: [
      {
        kind: 'upscale',
        fix: '',
        model_id: 'localsr_quick_x4_v1',
        state: 'done',
        url: 'data:image/png;base64,AAAA',
        width: 1024,
        height: 1024,
        seconds: 0.4,
        note: '',
      },
    ],
  };
}

function runningPatch(): PatchState {
  return {
    media_id: 'm1',
    state: 'running',
    region: REGION,
    estimate_seconds: 0,
    error: '',
    steps: [
      {
        kind: 'upscale',
        fix: '',
        model_id: 'localsr_quick_x4_v1',
        state: 'running',
        url: '',
        width: 0,
        height: 0,
        seconds: 0,
        note: '',
      },
    ],
  };
}

function renderPatch(overrides: Record<string, unknown> = {}) {
  const onMove = vi.fn();
  const onUpdate = vi.fn();
  const onClose = vi.fn();
  const res = render(PreviewPatch, {
    media: { id: 'm1', width: 1024, height: 1024 },
    stageStyle: 'width:512px;height:512px;left:50%;top:50%;transform:translate(-50%,-50%) scale(1)',
    zoom: 1,
    canvas: { width: 800, height: 600 },
    stage: { width: 512, height: 512 },
    pan: { x: 0, y: 0 },
    region: REGION,
    showFrame: true,
    loadingPhoto: false,
    patch: donePatch(),
    plan: PLAN,
    onMove,
    onUpdate,
    onClose,
    ...overrides,
  });
  return { ...res, onMove, onUpdate, onClose };
}

describe('PreviewPatch', () => {
  beforeEach(() => {
    resetHoldMHint();
    resetPatchKeysHint();
  });

  it('hides the top PatchBar in normal preview and renders the compact Move handle instead', () => {
    const { container } = renderPatch();
    expect(container.querySelector('.patch-bar')).toBeNull();
    expect(screen.getByRole('button', { name: 'Drag handle to move preview square' })).toBeTruthy();
  });

  it('does not flip when clicking or pressing Enter on the square; Original | Result is the control', async () => {
    const { onMove } = renderPatch();
    const frame = screen.getByTestId('patch-frame');
    const originalBtn = screen.getByRole('radio', { name: 'Original' });
    const resultBtn = screen.getByRole('radio', { name: 'Result' });
    expect(frame.getAttribute('aria-label')).toBe('Preview square');
    expect(frame.getAttribute('role')).toBe('group');
    expect(frame.getAttribute('aria-pressed')).toBeNull();
    expect(frame.getAttribute('title')).toBeNull();
    expect(frame.querySelector('img')).toBeTruthy();
    expect(resultBtn.getAttribute('aria-checked')).toBe('true');
    expect(originalBtn.getAttribute('aria-checked')).toBe('false');
    expect(originalBtn.getAttribute('title')).toBe('Show the original · Space, or hold M to peek');
    expect(resultBtn.getAttribute('title')).toBe('Show the result · Space, or hold M to peek');

    await fireEvent.pointerDown(frame, { button: 0, pointerId: 1, clientX: 300, clientY: 300 });
    await fireEvent.pointerUp(frame, { button: 0, pointerId: 1, clientX: 301, clientY: 300 });
    await fireEvent.keyDown(frame, { key: 'Enter' });

    expect(frame.querySelector('img')).toBeTruthy();
    expect(resultBtn.getAttribute('aria-checked')).toBe('true');
    expect(onMove).not.toHaveBeenCalled();

    await fireEvent.click(originalBtn);
    expect(originalBtn.getAttribute('aria-checked')).toBe('true');
    expect(resultBtn.getAttribute('aria-checked')).toBe('false');
    expect(frame.querySelector('img')).toBeNull();
  });

  it('switches between Original and Result from the floating pill without recomputing', async () => {
    const { onMove, onUpdate } = renderPatch();
    const frame = screen.getByTestId('patch-frame');
    const originalBtn = screen.getByRole('radio', { name: 'Original' });
    const resultBtn = screen.getByRole('radio', { name: 'Result' });
    expect(resultBtn.getAttribute('aria-checked')).toBe('true');
    expect(frame.querySelector('img')).toBeTruthy();

    await fireEvent.click(originalBtn);
    expect(originalBtn.getAttribute('aria-checked')).toBe('true');
    expect(resultBtn.getAttribute('aria-checked')).toBe('false');
    expect(frame.querySelector('img')).toBeNull();
    expect(onMove).not.toHaveBeenCalled();
    expect(onUpdate).not.toHaveBeenCalled();

    await fireEvent.click(resultBtn);
    expect(resultBtn.getAttribute('aria-checked')).toBe('true');
    expect(originalBtn.getAttribute('aria-checked')).toBe('false');
    expect(frame.querySelector('img')).toBeTruthy();
    expect(onMove).not.toHaveBeenCalled();
    expect(onUpdate).not.toHaveBeenCalled();
  });

  it('ignores accidental small bumps on the Move handle and only moves past 10 px drag', async () => {
    const { onMove } = renderPatch();
    const handle = screen.getByRole('button', { name: 'Drag handle to move preview square' });

    // Small 4 px accidental nudge does nothing.
    await fireEvent.pointerDown(handle, { button: 0, pointerId: 1, clientX: 300, clientY: 200 });
    await fireEvent.pointerMove(handle, { button: 0, pointerId: 1, clientX: 304, clientY: 200 });
    await fireEvent.pointerUp(handle, { button: 0, pointerId: 1, clientX: 304, clientY: 200 });
    expect(onMove).not.toHaveBeenCalled();

    // Deliberate 60 px drag moves and emits onMove on drop.
    await fireEvent.pointerDown(handle, { button: 0, pointerId: 2, clientX: 300, clientY: 200 });
    await fireEvent.pointerMove(handle, { button: 0, pointerId: 2, clientX: 360, clientY: 240 });
    await fireEvent.pointerUp(handle, { button: 0, pointerId: 2, clientX: 360, clientY: 240 });
    expect(onMove).toHaveBeenCalledTimes(1);
    expect(onMove.mock.calls[0][0].x).toBeGreaterThan(REGION.x);
  });

  it('shows only a progress bar while computing and removes it immediately when ready', async () => {
    const { container, rerender } = renderPatch({ patch: runningPatch() });
    const frame = screen.getByTestId('patch-frame');
    expect(frame.querySelector('img')).toBeNull();
    const loadingPill = screen.getByRole('status', { name: 'Previewing' });
    expect(loadingPill.textContent?.trim()).toBe('');
    const progress = container.querySelector('[role="progressbar"].patch-progress');
    expect(progress).toBeTruthy();
    expect(progress?.hasAttribute('aria-valuenow')).toBe(false);

    // When ready, the progress bar disappears immediately and the final result image shows.
    await rerender({ patch: donePatch() });
    expect(screen.queryByRole('status', { name: 'Previewing' })).toBeNull();
    expect(container.querySelector('[role="progressbar"].patch-progress')).toBeNull();
    expect(frame.querySelector('img')?.getAttribute('src')).toBe('data:image/png;base64,AAAA');
  });

  it('does not display intermediate steps during multi-step runs and only reveals the final step', async () => {
    const multiPlan = [
      { key: 'blur', name: 'Blur', modelId: 'nafnet_reds_deblur' },
      { key: 'jpeg', name: 'JPEG', modelId: 'fbcnn_color' },
      { key: 'upscale', name: '2×', modelId: 'localsr_quick_x4_v1' },
    ];
    const inBetween: PatchState = {
      media_id: 'm1',
      state: 'running',
      region: REGION,
      estimate_seconds: 0,
      error: '',
      steps: [
        {
          kind: 'fix',
          fix: 'blur',
          model_id: 'nafnet_reds_deblur',
          state: 'done',
          url: 'data:image/png;base64,STEP0',
          width: 256,
          height: 256,
          seconds: 1.5,
          note: '',
        },
        {
          kind: 'fix',
          fix: 'jpeg',
          model_id: 'fbcnn_color',
          state: 'running',
          url: '',
          width: 0,
          height: 0,
          seconds: 0,
          note: '',
          done: 2,
          total: 4,
        },
        {
          kind: 'upscale',
          fix: '',
          model_id: 'localsr_quick_x4_v1',
          state: 'waiting',
          url: '',
          width: 0,
          height: 0,
          seconds: 0,
          note: '',
        },
      ],
    };
    const { container, rerender } = renderPatch({ plan: multiPlan, patch: inBetween });
    const frame = screen.getByTestId('patch-frame');
    // Intermediate step 0 is done, but the square must stay on the original until the final step finishes.
    expect(frame.querySelector('img')).toBeNull();
    const progress = container.querySelector('[role="progressbar"].patch-progress');
    // 1.5 of 3 steps.
    expect(progress?.getAttribute('aria-valuenow')).toBe('50');
    expect(progress?.querySelector('i')?.getAttribute('style')).toContain('scaleX(0.5)');

    // If a later step is missing a model, intermediate steps still do not show.
    const stoppedOnMissing: PatchState = {
      ...inBetween,
      state: 'ready',
      steps: [
        inBetween.steps[0],
        { ...inBetween.steps[1], state: 'done', url: 'data:image/png;base64,STEP1' },
        { ...inBetween.steps[2], state: 'missing' },
      ],
    };
    await rerender({ plan: multiPlan, patch: stoppedOnMissing });
    expect(frame.querySelector('img')).toBeNull();
    expect(screen.getByRole('button', { name: 'Download' })).toBeTruthy();
    expect(screen.getByRole('status').textContent).toContain('2×');

    // Once all steps complete, the progress bar is gone and only the final step image is shown.
    const finished: PatchState = {
      ...inBetween,
      state: 'ready',
      steps: [
        inBetween.steps[0],
        { ...inBetween.steps[1], state: 'done', url: 'data:image/png;base64,STEP1' },
        {
          ...inBetween.steps[2],
          state: 'done',
          url: 'data:image/png;base64,FINAL',
          width: 512,
          height: 512,
          seconds: 0.3,
        },
      ],
    };
    await rerender({ plan: multiPlan, patch: finished });
    expect(container.querySelector('[role="progressbar"].patch-progress')).toBeNull();
    expect(frame.querySelector('img')?.getAttribute('src')).toBe('data:image/png;base64,FINAL');
  });

  it('shows granular progress when a step reports done/total (e.g. Kandinsky tiles or Video AI)', () => {
    const granular = runningPatch();
    granular.steps[0].done = 2;
    granular.steps[0].total = 4;
    const { container } = renderPatch({ patch: granular });
    const progress = container.querySelector('[role="progressbar"].patch-progress');
    // 2 of 4 tiles.
    expect(progress?.getAttribute('aria-valuenow')).toBe('50');
  });

  it('shows approximate %, elapsed timer and steady countdown ETA on runs expected to take 8s+', async () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(new Date('2026-12-05T12:00:00Z'));
      const multiPlan = [
        { key: 'blur', name: 'Blur', modelId: 'nafnet_reds_deblur' },
        { key: 'jpeg', name: 'JPEG', modelId: 'fbcnn_color' },
        { key: 'upscale', name: '4×', modelId: 'localsr_quick_x4_v1' },
      ];
      const patch: PatchState = {
        media_id: 'm1',
        state: 'running',
        region: REGION,
        estimate_seconds: 0,
        run_estimate_seconds: 15,
        error: '',
        steps: [
          {
            kind: 'fix',
            fix: 'blur',
            model_id: 'nafnet_reds_deblur',
            state: 'done',
            url: 'data:image/png;base64,STEP0',
            width: 256,
            height: 256,
            seconds: 4,
            note: '',
          },
          {
            kind: 'fix',
            fix: 'jpeg',
            model_id: 'fbcnn_color',
            state: 'running',
            url: '',
            width: 0,
            height: 0,
            seconds: 0,
            note: '',
          },
          {
            kind: 'upscale',
            fix: '',
            model_id: 'localsr_quick_x4_v1',
            state: 'waiting',
            url: '',
            width: 0,
            height: 0,
            seconds: 0,
            note: '',
          },
        ],
      };
      renderPatch({ plan: multiPlan, patch });
      const loadingPill = screen.getByRole('status', { name: 'Previewing' });
      expect(loadingPill.textContent).toContain('~33%');
      expect(loadingPill.textContent).toContain('0:00');
      expect(loadingPill.textContent).toContain('ETA ~0:15');

      // Advancing time while step 2 is still running must count ETA strictly DOWN, never up.
      await vi.advanceTimersByTimeAsync(4000);
      expect(loadingPill.textContent).toContain('0:04');
      expect(loadingPill.textContent).toContain('ETA ~0:11');
      expect(loadingPill.textContent).toContain('Step 2/3');
    } finally {
      vi.useRealTimers();
    }
  });

  it('does not flip to Original when clicked before the preview result is ready', async () => {
    const { rerender } = renderPatch({ patch: runningPatch() });
    const frame = screen.getByTestId('patch-frame');
    const originalBtn = screen.getByRole('radio', { name: 'Original' }) as HTMLButtonElement;
    const resultBtn = screen.getByRole('radio', { name: 'Result' }) as HTMLButtonElement;
    expect(originalBtn.disabled).toBe(true);
    expect(resultBtn.disabled).toBe(true);

    await fireEvent.pointerDown(frame, { button: 0, pointerId: 1, clientX: 300, clientY: 300 });
    await fireEvent.pointerUp(frame, { button: 0, pointerId: 1, clientX: 300, clientY: 300 });

    await rerender({ patch: donePatch() });
    expect(originalBtn.disabled).toBe(false);
    expect(resultBtn.disabled).toBe(false);
    expect(resultBtn.getAttribute('aria-checked')).toBe('true');
    expect(frame.querySelector('img')?.getAttribute('src')).toBe('data:image/png;base64,AAAA');
  });

  it('shows the hold-M pill when ready, dismisses on M or 4s, and holds M to flip from On or Off', async () => {
    vi.useFakeTimers();
    try {
      const { container, rerender } = renderPatch({ patch: runningPatch() });
      const originalBtn = screen.getByRole('radio', { name: 'Original' });
      const resultBtn = screen.getByRole('radio', { name: 'Result' });
      const handle = screen.getByRole('button', { name: 'Drag handle to move preview square' });
      const frame = screen.getByTestId('patch-frame');
      handle.focus();

      // Hint stays hidden while running.
      expect(container.querySelector('.hold-m-hint')).toBeNull();

      // Finishing keeps hint hidden until pointer-over; then reveals once.
      await rerender({ patch: donePatch() });
      expect(container.querySelector('.hold-m-hint')).toBeNull();
      await fireEvent.pointerEnter(frame);
      const hint = container.querySelector('.hold-m-hint');
      expect(hint?.textContent?.replace(/\s+/g, ' ').trim()).toBe(
        'Space shows the original · hold M to peek',
      );
      expect(Array.from(hint?.querySelectorAll('kbd') ?? []).map((el) => el.textContent)).toEqual([
        'Space',
        'M',
      ]);
      expect(resultBtn.getAttribute('aria-checked')).toBe('true');

      // keydown M dismisses the pill at once.
      await fireEvent.keyDown(window, { key: 'm' });
      expect(container.querySelector('.hold-m-hint')).toBeNull();

      // Holding M peeks at the original when Result is selected, and peeks at the result when Original is selected.
      await rerender({ holdingOriginal: true });
      expect(frame.querySelector('img')).toBeNull();
      expect(frame.classList.contains('dashed')).toBe(true);
      await rerender({ holdingOriginal: false });
      expect(frame.querySelector('img')).toBeTruthy();

      await fireEvent.click(originalBtn);
      expect(originalBtn.getAttribute('aria-checked')).toBe('true');
      expect(frame.querySelector('img')).toBeNull();
      await rerender({ holdingOriginal: true });
      expect(frame.querySelector('img')?.getAttribute('src')).toBe('data:image/png;base64,AAAA');
      expect(frame.classList.contains('dashed')).toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });

  it('auto-hides the hold-M pill after 4 s', async () => {
    vi.useFakeTimers();
    try {
      const { container, rerender } = renderPatch({ patch: runningPatch() });
      await rerender({ patch: donePatch() });
      await fireEvent.pointerEnter(screen.getByTestId('patch-frame'));
      expect(container.querySelector('.hold-m-hint')).toBeTruthy();
      await vi.advanceTimersByTimeAsync(3900);
      expect(container.querySelector('.hold-m-hint')).toBeTruthy();
      await vi.advanceTimersByTimeAsync(200);
      expect(container.querySelector('.hold-m-hint')).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('switches an overrun step like Text to Finishing… instead of sticking at ETA ~0:01', async () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(new Date('2026-12-05T12:00:00Z'));
      const textPlan = [
        { key: 'upscale', name: '4×', kind: 'upscale', modelId: 'localsr_quick_x4_v1' },
        { key: 'text', name: 'Text', kind: 'text', modelId: 'flux2_klein_4b_q4_0' },
      ];
      const runningTextStep: PatchState = {
        media_id: 'm1',
        state: 'running',
        region: REGION,
        estimate_seconds: 0,
        run_estimate_seconds: 2,
        error: '',
        steps: [
          {
            kind: 'upscale',
            fix: '',
            model_id: 'localsr_quick_x4_v1',
            state: 'done',
            url: 'data:image/png;base64,UP',
            width: 1024,
            height: 1024,
            seconds: 1.2,
            note: '',
          },
          {
            kind: 'text',
            fix: 'text',
            model_id: 'flux2_klein_4b_q4_0',
            state: 'running',
            url: '',
            width: 0,
            height: 0,
            seconds: 0,
            note: '',
          },
        ],
      };
      renderPatch({ plan: textPlan, patch: runningTextStep });
      await vi.advanceTimersByTimeAsync(15_000);
      const loadingPill = screen.getByRole('status', { name: 'Previewing' });
      expect(loadingPill.textContent).toContain('0:15');
      expect(loadingPill.textContent).toContain('Finishing…');
      expect(loadingPill.textContent).not.toContain('ETA ~0:01');
      expect(loadingPill.textContent).not.toContain('~98%');
    } finally {
      vi.useRealTimers();
    }
  });

  it('does not say Finishing… while an earlier step of the plan is still running', async () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(new Date('2026-12-05T12:00:00Z'));
      const twoSteps = [
        { key: 'upscale', name: '4×', kind: 'upscale', modelId: 'localsr_quick_x4_v1' },
        { key: 'text', name: 'Text', kind: 'text', modelId: 'flux2_klein_4b_q4_0' },
      ];
      const firstStepRunning: PatchState = {
        media_id: 'm1',
        state: 'running',
        region: REGION,
        estimate_seconds: 0,
        run_estimate_seconds: 2,
        error: '',
        steps: [
          {
            kind: 'upscale',
            fix: '',
            model_id: 'localsr_quick_x4_v1',
            state: 'running',
            url: '',
            width: 0,
            height: 0,
            seconds: 0,
            note: '',
          },
          {
            kind: 'text',
            fix: 'text',
            model_id: 'flux2_klein_4b_q4_0',
            state: 'waiting',
            url: '',
            width: 0,
            height: 0,
            seconds: 0,
            note: '',
          },
        ],
      };
      renderPatch({ plan: twoSteps, patch: firstStepRunning });
      await vi.advanceTimersByTimeAsync(15_000);
      const loadingPill = screen.getByRole('status', { name: 'Previewing' });
      expect(loadingPill.textContent).toContain('Step 1/2');
      expect(loadingPill.textContent).not.toContain('Finishing…');
      expect(loadingPill.textContent).toContain('Still working…');
    } finally {
      vi.useRealTimers();
    }
  });

  it('caps non-granular multi-step progress inside the active step instead of sticking at ~98%', async () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(new Date('2026-12-05T12:00:00Z'));
      const fivePlan = [
        { key: 'upscale', name: '4×', modelId: 'localsr_photo_m_x4_v1' },
        { key: 'faces', name: 'Faces', modelId: 'localsr_faces_x1' },
        { key: 'dehalo', name: 'Dehalo' },
        { key: 'sharpen', name: 'Natural sharpen' },
        { key: 'grain', name: 'Film grain' },
      ];
      const patch: PatchState = {
        media_id: 'm1',
        state: 'running',
        region: REGION,
        estimate_seconds: 0,
        run_estimate_seconds: 2,
        error: '',
        steps: [
          {
            kind: 'upscale',
            fix: '',
            model_id: 'localsr_photo_m_x4_v1',
            state: 'done',
            url: 'data:image/png;base64,S0',
            width: 1024,
            height: 1024,
            seconds: 1.0,
            note: '',
          },
          {
            kind: 'faces',
            fix: 'faces',
            model_id: 'localsr_faces_x1',
            state: 'done',
            url: 'data:image/png;base64,S1',
            width: 1024,
            height: 1024,
            seconds: 1.5,
            note: '',
          },
          {
            kind: 'dehalo',
            fix: 'dehalo',
            model_id: '',
            state: 'done',
            url: 'data:image/png;base64,S2',
            width: 1024,
            height: 1024,
            seconds: 0.2,
            note: '',
          },
          {
            kind: 'sharpen',
            fix: 'sharpen',
            model_id: '',
            state: 'running',
            url: '',
            width: 0,
            height: 0,
            seconds: 0,
            note: '',
          },
          {
            kind: 'grain',
            fix: 'grain',
            model_id: '',
            state: 'waiting',
            url: '',
            width: 0,
            height: 0,
            seconds: 0,
            note: '',
          },
        ],
      };
      renderPatch({ plan: fivePlan, patch });
      await vi.advanceTimersByTimeAsync(65_000);
      const loadingPill = screen.getByRole('status', { name: 'Previewing' });
      expect(loadingPill.textContent).toContain('Step 4/5');
      expect(loadingPill.textContent).not.toContain('~98%');
      expect(loadingPill.textContent).not.toContain('~92%');
      const pctMatch = /~(\d+)%/.exec(loadingPill.textContent ?? '');
      expect(pctMatch).not.toBeNull();
      expect(Number(pctMatch![1])).toBeLessThanOrEqual(70);
    } finally {
      vi.useRealTimers();
    }
  });

  it('flips Original | Result checked state while M is held and restores on release', async () => {
    const { rerender } = renderPatch();
    const originalBtn = screen.getByRole('radio', { name: 'Original' });
    const resultBtn = screen.getByRole('radio', { name: 'Result' });
    const frame = screen.getByTestId('patch-frame');

    // Starting on Result: holding M flips to Original, releasing restores Result.
    expect(resultBtn.getAttribute('aria-checked')).toBe('true');
    expect(originalBtn.getAttribute('aria-checked')).toBe('false');
    expect(frame.querySelector('img')).toBeTruthy();

    await rerender({ holdingOriginal: true });
    expect(originalBtn.getAttribute('aria-checked')).toBe('true');
    expect(resultBtn.getAttribute('aria-checked')).toBe('false');
    expect(frame.querySelector('img')).toBeNull();

    await rerender({ holdingOriginal: false });
    expect(resultBtn.getAttribute('aria-checked')).toBe('true');
    expect(originalBtn.getAttribute('aria-checked')).toBe('false');
    expect(frame.querySelector('img')).toBeTruthy();

    // Starting on Original: holding M flips to Result, releasing restores Original.
    await fireEvent.click(originalBtn);
    expect(originalBtn.getAttribute('aria-checked')).toBe('true');
    expect(resultBtn.getAttribute('aria-checked')).toBe('false');

    await rerender({ holdingOriginal: true });
    expect(resultBtn.getAttribute('aria-checked')).toBe('true');
    expect(originalBtn.getAttribute('aria-checked')).toBe('false');
    expect(frame.querySelector('img')).toBeTruthy();

    await rerender({ holdingOriginal: false });
    expect(originalBtn.getAttribute('aria-checked')).toBe('true');
    expect(resultBtn.getAttribute('aria-checked')).toBe('false');
    expect(frame.querySelector('img')).toBeNull();
  });

  it('uses the same pill in model and plan comparisons and shows the status pill under the square', async () => {
    const onUseB = vi.fn();
    const { container, rerender } = renderPatch({
      patch: donePatch(),
      patchB: runningPatch(),
      compare: {
        kind: 'model',
        aName: 'Quick ×4',
        bName: 'HAT-S ×4',
        fix: 'upscale',
        modelId: 'hat_s_x4',
      },
      side: 'b',
      onUseB,
    });

    expect(container.querySelector('.patch-bar')).toBeNull();
    const controls = screen.getByRole('group', { name: 'Preview square controls' });
    expect(controls).toBeTruthy();
    const compareGroup = screen.getByRole('radiogroup', { name: 'Compare models' });
    const [origBtn, aBtn, bBtn] = [...compareGroup.querySelectorAll('[role="radio"]')];
    expect(origBtn.textContent?.trim()).toBe('Original');
    expect(aBtn.textContent?.replace(/\s+/g, ' ').trim()).toBe('A Quick ×4');
    expect(bBtn.textContent?.replace(/\s+/g, ' ').trim()).toBe('B HAT-S ×4');
    expect(origBtn.getAttribute('aria-checked')).toBe('false');
    expect(aBtn.getAttribute('aria-checked')).toBe('false');
    expect(bBtn.getAttribute('aria-checked')).toBe('true');
    expect(screen.queryByRole('radio', { name: 'Result' })).toBeNull();

    // Status pill shows under the square while B is computing, and Use B is disabled.
    expect(screen.getByRole('status', { name: 'Previewing' })).toBeTruthy();
    const useB = screen.getByRole('button', { name: 'Use B' }) as HTMLButtonElement;
    expect(useB.disabled).toBe(true);
    expect(screen.queryByRole('button', { name: 'Keep A' })).toBeNull();

    // Once B completes, status pill clears and Use B is enabled.
    const doneB = donePatch();
    doneB.steps[0].model_id = 'hat_s_x4';
    doneB.steps[0].url = 'data:image/png;base64,BBBB';
    await rerender({ patchB: doneB });
    expect(screen.queryByRole('status', { name: 'Previewing' })).toBeNull();
    expect(useB.disabled).toBe(false);
    await fireEvent.click(useB);
    expect(onUseB).toHaveBeenCalledTimes(1);

    // A suggestion's Preview (plan comparison) draws no A/B radios and no Use B: just Original | Result.
    await rerender({
      compare: {
        kind: 'plan',
        groupLabel: 'Compare plans',
        aName: 'As set',
        bName: 'Suggested',
        bEntries: PLAN,
      },
      patchB: donePatch(),
    });
    expect(screen.queryByRole('radiogroup', { name: 'Compare plans' })).toBeNull();
    expect(screen.queryByRole('radio', { name: /^[AB] / })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Use B' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Keep A' })).toBeNull();
    expect(screen.getByRole('radiogroup', { name: 'Toggle enhanced preview' })).toBeTruthy();
  });

  it('a comparison that ends on a settings change says so', async () => {
    vi.useFakeTimers();
    try {
      const { rerender } = renderPatch({
        patch: donePatch(),
        patchB: donePatch(),
        compare: {
          kind: 'plan',
          groupLabel: 'Compare plans',
          aName: 'As set',
          bName: 'Suggested',
          bEntries: PLAN,
        },
        side: 'b',
      });
      await rerender({
        compare: null,
        compareEnded: 'Comparison ended: the settings changed.',
      });
      const status = screen.getByRole('status');
      expect(status.textContent?.trim()).toBe('Comparison ended: the settings changed.');
      await vi.advanceTimersByTimeAsync(3900);
      expect(screen.getByRole('status').textContent?.trim()).toBe(
        'Comparison ended: the settings changed.',
      );
      await vi.advanceTimersByTimeAsync(200);
      expect(screen.queryByText('Comparison ended: the settings changed.')).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('X moves focus with the checked side inside the unified Original | A | B radiogroup', async () => {
    renderPatch({
      patch: donePatch(),
      patchB: donePatch(),
      compare: {
        kind: 'model',
        aName: 'Quick ×4',
        bName: 'HAT-S ×4',
        fix: 'upscale',
        modelId: 'hat_s_x4',
      },
      side: 'a',
    });
    const compareGroup = screen.getByRole('radiogroup', { name: 'Compare models' });
    const [origBtn, aBtn, bBtn] = [
      ...compareGroup.querySelectorAll<HTMLButtonElement>('[role="radio"]'),
    ];
    aBtn.focus();
    expect(document.activeElement).toBe(aBtn);

    await fireEvent.keyDown(window, { key: 'x' });
    expect(bBtn.getAttribute('aria-checked')).toBe('true');
    expect(document.activeElement).toBe(bBtn);

    await fireEvent.keyDown(window, { key: 'x' });
    expect(aBtn.getAttribute('aria-checked')).toBe('true');
    expect(document.activeElement).toBe(aBtn);

    // From Original (remembering A), X flips to B and activates it.
    await fireEvent.click(origBtn);
    origBtn.focus();
    expect(origBtn.getAttribute('aria-checked')).toBe('true');
    await fireEvent.keyDown(window, { key: 'x' });
    expect(bBtn.getAttribute('aria-checked')).toBe('true');
    expect(document.activeElement).toBe(bBtn);

    // Focus outside the Compare models radiogroup is left untouched when pressing X.
    const handle = screen.getByRole('button', { name: 'Drag handle to move preview square' });
    handle.focus();
    await fireEvent.keyDown(window, { key: 'x' });
    expect(aBtn.getAttribute('aria-checked')).toBe('true');
    expect(document.activeElement).toBe(handle);
  });

  it('does not show a stalling synthetic percentage on a single-step run without granular progress', async () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(new Date('2026-12-05T12:00:00Z'));
      const slowSingle = runningPatch();
      slowSingle.run_estimate_seconds = 12;
      const { container } = renderPatch({ patch: slowSingle });
      await vi.advanceTimersByTimeAsync(10_000);
      const loadingPill = screen.getByRole('status', { name: 'Previewing' });
      expect(loadingPill.textContent).not.toMatch(/%/);
      const progress = container.querySelector('[role="progressbar"].patch-progress');
      expect(progress?.hasAttribute('aria-valuenow')).toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('Patch pill: Move, On/Off and Space (GUI check 18 Dec, item 5)', () => {
  const wide = (width: number) =>
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: width });
  beforeEach(() => {
    resetHoldMHint();
    resetPatchKeysHint();
  });
  afterEach(() => wide(1024));
  const originalRadio = () => screen.getByRole('radio', { name: 'Original' }) as HTMLButtonElement;
  const resultRadio = () => screen.getByRole('radio', { name: 'Result' }) as HTMLButtonElement;
  const label = () =>
    resultRadio().getAttribute('aria-checked') === 'true' ? 'Result' : 'Original';

  it('the segmented control omits permanent keycaps and Space toggles the square once per press', async () => {
    wide(1440);
    renderPatch();
    const group = screen.getByRole('radiogroup', { name: 'Toggle enhanced preview' });
    expect(group.querySelector('kbd')).toBeNull();
    expect(resultRadio().getAttribute('aria-keyshortcuts')).toBe('Space');
    expect(label()).toBe('Result');
    await fireEvent.keyDown(window, { key: ' ' });
    expect(label()).toBe('Original');
    // A held key repeats: no second toggle.
    await fireEvent.keyDown(window, { key: ' ', repeat: true });
    expect(label()).toBe('Original');
    await fireEvent.keyDown(window, { key: ' ' });
    expect(label()).toBe('Result');
    // From the Move handle too, which has no Space action of its own.
    const handle = screen.getByRole('button', { name: 'Drag handle to move preview square' });
    await fireEvent.keyDown(handle, { key: ' ' });
    expect(label()).toBe('Original');
    // Enter does nothing; neither does Space with a modifier.
    await fireEvent.keyDown(window, { key: 'Enter' });
    await fireEvent.keyDown(window, { key: ' ', metaKey: true });
    expect(label()).toBe('Original');
  });

  it('under 1100 px no key cap is shown and Space still toggles', async () => {
    wide(1024);
    renderPatch();
    expect(
      screen.getByRole('radiogroup', { name: 'Toggle enhanced preview' }).querySelector('kbd'),
    ).toBeNull();
    await fireEvent.keyDown(window, { key: ' ' });
    expect(label()).toBe('Original');
  });

  it('Space does not toggle while painting, in a text field, outside the viewer or on Close', async () => {
    wide(1440);
    const { rerender } = renderPatch({ painting: true });
    expect(resultRadio().getAttribute('aria-keyshortcuts')).toBeNull();
    await fireEvent.keyDown(window, { key: ' ' });
    expect(label()).toBe('Result');
    await rerender({ painting: false });
    const field = document.createElement('input');
    document.body.append(field);
    try {
      await fireEvent.keyDown(field, { key: ' ' });
      expect(label()).toBe('Result');
    } finally {
      field.remove();
    }
    // Other buttons (such as Close) answer Space themselves: no toggle from the window.
    await fireEvent.keyDown(screen.getByRole('button', { name: 'Close preview' }), { key: ' ' });
    expect(label()).toBe('Result');
    // Focus outside the viewer (the viewer's own rule says no).
    await rerender({ keyInViewer: () => false });
    await fireEvent.keyDown(window, { key: ' ' });
    expect(label()).toBe('Result');
  });

  it('Space does nothing until the result is ready, and Original stays checked', async () => {
    wide(1440);
    renderPatch({ patch: runningPatch() });
    expect(originalRadio().disabled).toBe(true);
    expect(resultRadio().disabled).toBe(true);
    expect(label()).toBe('Original');
    await fireEvent.keyDown(window, { key: ' ' });
    expect(label()).toBe('Original');
  });

  it('a plan comparison shows no A/B group, starts on the suggestion, and X does nothing', async () => {
    renderPatch({
      patch: donePatch(),
      patchB: donePatch(),
      compare: {
        kind: 'plan',
        groupLabel: 'Compare plans',
        aName: 'As set',
        bName: 'Suggested',
        bEntries: PLAN,
      },
      side: 'b',
    });
    expect(screen.queryByRole('group', { name: 'Compare plans' })).toBeNull();
    const controls = screen.getByRole('group', { name: 'Preview square controls' });
    const names = Array.from(controls.querySelectorAll('button')).map(
      (button) => button.getAttribute('aria-label') ?? button.textContent?.trim(),
    );
    expect(names).toEqual([
      'Drag handle to move preview square',
      'Original',
      'Result',
      'Preview size, 256 pixels',
      'Close preview',
    ]);
    await fireEvent.keyDown(window, { key: 'x' });
    expect(screen.queryByRole('group', { name: 'Compare plans' })).toBeNull();
  });

  it('a model comparison unifies Original | A | B into one radiogroup and keeps Use B', () => {
    renderPatch({
      patch: donePatch(),
      patchB: donePatch(),
      compare: {
        kind: 'model',
        aName: 'Quick ×4',
        bName: 'HAT-S ×4',
        fix: 'upscale',
        modelId: 'hat_s_x4',
      },
      side: 'b',
    });
    const group = screen.getByRole('radiogroup', { name: 'Compare models' });
    expect(group.querySelectorAll('[role="radio"]')).toHaveLength(3);
    expect(screen.queryByRole('radiogroup', { name: 'Toggle enhanced preview' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Use B' })).toBeTruthy();
  });

  it('shows the two-key Space and M hint when ready, uses M-only while painting, and switches wording for original', async () => {
    const { container, rerender } = renderPatch();
    const frame = screen.getByTestId('patch-frame');
    await fireEvent.pointerEnter(frame);
    const hint = container.querySelector('.hold-m-hint');
    expect(hint?.getAttribute('aria-hidden')).toBe('true');
    expect(hint?.textContent?.replace(/\s+/g, ' ').trim()).toBe(
      'Space shows the original · hold M to peek',
    );
    expect(Array.from(hint?.querySelectorAll('kbd') ?? []).map((el) => el.textContent)).toEqual([
      'Space',
      'M',
    ]);

    await rerender({ picked: 'original' });
    expect(hint?.textContent?.replace(/\s+/g, ' ').trim()).toBe(
      'Space shows the result · hold M to peek',
    );

    // While painting, Space pans: fall back to the M-only hint text.
    await rerender({ picked: null, painting: true });
    expect(hint?.textContent?.replace(/\s+/g, ' ').trim()).toBe('Hold M for the original');
    expect(Array.from(hint?.querySelectorAll('kbd') ?? []).map((el) => el.textContent)).toEqual([
      'M',
    ]);
  });

  it('gives the square hint its own session claim even after the main viewer M hint was shown', async () => {
    expect(claimHoldMHint()).toBe(true);
    const first = renderPatch();
    await fireEvent.pointerEnter(screen.getByTestId('patch-frame'));
    const hint = first.container.querySelector('.hold-m-hint');
    expect(hint?.textContent?.replace(/\s+/g, ' ').trim()).toBe(
      'Space shows the original · hold M to peek',
    );
    first.unmount();

    // Once shown on the square, it does not reappear in the same session.
    const second = renderPatch();
    await fireEvent.pointerEnter(screen.getByTestId('patch-frame'));
    expect(second.container.querySelector('.hold-m-hint')).toBeNull();
  });

  it('dismisses the two-key hint when Space toggles the square', async () => {
    wide(1440);
    const { container } = renderPatch();
    await fireEvent.pointerEnter(screen.getByTestId('patch-frame'));
    expect(container.querySelector('.hold-m-hint')).toBeTruthy();
    await fireEvent.keyDown(window, { key: ' ' });
    expect(container.querySelector('.hold-m-hint')).toBeNull();
    expect(label()).toBe('Original');
  });

  it('formats and localizes host and worker patch failure messages through plainError', () => {
    setLocalePreference('de');
    try {
      const failed: PatchState = {
        media_id: 'm1',
        state: 'failed',
        region: REGION,
        estimate_seconds: 0,
        error: 'RuntimeError: A job is already running.',
        steps: [],
      };
      renderPatch({ patch: failed });
      const alert = screen.getByRole('alert');
      expect(alert.textContent).toContain(translate('errors.worker.jobAlreadyRunning'));
      expect(alert.textContent).not.toContain('RuntimeError:');
      expect(alert.textContent).not.toContain('A job is already running.');
    } finally {
      setLocalePreference('en');
    }
  });

  it('renders a consistent inline download CTA, TAEF1 fast-decoder state, offline lock, and Progress bar across download phases', async () => {
    const onDownload = vi.fn();
    const missingPatch: PatchState = {
      media_id: 'm1',
      state: 'ready',
      region: REGION,
      estimate_seconds: 0,
      error: '',
      steps: [
        {
          kind: 'upscale',
          fix: '',
          model_id: 'localsr_quick_x4_v1',
          state: 'missing',
          url: '',
          width: 0,
          height: 0,
          seconds: 0,
          note: '',
        },
      ],
    };
    const plan = [
      { key: 'upscale', name: '4×', modelId: 'localsr_quick_x4_v1', modelName: 'Quick ×4' },
    ];
    const { container, rerender } = renderPatch({
      plan,
      patch: missingPatch,
      pendingDownload: {
        targetsCount: 1,
        fileCount: 1,
        onlyTaef1: false,
        resumable: false,
        singleName: 'Quick ×4',
        sizeLabel: '14 MB',
        tooltip: 'Quick ×4 (14 MB)',
      },
      onDownload,
    });

    // Original | Result stays mounted in place with descriptive disabled titles.
    const originalRadio = screen.getByRole('radio', { name: 'Original' }) as HTMLButtonElement;
    const resultRadio = screen.getByRole('radio', { name: 'Result' }) as HTMLButtonElement;
    expect(originalRadio.disabled).toBe(true);
    expect(resultRadio.disabled).toBe(true);
    expect(originalRadio.title).toBe('Showing original.');
    expect(resultRadio.title).toBe('Download needed to preview.');

    // Inline status pill shows model name + one-click Download CTA.
    expect(screen.getByRole('status').textContent).toContain('Quick ×4');
    const dlBtn = screen.getByRole('button', { name: 'Download 14 MB' }) as HTMLButtonElement;
    expect(dlBtn.disabled).toBe(false);
    await fireEvent.click(dlBtn);
    expect(onDownload).toHaveBeenCalledTimes(1);

    // Resumable partial download switches CTA to Resume; offline prefixes Offline and disables CTA.
    await rerender({
      plan,
      patch: missingPatch,
      offline: true,
      pendingDownload: {
        targetsCount: 1,
        fileCount: 1,
        onlyTaef1: false,
        resumable: true,
        singleName: 'Quick ×4',
        sizeLabel: '8 MB',
        tooltip: 'Quick ×4 (8 MB)',
      },
      onDownload,
    });
    expect(screen.getByRole('status').textContent).toContain('Offline: Quick ×4');
    const resumeBtn = screen.getByRole('button', { name: 'Resume 8 MB' }) as HTMLButtonElement;
    expect(resumeBtn.disabled).toBe(true);
    expect(resultRadio.title).toBe('Connect to download the preview files.');

    // Kandinsky installed with only TAEF1 missing names Fast preview decoder and explains TAEF1.
    await rerender({
      plan: [
        {
          key: 'upscale',
          name: '4×',
          modelId: 'kandinsky_imagesr_2_q8',
          modelName: 'Kandinsky ImageSR 2.0',
        },
      ],
      patch: {
        ...missingPatch,
        steps: [{ ...missingPatch.steps[0], model_id: 'taef1' }],
      },
      offline: false,
      pendingDownload: {
        targetsCount: 1,
        fileCount: 1,
        onlyTaef1: true,
        resumable: false,
        singleName: '',
        sizeLabel: '9.8 MB',
        tooltip: 'TAEF1 (9.8 MB)',
      },
      onDownload,
    });
    expect(screen.getByRole('status').textContent).toContain('Fast preview decoder');
    expect(screen.getByRole('button', { name: 'Download 9.8 MB' })).toBeTruthy();
    expect(container.querySelector('.patch-status-text')?.getAttribute('title')).toContain(
      'Exports use the full decoder.',
    );

    // Starting download (before first bytes) -> indeterminate Progress + Starting download…
    await rerender({
      plan,
      patch: missingPatch,
      downloadProgress: { phase: 'downloading', percent: 0, started: false, current: 1, total: 2 },
    });
    expect(screen.getByTestId('patch-frame').querySelector('img')).toBeNull();
    expect(screen.getByRole('status').textContent).toContain('Starting download…');
    expect(
      container
        .querySelector('[role="progressbar"][aria-label="Preview download progress"]')
        ?.hasAttribute('aria-valuenow'),
    ).toBe(false);

    // Multi-file downloading: determinate Progress with file count and percentage.
    await rerender({
      plan,
      patch: donePatch(),
      downloadProgress: { phase: 'downloading', percent: 42, started: true, current: 2, total: 3 },
    });
    expect(screen.getByTestId('patch-frame').querySelector('img')).toBeNull();
    expect(screen.getByRole('status').textContent).toContain('Downloading 2 of 3 (42%)');
    expect(
      container
        .querySelector('[role="progressbar"][aria-label="Preview download progress"]')
        ?.getAttribute('aria-valuenow'),
    ).toBe('42');

    // Verification & preparing phases.
    await rerender({
      plan,
      patch: missingPatch,
      downloadProgress: { phase: 'verifying', percent: 100 },
    });
    expect(screen.getByRole('status').textContent).toContain('Verifying…');

    await rerender({
      plan,
      patch: missingPatch,
      downloadProgress: { phase: 'preparing', percent: 68 },
    });
    expect(screen.getByRole('status').textContent).toContain('Preparing (68%)');
  });

  it('handles per-side download readiness in unified Original | A | B without blocking selection', async () => {
    const onDownload = vi.fn();
    const bMissing: PatchState = {
      media_id: 'm1',
      state: 'ready',
      region: REGION,
      estimate_seconds: 0,
      error: '',
      steps: [
        {
          kind: 'upscale',
          fix: '',
          model_id: 'hat_s_x4',
          state: 'missing',
          url: '',
          width: 0,
          height: 0,
          seconds: 0,
          note: '',
        },
      ],
    };
    const { rerender } = renderPatch({
      patch: donePatch(),
      patchB: bMissing,
      compare: {
        kind: 'model',
        aName: 'Quick ×4',
        bName: 'HAT-S ×4',
        fix: 'upscale',
        modelId: 'hat_s_x4',
      },
      side: 'a',
      pendingDownload: {
        targetsCount: 1,
        fileCount: 1,
        onlyTaef1: false,
        resumable: false,
        singleName: 'HAT-S ×4',
        sizeLabel: '82 MB',
        tooltip: 'HAT-S ×4 (82 MB)',
      },
      onDownload,
    });

    const compareGroup = screen.getByRole('radiogroup', { name: 'Compare models' });
    const [origBtn, aBtn, bBtn] = [
      ...compareGroup.querySelectorAll<HTMLButtonElement>('[role="radio"]'),
    ];
    expect(origBtn.disabled).toBe(false);
    expect(aBtn.disabled).toBe(false);
    expect(bBtn.disabled).toBe(false);
    expect(bBtn.classList.contains('incomplete')).toBe(true);
    expect(bBtn.getAttribute('aria-describedby')).toBe('patch-side-b-status');

    // Side A is ready: its result stays visible with no download pill.
    expect(aBtn.getAttribute('aria-checked')).toBe('true');
    expect(screen.getByTestId('patch-frame').querySelector('img')?.getAttribute('src')).toBe(
      'data:image/png;base64,AAAA',
    );
    expect(screen.queryByRole('button', { name: 'Download 82 MB' })).toBeNull();

    // Selecting B shows B's download CTA pill over original pixels.
    await fireEvent.click(bBtn);
    expect(bBtn.getAttribute('aria-checked')).toBe('true');
    expect(screen.getByTestId('patch-frame').querySelector('img')).toBeNull();
    const dlBtn = screen.getByRole('button', { name: 'Download 82 MB' });
    await fireEvent.click(dlBtn);
    expect(onDownload).toHaveBeenCalledTimes(1);

    // Selecting Original suppresses B's download CTA pill and keeps Original checked.
    await fireEvent.click(origBtn);
    expect(origBtn.getAttribute('aria-checked')).toBe('true');
    expect(screen.queryByRole('button', { name: 'Download 82 MB' })).toBeNull();

    // Space returns to remembered incomplete side B and restores its download CTA.
    await fireEvent.keyDown(window, { key: ' ' });
    expect(bBtn.getAttribute('aria-checked')).toBe('true');
    expect(screen.getByRole('button', { name: 'Download 82 MB' })).toBeTruthy();

    // While B is actively downloading, A stays inspectable and B shows live download progress.
    await rerender({
      side: 'b',
      downloadProgress: { phase: 'downloading', percent: 55, started: true },
    });
    expect(screen.getByRole('status').textContent).toContain('Downloading');
    expect(screen.getByRole('status').textContent).toContain('55%');

    await fireEvent.click(aBtn);
    expect(aBtn.getAttribute('aria-checked')).toBe('true');
    expect(screen.getByTestId('patch-frame').querySelector('img')?.getAttribute('src')).toBe(
      'data:image/png;base64,AAAA',
    );
    expect(screen.queryByRole('status')).toBeNull();

    await fireEvent.click(bBtn);
    expect(screen.getByTestId('patch-frame').querySelector('img')).toBeNull();
    expect(screen.getByRole('status').textContent).toContain('55%');
  });

  it('supports arrow navigation, Space toggle, Hold M peek, and focus restore in unified Original | A | B', async () => {
    const doneB = donePatch();
    doneB.steps[0].model_id = 'hat_s_x4';
    doneB.steps[0].url = 'data:image/png;base64,BBBB';
    const { rerender } = renderPatch({
      patch: donePatch(),
      patchB: doneB,
      compare: {
        kind: 'model',
        aName: 'Quick ×4',
        bName: 'HAT-S ×4',
        fix: 'upscale',
        modelId: 'hat_s_x4',
      },
      side: 'a',
    });

    const compareGroup = screen.getByRole('radiogroup', { name: 'Compare models' });
    const [origBtn, aBtn, bBtn] = [
      ...compareGroup.querySelectorAll<HTMLButtonElement>('[role="radio"]'),
    ];
    const frame = screen.getByTestId('patch-frame');

    // ArrowRight wraps Original -> A -> B -> Original.
    aBtn.focus();
    await fireEvent.keyDown(aBtn, { key: 'ArrowRight' });
    expect(bBtn.getAttribute('aria-checked')).toBe('true');
    expect(document.activeElement).toBe(bBtn);
    expect(frame.querySelector('img')?.getAttribute('src')).toBe('data:image/png;base64,BBBB');

    await fireEvent.keyDown(bBtn, { key: 'ArrowRight' });
    expect(origBtn.getAttribute('aria-checked')).toBe('true');
    expect(document.activeElement).toBe(origBtn);
    expect(frame.querySelector('img')).toBeNull();

    // Space toggles between Original and remembered side B with roving focus.
    const spaceToB = new KeyboardEvent('keydown', { key: ' ', bubbles: true, cancelable: true });
    origBtn.dispatchEvent(spaceToB);
    await Promise.resolve();
    expect(bBtn.getAttribute('aria-checked')).toBe('true');
    expect(document.activeElement).toBe(bBtn);

    // Hold M on B peeks Original without losing remembered side B; release restores B.
    await rerender({ side: 'b', holdingOriginal: true });
    expect(origBtn.getAttribute('aria-checked')).toBe('true');
    expect(bBtn.getAttribute('aria-checked')).toBe('false');
    expect(frame.querySelector('img')).toBeNull();
    await rerender({ side: 'b', holdingOriginal: false });
    expect(bBtn.getAttribute('aria-checked')).toBe('true');
    expect(frame.querySelector('img')?.getAttribute('src')).toBe('data:image/png;base64,BBBB');

    // Starting background computation on B while Original is explicitly selected does not yank off Original.
    await fireEvent.click(origBtn);
    expect(origBtn.getAttribute('aria-checked')).toBe('true');
    await rerender({ side: 'b', picked: 'original', patchB: runningPatch() });
    expect(origBtn.getAttribute('aria-checked')).toBe('true');
    expect(screen.queryByRole('status', { name: 'Previewing' })).toBeNull();

    // Hold M from Original while remembered side B is not ready stays on Original.
    await rerender({
      side: 'b',
      picked: 'original',
      patchB: runningPatch(),
      holdingOriginal: true,
    });
    expect(origBtn.getAttribute('aria-checked')).toBe('true');
    expect(frame.querySelector('img')).toBeNull();
    await rerender({ side: 'b', picked: 'original', holdingOriginal: false, patchB: doneB });

    // Leaving model comparison while a model radio is focused restores focus to the two-way control.
    await fireEvent.click(aBtn);
    aBtn.focus();
    expect(document.activeElement).toBe(aBtn);
    await rerender({ side: 'a', picked: null, compare: null });
    expect(screen.getByRole('radiogroup', { name: 'Toggle enhanced preview' })).toBeTruthy();
    expect(document.activeElement).toBe(screen.getByRole('radio', { name: 'Result' }));
  });

  it('selects preview patch sizes, lists Kandinsky 4B tile counts, and surfaces image and memory limits', async () => {
    const onSelectSize = vi.fn();
    const onClose = vi.fn();
    const region384 = { x: 256, y: 256, width: 384, height: 384 };
    const { container, rerender } = renderPatch({
      media: { id: 'm1', width: 2400, height: 1800 },
      region: region384,
      patch: { ...donePatch(), region: region384 },
      preferredSize: 384,
      kandinskyTileScale: 4,
      onSelectSize,
      onClose,
    });

    const sizeBtn = screen.getByRole('button', { name: 'Preview size, 384 pixels' });
    expect(sizeBtn.textContent?.trim()).toBe('384');
    await fireEvent.click(sizeBtn);

    const menu = screen.getByRole('menu', { name: 'Preview size' });
    const items = [...menu.querySelectorAll<HTMLButtonElement>('[role="menuitemradio"]')];
    expect(items.map((el) => el.dataset.patchSize)).toEqual(['192', '256', '384', '512', '768']);
    expect(items[0].textContent?.replace(/\s+/g, ' ').trim()).toContain('192 px 1 tile');
    expect(items[2].getAttribute('aria-checked')).toBe('true');
    expect(items[2].textContent?.replace(/\s+/g, ' ').trim()).toContain('384 px 4 tiles');
    expect(items[4].textContent?.replace(/\s+/g, ' ').trim()).toContain('768 px 16 tiles');

    // Escape closes the size menu without closing the preview square.
    await fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByRole('menu', { name: 'Preview size' })).toBeNull();
    expect(onClose).not.toHaveBeenCalled();

    // Selecting 192 px emits onSelectSize(192) and closes the menu.
    await fireEvent.click(sizeBtn);
    await fireEvent.click(screen.getByRole('menuitemradio', { name: /192 px/ }));
    expect(onSelectSize).toHaveBeenCalledWith(192);
    expect(screen.queryByRole('menu', { name: 'Preview size' })).toBeNull();

    // Small image clamping: 300 × 240 photo with preferred 512 px displays 240 and notes image limit.
    const smallRegion = { x: 32, y: 0, width: 240, height: 240 };
    await rerender({
      media: { id: 'small', width: 300, height: 240 },
      region: smallRegion,
      patch: { ...donePatch(), media_id: 'small', region: smallRegion },
      preferredSize: 512,
      kandinskyTileScale: null,
      onSelectSize,
    });
    const clampedBtn = screen.getByRole('button', { name: 'Preview size, 240 pixels' });
    expect(clampedBtn.getAttribute('title')).toContain('Limited by image size (preferred: 512 px)');
    await fireEvent.click(clampedBtn);
    expect(container.querySelector('.patch-size-footer')?.textContent).toContain(
      'Using 240 px for this image.',
    );
    await fireEvent.keyDown(window, { key: 'Escape' });

    // Memory step-down: preferred 768 px stepped down to 512 px marks button and shows idle notice.
    const memRegion = { x: 256, y: 256, width: 512, height: 512 };
    await rerender({
      media: { id: 'm2', width: 2400, height: 1800 },
      region: memRegion,
      patch: { ...donePatch(), media_id: 'm2', region: memRegion },
      preferredSize: 768,
      memoryLimitedSize: 512,
      kandinskyTileScale: null,
      onSelectSize,
    });
    const memBtn = screen.getByRole('button', { name: 'Preview size, 512 pixels' });
    expect(memBtn.classList.contains('memory-limited')).toBe(true);
    expect(screen.getByRole('status').textContent).toContain(
      'Preview reduced to 512 px to fit memory.',
    );
  });

  it('uses a segmented Original | Result radiogroup instead of an On/Off switch', async () => {
    renderPatch();
    expect(screen.queryByRole('switch')).toBeNull();
    const group = screen.getByRole('radiogroup', { name: 'Toggle enhanced preview' });
    const radios = [...group.querySelectorAll<HTMLButtonElement>('[role="radio"]')];
    expect(radios.map((b) => b.textContent?.trim())).toEqual(['Original', 'Result']);
    expect(radios[0].getAttribute('aria-checked')).toBe('false');
    expect(radios[1].getAttribute('aria-checked')).toBe('true');

    await fireEvent.click(radios[0]);
    expect(radios[0].getAttribute('aria-checked')).toBe('true');
    expect(radios[1].getAttribute('aria-checked')).toBe('false');
    expect(screen.getByTestId('patch-frame').querySelector('img')).toBeNull();

    await fireEvent.click(radios[1]);
    expect(radios[0].getAttribute('aria-checked')).toBe('false');
    expect(radios[1].getAttribute('aria-checked')).toBe('true');
    expect(screen.getByTestId('patch-frame').querySelector('img')).toBeTruthy();
  });

  it('toggles Original and Result with Space while a patch-view-btn radio is focused and syncs roving focus', async () => {
    renderPatch();
    const group = screen.getByRole('radiogroup', { name: 'Toggle enhanced preview' });
    const [originalBtn, resultBtn] = [
      ...group.querySelectorAll<HTMLButtonElement>('[role="radio"]'),
    ];

    resultBtn.focus();
    expect(document.activeElement).toBe(resultBtn);
    expect(resultBtn.getAttribute('aria-checked')).toBe('true');

    const spaceOnResult = new KeyboardEvent('keydown', {
      key: ' ',
      bubbles: true,
      cancelable: true,
    });
    resultBtn.dispatchEvent(spaceOnResult);
    await Promise.resolve();

    expect(spaceOnResult.defaultPrevented).toBe(true);
    expect(originalBtn.getAttribute('aria-checked')).toBe('true');
    expect(resultBtn.getAttribute('aria-checked')).toBe('false');
    expect(document.activeElement).toBe(originalBtn);

    const spaceOnOriginal = new KeyboardEvent('keydown', {
      key: ' ',
      bubbles: true,
      cancelable: true,
    });
    originalBtn.dispatchEvent(spaceOnOriginal);
    await Promise.resolve();

    expect(spaceOnOriginal.defaultPrevented).toBe(true);
    expect(resultBtn.getAttribute('aria-checked')).toBe('true');
    expect(document.activeElement).toBe(resultBtn);
  });
});
