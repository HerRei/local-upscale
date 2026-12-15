import { get } from 'svelte/store';
import { describe, expect, it, vi } from 'vitest';
import { demoSnapshot } from './demo';
import { createHostNotices, type HostNoticesApi } from './hostNotices';
import type { AppSnapshot } from './types';

function makeApi(overrides: Partial<HostNoticesApi> = {}): HostNoticesApi {
  return {
    isTauri: vi.fn(() => true),
    installLinuxMenu: vi.fn(async () => undefined),
    uninstallLinuxMenu: vi.fn(async () => undefined),
    dismissLinuxMenuPrompt: vi.fn(async () => undefined),
    dismissGpuDownloadNotice: vi.fn(async () => undefined),
    ...overrides,
  };
}

describe('createHostNotices', () => {
  it('installs the Linux menu entry, tracks busy state, and reads the latest snapshot', async () => {
    let snapshot: AppSnapshot = {
      ...demoSnapshot(),
      linux_menu_offer: true,
      linux_menu_installed: false,
    };
    let resolveInstall!: () => void;
    const api = makeApi({
      installLinuxMenu: vi.fn(
        () =>
          new Promise<void>((resolve) => {
            resolveInstall = resolve;
          }),
      ),
    });
    const showModal = vi.fn();
    const notices = createHostNotices({
      getSnapshot: () => snapshot,
      onSnapshot: (next) => {
        snapshot = next;
      },
      showModal,
      api,
    });

    expect(get(notices.linuxMenuBusy)).toBe(false);
    const pending = notices.acceptLinuxMenu();
    expect(get(notices.linuxMenuBusy)).toBe(true);

    // A second click while busy is ignored.
    await notices.acceptLinuxMenu();
    expect(api.installLinuxMenu).toHaveBeenCalledTimes(1);

    // Concurrent snapshot update before the host call resolves is preserved.
    snapshot = { ...snapshot, gpu_download_notice: 'keep-me' };
    resolveInstall();
    await pending;

    expect(get(notices.linuxMenuBusy)).toBe(false);
    expect(snapshot.linux_menu_offer).toBe(false);
    expect(snapshot.linux_menu_installed).toBe(true);
    expect(snapshot.settings.linux_menu_prompt_dismissed).toBe(true);
    expect(snapshot.gpu_download_notice).toBe('keep-me');
    expect(showModal).not.toHaveBeenCalled();
  });

  it('reports installLinuxMenu errors and clears busy state without updating snapshot', async () => {
    const initial: AppSnapshot = {
      ...demoSnapshot(),
      linux_menu_offer: true,
      linux_menu_installed: false,
    };
    const onSnapshot = vi.fn();
    const showModal = vi.fn();
    const notices = createHostNotices({
      getSnapshot: () => initial,
      onSnapshot,
      showModal,
      api: makeApi({
        installLinuxMenu: vi.fn(async () => {
          throw new Error('permission denied');
        }),
      }),
    });

    await notices.acceptLinuxMenu();

    expect(get(notices.linuxMenuBusy)).toBe(false);
    expect(onSnapshot).not.toHaveBeenCalled();
    expect(showModal).toHaveBeenCalledWith(
      'Could not add to applications menu',
      'Error: permission denied',
    );
  });

  it('uninstalls the Linux menu entry, guards re-entrancy, and reports errors', async () => {
    let snapshot: AppSnapshot = {
      ...demoSnapshot(),
      linux_menu_offer: false,
      linux_menu_installed: true,
    };
    let resolveUninstall!: () => void;
    const api = makeApi({
      uninstallLinuxMenu: vi.fn(
        () =>
          new Promise<void>((resolve) => {
            resolveUninstall = resolve;
          }),
      ),
    });
    const showModal = vi.fn();
    const notices = createHostNotices({
      getSnapshot: () => snapshot,
      onSnapshot: (next) => {
        snapshot = next;
      },
      showModal,
      api,
    });

    const pending = notices.removeLinuxMenu();
    expect(get(notices.linuxMenuBusy)).toBe(true);
    await notices.removeLinuxMenu();
    expect(api.uninstallLinuxMenu).toHaveBeenCalledTimes(1);

    resolveUninstall();
    await pending;

    expect(get(notices.linuxMenuBusy)).toBe(false);
    expect(snapshot.linux_menu_installed).toBe(false);
    expect(snapshot.settings.linux_menu_prompt_dismissed).toBe(true);

    const failModal = vi.fn();
    const failing = createHostNotices({
      getSnapshot: () => snapshot,
      onSnapshot: vi.fn(),
      showModal: failModal,
      api: makeApi({
        uninstallLinuxMenu: vi.fn(async () => {
          throw 'disk busy';
        }),
      }),
    });
    await failing.removeLinuxMenu();
    expect(get(failing.linuxMenuBusy)).toBe(false);
    expect(failModal).toHaveBeenCalledWith('Could not remove from applications menu', 'disk busy');
  });

  it('dismisses the Linux menu prompt locally and persists only under Tauri', async () => {
    let snapshot: AppSnapshot = {
      ...demoSnapshot(),
      linux_menu_offer: true,
    };
    const webApi = makeApi({ isTauri: vi.fn(() => false) });
    const webNotices = createHostNotices({
      getSnapshot: () => snapshot,
      onSnapshot: (next) => {
        snapshot = next;
      },
      showModal: vi.fn(),
      api: webApi,
    });

    await webNotices.dismissLinuxMenu();
    expect(snapshot.linux_menu_offer).toBe(false);
    expect(snapshot.settings.linux_menu_prompt_dismissed).toBe(true);
    expect(webApi.dismissLinuxMenuPrompt).not.toHaveBeenCalled();

    const showModal = vi.fn();
    const tauriApi = makeApi({
      dismissLinuxMenuPrompt: vi.fn(async () => {
        throw new Error('disk full');
      }),
    });
    const tauriNotices = createHostNotices({
      getSnapshot: () => snapshot,
      onSnapshot: (next) => {
        snapshot = next;
      },
      showModal,
      api: tauriApi,
    });

    await tauriNotices.dismissLinuxMenu();
    expect(tauriApi.dismissLinuxMenuPrompt).toHaveBeenCalledTimes(1);
    expect(showModal).toHaveBeenCalledWith('Could not save settings', 'Error: disk full');
  });

  it('dismisses the GPU download notice and clears offer_after_move when engines exist', async () => {
    let snapshot: AppSnapshot = {
      ...demoSnapshot(),
      gpu_download_notice: 'Download CUDA engine',
      engines: {
        supported: true,
        managed_by_store: false,
        configured: true,
        active_backend: 'cpu',
        active_engine_id: '',
        bundled_backend: 'cpu',
        installed: [],
        recommendation: { backend: '' },
        catalog: [],
        download: { stage: 'idle', backend: '', engine_id: '', downloaded: 0, total: 0 },
        offer_after_move: 'cuda',
      },
    };
    const showModal = vi.fn();
    const api = makeApi();
    const notices = createHostNotices({
      getSnapshot: () => snapshot,
      onSnapshot: (next) => {
        snapshot = next;
      },
      showModal,
      api,
    });

    await notices.dismissGpuDownloadNotice();
    expect(snapshot.settings.gpu_download_notice_dismissed).toBe(true);
    expect(snapshot.gpu_download_notice).toBeNull();
    expect(snapshot.engines?.offer_after_move).toBeNull();
    expect(api.dismissGpuDownloadNotice).toHaveBeenCalledTimes(1);
    expect(showModal).not.toHaveBeenCalled();

    // When engines is absent and Tauri is false, it skips host persistence cleanly.
    let noEnginesSnap: AppSnapshot = {
      ...demoSnapshot(),
      gpu_download_notice: 'GPU notice',
      engines: undefined,
    };
    const webApi = makeApi({ isTauri: vi.fn(() => false) });
    const webNotices = createHostNotices({
      getSnapshot: () => noEnginesSnap,
      onSnapshot: (next) => {
        noEnginesSnap = next;
      },
      showModal,
      api: webApi,
    });
    await webNotices.dismissGpuDownloadNotice();
    expect(noEnginesSnap.engines).toBeUndefined();
    expect(noEnginesSnap.gpu_download_notice).toBeNull();
    expect(webApi.dismissGpuDownloadNotice).not.toHaveBeenCalled();

    // Reports host persistence failure via showModal.
    const failModal = vi.fn();
    const failNotices = createHostNotices({
      getSnapshot: () => snapshot,
      onSnapshot: vi.fn(),
      showModal: failModal,
      api: makeApi({
        dismissGpuDownloadNotice: vi.fn(async () => {
          throw new Error('save failed');
        }),
      }),
    });
    await failNotices.dismissGpuDownloadNotice();
    expect(failModal).toHaveBeenCalledWith('Could not save settings', 'Error: save failed');
  });
});
