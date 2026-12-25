// @vitest-environment jsdom
// GUI round 2, #29: a button that is off says why on hover, and only while it is off.
import { cleanup, render, screen } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import EngineRecommendationCard from './EngineRecommendationCard.svelte';
import ReportDialog from './ReportDialog.svelte';
import ViewerHud from './ViewerHud.svelte';
import { demoSnapshot } from './lib/demo';
import { recommendedEngineOffer } from './lib/engines';
import { resetLocaleForTests, setLocalePreference } from './lib/i18n';

beforeEach(() => {
  localStorage.clear();
  setLocalePreference('en');
});

afterEach(() => {
  cleanup();
  localStorage.clear();
  resetLocaleForTests();
});

describe('titles on buttons that are off (GUI round 2, #29)', () => {
  const engineCard = (props: { processing: boolean; error?: unknown }) => {
    const engines = demoSnapshot().engines!;
    const offer = recommendedEngineOffer(
      {
        ...engines,
        installed: [],
        recommendation: {
          backend: 'cuda',
          adapter_name: 'RTX 4090',
          cuda_unavailable_reason: null,
        },
        catalog: [
          {
            backend: 'cuda',
            engine_id: 'cuda',
            version: '0.8.0',
            size: 1_500_000_000,
            manifest_url: '',
            parts_count: 1,
            installed: false,
            active: false,
          },
        ],
      },
      demoSnapshot().settings,
    );
    return render(EngineRecommendationCard, {
      offer: offer!,
      download: engines.download,
      onDownload: vi.fn(),
      onCancel: vi.fn(),
      onDismiss: vi.fn(),
      ...props,
    });
  };

  it('the engine card says to wait while a job runs, and nothing otherwise', () => {
    engineCard({ processing: true });
    const download = screen.getByRole('button', { name: 'Download' });
    expect(download).toHaveProperty('disabled', true);
    expect(download.getAttribute('title')).toBe('Wait for processing to finish.');
    cleanup();
    engineCard({ processing: false });
    expect(screen.getByRole('button', { name: 'Download' }).getAttribute('title')).toBeNull();
  });

  it('the engine card Try again says the same while a job runs', () => {
    const unreachable = {
      code: 'unreachable',
      hosts: ['github.com'],
      portable_url: 'https://example.com',
    };
    engineCard({ processing: true, error: unreachable });
    const retry = screen.getByRole('button', { name: 'Try again' });
    expect(retry).toHaveProperty('disabled', true);
    expect(retry.getAttribute('title')).toBe('Wait for processing to finish.');
    cleanup();
    engineCard({ processing: false, error: unreachable });
    expect(screen.getByRole('button', { name: 'Try again' }).getAttribute('title')).toBeNull();
  });

  it('every zoom bar names the limit on the button that stops there', () => {
    for (const placement of ['bar', 'hud'] as const) {
      for (const headerActive of placement === 'bar' ? [false] : [false, true]) {
        const props = {
          placement,
          headerActive,
          minZoom: 1,
          maxZoom: 8,
          actualPixelZoom: 2,
          onZoomOut: vi.fn(),
          onZoomIn: vi.fn(),
          onFit: vi.fn(),
          onActualSize: vi.fn(),
        };
        const where = `${placement}${headerActive ? ', split header' : ''}`;
        const zoomOut = () => screen.getByRole('button', { name: 'Zoom out' });
        const zoomIn = () => screen.getByRole('button', { name: 'Zoom in' });

        render(ViewerHud, { ...props, zoom: 1 });
        expect(zoomOut().getAttribute('title'), where).toBe('Already at minimum zoom.');
        expect(zoomIn().getAttribute('title'), where).toBeNull();
        cleanup();

        render(ViewerHud, { ...props, zoom: 8 });
        expect(zoomIn().getAttribute('title'), where).toBe('Already at maximum zoom.');
        expect(zoomOut().getAttribute('title'), where).toBeNull();
        cleanup();

        render(ViewerHud, { ...props, zoom: 3 });
        expect(zoomOut().getAttribute('title'), where).toBeNull();
        expect(zoomIn().getAttribute('title'), where).toBeNull();
        cleanup();
      }
    }
  });

  it('Open GitHub issue says it is preparing diagnostics, and the buttons never submit', () => {
    const props = {
      reportDiagnostics: '{}',
      reportMessage: '',
      reviewedCrash: null,
      reportIncludeDiagnostics: true,
      reportHappened: '',
      onClose: vi.fn(),
      onOpenReport: vi.fn(),
    };
    render(ReportDialog, { ...props, reportLoading: true });
    const open = screen.getByRole('button', { name: 'Open GitHub issue' });
    expect(open).toHaveProperty('disabled', true);
    expect(open.getAttribute('title')).toBe('Preparing diagnostics…');
    expect(open.getAttribute('type')).toBe('button');
    expect(screen.getByRole('button', { name: 'Cancel' }).getAttribute('type')).toBe('button');
    cleanup();
    render(ReportDialog, { ...props, reportLoading: false });
    expect(
      screen.getByRole('button', { name: 'Open GitHub issue' }).getAttribute('title'),
    ).toBeNull();
  });
});
