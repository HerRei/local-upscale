// @vitest-environment jsdom

import { cleanup, render, screen } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import TopNotices from './TopNotices.svelte';
import { demoSnapshot } from './lib/demo';
import type { EngineOffer } from './lib/engines';
import { emptyUpdateStatus, updateDialogOpen, updateState } from './lib/updates';

let currentUpdateStatus = { ...emptyUpdateStatus };

const api = vi.hoisted(() => ({
  isTauri: vi.fn(() => true),
  listenForUpdates: vi.fn(async () => () => {}),
  openDownloadPage: vi.fn(async () => {}),
  openIntelMacHelp: vi.fn(async () => {}),
  openUserGuide: vi.fn(async () => {}),
  skipUpdate: vi.fn(),
  updateStatus: vi.fn(async () => currentUpdateStatus),
}));
vi.mock('./lib/api', () => api);

const storage = new Map<string, string>();

const SAMPLE_OFFER: EngineOffer = {
  backend: 'cuda',
  adapterName: 'RTX 4070',
  shortName: 'NVIDIA',
  sizeText: '1.2 GB',
  message: 'Your RTX 4070 can run LocalSR much faster with the NVIDIA engine (1.2 GB).',
};

function baseProps() {
  const snapshot = demoSnapshot();
  return {
    snapshot,
    settings: { ...snapshot.settings, privacy_choice_made: true },
    busy: false,
    updateNoticeVisible: false,
    engineOffer: null as EngineOffer | null,
    engineError: '',
    linuxMenuBusy: false,
    downloadEngine: vi.fn(),
    cancelEngineDownload: vi.fn(),
    dismissGpuDownloadNotice: vi.fn(),
    acceptLinuxMenu: vi.fn(),
    dismissLinuxMenu: vi.fn(),
    attempt: vi.fn(async (_title: string, run: () => Promise<unknown>) => {
      await run();
    }),
  };
}

afterEach(cleanup);

beforeEach(() => {
  vi.clearAllMocks();
  storage.clear();
  storage.set('localsr.welcome.seen', '1');
  vi.stubGlobal('localStorage', {
    getItem: (key: string) => storage.get(key) ?? null,
    setItem: (key: string, value: string) => storage.set(key, value),
  });
  updateDialogOpen.set(false);
  currentUpdateStatus = { ...emptyUpdateStatus };
  updateState.set(currentUpdateStatus);
});

describe('TopNotices', () => {
  it('renders .top-notices directly without an extra wrapper element', () => {
    const { container } = render(TopNotices, { props: baseProps() });
    const topNotices = container.querySelector(':scope > .top-notices');
    expect(topNotices).not.toBeNull();
  });

  it('shows the engine recommendation card, forwards busy to processing, and wires callbacks', async () => {
    const user = userEvent.setup();
    const props = {
      ...baseProps(),
      busy: true,
      engineOffer: SAMPLE_OFFER,
      engineError: 'Network reset',
    };
    const { rerender } = render(TopNotices, { props });

    expect(screen.getByText(SAMPLE_OFFER.message)).toBeTruthy();
    expect(screen.getByRole('alert').textContent).toContain('Network reset');

    const downloadBtn = screen.getByRole('button', { name: 'Download' }) as HTMLButtonElement;
    expect(downloadBtn.disabled).toBe(true);

    await rerender({ ...props, busy: false });
    expect(downloadBtn.disabled).toBe(false);

    await user.click(downloadBtn);
    expect(props.downloadEngine).toHaveBeenCalledWith('cuda');

    await user.click(screen.getByRole('button', { name: 'Not now' }));
    expect(props.dismissGpuDownloadNotice).toHaveBeenCalledTimes(1);

    await rerender({
      ...props,
      busy: true,
      snapshot: {
        ...props.snapshot,
        engines: {
          supported: true,
          managed_by_store: false,
          configured: true,
          bundled_backend: 'cpu',
          active_backend: 'cpu',
          active_engine_id: 'bundled-cpu',
          installed: [],
          catalog: [],
          recommendation: {
            backend: 'cuda',
            adapter_name: 'RTX 4070',
            cuda_unavailable_reason: null,
          },
          download: {
            stage: 'downloading',
            backend: 'cuda',
            engine_id: 'cuda-12',
            downloaded: 50,
            total: 100,
          },
        },
      },
    });
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(props.cancelEngineDownload).toHaveBeenCalledTimes(1);
  });

  it('shows the GPU download notice when no engine offer is active and runs openDownloadPage through attempt', async () => {
    const user = userEvent.setup();
    const props = baseProps();
    props.snapshot = {
      ...props.snapshot,
      gpu_download_notice: 'Download the GPU build for faster processing.',
    };
    render(TopNotices, { props });

    expect(screen.getByText('Download the GPU build for faster processing.')).toBeTruthy();

    await user.click(screen.getByRole('button', { name: 'Open download page' }));
    expect(props.attempt).toHaveBeenCalledWith(
      'Could not open the download page',
      expect.any(Function),
    );
    expect(api.openDownloadPage).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole('button', { name: 'Not now' }));
    expect(props.dismissGpuDownloadNotice).toHaveBeenCalledTimes(1);
  });

  it('shows the Linux menu notice and wires accept, dismiss, and busy state', async () => {
    const user = userEvent.setup();
    const props = {
      ...baseProps(),
      linuxMenuBusy: false,
    };
    props.snapshot = {
      ...props.snapshot,
      linux_menu_offer: true,
    };
    const { rerender } = render(TopNotices, { props });

    const addBtn = screen.getByRole('button', { name: 'Add to menu' }) as HTMLButtonElement;
    const dismissBtn = screen.getByRole('button', { name: 'Not now' }) as HTMLButtonElement;
    expect(addBtn.disabled).toBe(false);

    await user.click(addBtn);
    expect(props.acceptLinuxMenu).toHaveBeenCalledTimes(1);

    await user.click(dismissBtn);
    expect(props.dismissLinuxMenu).toHaveBeenCalledTimes(1);

    await rerender({ ...props, linuxMenuBusy: true });
    expect(addBtn.disabled).toBe(true);
    expect(dismissBtn.disabled).toBe(true);
  });

  it('hides engine, GPU, and Linux notices while UpdateNotice is visible', () => {
    currentUpdateStatus = {
      ...emptyUpdateStatus,
      configured: true,
      stage: 'available',
      version: '0.9.0',
    };
    updateState.set(currentUpdateStatus);
    const props = {
      ...baseProps(),
      engineOffer: SAMPLE_OFFER,
    };
    props.snapshot = {
      ...props.snapshot,
      linux_menu_offer: true,
    };
    render(TopNotices, { props });

    expect(screen.getByText(/LocalSR 0\.9\.0 is available/)).toBeTruthy();
    expect(screen.queryByText(SAMPLE_OFFER.message)).toBeNull();
    expect(screen.queryByText('Add LocalSR to your applications menu?')).toBeNull();
  });
});
