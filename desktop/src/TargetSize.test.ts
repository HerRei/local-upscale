// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { tick } from 'svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import TargetSize from './TargetSize.svelte';
import { formatLimitSentence } from './lib/targetSize';
import type { TargetSizeSetting } from './lib/types';

afterEach(cleanup);

function props(
  setting: TargetSizeSetting,
  extra: { photos?: [number, number][]; format?: string } = {},
) {
  return {
    setting,
    format: extra.format ?? 'png',
    photos: extra.photos ?? [],
    commit: vi.fn(),
  };
}

const edge = (pixels: number): TargetSizeSetting => ({ kind: 'long_edge', pixels });
const field = (name: string) => screen.getByRole('textbox', { name }) as HTMLInputElement;
const status = () => screen.getByRole('status').textContent?.trim();

describe('TargetSize, in pixels', () => {
  it('lists the four kinds and focuses the number', async () => {
    render(TargetSize, props(edge(3000)));
    const kind = screen.getByRole('combobox', { name: 'Kind of size' }) as HTMLSelectElement;
    expect(Array.from(kind.options).map((option) => option.textContent)).toEqual([
      'Long edge',
      'Width',
      'Height',
      'Print size',
    ]);
    expect(kind.value).toBe('long_edge');
    expect(screen.getByText('Size')).toBeTruthy();
    expect(screen.getByText('px')).toBeTruthy();
    expect(field('Long edge').value).toBe('3000');
    await waitFor(() => expect(document.activeElement).toBe(field('Long edge')));
    expect(field('Pixels per inch').value).toBe('');
    expect(screen.getByText('PPI').getAttribute('for')).toBe('size-ppi');
  });

  it('says the size and the scale for one photo, and resize only under 5 %', () => {
    const view = render(TargetSize, props(edge(9600), { photos: [[3000, 2000]] }));
    expect(status()).toBe('9600 × 6400 px · ×3.2');
    view.unmount();
    render(TargetSize, props(edge(3100), { photos: [[3000, 2000]] }));
    expect(status()).toBe('3100 × 2067 px · resize only');
  });

  it('says nothing for a size in pixels with no photo or several', () => {
    const none = render(TargetSize, props(edge(3000)));
    expect(status()).toBe('');
    none.unmount();
    render(
      TargetSize,
      props(edge(3000), {
        photos: [
          [3000, 2000],
          [1000, 1000],
        ],
      }),
    );
    expect(status()).toBe('');
  });

  it('Enter stores the number, and a field is not taken per key', async () => {
    const user = userEvent.setup();
    const start = props(edge(3000));
    render(TargetSize, start);
    await user.clear(field('Long edge'));
    await user.type(field('Long edge'), '4000');
    expect(start.commit).not.toHaveBeenCalled();
    await user.keyboard('{Enter}');
    expect(start.commit).toHaveBeenCalledTimes(1);
    expect(start.commit).toHaveBeenLastCalledWith({ kind: 'long_edge', pixels: 4000 });
  });

  it('leaving the field stores it too', async () => {
    const user = userEvent.setup();
    const start = props(edge(3000));
    render(TargetSize, start);
    await user.clear(field('Long edge'));
    await user.type(field('Long edge'), '5000');
    await user.tab();
    expect(start.commit).toHaveBeenLastCalledWith({ kind: 'long_edge', pixels: 5000 });
  });

  it('Esc puts the saved value back first, and then closes (it reaches the popover)', async () => {
    const user = userEvent.setup();
    const start = props(edge(3000));
    render(TargetSize, start);
    await user.clear(field('Long edge'));
    await user.type(field('Long edge'), '999');
    const seen = vi.fn();
    window.addEventListener('keydown', seen);
    await user.keyboard('{Escape}');
    expect(field('Long edge').value).toBe('3000');
    expect(start.commit).not.toHaveBeenCalled();
    // That Escape was the field's: it did not reach the popover.
    expect(seen).not.toHaveBeenCalled();
    await user.keyboard('{Escape}');
    expect(seen).toHaveBeenCalledTimes(1);
    window.removeEventListener('keydown', seen);
  });

  it('an invalid number is not stored and says why', async () => {
    const user = userEvent.setup();
    const start = props(edge(3000));
    render(TargetSize, start);
    await user.clear(field('Long edge'));
    await user.type(field('Long edge'), '0');
    await user.keyboard('{Enter}');
    expect(start.commit).not.toHaveBeenCalled();
    expect(field('Long edge').value).toBe('0');
    expect(field('Long edge').getAttribute('aria-invalid')).toBe('true');
    expect(status()).toBe('The size must be from 1 to 65535 pixels.');
    expect(screen.getByRole('status').classList.contains('inline-warning')).toBe(true);
    // Words are refused the same way, and a valid number clears it.
    await user.clear(field('Long edge'));
    await user.type(field('Long edge'), 'abc{Enter}');
    expect(start.commit).not.toHaveBeenCalled();
    await user.clear(field('Long edge'));
    await user.type(field('Long edge'), '2500{Enter}');
    expect(start.commit).toHaveBeenLastCalledWith({ kind: 'long_edge', pixels: 2500 });
    expect(field('Long edge').getAttribute('aria-invalid')).toBeNull();
  });

  it('a size the format cannot store is not stored', async () => {
    const user = userEvent.setup();
    const start = props(edge(3000), { format: 'webp' });
    render(TargetSize, start);
    await user.clear(field('Long edge'));
    await user.type(field('Long edge'), '20000{Enter}');
    expect(start.commit).not.toHaveBeenCalled();
    expect(status()).toBe(formatLimitSentence('webp'));
    expect(field('Long edge').getAttribute('aria-invalid')).toBe('true');
  });

  it('more than 16 times the photo is refused with the photo’s own reason', async () => {
    const user = userEvent.setup();
    const start = props(edge(3000), { photos: [[2000, 1000]] });
    render(TargetSize, start);
    await user.clear(field('Long edge'));
    await user.type(field('Long edge'), '40000{Enter}');
    expect(start.commit).not.toHaveBeenCalled();
    expect(status()).toContain('times the photo');
  });

  it('a size above the model’s scale is no error', async () => {
    const user = userEvent.setup();
    const start = props(edge(3000), { photos: [[1000, 667]] });
    render(TargetSize, start);
    await user.clear(field('Long edge'));
    await user.type(field('Long edge'), '9000{Enter}');
    expect(start.commit).toHaveBeenLastCalledWith({ kind: 'long_edge', pixels: 9000 });
  });

  it('a PPI is written with the pixels, and an empty one means none', async () => {
    const user = userEvent.setup();
    const start = props(edge(3000));
    const view = render(TargetSize, start);
    await user.type(field('Pixels per inch'), '300{Enter}');
    expect(start.commit).toHaveBeenLastCalledWith({ kind: 'long_edge', pixels: 3000, ppi: 300 });
    view.unmount();
    const second = props({ kind: 'long_edge', pixels: 3000, ppi: 300 });
    render(TargetSize, second);
    await user.clear(field('Pixels per inch'));
    await user.keyboard('{Enter}');
    const written = second.commit.mock.calls.at(-1)![0] as TargetSizeSetting;
    expect(written.pixels).toBe(3000);
    expect(written.ppi ?? null).toBeNull();
  });

  it('a typed size applies after a pause, without blur', async () => {
    vi.useFakeTimers();
    try {
      const start = props(edge(3000));
      render(TargetSize, start);
      const input = field('Long edge');
      await fireEvent.input(input, { target: { value: '4500' } });
      vi.advanceTimersByTime(399);
      expect(start.commit).not.toHaveBeenCalled();
      vi.advanceTimersByTime(1);
      expect(start.commit).toHaveBeenCalledTimes(1);
      expect(start.commit).toHaveBeenLastCalledWith({ kind: 'long_edge', pixels: 4500 });

      await fireEvent.input(input, { target: { value: '0' } });
      vi.advanceTimersByTime(400);
      await tick();
      expect(start.commit).toHaveBeenCalledTimes(1);
      expect(input.getAttribute('aria-invalid')).toBe('true');
    } finally {
      vi.useRealTimers();
    }
  });

  it('changing the kind keeps the number between the pixel kinds', async () => {
    const user = userEvent.setup();
    const start = props(edge(3000));
    render(TargetSize, start);
    await user.selectOptions(screen.getByRole('combobox', { name: 'Kind of size' }), 'width');
    expect(start.commit).toHaveBeenLastCalledWith({ kind: 'width', pixels: 3000 });
  });
});

