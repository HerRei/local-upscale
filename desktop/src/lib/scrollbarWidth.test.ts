// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import { measureScrollbarWidth, trackScrollbarWidth } from './scrollbarWidth';

afterEach(() => {
  vi.restoreAllMocks();
  document.documentElement.style.removeProperty('--scrollbar-width');
});

describe('scrollbar width', () => {
  it('is the probe width minus its content width, and leaves no probe behind', () => {
    vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockReturnValue(100);
    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(85);
    const before = document.body.childElementCount;
    expect(measureScrollbarWidth()).toBe(15);
    expect(document.body.childElementCount).toBe(before);
  });

  it('is 0 for overlay scrollbars and never negative', () => {
    vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockReturnValue(100);
    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(100);
    expect(measureScrollbarWidth()).toBe(0);
    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(120);
    expect(measureScrollbarWidth()).toBe(0);
  });

  it('publishes the width as a CSS variable and measures again after load', () => {
    const offset = vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockReturnValue(100);
    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(100);
    const stop = trackScrollbarWidth();
    expect(document.documentElement.style.getPropertyValue('--scrollbar-width')).toBe('0px');
    offset.mockReturnValue(111);
    window.dispatchEvent(new Event('load'));
    expect(document.documentElement.style.getPropertyValue('--scrollbar-width')).toBe('11px');
    stop();
    offset.mockReturnValue(130);
    window.dispatchEvent(new Event('load'));
    expect(document.documentElement.style.getPropertyValue('--scrollbar-width')).toBe('11px');
  });
});
