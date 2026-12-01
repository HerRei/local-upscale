// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import PaintBar from './PaintBar.svelte';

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
});
