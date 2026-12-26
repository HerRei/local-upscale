// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { get } from 'svelte/store';
import { tick } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import EditComposer from './EditComposer.svelte';
import ExpandOverlay from './ExpandOverlay.svelte';
import ExpandSection from './ExpandSection.svelte';
import { NO_SIDES, type Sides } from './lib/expand';
import {
  clearExpand,
  expandMode,
  expandPrompt,
  expandShape,
  expandSides,
  setExpand,
} from './lib/expandStore';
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
  expandMode.set(false);
  expandPrompt.set('');
});
afterEach(cleanup);

describe('the composer has no Expand tool any more', () => {
  it('shows no Expand… tool or chip, with Labs on, the feature listed and an expansion set', () => {
    setExpand('p1', { left: 667, top: 0, right: 666, bottom: 0 });
    render(EditComposer, {
      value: '',
      features: ['edit_mask', 'edit_expand', 'edit_references'],
      model: klein,
      photo,
      limit: 3,
    });
    expect(screen.queryByText('Expand…')).toBeNull();
    expect(screen.queryByText('5333 × 3000')).toBeNull();
    // The mask tool is back to its own condition: an expansion does not hide it.
    expect(screen.getByText('Paint mask…')).toBeTruthy();
    const field = screen.getByLabelText('What to change') as HTMLTextAreaElement;
    expect(field.placeholder).not.toMatch(/Optional/);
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

describe('the Expand section', () => {
  function section(sides: Sides, extra: Record<string, unknown> = {}) {
    const calls = { sides: [] as Sides[], shapes: [] as string[], clearMask: 0 };
    const view = render(ExpandSection, {
      media: { width: 4000, height: 3000 },
      sides,
      shape: 'free',
      prompt: '',
      onShape: (shape: string, next: Sides) => {
        calls.shapes.push(shape);
        calls.sides.push(next);
      },
      onSides: (next: Sides) => calls.sides.push(next),
      clearMask: () => (calls.clearMask += 1),
      ...extra,
    });
    return { calls, view };
  }
  it('has the Expand head with the Labs tag, Shape, New size and Clear, and no Done', () => {
    section(NO_SIDES);
    const head = document.querySelector('.panel-head') as HTMLElement;
    expect(head.querySelector('.panel-head-title')?.textContent?.trim()).toBe('Expand');
    expect(head.querySelector('.fix-tag')?.textContent?.trim()).toBe('Labs');
    expect(screen.getByRole('button', { name: 'About Expand' })).toBeTruthy();
    expect(screen.getByText('Shape')).toBeTruthy();
    expect(screen.getByText('New size')).toBeTruthy();
    expect(screen.getByRole('combobox', { name: 'Shape' })).toBeTruthy();
    expect((screen.getByLabelText('Width in pixels') as HTMLInputElement).value).toBe('4000');
    expect((screen.getByLabelText('Height in pixels') as HTMLInputElement).value).toBe('3000');
    expect((screen.getByRole('button', { name: 'Clear' }) as HTMLButtonElement).disabled).toBe(
      true,
    );
    expect(screen.queryByText('Done')).toBeNull();
    expect(screen.queryByRole('toolbar')).toBeNull();
  });
  it('does not take the focus when it appears (the Mode segment keeps it)', () => {
    const before = document.activeElement;
    section(NO_SIDES);
    expect(document.activeElement).toBe(before);
  });
  it('turns a too-large typed width into the limit, with the range as title', async () => {
    const { calls } = section(NO_SIDES);
    const width = screen.getByLabelText('Width in pixels') as HTMLInputElement;
    expect(width.title).toBe('4000 to 8000 px');
    expect(width.min).toBe('4000');
    expect(width.max).toBe('8000');
    await fireEvent.input(width, { target: { value: '99999' } });
    await fireEvent.change(width);
    expect(calls.sides.at(-1)).toEqual({ left: 2000, top: 0, right: 2000, bottom: 0 });
  });
  it('lists a shape that needs more than half a side as too large, disabled', async () => {
    const { calls } = section(NO_SIDES);
    const option = screen.getByRole('option', { name: '9:16 · too large' }) as HTMLOptionElement;
    expect(option.disabled).toBe(true);
    await fireEvent.change(screen.getByRole('combobox', { name: 'Shape' }), {
      target: { value: '16:9' },
    });
    expect(calls.shapes.at(-1)).toBe('16:9');
    expect(calls.sides.at(-1)).toEqual({ left: 667, top: 0, right: 666, bottom: 0 });
  });
  it('Clear goes back to the photo size and Free shape; Esc in a field only puts its value back', async () => {
    const { calls } = section({ left: 100, top: 0, right: 0, bottom: 0 });
    const width = screen.getByLabelText('Width in pixels') as HTMLInputElement;
    width.value = '5000';
    await fireEvent.keyDown(width, { key: 'Escape' });
    expect(width.value).toBe('4100');
    expect(calls.sides).toHaveLength(0);
    await fireEvent.click(screen.getByRole('button', { name: 'Clear' }));
    expect(calls.shapes.at(-1)).toBe('free');
    expect(calls.sides.at(-1)).toEqual(NO_SIDES);
  });
  it('announces the new size politely and only after the numbers stopped changing', async () => {
    vi.useFakeTimers();
    try {
      const { view } = section(NO_SIDES);
      const live = document.querySelector('[role="status"][aria-live="polite"]')!;
      expect(live.textContent?.trim()).toBe('');
      await view.rerender({ sides: { left: 100, top: 0, right: 0, bottom: 0 } });
      vi.advanceTimersByTime(300);
      await view.rerender({ sides: { left: 200, top: 0, right: 0, bottom: 0 } });
      vi.advanceTimersByTime(300);
      expect(live.textContent?.trim()).toBe('');
      vi.advanceTimersByTime(200);
      await tick();
      expect(live.textContent?.trim()).toBe('New size 4,200 × 3,000 pixels');
    } finally {
      vi.useRealTimers();
    }
  });
  it('has its own optional prompt, without mask or reference tools', () => {
    section(NO_SIDES);
    const field = screen.getByLabelText(
      'What the new area should show (optional)',
    ) as HTMLTextAreaElement;
    expect(field.placeholder).toBe(
      'Optional: what the new area should show, such as “more sky and open water”.',
    );
    expect(screen.queryByText('Paint mask…')).toBeNull();
    expect(screen.queryByText('Reference')).toBeNull();
    expect(document.querySelector('.composer-foot')).toBeNull();
  });
  it('says the photo is being processed and turns the size controls off', () => {
    section({ left: 100, top: 0, right: 0, bottom: 0 }, { closed: true, masked: true });
    expect(
      screen.getByText('This photo is being processed. Expand it when it is done.'),
    ).toBeTruthy();
    // One note at a time.
    expect(screen.queryByText('Expand cannot use the painted mask.')).toBeNull();
    expect((screen.getByLabelText('Width in pixels') as HTMLInputElement).disabled).toBe(true);
    expect((screen.getByRole('combobox', { name: 'Shape' }) as HTMLSelectElement).disabled).toBe(
      true,
    );
    expect((screen.getByRole('button', { name: 'Clear' }) as HTMLButtonElement).disabled).toBe(
      true,
    );
  });
  it('names a painted mask with Clear the mask, before the references note', async () => {
    const { calls } = section(NO_SIDES, { masked: true, referenceCount: 2 });
    expect(screen.getByText('Expand cannot use the painted mask.')).toBeTruthy();
    expect(screen.queryByText('Expand uses no references.')).toBeNull();
    await fireEvent.click(screen.getByRole('button', { name: 'Clear the mask' }));
    expect(calls.clearMask).toBe(1);
  });
  it('says a 1 × 1 photo is too small and turns Shape and the size off (GUI R2 C2-09)', () => {
    section(NO_SIDES, { media: { width: 1, height: 1 } });
    expect(screen.getByText('This photo is too small to expand.')).toBeTruthy();
    expect((screen.getByRole('combobox', { name: 'Shape' }) as HTMLSelectElement).disabled).toBe(
      true,
    );
    expect((screen.getByLabelText('Width in pixels') as HTMLInputElement).disabled).toBe(true);
    expect((screen.getByLabelText('Height in pixels') as HTMLInputElement).disabled).toBe(true);
  });
  it('says references are not used, and needs nothing removed', () => {
    section(NO_SIDES, { referenceCount: 1 });
    expect(screen.getByText('Expand uses no references.')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Remove them' })).toBeNull();
  });
  it('speaks German with du and ß, and Chinese', async () => {
    setLocalePreference('de');
    section({ left: 100, top: 0, right: 0, bottom: 0 }, { masked: true });
    expect(document.querySelector('.panel-head-title')?.textContent?.trim()).toBe('Erweitern');
    expect(screen.getByText('Format')).toBeTruthy();
    expect(screen.getByText('Neue Größe')).toBeTruthy();
    expect(screen.getByLabelText('Breite in Pixeln')).toBeTruthy();
    expect(screen.getByRole('option', { name: '9:16 · zu groß' })).toBeTruthy();
    expect(screen.getByText('„Erweitern“ kann die gemalte Maske nicht nutzen.')).toBeTruthy();
    expect(screen.getByLabelText('Was der neue Bereich zeigen soll (optional)')).toBeTruthy();
    // Clear goes back to the photo's own size: Zurücksetzen, not Leeren (GUI R2 C2-13).
    expect(screen.getByRole('button', { name: 'Zurücksetzen' })).toBeTruthy();
    cleanup();
    setLocalePreference('zh-CN');
    section(NO_SIDES);
    expect(screen.getByText('新尺寸')).toBeTruthy();
    expect(screen.getByLabelText('新增区域应呈现的内容（可选）')).toBeTruthy();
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
  it('places the readout inside the viewer when the right handle is at its edge', async () => {
    // Viewer 600 × 400 at 0,0; the right handle's centre on the viewer's right edge.
    const host = document.createElement('div');
    host.style.position = 'relative';
    document.body.append(host);
    const rect = (left: number, top: number, width: number, height: number) =>
      ({
        left,
        top,
        width,
        height,
        right: left + width,
        bottom: top + height,
        x: left,
        y: top,
      }) as DOMRect;
    const spy = vi
      .spyOn(HTMLElement.prototype, 'getBoundingClientRect')
      .mockImplementation(function (this: HTMLElement) {
        if (this === host) return rect(0, 0, 600, 400);
        if (this.classList.contains('edge-right')) return rect(588, 188, 24, 24);
        return rect(0, 0, 0, 0);
      });
    const parent = vi
      .spyOn(HTMLElement.prototype, 'offsetParent', 'get')
      .mockImplementation(() => host);
    const width = vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockReturnValue(110);
    const height = vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(20);
    try {
      render(ExpandOverlay, {
        target: host,
        props: {
          media: { width: 4000, height: 3000 },
          sides: { left: 0, top: 0, right: 2000, bottom: 0 },
          onChange: vi.fn(),
        },
      });
      await fireEvent.focus(screen.getByRole('slider', { name: 'Right edge' }));
      const readout = await waitFor(() => {
        const el = host.querySelector<HTMLElement>('.expand-readout');
        expect(el?.style.visibility).toBe('visible');
        return el!;
      });
      expect(readout.textContent).toContain('+2,000 px');
      const left = Number.parseFloat(readout.style.left);
      const top = Number.parseFloat(readout.style.top);
      expect(left).toBeGreaterThanOrEqual(0);
      expect(left + 110).toBeLessThanOrEqual(600 - 12);
      expect(top).toBeGreaterThanOrEqual(0);
      expect(top + 20).toBeLessThanOrEqual(400);
    } finally {
      spy.mockRestore();
      parent.mockRestore();
      width.mockRestore();
      height.mockRestore();
      host.remove();
    }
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
  it('has four corner handles, hidden from the keyboard and screen readers, that move two edges', async () => {
    const changes: Sides[] = [];
    const proto = HTMLElement.prototype as unknown as Record<string, unknown>;
    proto.setPointerCapture ??= () => {};
    render(ExpandOverlay, {
      media: { width: 4000, height: 3000 },
      scale: 1,
      sides: NO_SIDES,
      onChange: (next: Sides) => changes.push(next),
    });
    const corners = document.querySelectorAll<HTMLElement>('.expand-handle.corner');
    expect(corners).toHaveLength(4);
    for (const corner of corners) {
      expect(corner.getAttribute('aria-hidden')).toBe('true');
      expect(corner.getAttribute('tabindex')).toBe('-1');
      expect(corner.getAttribute('role')).toBeNull();
    }
    const topLeft = document.querySelector<HTMLElement>('.expand-handle.corner-top-left')!;
    await fireEvent.pointerDown(topLeft, { button: 0, clientX: 100, clientY: 100, pointerId: 1 });
    await fireEvent.pointerMove(topLeft, { clientX: 60, clientY: 70, pointerId: 1 });
    expect(changes.at(-1)).toEqual({ left: 40, top: 30, right: 0, bottom: 0 });
    const bottomRight = document.querySelector<HTMLElement>('.expand-handle.corner-bottom-right')!;
    await fireEvent.pointerDown(bottomRight, { button: 0, clientX: 0, clientY: 0, pointerId: 2 });
    await fireEvent.pointerMove(bottomRight, { clientX: 20, clientY: 10, pointerId: 2 });
    expect(changes.at(-1)).toEqual({ left: 0, top: 0, right: 20, bottom: 10 });
  });
  it('still shows the four edge sliders beside the corners', () => {
    render(ExpandOverlay, {
      media: { width: 4000, height: 3000 },
      sides: NO_SIDES,
      onChange: vi.fn(),
    });
    expect(screen.getAllByRole('slider')).toHaveLength(4);
  });
  it('commits (releases the view) when the pointer goes up, not while it moves', async () => {
    const commits: number[] = [];
    const proto = HTMLElement.prototype as unknown as Record<string, unknown>;
    proto.setPointerCapture ??= () => {};
    render(ExpandOverlay, {
      media: { width: 4000, height: 3000 },
      scale: 1,
      sides: NO_SIDES,
      onChange: vi.fn(),
      onCommit: () => commits.push(1),
    });
    const right = screen.getByRole('slider', { name: 'Right edge' });
    await fireEvent.pointerDown(right, { button: 0, clientX: 0, clientY: 0, pointerId: 3 });
    await fireEvent.pointerMove(right, { clientX: 50, clientY: 0, pointerId: 3 });
    expect(commits).toHaveLength(0);
    await fireEvent.pointerUp(right, { pointerId: 3 });
    expect(commits).toHaveLength(1);
  });
  it('draws the new area as four strips round the photo, not as a fill behind a frame', () => {
    render(ExpandOverlay, {
      media: { width: 1000, height: 500 },
      sides: { left: 100, top: 50, right: 200, bottom: 0 },
      onChange: vi.fn(),
    });
    const strips = [...document.querySelectorAll<HTMLElement>('.expand-new')];
    expect(strips.map((strip) => strip.dataset.side)).toEqual(['top', 'right', 'bottom', 'left']);
    const style = (side: string) =>
      document.querySelector<HTMLElement>(`.expand-new[data-side="${side}"]`)!.style;
    // Percent of the photo: top band over the whole new width, side bands beside the photo.
    expect(style('top').cssText).toContain('left: -10%');
    expect(style('top').cssText).toContain('top: -10%');
    expect(style('top').cssText).toContain('width: 130%');
    expect(style('top').cssText).toContain('height: 10%');
    expect(style('left').cssText).toContain('width: 10%');
    expect(style('left').cssText).toContain('height: 100%');
    expect(style('right').cssText).toContain('left: 100%');
    expect(style('right').cssText).toContain('width: 20%');
    expect(style('bottom').cssText).toContain('height: 0%');
  });
});

describe('the store', () => {
  it('starts on Change with an empty Expand prompt', () => {
    expect(get(expandMode)).toBe(false);
    expect(get(expandPrompt)).toBe('');
  });
  it('an empty expansion is no entry, and clearing removes the entry', () => {
    setExpand('p1', NO_SIDES);
    expect(get(expandSides)).toEqual({});
    setExpand('p1', { left: 5, top: 0, right: 0, bottom: 0 });
    clearExpand('p1');
    expect(get(expandSides)).toEqual({});
  });
  it('stores expandShape per mediaId and clears it in clearExpand', () => {
    expect(get(expandShape)).toEqual({});
    expandShape.set({ p1: '1:1', p2: '16:9' });
    clearExpand('p1');
    expect(get(expandShape)).toEqual({ p2: '16:9' });
  });
  it('disables Expand controls and shows tooSmall note for < 64 px photos, and re-syncs clamped input values', async () => {
    const view = render(ExpandSection, {
      media: { width: 48, height: 48 },
      sides: NO_SIDES,
      shape: 'free',
      prompt: '',
      onShape: vi.fn(),
      onSides: vi.fn(),
    });
    expect(screen.getByText('This photo is too small to expand.')).toBeTruthy();
    expect((screen.getByRole('combobox', { name: 'Shape' }) as HTMLSelectElement).disabled).toBe(
      true,
    );
    expect((screen.getByLabelText('Width in pixels') as HTMLInputElement).disabled).toBe(true);

    await view.rerender({
      media: { width: 4000, height: 3000 },
      sides: NO_SIDES,
      shape: 'free',
    });
    const widthInput = screen.getByLabelText('Width in pixels') as HTMLInputElement;
    expect(widthInput.disabled).toBe(false);
    widthInput.value = '500';
    await fireEvent.change(widthInput);
    expect(widthInput.value).toBe('4000');
  });
});
