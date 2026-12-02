// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import PatchBar, { type PatchBarState } from './PatchBar.svelte';
import type { StepChip } from './lib/jobSteps';

afterEach(cleanup);

const original: StepChip = { id: 'original', label: 'Original' };
const done = (): StepChip[] => [
  original,
  { id: 'noise', label: 'Noise', title: 'After Noise · 2.1 s' },
  { id: 'upscale', label: '4×', pressed: true },
];

const bar = () => screen.getByRole('group', { name: 'Preview on photo' });
const status = () => within(bar()).getByRole('status').textContent?.replace(/\s+/g, ' ').trim();
const firstRow = () => bar().querySelector('.patch-bar-line') as HTMLElement;
const controls = (root: HTMLElement) =>
  Array.from(root.querySelectorAll<HTMLElement>('button, [role="button"]'));

describe('PatchBar', () => {
  it('is a group named Preview on photo with a Showing group of chips', () => {
    render(PatchBar, { chips: done() });
    const chips = within(bar()).getByRole('group', { name: 'Step the preview shows' });
    expect(
      within(chips)
        .getAllByRole('button')
        .map((chip) => chip.textContent?.trim()),
    ).toEqual(['Original', 'Noise', '4×']);
    expect(bar().textContent).toContain('Showing');
    expect(within(chips).getByRole('button', { name: 'Original' }).getAttribute('title')).toBe(
      'The photo as it is. Hold M to see it for a moment.',
    );
    expect(within(chips).getByRole('button', { name: 'Noise' }).getAttribute('title')).toBe(
      'After Noise · 2.1 s',
    );
  });

  describe('states', () => {
    it('all done: chips only, no text', () => {
      render(PatchBar, { chips: done(), state: { kind: 'idle' } });
      expect(status()).toBe('');
    });

    it('running with no picture: the step and its seconds, with the activity dot', () => {
      const chips = done();
      chips[2] = { ...chips[2], running: true };
      render(PatchBar, { chips, state: { kind: 'running', text: '4× · 3 s' } });
      expect(status()).toBe('4× · 3 s');
      expect(within(bar()).getByRole('status').querySelector('.activity-dot')).toBeTruthy();
      expect(
        within(bar()).getByRole('button', { name: '4×' }).querySelector('.activity-dot'),
      ).toBeTruthy();
    });

    it('running with an older picture: Out of date comes first', () => {
      render(PatchBar, {
        chips: done(),
        state: { kind: 'running', text: '4× · 3 s' },
        outOfDate: true,
      });
      expect(status()).toBe('Out of date · 4× · 3 s');
    });

    it('waiting for a click: Out of date and the button with the time', async () => {
      const onUpdate = vi.fn();
      render(PatchBar, {
        chips: done(),
        state: { kind: 'waiting', seconds: 12 },
        outOfDate: true,
        onUpdate,
      });
      expect(status()).toBe('Out of date Update preview · about 10 s');
      await fireEvent.click(screen.getByRole('button', { name: 'Update preview · about 10 s' }));
      expect(onUpdate).toHaveBeenCalledTimes(1);
    });

    it('a long wait reads as minutes, not as 320 s', () => {
      render(PatchBar, { chips: done(), state: { kind: 'waiting', seconds: 320 } });
      expect(status()).toBe('Update preview · about 5:20');
    });

    it('waiting with no kept picture and no time: only the button', () => {
      render(PatchBar, { chips: done(), state: { kind: 'waiting', seconds: 0 } });
      expect(status()).toBe('Update preview');
    });

    it('model missing: the chip has the arrow and the button names the size', async () => {
      const onDownload = vi.fn();
      const chips = done();
      chips[1] = {
        id: 'noise',
        label: 'Noise',
        missing: true,
        title: 'RealPLKSR Denoise is not downloaded.',
      };
      render(PatchBar, { chips, state: { kind: 'missing', size: '30 MB' }, onDownload });
      expect(status()).toBe('Download 30 MB and preview');
      expect(screen.getByRole('button', { name: /Noise/ }).textContent?.trim()).toMatch(
        /^↓\s*Noise$/,
      );
      await fireEvent.click(screen.getByRole('button', { name: 'Download 30 MB and preview' }));
      expect(onDownload).toHaveBeenCalledTimes(1);
    });

    it('model missing with no size known', () => {
      render(PatchBar, { chips: done(), state: { kind: 'missing', size: '' } });
      expect(status()).toBe('Download and preview');
    });

    it('needs a file: the name; Open Enhance only on the Viewer page', async () => {
      const onOpenEnhance = vi.fn();
      render(PatchBar, {
        chips: [original, { id: 'noise', label: 'Noise' }],
        state: { kind: 'needsFile', name: 'Noise', openEnhance: false },
        onOpenEnhance,
      });
      expect(status()).toBe('Noise needs your file');
      expect(screen.queryByRole('button', { name: 'Open Enhance' })).toBeNull();
      cleanup();
      render(PatchBar, {
        chips: [original, { id: 'noise', label: 'Noise' }],
        state: { kind: 'needsFile', name: 'Noise', openEnhance: true },
        onOpenEnhance,
      });
      expect(status()).toBe('Noise needs your file Open Enhance');
      await fireEvent.click(screen.getByRole('button', { name: 'Open Enhance' }));
      expect(onOpenEnhance).toHaveBeenCalledTimes(1);
    });

    it('failed: the message in the title and Try again', async () => {
      const onRetry = vi.fn();
      render(PatchBar, {
        chips: [original],
        state: { kind: 'failed', error: 'Out of memory' },
        onRetry,
      });
      expect(status()).toBe('Preview failed. Try again');
      expect(screen.getByText('Preview failed.').getAttribute('title')).toBe('Out of memory');
      await fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
      expect(onRetry).toHaveBeenCalledTimes(1);
    });

    it('nothing to run: the panel`s own line, only Original', () => {
      render(PatchBar, {
        chips: [original],
        state: {
          kind: 'empty',
          reason: 'Nothing to run. Pick what to fix, or choose a larger size.',
        },
      });
      expect(status()).toBe('Nothing to run. Pick what to fix, or choose a larger size.');
      expect(within(bar()).getAllByRole('button', { name: 'Original' })).toHaveLength(1);
    });

    it('loading the photo: only Original and no text', () => {
      render(PatchBar, { chips: [original], state: { kind: 'idle' } });
      expect(status()).toBe('');
      expect(screen.getByRole('button', { name: 'Original' })).toBeTruthy();
    });

    it('cannot be shown: the chip is disabled and struck through, its reason in the title', () => {
      render(PatchBar, {
        chips: [
          original,
          {
            id: 'cutout',
            label: 'Background',
            skipped: true,
            disabled: true,
            title: 'This step changes transparency, which the preview cannot show.',
          },
        ],
      });
      const chip = screen.getByRole('button', { name: 'Background' }) as HTMLButtonElement;
      expect(chip.disabled).toBe(true);
      expect(chip.classList.contains('skipped')).toBe(true);
      expect(chip.getAttribute('title')).toContain('transparency');
    });

    it('square off screen: Inside the square comes before the chips', () => {
      render(PatchBar, { chips: done(), insideSquare: true });
      const note = within(bar()).getByText('Inside the square');
      const chips = within(bar()).getByRole('group', { name: 'Step the preview shows' });
      expect(note.compareDocumentPosition(chips) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      cleanup();
      render(PatchBar, { chips: done(), insideSquare: false });
      expect(screen.queryByText('Inside the square')).toBeNull();
    });
  });

  describe('first row', () => {
    const everyState: [string, Partial<{ state: PatchBarState; backTo: string }>][] = [
      ['idle', { state: { kind: 'idle' } }],
      ['running', { state: { kind: 'running', text: '4× · 3 s' } }],
      ['waiting', { state: { kind: 'waiting', seconds: 12 } }],
      ['missing', { state: { kind: 'missing', size: '30 MB' } }],
      ['needs a file', { state: { kind: 'needsFile', name: 'Noise', openEnhance: true } }],
      ['failed', { state: { kind: 'failed', error: '' } }],
      ['empty', { state: { kind: 'empty', reason: 'Nothing to run.' } }],
      ['back to a row', { state: { kind: 'idle' }, backTo: 'Noise' }],
    ];
    for (const [name, props] of everyState) {
      it(`✕ and ? are the last two controls of the first row: ${name}`, () => {
        render(PatchBar, { chips: done(), compare: null, ...props });
        const row = controls(firstRow());
        const [help, close] = row.slice(-2);
        expect(help.getAttribute('aria-label')).toBe('About Preview on photo');
        expect(close.getAttribute('aria-label')).toBe('Close preview');
      });
    }

    it('is the same with a comparison below: the second row has no ✕ or ?', () => {
      render(PatchBar, {
        chips: done(),
        compare: { label: 'Noise model', aName: 'A1', bName: 'B1', side: 'b', bReady: true },
      });
      const row = controls(firstRow());
      expect(row.at(-1)?.getAttribute('aria-label')).toBe('Close preview');
      expect(row.at(-2)?.getAttribute('aria-label')).toBe('About Preview on photo');
      const second = bar().querySelector('.patch-bar-compare') as HTMLElement;
      expect(second.querySelector('[aria-label="Close preview"]')).toBeNull();
    });

    it('Tab order: chips, the state button, Show square, Back to, then ? and ✕', () => {
      render(PatchBar, {
        chips: done(),
        state: { kind: 'waiting', seconds: 12 },
        backTo: 'Noise',
      });
      expect(
        controls(firstRow()).map(
          (control) => control.getAttribute('aria-label') ?? control.textContent?.trim(),
        ),
      ).toEqual([
        'Original',
        'Noise',
        '4×',
        'Update preview · about 10 s',
        'Show square',
        'Back to Noise',
        'About Preview on photo',
        'Close preview',
      ]);
    });
  });

  describe('controls', () => {
    it('the close control is named, titled and calls onClose', async () => {
      const onClose = vi.fn();
      render(PatchBar, { chips: done(), onClose });
      const close = screen.getByRole('button', { name: 'Close preview' });
      expect(close.textContent?.trim()).toBe('✕');
      expect(close.getAttribute('title')).toBe('Close (Esc)');
      await fireEvent.click(close);
      expect(onClose).toHaveBeenCalledTimes(1);
    });

    it('the tip carries the label and the text', () => {
      render(PatchBar, { chips: done() });
      const tip = screen.getByRole('button', { name: 'About Preview on photo' });
      expect(tip).toBeTruthy();
      expect(bar().textContent).toContain('Click the photo to move the square.');
      expect(bar().textContent).toContain('press Esc.');
    });

    it('a chip press calls onPick with its id', async () => {
      const onPick = vi.fn();
      render(PatchBar, { chips: done(), onPick });
      await fireEvent.click(screen.getByRole('button', { name: 'Noise' }));
      expect(onPick).toHaveBeenCalledWith('noise');
    });

    it('Zoom to names the percent it reaches and calls onZoomTo; it is absent without one', async () => {
      const onZoomTo = vi.fn();
      render(PatchBar, { chips: done(), zoomTo: 800, onZoomTo });
      const button = screen.getByRole('button', { name: 'Zoom to 800%' });
      await fireEvent.click(button);
      expect(onZoomTo).toHaveBeenCalledTimes(1);
      // After Show square, before ? and ✕.
      expect(
        controls(firstRow()).map(
          (control) => control.getAttribute('aria-label') ?? control.textContent?.trim(),
        ),
      ).toEqual([
        'Original',
        'Noise',
        '4×',
        'Show square',
        'Zoom to 800%',
        'About Preview on photo',
        'Close preview',
      ]);
      cleanup();
      render(PatchBar, { chips: done(), zoomTo: null });
      expect(screen.queryByRole('button', { name: /^Zoom to/ })).toBeNull();
    });

    it('Show square has its title and calls onShowSquare', async () => {
      const onShowSquare = vi.fn();
      render(PatchBar, { chips: done(), onShowSquare });
      const button = screen.getByRole('button', { name: 'Show square' });
      expect(button.getAttribute('title')).toBe('Brings the square into view. Arrow keys move it.');
      await fireEvent.click(button);
      expect(onShowSquare).toHaveBeenCalledTimes(1);
    });

    it('arrow keys on Show square call onMove, on a chip they do not', async () => {
      const onMove = vi.fn();
      render(PatchBar, { chips: done(), onMove });
      const square = screen.getByRole('button', { name: 'Show square' });
      await fireEvent.keyDown(square, { key: 'ArrowRight' });
      await fireEvent.keyDown(square, { key: 'ArrowDown', shiftKey: true });
      expect(onMove.mock.calls).toEqual([
        ['ArrowRight', false],
        ['ArrowDown', true],
      ]);
      onMove.mockClear();
      for (const chip of ['Original', 'Noise', '4×']) {
        await fireEvent.keyDown(screen.getByRole('button', { name: chip }), { key: 'ArrowRight' });
      }
      await fireEvent.keyDown(square, { key: 'Enter' });
      expect(onMove).not.toHaveBeenCalled();
    });

    it('Back to names the row and calls onBack; it is absent without one', async () => {
      const onBack = vi.fn();
      render(PatchBar, { chips: done(), backTo: 'Upscaler', onBack });
      await fireEvent.click(screen.getByRole('button', { name: 'Back to Upscaler' }));
      expect(onBack).toHaveBeenCalledTimes(1);
      cleanup();
      render(PatchBar, { chips: done() });
      expect(screen.queryByRole('button', { name: /^Back to/ })).toBeNull();
    });
  });

  describe('two models', () => {
    const compare = {
      label: 'Noise model',
      aName: 'RealPLKSR Denoise',
      bName: 'SCUNet Color',
      side: 'b' as const,
      bReady: true,
    };

    it('shows the label, A and B with the pressed side, and Use B and Keep A', async () => {
      const onSide = vi.fn();
      const onUseB = vi.fn();
      const onKeepA = vi.fn();
      render(PatchBar, { chips: done(), compare, onSide, onUseB, onKeepA });
      expect(bar().textContent).toContain('Noise model');
      const switcher = within(bar()).getByRole('group', { name: 'Compare models' });
      expect(switcher.getAttribute('title')).toBe('Press X to flip');
      const [a, b] = within(switcher).getAllByRole('button');
      expect(a.textContent?.replace(/\s+/g, ' ').trim()).toBe('A RealPLKSR Denoise');
      expect(b.textContent?.replace(/\s+/g, ' ').trim()).toBe('B SCUNet Color');
      expect(a.getAttribute('aria-pressed')).toBe('false');
      expect(b.getAttribute('aria-pressed')).toBe('true');
      await fireEvent.click(a);
      expect(onSide).toHaveBeenCalledWith('a');
      await fireEvent.click(screen.getByRole('button', { name: 'Use B' }));
      await fireEvent.click(screen.getByRole('button', { name: 'Keep A' }));
      expect(onUseB).toHaveBeenCalledTimes(1);
      expect(onKeepA).toHaveBeenCalledTimes(1);
      expect(screen.queryByRole('button', { name: 'Done' })).toBeNull();
    });

    it('Use B is disabled until B is ready', async () => {
      const onUseB = vi.fn();
      render(PatchBar, { chips: done(), compare: { ...compare, bReady: false }, onUseB });
      const use = screen.getByRole('button', { name: 'Use B' }) as HTMLButtonElement;
      expect(use.disabled).toBe(true);
      await userEvent.setup().click(use);
      expect(onUseB).not.toHaveBeenCalled();
      expect((screen.getByRole('button', { name: 'Keep A' }) as HTMLButtonElement).disabled).toBe(
        false,
      );
      cleanup();
      render(PatchBar, { chips: done(), compare, onUseB });
      expect((screen.getByRole('button', { name: 'Use B' }) as HTMLButtonElement).disabled).toBe(
        false,
      );
    });

    it('the label is Upscaler for the size step', () => {
      render(PatchBar, { chips: done(), compare: { ...compare, label: 'Upscaler' } });
      expect(bar().textContent).toContain('Upscaler');
    });

    it('the bar tip does not mention Plan for a model comparison', () => {
      render(PatchBar, { chips: done(), compare });
      expect(bar().textContent).not.toContain('Plan flips between');
    });
  });

  describe('Plan row (W3.10 - W3.12)', () => {
    const planCompare = {
      label: 'Plan',
      groupLabel: 'Compare plans',
      aName: 'As set',
      bName: 'Suggested',
      side: 'b' as const,
      bReady: true,
      useTitle: 'Uses the suggestion: Tick Noise · NAFNet SIDD Width64 · Full',
      keepTitle: 'Closes the comparison and changes nothing',
      tip: 'Plan flips between your settings and the suggested ones; X flips too.',
    };

    it('the row reads Plan, A As set, B Suggested, and adds the Plan tip sentence', () => {
      render(PatchBar, { chips: done(), compare: planCompare });
      expect(bar().textContent).toContain('Plan');
      const switcher = within(bar()).getByRole('group', { name: 'Compare plans' });
      expect(switcher.getAttribute('title')).toBe('Press X to flip');
      const [a, b] = within(switcher).getAllByRole('button');
      expect(a.textContent?.replace(/\s+/g, ' ').trim()).toBe('A As set');
      expect(b.textContent?.replace(/\s+/g, ' ').trim()).toBe('B Suggested');
      expect(screen.getByRole('button', { name: 'Use B' }).getAttribute('title')).toBe(
        'Uses the suggestion: Tick Noise · NAFNet SIDD Width64 · Full',
      );
      expect(screen.getByRole('button', { name: 'Keep A' }).getAttribute('title')).toBe(
        'Closes the comparison and changes nothing',
      );
      expect(bar().textContent).toContain(
        'Plan flips between your settings and the suggested ones; X flips too.',
      );
    });

    it('marked sides read not complete with their mark title, and disabled Use B explains why', () => {
      render(PatchBar, {
        chips: done(),
        compare: {
          ...planCompare,
          bReady: false,
          aMark: 'Made with earlier settings.',
          bMark: 'NAFNet SIDD Width64 is not downloaded.',
        },
      });
      const switcher = within(bar()).getByRole('group', { name: 'Compare plans' });
      const [a, b] = within(switcher).getAllByRole('button');
      expect(a.textContent?.replace(/\s+/g, ' ').trim()).toBe('A As set · not complete');
      expect(a.getAttribute('title')).toBe('Made with earlier settings.');
      expect(b.textContent?.replace(/\s+/g, ' ').trim()).toBe('B Suggested · not complete');
      expect(b.getAttribute('title')).toBe('NAFNet SIDD Width64 is not downloaded.');
      const useB = screen.getByRole('button', { name: 'Use B' }) as HTMLButtonElement;
      expect(useB.disabled).toBe(true);
      expect(useB.title).toBe('Available when both sides show their last step.');
      expect((screen.getByRole('button', { name: 'Keep A' }) as HTMLButtonElement).disabled).toBe(
        false,
      );
    });

    it('another failure on Use B shows Could not use the suggestion. with Try again in the row', async () => {
      const onUseB = vi.fn();
      render(PatchBar, {
        chips: done(),
        compare: { ...planCompare, error: 'The settings file is locked.' },
        onUseB,
      });
      const row = bar().querySelector('.patch-bar-compare') as HTMLElement;
      const err = within(row).getByText('Could not use the suggestion.');
      expect(err.getAttribute('title')).toBe('The settings file is locked.');
      await fireEvent.click(within(row).getByRole('button', { name: 'Try again' }));
      expect(onUseB).toHaveBeenCalledTimes(1);
    });

    it('groups the Plan label with an opaque step-chips-row track like the Showing row', () => {
      render(PatchBar, { chips: done(), compare: planCompare });
      const row = bar().querySelector('.patch-bar-compare') as HTMLElement;
      const chipsGroup = row.querySelector('.step-chips') as HTMLElement | null;
      expect(chipsGroup).not.toBeNull();
      expect(chipsGroup?.querySelector('.step-chips-label')?.textContent).toBe('Plan');
      const track = chipsGroup?.querySelector('.step-chips-row') as HTMLElement | null;
      expect(track).not.toBeNull();
      expect(track?.getAttribute('aria-label')).toBe('Compare plans');
      expect(within(track!).getAllByRole('button')).toHaveLength(2);
    });
  });
});
