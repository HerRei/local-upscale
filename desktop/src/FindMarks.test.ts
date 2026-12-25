// @vitest-environment jsdom
import { cleanup, render, screen, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import FindMarks from './FindMarks.svelte';
import { demoSnapshot } from './lib/demo';

afterEach(cleanup);

function props(extra: Record<string, unknown> = {}) {
  return {
    found: 0,
    painted: 0,
    status: 'idle' as const,
    many: false,
    searched: false,
    message: '',
    sensitivity: 0.35,
    setSensitivity: vi.fn(),
    find: vi.fn(),
    stop: vi.fn(),
    clearFound: vi.fn(),
    ...extra,
  };
}

const trigger = () => screen.getByRole('button', { name: /^(Find…|\d+ marks?|Looking…)/ });
async function open(user: ReturnType<typeof userEvent.setup>) {
  await user.click(trigger());
  return screen.getByRole('group', { name: 'Find marks' });
}

describe('FindMarks', () => {
  it('the trigger reads Find… before a search and 312 marks after', () => {
    render(FindMarks, props());
    expect(trigger().textContent?.trim()).toBe('Find…');
    expect(trigger().getAttribute('title')).toBe('Looks for dust and scratches by itself');
    cleanup();
    render(FindMarks, props({ found: 312 }));
    expect(trigger().textContent?.trim()).toBe('312 marks');
    cleanup();
    render(FindMarks, props({ found: 1 }));
    expect(trigger().textContent?.trim()).toBe('1 mark');
  });

  it('the popover has the three stops, Normal pressed, and a Find marks button', async () => {
    const user = userEvent.setup();
    const start = props();
    render(FindMarks, start);
    const popover = await open(user);
    const stops = within(popover).getByRole('radiogroup', { name: 'Sensitivity' });
    const radios = within(stops).getAllByRole('radio');
    expect(radios.map((radio) => radio.textContent)).toEqual(['Careful', 'Normal', 'Thorough']);
    expect(radios.map((radio) => radio.getAttribute('aria-checked'))).toEqual([
      'false',
      'true',
      'false',
    ]);
    expect(radios.map((radio) => radio.getAttribute('title'))).toEqual([
      'Only clear marks',
      'The usual setting',
      'Fainter marks too; check fine detail',
    ]);
    // Choosing a stop does not search; the button does.
    await user.click(radios[2]);
    expect(start.setSensitivity).toHaveBeenLastCalledWith(0.6);
    expect(start.find).not.toHaveBeenCalled();
    await user.click(within(popover).getByRole('button', { name: 'Find marks' }));
    expect(start.find).toHaveBeenCalledTimes(1);
  });

  it('arrow keys move between the stops', async () => {
    const user = userEvent.setup();
    const start = props();
    render(FindMarks, start);
    const popover = await open(user);
    within(popover).getByRole('radio', { name: 'Normal' }).focus();
    await user.keyboard('{ArrowRight}');
    expect(start.setSensitivity).toHaveBeenLastCalledWith(0.6);
    await user.keyboard('{ArrowLeft}');
    expect(start.setSensitivity).toHaveBeenLastCalledWith(0.15);
  });

  it('after a search the button reads Find again and the count line says what was found', async () => {
    const user = userEvent.setup();
    render(FindMarks, props({ found: 312, painted: 3, searched: true }));
    const popover = await open(user);
    expect(within(popover).getByRole('button', { name: 'Find again' })).toBeTruthy();
    expect(within(popover).getByText('312 found · 3 painted by you')).toBeTruthy();
    expect(within(popover).queryByText('Many marks. Check them first.')).toBeNull();
  });

  it('None found after a search that found nothing', async () => {
    const user = userEvent.setup();
    render(FindMarks, props({ searched: true }));
    const popover = await open(user);
    expect(within(popover).getByText('None found')).toBeTruthy();
  });

  it('the busy line replaces the stops and the button, and Stop cancels', async () => {
    const user = userEvent.setup();
    const start = props({ status: 'searching', found: 312 });
    render(FindMarks, start);
    expect(trigger().textContent?.trim()).toBe('Looking…');
    const popover = await open(user);
    expect(within(popover).getByText('Looking for marks…')).toBeTruthy();
    expect(within(popover).queryByRole('radiogroup', { name: 'Sensitivity' })).toBeNull();
    expect(within(popover).queryByRole('button', { name: /^Find/ })).toBeNull();
    await user.click(within(popover).getByRole('button', { name: 'Stop' }));
    expect(start.stop).toHaveBeenCalledTimes(1);
  });

  it('many shows the warning line and the hidden text on the trigger', async () => {
    const user = userEvent.setup();
    render(FindMarks, props({ found: 312, many: true, searched: true }));
    expect(trigger().querySelector('.visually-hidden')?.textContent).toBe(', many');
    expect(trigger().querySelector('.warn')).not.toBeNull();
    const popover = await open(user);
    const warning = within(popover).getByRole('status');
    expect(warning.textContent?.trim()).toBe('Many marks. Check them first.');
    expect(warning.classList.contains('inline-message')).toBe(true);
    expect(warning.classList.contains('inline-warning')).toBe(true);
  });

  it('Clear found marks calls clear, and is not there without found marks', async () => {
    const user = userEvent.setup();
    const start = props({ found: 5, searched: true });
    render(FindMarks, start);
    const popover = await open(user);
    await user.click(within(popover).getByRole('button', { name: 'Clear found marks' }));
    expect(start.clearFound).toHaveBeenCalledTimes(1);
    cleanup();
    render(FindMarks, props({ searched: true }));
    const none = await open(userEvent.setup());
    expect(within(none).queryByRole('button', { name: 'Clear found marks' })).toBeNull();
  });

  it('a refusal shows the host’s text as it is', async () => {
    const user = userEvent.setup();
    render(
      FindMarks,
      props({ status: 'failed', message: 'Marks can be changed when the queue is done.' }),
    );
    const popover = await open(user);
    const alert = within(popover).getByRole('alert');
    expect(alert.textContent).toContain('Marks can be changed when the queue is done.');
    expect(alert.classList.contains('inline-message')).toBe(true);
    expect(alert.classList.contains('inline-warning')).toBe(true);
    expect(within(alert).getByRole('button', { name: 'Copy details' })).toBeTruthy();
  });

  it('the ? explains it', async () => {
    const user = userEvent.setup();
    render(FindMarks, props());
    await open(user);
    expect(document.getElementById('help-find-marks')?.textContent).toMatch(
      /^Nothing is filled until you start\. Thorough catches fainter marks than Careful/,
    );
    expect(document.getElementById('help-find-marks')?.textContent).toContain(
      'Long scratches are not found: paint them.',
    );
  });

  // GUI campaign A-18: the choice is the fill model (MI-GAN only fills), so it is not a "Finder".
  it('shows Fill with under the sensitivity stops when repair models exist in the catalog', async () => {
    const user = userEvent.setup();
    const snapshot = demoSnapshot();
    const updateSettings = vi.fn();
    render(
      FindMarks,
      props({
        models: snapshot.catalog.models,
        settings: { step_stages: [{ step: 'repair' }] },
        updateSettings,
      }),
    );
    const popover = await open(user);
    expect(within(popover).queryByRole('menu', { name: 'Finder' })).toBeNull();
    const menu = within(popover).getByRole('menu', { name: 'Fill with' });
    const items = within(menu).getAllByRole('menuitemradio') as HTMLButtonElement[];
    expect(items[0].querySelector('.picker-name')?.textContent?.trim()).toBe('Standard');
    const standIn = items.find((item) =>
      item.querySelector('.picker-name')?.textContent?.includes('LocalSR Dust v3 · soon'),
    );
    expect(standIn).toBeDefined();
    expect(standIn!.disabled).toBe(true);
    expect(standIn!.getAttribute('title')).toBe('Coming in an update.');
  });

  it('the link reads Clear found marks', async () => {
    const user = userEvent.setup();
    const start = props({ found: 5, searched: true });
    render(FindMarks, start);
    const popover = await open(user);
    const link = within(popover).getByRole('button', { name: 'Clear found marks' });
    expect(link.getAttribute('title')).toBe(
      'Takes the found marks off this photo. Nothing in the photo changes.',
    );
    await user.click(link);
    expect(start.clearFound).toHaveBeenCalledTimes(1);
  });
});