describe('TargetSize, a print size', () => {
  const sheet: TargetSizeSetting = { kind: 'print', width: 20, height: 30, unit: 'cm', ppi: 300 };

  it('has width, height, unit and PPI, and a sheet size without a photo', () => {
    render(TargetSize, props(sheet));
    expect(field('Width').value).toBe('20');
    expect(field('Height').value).toBe('30');
    expect((screen.getByRole('combobox', { name: 'Unit' }) as HTMLSelectElement).value).toBe('cm');
    expect(field('Pixels per inch').value).toBe('300');
    // Width times height of the sheet as typed: 20 cm is 2362 px at 300 PPI.
    expect(status()).toBe('2362 × 3543 px sheet');
  });

  it('stores width, height, unit and PPI', async () => {
    const user = userEvent.setup();
    const start = props(sheet);
    render(TargetSize, start);
    await user.clear(field('Width'));
    await user.type(field('Width'), '21{Enter}');
    expect(start.commit).toHaveBeenLastCalledWith({ ...sheet, width: 21 });
    await user.selectOptions(screen.getByRole('combobox', { name: 'Unit' }), 'in');
    expect(start.commit).toHaveBeenLastCalledWith({ ...sheet, unit: 'in' });
    await user.clear(field('Pixels per inch'));
    await user.type(field('Pixels per inch'), '240{Enter}');
    expect(start.commit).toHaveBeenLastCalledWith({ ...sheet, ppi: 240 });
    await user.clear(field('Height'));
    await user.type(field('Height'), '29.7{Enter}');
    expect(start.commit).toHaveBeenLastCalledWith({ ...sheet, height: 29.7 });
  });

  it('refuses a missing PPI and says so', async () => {
    const user = userEvent.setup();
    const start = props(sheet);
    render(TargetSize, start);
    await waitFor(() => expect(document.activeElement).toBe(field('Width')));
    await user.clear(field('Pixels per inch'));
    await user.keyboard('{Enter}');
    expect(start.commit).not.toHaveBeenCalled();
    expect(status()).toBe('The PPI must be from 1 to 2400.');
  });

  it('says the size the photo gets on the sheet', () => {
    render(TargetSize, props(sheet, { photos: [[4000, 6000]] }));
    expect(status()).toBe('2362 × 3543 px · resize only');
  });

  it('to and from Print size writes the default sheet or the last size in pixels', async () => {
    const user = userEvent.setup();
    const start = props(edge(3000));
    const view = render(TargetSize, start);
    await user.selectOptions(screen.getByRole('combobox', { name: 'Kind of size' }), 'print');
    expect(start.commit).toHaveBeenLastCalledWith({
      kind: 'print',
      width: 20,
      height: 30,
      unit: 'cm',
      ppi: 300,
    });
    // Back in pixels: the last pixel value of this session.
    await view.rerender({ setting: sheet });
    await user.selectOptions(screen.getByRole('combobox', { name: 'Kind of size' }), 'height');
    const back = start.commit.mock.calls.at(-1)![0] as TargetSizeSetting;
    expect(back.kind).toBe('height');
    expect(back.pixels).toBe(3000);
  });
});
