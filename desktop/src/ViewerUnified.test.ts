// @vitest-environment jsdom

import { cleanup, render, screen } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { EXAMPLES } from './lib/examples';
import ModelExample from './ModelExample.svelte';
import VideoComparison from './VideoComparison.svelte';

beforeEach(() => {
  vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => undefined);
  vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => undefined);
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const FORBIDDEN = /\b(Before|After|Enhanced)\b/;

describe('E-8 rendered copy: no Before / After / Enhanced in VideoComparison or ModelExample', () => {
  it('VideoComparison uses Original and model/Result wording in split and peek states', async () => {
    const { container, rerender } = render(VideoComparison, {
      originalSrc: 'asset://localhost/original.mp4',
      enhancedSrc: 'asset://localhost/enhanced.mp4',
      view: 'split',
      peeking: false,
    });

    // Split view renders top corner labels with Original and Result/model name, never Enhanced.
    const splitLabels = container.querySelector('.divider-labels');
    expect(splitLabels).not.toBeNull();
    expect(splitLabels?.textContent).toContain('Original');
    expect(splitLabels?.textContent ?? '').not.toMatch(FORBIDDEN);

    // Peeking from Original view flips to the result chip without rendering "Enhanced".
    await rerender({ view: 'enhanced', peeking: true });
    const chip = container.querySelector('.original-chip');
    expect(chip).not.toBeNull();
    expect(chip?.textContent ?? '').not.toMatch(FORBIDDEN);

    // Whole rendered text of VideoComparison contains none of Before / After / Enhanced.
    expect(container.textContent ?? '').not.toMatch(FORBIDDEN);
  });

  it('ModelExample uses Original and model/Result wording across plain, partner, and variant examples', () => {
    const plain = EXAMPLES.find((entry) => !entry.variants?.length)!;
    const withVariants = EXAMPLES.find((entry) => (entry.variants?.length ?? 0) > 0)!;

    const first = render(ModelExample, {
      example: plain,
      caption: 'Example · 4×',
    });
    const plainRadios = screen.getAllByRole('radio').map((el) => el.textContent?.trim() ?? '');
    expect(plainRadios[0]).toBe('Original');
    expect(plainRadios.join(' ')).not.toMatch(FORBIDDEN);
    expect(first.container.querySelector('.divider-labels')).not.toBeNull();
    expect(first.container.querySelector('.compare-line')).not.toBeNull();
    expect(first.container.textContent ?? '').not.toMatch(FORBIDDEN);
    first.unmount();

    const partnered = render(ModelExample, {
      example: plain,
      caption: 'Example · 4×',
      partner: { example: plain, ownLabel: 'Small', label: 'Large' },
    });
    const partnerRadios = screen.getAllByRole('radio').map((el) => el.textContent?.trim() ?? '');
    expect(partnerRadios).toEqual(['Original', 'Small', 'Large']);
    expect(partnered.container.textContent ?? '').not.toMatch(FORBIDDEN);
    partnered.unmount();

    const variantView = render(ModelExample, {
      example: withVariants,
      caption: 'Example · 4×',
    });
    const variantRadios = screen.getAllByRole('radio').map((el) => el.textContent?.trim() ?? '');
    expect(variantRadios[0]).toBe('Original');
    expect(variantRadios.join(' ')).not.toMatch(FORBIDDEN);
    expect(variantView.container.textContent ?? '').not.toMatch(FORBIDDEN);
    variantView.unmount();
  });
});
