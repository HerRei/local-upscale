// @vitest-environment jsdom
import { cleanup, render } from '@testing-library/svelte';
import { afterEach, describe, expect, it } from 'vitest';
import ViewerHud from './ViewerHud.svelte';

afterEach(cleanup);

describe('ViewerHud zoom readout', () => {
  it('says in its tooltip that the percentage is relative to Fit', () => {
    const { container } = render(ViewerHud, {
      placement: 'header',
      shown: true,
      zoom: 2,
      minZoom: 1,
      maxZoom: 4,
      onZoomOut: () => {},
      onZoomIn: () => {},
      onFit: () => {},
    });
    const readout = container.querySelector('.zoom-readout');
    expect(readout?.textContent).toBe('200%');
    expect(readout?.getAttribute('title')).toBe('Zoom relative to Fit. Dynamic maximum 400%');
  });

  it('marks collapsed .zoom-hud-actions inert until shown (C3-11)', async () => {
    const view = render(ViewerHud, {
      placement: 'hud',
      headerActive: false,
      shown: false,
      zoom: 1,
      minZoom: 1,
      maxZoom: 4,
      actualPixelZoom: 2,
      onZoomOut: () => {},
      onZoomIn: () => {},
      onFit: () => {},
      onActualSize: () => {},
    });
    const groups = () => [...view.container.querySelectorAll('.zoom-hud-actions')];
    expect(groups()).toHaveLength(2);
    for (const group of groups()) {
      expect(group.hasAttribute('inert')).toBe(true);
    }

    await view.rerender({
      placement: 'hud',
      headerActive: false,
      shown: true,
      zoom: 1,
      minZoom: 1,
      maxZoom: 4,
      actualPixelZoom: 2,
      onZoomOut: () => {},
      onZoomIn: () => {},
      onFit: () => {},
      onActualSize: () => {},
    });
    for (const group of groups()) {
      expect(group.hasAttribute('inert')).toBe(false);
    }
  });
});
