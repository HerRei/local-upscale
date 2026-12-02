// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import PaintBar from './PaintBar.svelte';
import { brushModes } from './lib/maskPaint';

afterEach(cleanup);

const props = (name: string, tip: string) => ({
  name,
  tip,
  mode: 'paint' as const,
  size: 24,
  limits: { min: 2, max: 300 },
  onMode: vi.fn(),
  onSize: vi.fn(),
  onUndo: vi.fn(),
  onClear: vi.fn(),
  onDone: vi.fn(),
});

describe('PaintBar', () => {
  it("is named after what is painted, and its tip is the target's", () => {
    render(PaintBar, props('Noise: area', 'Paint where Noise should work.'));
    expect(screen.getByRole('toolbar', { name: 'Noise: area' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'About Noise: area' })).toBeTruthy();
    expect(document.getElementById('help-noise-area')?.textContent).toBe(
      'Paint where Noise should work.',
    );
  });

  it('keeps the controls every target has', () => {
    render(PaintBar, props('Dust & scratches', 'x'));
    for (const name of ['Paint', 'Erase', 'Undo', 'Clear', 'Done']) {
      expect(
        screen.getByRole(name === 'Paint' || name === 'Erase' ? 'radio' : 'button', { name }),
      ).toBeTruthy();
    }
    expect(screen.getByRole('slider', { name: 'Brush size' })).toBeTruthy();
  });

  it('has Invert only for the area of a step, and it swaps painted and unpainted', async () => {
    const user = userEvent.setup();
    render(PaintBar, props('Dust & scratches', 'x'));
    expect(screen.queryByRole('button', { name: 'Invert' })).toBeNull();
    cleanup();
    const onInvert = vi.fn();
    render(PaintBar, { ...props('Noise: area', 'x'), onInvert });
    const invert = screen.getByRole('button', { name: 'Invert' }) as HTMLButtonElement;
    expect(invert.title).toBe('Swap painted and unpainted');
    await user.click(invert);
    expect(onInvert).toHaveBeenCalledTimes(1);
    cleanup();
    render(PaintBar, { ...props('Noise: area', 'x'), onInvert, canInvert: false });
    expect((screen.getByRole('button', { name: 'Invert' }) as HTMLButtonElement).disabled).toBe(
      true,
    );
  });

  it('shows Preview only when offered and disables it with previewBlocked', async () => {
    const user = userEvent.setup();
    render(PaintBar, props('Dust & scratches', 'x'));
    expect(screen.queryByRole('button', { name: 'Preview' })).toBeNull();
    cleanup();
    const onPreview = vi.fn();
    render(PaintBar, {
      ...props('Remove objects', 'x'),
      onPreview,
      previewBlocked: 'Paint over something first.',
    });
    const blocked = screen.getByRole('button', { name: 'Preview' }) as HTMLButtonElement;
    expect(blocked.disabled).toBe(true);
    expect(blocked.title).toBe('Paint over something first.');
    cleanup();
    render(PaintBar, { ...props('Remove objects', 'x'), onPreview });
    const button = screen.getByRole('button', { name: 'Preview' }) as HTMLButtonElement;
    expect(button.disabled).toBe(false);
    expect(button.title).toBe('Ends painting and shows the fill on the photo');
    await user.click(button);
    expect(onPreview).toHaveBeenCalledTimes(1);
  });

  it('offers Text, Not text and Erase for text and Paint and Erase for the others', async () => {
    const user = userEvent.setup();
    const base = props('Text', 'x');
    const view = render(PaintBar, { ...base, modes: brushModes({ kind: 'text' }) });
    for (const label of ['Text', 'Not text', 'Erase']) {
      expect(screen.getByRole('radio', { name: label })).toBeTruthy();
    }
    expect(screen.queryByRole('button', { name: 'Invert' })).toBeNull();
    await user.click(screen.getByRole('radio', { name: 'Not text' }));
    expect(base.onMode).toHaveBeenCalledWith('exclude');
    await view.rerender({ ...base, mode: 'exclude', modes: brushModes({ kind: 'text' }) });
    await user.keyboard('{ArrowRight}');
    expect(base.onMode).toHaveBeenCalledWith('erase');
  });
});
