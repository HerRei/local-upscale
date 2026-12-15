// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import RemoveFill from './RemoveFill.svelte';

afterEach(cleanup);

const reasons: Record<string, string> = {
  gan: 'Not available in this engine.',
  generative: 'Needs a fill model from the library.',
};

describe('RemoveFill', () => {
  const options = () => Array.from((screen.getByRole('combobox') as HTMLSelectElement).options);

  it('lists the four methods with their titles under the bar’s label', () => {
    render(RemoveFill, { method: 'auto', blocked: () => '', choose: vi.fn() });
    const list = screen.getByRole('combobox', { name: 'How the place is filled' });
    expect(list.getAttribute('title')).toBe('How the place is filled');
    expect(options().map((option) => option.textContent)).toEqual([
      'Automatic',
      'Classic',
      'MI-GAN',
      'Generative',
    ]);
    expect(options().map((option) => option.title)).toEqual([
      'Thin objects from the photo itself, thicker ones with a model',
      'From the photo itself, at full resolution. Best for cables and small things on even ground.',
      'A small model continues the surroundings into the gap.',
      'A large model redraws the place. Slow, and the result can differ each time.',
    ]);
  });

  it('a method that cannot be chosen is disabled with its reason', () => {
    render(RemoveFill, {
      method: 'auto',
      blocked: (method: string) => reasons[method] ?? '',
      choose: vi.fn(),
    });
    const [auto, classic, gan, generative] = options();
    expect(auto.disabled || classic.disabled).toBe(false);
    expect(gan.disabled).toBe(true);
    expect(gan.title).toBe('Not available in this engine.');
    expect(generative.disabled).toBe(true);
    expect(generative.title).toBe('Needs a fill model from the library.');
  });

  it('choosing one calls back with its value', async () => {
    const choose = vi.fn();
    render(RemoveFill, { method: 'auto', blocked: () => '', choose });
    await userEvent.setup().selectOptions(screen.getByRole('combobox'), 'Classic');
    expect(choose).toHaveBeenCalledWith('classic');
  });

  it('Generative is blocked with its numbers when the paint is too large', () => {
    render(RemoveFill, {
      method: 'gan',
      blocked: () => '',
      generativeTooLarge: { share: 0.231, limit: 0.159 },
      choose: vi.fn(),
    });
    const generative = options().find((option) => option.value === 'generative')!;
    expect(generative.disabled).toBe(true);
    expect(generative.textContent).toBe('Generative · area too large');
    expect(generative.title).toBe(
      'One painted object covers 24 % of the photo. Generative fills up to 15 %; above that it tends to invent something new. Paint less, or use MI-GAN.',
    );
  });
});
