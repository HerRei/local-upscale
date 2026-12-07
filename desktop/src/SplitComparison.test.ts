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

  it('leaves a gap under each crop with transparency, so the side is not drawn twice there', () => {
    const noop = () => {};
    // As in the app: the crops are files, and the host says which one has alpha.
    const withAlpha = (base: ComparisonSide, alpha: boolean): ComparisonSide => ({
      ...base,
      region: base.region && { ...base.region, has_alpha: alpha },
    });
    const props = (crop: string, alpha: boolean) => ({
      stageStyle: '',
      split: true,
      view: 'split' as const,
      peeking: false,
      resultClip: 40,
      showing: withAlpha(side('HAT-L · 4× output', 'data:image/png;base64,show', crop), alpha),
      reference: withAlpha(side('SwinIR-M · 2× output', 'data:image/png;base64,ref', crop), alpha),
      divider: { x: 0, top: 0, bottom: 0, handleY: 0, percent: 40 },
      dividerDown: noop,
      dividerMove: noop,
      dividerUp: noop,
      dividerKey: noop,
    });
    const cutOut = render(
      SplitComparison,
      props('http://asset.localhost/previews/cut-out.png', true),
    );
    const reference = cutOut.container.querySelector('.reference-image')?.getAttribute('style');
    const result = cutOut.container.querySelector('.result-image')?.getAttribute('style');
    // The crop covers 10–50 % across: left of the divider 10–40 %, right of it 40–50 %.
    expect(reference).toContain('polygon(evenodd, 0% 0%, 40% 0%');
    expect(reference).toContain(
      'calc(10% + 1px) calc(10% + 1px), 40% calc(10% + 1px), 40% calc(50% - 1px), calc(10% + 1px) calc(50% - 1px)',
    );
    expect(result).toContain('polygon(evenodd, 40% 0%, 100% 0%');
    expect(result).toContain(
      '40% calc(10% + 1px), calc(50% - 1px) calc(10% + 1px), calc(50% - 1px) calc(50% - 1px), 40% calc(50% - 1px)',
    );
    // The crops themselves keep the plain clip of their side.
    const overlays = [...cutOut.container.querySelectorAll('.region-overlay')].map((overlay) =>
      overlay.getAttribute('style')?.replace(/;$/, ''),
    );
    expect(overlays).toEqual(['clip-path: inset(0 60% 0 0)', 'clip-path: inset(0 0 0 40%)']);
    cutOut.unmount();

    const opaque = render(
      SplitComparison,
      props('http://asset.localhost/previews/opaque.png', false),
    );
    const plain = (selector: string) =>
      opaque.container.querySelector(selector)?.getAttribute('style')?.replace(/;$/, '');
    expect(plain('.reference-image')).toBe('clip-path: inset(0 60% 0 0)');
    expect(plain('.result-image')).toBe('clip-path: inset(0 0 0 40%)');
  });
});
