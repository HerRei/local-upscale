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
});
