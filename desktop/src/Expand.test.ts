// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/svelte';
import { get } from 'svelte/store';
import { tick } from 'svelte';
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

describe('round 2: the bar and the overlay finish the spec', () => {
  it('shows the hint line while nothing is added and drops it with the first change', async () => {
    const { rerender } = render(ExpandBar, {
      media: { width: 4000, height: 3000 },
      sides: NO_SIDES,
      shape: 'free',
      onShape: vi.fn(),
      onSides: vi.fn(),
      onDone: vi.fn(),
    });
    expect(screen.getByText('Drag an edge outward, or choose a shape.')).toBeTruthy();
    await rerender({ sides: { left: 40, top: 0, right: 0, bottom: 0 } });
    expect(screen.queryByText('Drag an edge outward, or choose a shape.')).toBeNull();
  });
  it('speaks the hint in German with du', () => {
    setLocalePreference('de');
    render(ExpandBar, {
      media: { width: 4000, height: 3000 },
      sides: NO_SIDES,
      shape: 'free',
      onShape: vi.fn(),
      onSides: vi.fn(),
      onDone: vi.fn(),
    });
    expect(screen.getByText('Ziehe eine Kante nach außen oder wähle ein Format.')).toBeTruthy();
  });
  it('announces the new size politely and only after the numbers stopped changing', async () => {
    vi.useFakeTimers();
    try {
      const { rerender } = render(ExpandBar, {
        media: { width: 4000, height: 3000 },
        sides: NO_SIDES,
        shape: 'free',
        onShape: vi.fn(),
        onSides: vi.fn(),
        onDone: vi.fn(),
      });
      const live = document.querySelector('[role="status"][aria-live="polite"]')!;
      expect(live.textContent?.trim()).toBe('');
      await rerender({ sides: { left: 100, top: 0, right: 0, bottom: 0 } });
      vi.advanceTimersByTime(300);
      await rerender({ sides: { left: 200, top: 0, right: 0, bottom: 0 } });
      vi.advanceTimersByTime(300);
      expect(live.textContent?.trim()).toBe('');
      vi.advanceTimersByTime(200);
      await tick();
      expect(live.textContent?.trim()).toBe('New size 4,200 × 3,000 pixels');
    } finally {
      vi.useRealTimers();
    }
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
});

describe('round 2: the composer words', () => {
  const withRef = [
    { id: 'r1', name: 'r.png', status: 'ready', width: 10, height: 10, preview_data_url: '' },
  ] as unknown as import('./lib/types').EditReference[];
  it('asks for an optional prompt with its own placeholder while an expand is set', () => {
    setExpand('p1', { left: 100, top: 0, right: 0, bottom: 0 });
    render(EditComposer, {
      value: '',
      features: ['edit_mask', 'edit_expand', 'edit_references'],
      model: klein,
      photo,
      labsExpand: true,
      limit: 3,
    });
    const field = screen.getByLabelText('What to change') as HTMLTextAreaElement;
    expect(field.placeholder).toBe(
      'Optional: what the new area should show, such as “more sky and open water”.',
    );
  });
  it('keeps the ordinary placeholder without an expand', () => {
    render(EditComposer, {
      value: '',
      features: ['edit_mask', 'edit_expand'],
      model: klein,
      photo,
      labsExpand: true,
    });
    const field = screen.getByLabelText('What to change') as HTMLTextAreaElement;
    expect(field.placeholder).not.toMatch(/Optional/);
  });
  it('says Expand uses no references, with Remove them, and turns the Reference tool off', async () => {
    setExpand('p1', { left: 100, top: 0, right: 0, bottom: 0 });
    const removed: string[][] = [];
    render(EditComposer, {
      value: '',
      features: ['edit_mask', 'edit_expand', 'edit_references'],
      model: klein,
      photo,
      labsExpand: true,
      limit: 3,
      references: withRef,
      removeReferences: (ids: string[]) => removed.push(ids),
    });
    expect(screen.getByText('Expand uses no references.')).toBeTruthy();
    await fireEvent.click(screen.getByText('Remove them'));
    expect(removed).toEqual([['r1']]);
    const add = screen.getByLabelText(/reference/i, { selector: 'button.composer-tool' });
    expect((add as HTMLButtonElement).disabled).toBe(true);
    expect(add.getAttribute('title')).toBe('Expand uses the photo only');
  });
  it('turns Paint mask off with a reason while the bar is open', () => {
    openExpand('p1');
    render(EditComposer, {
      value: '',
      features: ['edit_mask', 'edit_expand'],
      model: klein,
      photo,
      labsExpand: true,
    });
    const paint = screen.getByText('Paint mask…').closest('button') as HTMLButtonElement;
    expect(paint.disabled).toBe(true);
    expect(paint.title).toBe('Finish expanding to paint a mask');
  });
  it('speaks German for the placeholder and the references line', () => {
    setLocalePreference('de');
    setExpand('p1', { left: 100, top: 0, right: 0, bottom: 0 });
    render(EditComposer, {
      value: '',
      features: ['edit_mask', 'edit_expand', 'edit_references'],
      model: klein,
      photo,
      labsExpand: true,
      limit: 3,
      references: withRef,
    });
    expect(screen.getByText('„Erweitern“ nutzt keine Referenzbilder.')).toBeTruthy();
    const field = screen.getByLabelText('Änderung') as HTMLTextAreaElement;
    expect(field.placeholder).toContain('Optional: was der neue Bereich zeigen soll');
  });
});

describe('round 2: the new area never covers the photo', () => {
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

describe('round 3: the new area without LocalSR Photo S', () => {
  const props = {
    media: { width: 4000, height: 3000 },
    shape: 'free' as const,
    onShape: vi.fn(),
    onSides: vi.fn(),
    onDone: vi.fn(),
  };
  const line = 'New area enlarged with bicubic; install Photo S for a sharper fill.';
  it('says so once an expansion is set, and not while the start hint shows', async () => {
    const { rerender } = render(ExpandBar, { ...props, sides: NO_SIDES, photoModelMissing: true });
    expect(screen.queryByText(line)).toBeNull();
    await rerender({ sides: { left: 40, top: 0, right: 0, bottom: 0 } });
    expect(screen.getByText(line)).toBeTruthy();
  });
  it('says nothing when Photo S is installed', () => {
    render(ExpandBar, { ...props, sides: { left: 40, top: 0, right: 0, bottom: 0 } });
    expect(screen.queryByText(line)).toBeNull();
  });
  it('speaks German with du and ß, and Chinese', () => {
    setLocalePreference('de');
    const sides = { left: 40, top: 0, right: 0, bottom: 0 };
    render(ExpandBar, { ...props, sides, photoModelMissing: true });
    expect(
      screen.getByText(
        'Der neue Bereich wird bikubisch vergrößert; installiere Photo S für eine schärfere Füllung.',
      ),
    ).toBeTruthy();
    cleanup();
    setLocalePreference('zh-CN');
    render(ExpandBar, { ...props, sides, photoModelMissing: true });
    expect(
      screen.getByText('新区域以双三次插值放大；安装 Photo S 可获得更清晰的填充。'),
    ).toBeTruthy();
  });
});

describe('the cap hint', () => {
  const props = {
    media: { width: 4000, height: 3000 },
    shape: 'free' as const,
    onShape: vi.fn(),
    onSides: vi.fn(),
    onDone: vi.fn(),
  };
  const line = "Limit reached: Expand adds at most half the photo's size on each side.";
  it('shows once a side reaches half the photo, replacing the other hints, and goes again', async () => {
    const { rerender } = render(ExpandBar, {
      ...props,
      sides: { left: 1999, top: 0, right: 0, bottom: 0 },
      photoModelMissing: true,
    });
    expect(screen.queryByText(line)).toBeNull();
    await rerender({ sides: { left: 2000, top: 0, right: 0, bottom: 0 } });
    expect(screen.getByText(line)).toBeTruthy();
    expect(screen.queryByText(/install Photo S/)).toBeNull();
    await rerender({ sides: { left: 0, top: 1500, right: 0, bottom: 0 } });
    expect(screen.getByText(line)).toBeTruthy();
    await rerender({ sides: { left: 100, top: 0, right: 0, bottom: 0 } });
    expect(screen.queryByText(line)).toBeNull();
  });
  it('shows after a typed size beyond the range was cut to the limit', async () => {
    const onSides = vi.fn();
    render(ExpandBar, { ...props, onSides, sides: NO_SIDES });
    const width = screen.getByLabelText('Width in pixels') as HTMLInputElement;
    await fireEvent.input(width, { target: { value: '99999' } });
    await fireEvent.change(width);
    cleanup();
    render(ExpandBar, { ...props, sides: onSides.mock.calls.at(-1)![0] as Sides });
    expect(screen.getByText(line)).toBeTruthy();
  });
  it('speaks German with du and ß, and Chinese', () => {
    const sides = { left: 2000, top: 0, right: 0, bottom: 0 };
    setLocalePreference('de');
    render(ExpandBar, { ...props, sides });
    expect(
      screen.getByText(
        'Grenze erreicht: Auf jeder Seite kommt höchstens die Hälfte der Fotogröße dazu.',
      ),
    ).toBeTruthy();
    cleanup();
    setLocalePreference('zh-CN');
    render(ExpandBar, { ...props, sides });
    expect(screen.getByText('已达上限：每一边最多扩展照片尺寸的一半。')).toBeTruthy();
  });
});
