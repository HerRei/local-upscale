// @vitest-environment jsdom
import { cleanup, render } from '@testing-library/svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';
import EmptyStage from './EmptyStage.svelte';

function mockCanvasContext(): CanvasRenderingContext2D {
  return {
    createLinearGradient: () => ({ addColorStop: vi.fn() }),
    fillRect: vi.fn(),
    beginPath: vi.fn(),
    arc: vi.fn(),
    fill: vi.fn(),
    moveTo: vi.fn(),
    lineTo: vi.fn(),
    drawImage: vi.fn(),
    save: vi.fn(),
    restore: vi.fn(),
    rect: vi.fn(),
    clip: vi.fn(),
    clearRect: vi.fn(),
  } as unknown as CanvasRenderingContext2D;
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  Object.defineProperty(document, 'hidden', { configurable: true, value: false });
});
describe('EmptyStage', () => {
  it('does not spin forever when the stage is hidden (clientWidth 0)', () => {
    let lineTos = 0;
    const context = {
      ...mockCanvasContext(),
      lineTo: () => {
        lineTos += 1;
        if (lineTos > 100_000) throw new Error('paintScene loops forever');
      },
    } as unknown as CanvasRenderingContext2D;
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(context);
    expect(() => render(EmptyStage, { addFiles: () => undefined })).not.toThrow();
  });

  it('paints one still picture and never starts a frame loop', () => {
    const context = mockCanvasContext();
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(context);
    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(240);
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(160);
    const raf = vi.spyOn(window, 'requestAnimationFrame').mockReturnValue(1);

    const view = render(EmptyStage, { addFiles: () => undefined });
    Object.defineProperty(document, 'hidden', { configurable: true, value: true });
    document.dispatchEvent(new Event('visibilitychange'));
    Object.defineProperty(document, 'hidden', { configurable: true, value: false });
    document.dispatchEvent(new Event('visibilitychange'));

    expect(raf).not.toHaveBeenCalled();
    expect(context.drawImage).toHaveBeenCalledTimes(2);
    expect(view.container.querySelector<HTMLElement>('.divider')?.style.left).toBe('50%');
  });

  it('offers the workflows and release summary as quiet links inside the unified EmptyState block', async () => {
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null);
    const openWorkflows = vi.fn();
    const openWhatsNew = vi.fn();
    const view = render(EmptyStage, {
      addFiles: () => undefined,
      openWorkflows,
      openWhatsNew,
    });
    const workflowLink = view.getByRole('button', { name: 'Start from a workflow…' });
    workflowLink.click();
    expect(openWorkflows).toHaveBeenCalledTimes(1);

    const whatsNewLink = view.getByRole('button', { name: "What's new in 0.8.0" });
    whatsNewLink.click();
    expect(openWhatsNew).toHaveBeenCalledTimes(1);
  });

  it('omits the legacy capabilities feature strip (D74 / R1)', () => {
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null);
    const view = render(EmptyStage, {
      addFiles: () => undefined,
      addFolder: () => undefined,
      openWorkflows: () => undefined,
    });
    expect(view.container.querySelector('.capabilities')).toBeNull();
    expect(view.getByRole('button', { name: 'Add files…' })).toBeTruthy();
    expect(view.getByRole('button', { name: 'Add folder…' })).toBeTruthy();
  });
});
