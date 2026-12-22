// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/svelte';
import { get } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import EditComposer from './EditComposer.svelte';
import ExpandBar from './ExpandBar.svelte';
import ExpandOverlay from './ExpandOverlay.svelte';
import { NO_SIDES, type Sides } from './lib/expand';
import { clearExpand, expandOpenFor, expandSides, openExpand, setExpand } from './lib/expandStore';
import { resetLocaleForTests, setLocalePreference } from './lib/i18n';
import { buildEditStartInput } from './lib/startInput';
import type { EditModel, MediaItem, UiSettings } from './lib/types';

const photo = {
  id: 'p1',
  path: '/p/a.jpg',
  name: 'a.jpg',
  kind: 'image',
  width: 4000,
  height: 3000,
  selected: true,
} as MediaItem;
const klein = { model_id: 'flux2_klein_4b_q4_0', family: 'flux2-klein-4b' } as EditModel;

beforeEach(() => {
  resetLocaleForTests();
  expandSides.set({});
  expandOpenFor.set(null);
});
afterEach(cleanup);

describe('Expand stays off until Labs turns it on', () => {
  it('has no Expand tool with the Labs setting off, even when the engine lists it', () => {
    render(EditComposer, {
      value: '',
      features: ['edit_mask', 'edit_expand'],
      model: klein,
      photo,
      labsExpand: false,
    });
    expect(screen.queryByText('Expand…')).toBeNull();
  });
  it('has none with Labs on but an engine without the feature', () => {
    render(EditComposer, {
      value: '',
      features: ['edit_mask'],
      model: klein,
      photo,
      labsExpand: true,
    });
    expect(screen.queryByText('Expand…')).toBeNull();
  });
  it('shows it with both, opens expand mode and then shows the chip and hides Paint mask', async () => {
    render(EditComposer, {
      value: '',
      features: ['edit_mask', 'edit_expand'],
      model: klein,
      photo,
      labsExpand: true,
    });
    await fireEvent.click(screen.getByText('Expand…'));
    expect(get(expandOpenFor)).toBe('p1');
    expect(screen.queryByText('Paint mask…')).not.toBeNull();
    setExpand('p1', { left: 667, top: 0, right: 666, bottom: 0 });
    expect(await screen.findByText('5333 × 3000')).toBeTruthy();
    expect(screen.queryByText('Paint mask…')).toBeNull();
    await fireEvent.click(screen.getByLabelText('Clear the expansion'));
    expect(get(expandSides)).toEqual({});
  });
  it('sends no expand field unless one is set, and the sides when it is', () => {
    const settings = { edit_seed: 1, output_directory: '' } as UiSettings;
    const base = {
      modelId: 'm',
      prompt: '',
      runtimePath: 'r',
      deviceId: 'mps',
      maxDimension: 512,
      steps: 4,
      acceptedTerms: false,
    };
    expect(buildEditStartInput(settings, base)).not.toHaveProperty('expand');
    const sides = { left: 1, top: 2, right: 3, bottom: 4 };
    expect(buildEditStartInput(settings, { ...base, expand: sides }).expand).toEqual(sides);
  });
});

describe('the bar', () => {
  function bar(sides: Sides, extra: Record<string, unknown> = {}) {
    const calls = { sides: [] as Sides[], done: 0 };
    render(ExpandBar, {
      media: { width: 4000, height: 3000 },
      sides,
      shape: 'free',
      onShape: (_s: string, next: Sides) => calls.sides.push(next),
      onSides: (next: Sides) => calls.sides.push(next),
      onDone: () => (calls.done += 1),
      ...extra,
    });
    return calls;
  }
  it('has the toolbar name, the Labs tag, two size fields and Done', async () => {
    const calls = bar(NO_SIDES);
    expect(screen.getByRole('toolbar', { name: 'Expand' })).toBeTruthy();
    expect(screen.getByText('Labs')).toBeTruthy();
    expect((screen.getByLabelText('Width in pixels') as HTMLInputElement).value).toBe('4000');
    await fireEvent.click(screen.getByText('Done'));
    expect(calls.done).toBe(1);
  });
  it('turns a too-large typed width into the limit, with the range as title', async () => {
    const calls = bar(NO_SIDES);
    const width = screen.getByLabelText('Width in pixels') as HTMLInputElement;
    expect(width.title).toBe('4000 to 8000 px');
    await fireEvent.input(width, { target: { value: '99999' } });
    await fireEvent.change(width);
    expect(calls.sides.at(-1)).toEqual({ left: 2000, top: 0, right: 2000, bottom: 0 });
  });
  it('lists a shape that needs more than half a side as too large, disabled', () => {
    bar(NO_SIDES);
    const option = screen.getByRole('option', { name: '9:16 · too large' }) as HTMLOptionElement;
    expect(option.disabled).toBe(true);
  });
  it('Clear is off with nothing added and Esc in a field does not finish', async () => {
    const calls = bar(NO_SIDES);
    expect((screen.getByText('Clear') as HTMLButtonElement).disabled).toBe(true);
    await fireEvent.keyDown(screen.getByLabelText('Width in pixels'), { key: 'Escape' });
    expect(calls.done).toBe(0);
  });
  it('speaks German at 1024 px with ß, du and the same controls', async () => {
    setLocalePreference('de');
    bar({ left: 100, top: 0, right: 0, bottom: 0 });
    expect(screen.getByRole('toolbar', { name: 'Erweitern' })).toBeTruthy();
    expect(screen.getByLabelText('Breite in Pixeln')).toBeTruthy();
    expect(screen.getByRole('option', { name: '9:16 · zu groß' })).toBeTruthy();
    expect(screen.getByText('Fertig')).toBeTruthy();
  });
});

describe('the overlay', () => {
  it('has four named edge sliders with pixel values and moves one with the arrow keys', async () => {
    const changes: Sides[] = [];
    render(ExpandOverlay, {
      media: { width: 4000, height: 3000 },
      sides: NO_SIDES,
      onChange: (next: Sides) => changes.push(next),
    });
    for (const name of ['Left edge', 'Top edge', 'Right edge', 'Bottom edge'])
      expect(screen.getByRole('slider', { name }).getAttribute('aria-valuemax')).toBeTruthy();
    const right = screen.getByRole('slider', { name: 'Right edge' });
    expect(right.getAttribute('aria-valuemax')).toBe('2000');
    await fireEvent.keyDown(right, { key: 'ArrowRight' });
    expect(changes.at(-1)?.right).toBe(40);
    await fireEvent.keyDown(right, { key: 'End' });
    expect(changes.at(-1)?.right).toBe(2000);
  });
  it('shows no handles outside expand mode', () => {
    render(ExpandOverlay, {
      media: { width: 4000, height: 3000 },
      sides: { left: 10, top: 0, right: 0, bottom: 0 },
      editing: false,
      onChange: vi.fn(),
    });
    expect(screen.queryAllByRole('slider')).toHaveLength(0);
  });
});

describe('the store', () => {
  it('an empty expansion is no entry, and clearing closes the bar', () => {
    setExpand('p1', NO_SIDES);
    expect(get(expandSides)).toEqual({});
    setExpand('p1', { left: 5, top: 0, right: 0, bottom: 0 });
    openExpand('p1');
    clearExpand('p1');
    expect(get(expandSides)).toEqual({});
    expect(get(expandOpenFor)).toBeNull();
  });
});
