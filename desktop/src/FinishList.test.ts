// @vitest-environment jsdom
import { cleanup, render, screen, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import FinishList from './FinishList.svelte';
import { demoSnapshot } from './lib/demo';
import type { StepStageSelection, UiSettings } from './lib/types';

afterEach(cleanup);

const FEATURES = ['image_dehalo', 'image_sharpen'];

function props(
  mediaKind: 'image' | 'video',
  stages: StepStageSelection[] = [],
  extra: Record<string, unknown> = {},
) {
  const snapshot = demoSnapshot();
  return {
    settings: {
      ...snapshot.settings,
      task: mediaKind === 'video' ? 'video' : 'upscale',
      step_stages: stages,
    } as UiSettings,
    mediaKind,
    features: FEATURES,
    settingsLocked: false,
    preservingHdr: false,
    enlarges: true,
    hdrSource: false,
    seeFixOnPhoto: vi.fn(),
    previewStepParams: vi.fn(),
    patchLink: '' as const,
    updateSettings: vi.fn(),
    radioGroupKeydown: vi.fn(),
    ...extra,
  };
}

describe('FinishList', () => {
  it('with nothing ticked the list is one row that reads More (2)', async () => {
    const user = userEvent.setup();
    render(FinishList, props('image'));
    expect(screen.getByText('Finish')).toBeTruthy();
    expect(screen.queryByRole('group', { name: 'Finish' })).toBeNull();
    const more = screen.getByRole('button', { name: 'More (2)' });
    expect(more.getAttribute('aria-expanded')).toBe('false');
    await user.click(more);
    const group = screen.getByRole('group', { name: 'Finish' });
    expect(Array.from(group.querySelectorAll('.fix-name')).map((name) => name.textContent)).toEqual(
      ['Dehalo', 'Natural sharpen'],
    );
    expect(screen.getByRole('button', { name: 'Fewer' })).toBeTruthy();
  });

  it('is absent when the engine lists none of the steps', () => {
    render(FinishList, props('image', [], { features: [] }));
    expect(screen.queryByText('Finish')).toBeNull();
  });

  it('ticking Dehalo stores strength 1 and shows Full', async () => {
    const user = userEvent.setup();
    const start = props('image');
    const view = render(FinishList, start);
    await user.click(screen.getByRole('button', { name: 'More (2)' }));
    await user.click(screen.getByRole('checkbox', { name: 'Dehalo' }));
    expect(start.updateSettings).toHaveBeenLastCalledWith({
      step_stages: [{ step: 'dehalo', params: { strength: 1 } }],
    });
    await view.rerender({
      settings: { ...start.settings, step_stages: [{ step: 'dehalo', params: { strength: 1 } }] },
    });
    expect(screen.getByRole('button', { name: /^Dehalo options/ }).textContent?.trim()).toBe(
      'Full',
    );
  });

  it('Natural sharpen starts on Medium', async () => {
    const user = userEvent.setup();
    const start = props('image');
    const view = render(FinishList, start);
    await user.click(screen.getByRole('button', { name: 'More (2)' }));
    await user.click(screen.getByRole('checkbox', { name: 'Natural sharpen' }));
    expect(start.updateSettings).toHaveBeenLastCalledWith({
      step_stages: [{ step: 'sharpen', params: { strength: 0.5 } }],
    });
    await view.rerender({
      settings: {
        ...start.settings,
        step_stages: [{ step: 'sharpen', params: { strength: 0.5 } }],
      },
    });
    const value = screen.getByRole('button', { name: /^Natural sharpen options/ });
    expect(value.textContent?.trim()).toBe('Medium');
    await user.click(value);
    const popover = screen.getByRole('group', { name: 'Natural sharpen options' });
    const medium = within(popover).getByRole('radio', { name: 'Medium' });
    expect(medium.getAttribute('aria-checked')).toBe('true');
    expect(medium.getAttribute('title')).toBe('50 % of the effect');
    await user.click(within(popover).getByRole('radio', { name: 'Full' }));
    expect(start.updateSettings).toHaveBeenLastCalledWith({
      step_stages: [{ step: 'sharpen', params: { strength: 1 } }],
    });
  });

  it('a ticked row stays when the list is closed', async () => {
    const user = userEvent.setup();
    const start = props('image', [{ step: 'sharpen', params: { strength: 0.6 } }]);
    const view = render(FinishList, start);
    // One unticked row is not hidden behind a link.
    expect(screen.queryByRole('button', { name: /More/ })).toBeNull();
    // A stored amount off the stops reads as a percentage.
    expect(
      screen.getByRole('button', { name: /^Natural sharpen options/ }).textContent?.trim(),
    ).toBe('60%');
    // With both rows ticked off the list is one line again, and ticking one keeps that row.
    await view.rerender({ settings: { ...start.settings, step_stages: [] } });
    expect(screen.getByRole('button', { name: 'More (2)' })).toBeTruthy();
    await view.rerender({
      settings: { ...start.settings, step_stages: [{ step: 'dehalo', params: { strength: 1 } }] },
    });
    const group = screen.getByRole('group', { name: 'Finish' });
    expect(Array.from(group.querySelectorAll('.fix-name')).map((n) => n.textContent)).toEqual([
      'Dehalo',
      'Natural sharpen',
    ]);
  });

  it('the rows are disabled with their reason while HDR is preserved', async () => {
    const user = userEvent.setup();
    render(
      FinishList,
      props('video', [{ step: 'dehalo', params: { strength: 1 } }], { preservingHdr: true }),
    );
    await user.click(screen.getByRole('button', { name: /More/ }));
    for (const name of ['Dehalo', 'Natural sharpen']) {
      const box = screen.getByRole('checkbox', { name }) as HTMLInputElement;
      expect(box.disabled).toBe(true);
      // The stored step reads unticked, as De-flicker does.
      expect(box.checked).toBe(false);
      expect(box.closest('.fix-row')?.getAttribute('title')).toBe(
        'Not available while HDR is preserved.',
      );
    }
  });

  it('the same stored rows stay usable on a photo with HDR preserved', () => {
    render(
      FinishList,
      props('image', [{ step: 'dehalo', params: { strength: 1 } }], { preservingHdr: true }),
    );
    const box = screen.getByRole('checkbox', { name: 'Dehalo' }) as HTMLInputElement;
    expect(box.checked).toBe(true);
    expect(box.disabled).toBe(false);
  });

  it('a stored row of an engine without the feature can still be unticked', async () => {
    const user = userEvent.setup();
    const start = props('image', [{ step: 'dehalo', params: { strength: 1 } }], { features: [] });
    render(FinishList, start);
    const box = screen.getByRole('checkbox', { name: 'Dehalo' }) as HTMLInputElement;
    expect(box.checked).toBe(true);
    expect(box.closest('.fix-row')?.getAttribute('title')).toBe(
      'This engine cannot do this. Update LocalSR.',
    );
    await user.click(box);
    expect(start.updateSettings).toHaveBeenLastCalledWith({ step_stages: [] });
  });

  it('arrow keys move between the stops', async () => {
    const user = userEvent.setup();
    const start = props('image', [{ step: 'dehalo', params: { strength: 1 } }]);
    render(FinishList, start);
    await user.click(screen.getByRole('button', { name: /^Dehalo options/ }));
    const popover = screen.getByRole('group', { name: 'Dehalo options' });
    const stops = within(popover).getByRole('radiogroup', { name: 'Strength' });
    const radios = within(stops).getAllByRole('radio');
    expect(radios.map((radio) => radio.textContent)).toEqual(['Light', 'Medium', 'Full']);
    // The group's keydown handler is the panel's shared one.
    radios[2].focus();
    await user.keyboard('{ArrowLeft}');
    expect(start.radioGroupKeydown).toHaveBeenCalled();
  });

  it('the preview link shows only where the preview is offered and asks for the step', async () => {
    const user = userEvent.setup();
    const start = props('image', [{ step: 'sharpen', params: { strength: 0.5 } }], {
      patchLink: 'photo',
    });
    render(FinishList, start);
    await user.click(screen.getByRole('button', { name: /^Natural sharpen options/ }));
    await user.click(screen.getByRole('button', { name: 'See it on this photo' }));
    expect(start.seeFixOnPhoto).toHaveBeenCalledWith('sharpen');
  });

  it('a video reads See it on this frame', async () => {
    const user = userEvent.setup();
    render(
      FinishList,
      props('video', [{ step: 'sharpen', params: { strength: 0.5 } }], { patchLink: 'photo' }),
    );
    await user.click(screen.getByRole('button', { name: /^Natural sharpen options/ }));
    expect(screen.getByRole('button', { name: 'See it on this frame' })).toBeTruthy();
  });
});
