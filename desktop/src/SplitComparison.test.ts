// @vitest-environment jsdom
import { render } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import SplitComparison from './SplitComparison.svelte';
import type { ComparisonSide } from './lib/results';

const side = (label: string, src: string, crop: string): ComparisonSide => ({
  src,
  label,
  state: 'ready',
  error: '',
  width: 1000,
  height: 1000,
  region: {
    bounds: { x: 100, y: 100, width: 400, height: 400, target_width: 400, target_height: 400 },
    data_url: crop,
  },
});

describe('SplitComparison', () => {
  it('draws the reference crop only left of the divider, so a cut-out shows the background', () => {
    const noop = () => {};
    const { container } = render(SplitComparison, {
      stageStyle: '',
      split: true,
      view: 'split',
      peeking: false,
      resultClip: 40,
      showing: side(
        'HAT-L · 4× output',
        'data:image/png;base64,show',
        'data:image/png;base64,showcrop',
      ),
      reference: side(
        'SwinIR-M · 2× output',
        'data:image/png;base64,ref',
        'data:image/png;base64,refcrop',
      ),
      divider: { x: 0, top: 0, bottom: 0, handleY: 0, percent: 40 },
      dividerDown: noop,
      dividerMove: noop,
      dividerUp: noop,
      dividerKey: noop,
    });
    const crop = container.querySelector('img[src="data:image/png;base64,refcrop"]');
    const overlay = crop?.closest('.region-overlay');
    expect(overlay).not.toBeNull();
    expect(overlay?.getAttribute('style')).toBe(
      container.querySelector('.reference-image')?.getAttribute('style'),
    );
    expect(overlay?.getAttribute('style')).toContain('inset(0 60% 0 0)');
  });
});
