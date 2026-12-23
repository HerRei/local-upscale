import { get } from 'svelte/store';
import { describe, expect, it, vi } from 'vitest';
import { demoSnapshot } from './demo';
import { createEngineManager, type EngineManagerApi } from './engineManager';
import type { AppSnapshot, EngineCatalogEntry, EngineDownloadStatus } from './types';

function makeSnapshot(): AppSnapshot {
  return structuredClone(demoSnapshot());
}

function makeApi(overrides: Partial<EngineManagerApi> = {}): EngineManagerApi {
  return {
    refreshEngineCatalog: vi.fn<EngineManagerApi['refreshEngineCatalog']>().mockResolvedValue([]),
    installEngine: vi.fn<EngineManagerApi['installEngine']>().mockResolvedValue(undefined),
    cancelEngineInstall: vi
      .fn<EngineManagerApi['cancelEngineInstall']>()
      .mockResolvedValue(undefined),
    useEngine: vi.fn<EngineManagerApi['useEngine']>().mockResolvedValue(undefined),
    verifyEngine: vi.fn<EngineManagerApi['verifyEngine']>().mockResolvedValue(undefined),
    removeEngine: vi.fn<EngineManagerApi['removeEngine']>().mockResolvedValue(undefined),
    chooseEngineManifest: vi.fn<EngineManagerApi['chooseEngineManifest']>().mockResolvedValue(null),
    importEngine: vi.fn<EngineManagerApi['importEngine']>().mockResolvedValue(undefined),
    ...overrides,
  };
}

function createHarness(
  initialSnapshot: AppSnapshot = makeSnapshot(),
  apiOverrides: Partial<EngineManagerApi> = {},
) {
  let snapshot = initialSnapshot;
  const api = makeApi(apiOverrides);
  const refresh = vi.fn<() => Promise<void>>().mockResolvedValue(undefined);
  const onSnapshot = vi.fn<(next: AppSnapshot) => void>((next) => {
    snapshot = next;
  });
  const manager = createEngineManager({
    api,
    getSnapshot: () => snapshot,
    refresh,
    onSnapshot,
  });
  return {
    manager,
    api,
    refresh,
    onSnapshot,
    getSnapshot: () => snapshot,
    setSnapshot: (next: AppSnapshot) => {
      snapshot = next;
    },
  };
}

describe('createEngineManager', () => {
  it('downloads an engine, surfaces plain errors on failure, and clears them on retry', async () => {
    const { manager, api, refresh } = createHarness();
    vi.mocked(api.installEngine).mockRejectedValueOnce(
      'network error: error sending request for url (https://example.com)',
    );
    refresh.mockRejectedValueOnce(new Error('transient refresh error'));

    await manager.downloadEngine('cuda');

    expect(api.installEngine).toHaveBeenCalledWith('cuda');
    expect(refresh).toHaveBeenCalledTimes(1);
    expect(get(manager.engineError)).toEqual({
      message: 'Could not reach the download server. Check your internet connection and try again.',
      backend: 'cuda',
      action: 'download',
    });

    await manager.downloadEngine('cuda');

    expect(api.installEngine).toHaveBeenCalledTimes(2);
    expect(refresh).toHaveBeenCalledTimes(2);
    expect(get(manager.engineError)).toEqual({ message: '', backend: '', action: '' });
  });

  it('cancels downloads and suppresses errors when cancelled by status or error message', async () => {
    let rejectInstall: (reason?: unknown) => void = () => undefined;
    const { manager, api, refresh } = createHarness(makeSnapshot(), {
      installEngine: vi.fn<EngineManagerApi['installEngine']>(
        () =>
          new Promise<void>((_resolve, reject) => {
            rejectInstall = reject;
          }),
      ),
    });

    const pending = manager.downloadEngine('cuda');
    await manager.cancelEngineDownload();
    expect(api.cancelEngineInstall).toHaveBeenCalledTimes(1);

    manager.handleEngineStatus({
      stage: 'cancelled',
      backend: 'cuda',
      engine_id: 'windows-x86_64-cuda-demo',
      downloaded: 100,
      total: 1000,
      error: null,
    });
    rejectInstall(new Error('stream aborted'));
    await pending;

    expect(get(manager.engineError)).toEqual({ message: '', backend: '', action: '' });
    expect(refresh).toHaveBeenCalledTimes(1);

    // Also suppresses rejection whose error text mentions cancellation.
    vi.mocked(api.installEngine).mockRejectedValueOnce('Engine download cancelled by user');
    await manager.downloadEngine('directml');
    expect(get(manager.engineError)).toEqual({ message: '', backend: '', action: '' });

    // Surface error if cancelEngineInstall itself fails.
    vi.mocked(api.cancelEngineInstall).mockRejectedValueOnce('Failed to cancel');
    await manager.cancelEngineDownload();
    expect(get(manager.engineError).message).toBe('Failed to cancel');
  });

  it('propagates status updates via onSnapshot and handles error, downloading, and installed stages', () => {
    const initial = makeSnapshot();
    const { manager, onSnapshot, refresh, getSnapshot } = createHarness(initial);

    const errorStatus: EngineDownloadStatus = {
      stage: 'error',
      backend: 'cuda',
      engine_id: 'windows-x86_64-cuda-demo',
      downloaded: 0,
      total: 1000,
      error: null,
    };
    manager.handleEngineStatus(errorStatus);

    expect(onSnapshot).toHaveBeenCalledTimes(1);
    expect(getSnapshot()).not.toBe(initial);
    expect(getSnapshot().engines?.download).toEqual(errorStatus);
    expect(initial.engines?.download.stage).toBe('idle');
    expect(get(manager.engineError)).toEqual({
      message: 'Engine installation failed.',
      backend: 'cuda',
      action: 'download',
    });

    manager.handleEngineStatus({
      ...errorStatus,
      stage: 'error',
      error: 'Not enough space on disk',
    });
    expect(get(manager.engineError)).toEqual({
      message: 'Not enough space on disk',
      backend: 'cuda',
      action: 'download',
    });

    manager.handleEngineStatus({
      ...errorStatus,
      stage: 'downloading',
      downloaded: 500,
      error: null,
    });
    expect(get(manager.engineError)).toEqual({ message: '', backend: '', action: '' });
    expect(refresh).not.toHaveBeenCalled();

    manager.handleEngineStatus({
      ...errorStatus,
      stage: 'installed',
      downloaded: 1000,
      error: null,
    });
    expect(get(manager.engineError)).toEqual({ message: '', backend: '', action: '' });
    expect(refresh).toHaveBeenCalledTimes(1);
  });

  it('ignores engine status events when snapshot.engines is absent', () => {
    const snapshot = makeSnapshot();
    snapshot.engines = undefined;
    const { manager, onSnapshot, refresh } = createHarness(snapshot);

    manager.handleEngineStatus({
      stage: 'error',
      backend: 'cuda',
      engine_id: 'id',
      downloaded: 0,
      total: 0,
      error: 'boom',
    });

    expect(onSnapshot).not.toHaveBeenCalled();
    expect(refresh).not.toHaveBeenCalled();
    expect(get(manager.engineError)).toEqual({ message: '', backend: '', action: '' });
  });

  it('verifies installed engines, tracks verifiedBackend and actionBusy, and records errors', async () => {
    const snapshot = makeSnapshot();
    snapshot.engines!.installed.push({
      id: 'windows-x86_64-directml-demo',
      backend: 'directml',
      bundled: false,
      active: false,
      path: '/engines/directml',
    });

    let resolveVerify: () => void = () => undefined;
    const { manager, api, refresh } = createHarness(snapshot, {
      verifyEngine: vi.fn<EngineManagerApi['verifyEngine']>(
        () =>
          new Promise<void>((resolve) => {
            resolveVerify = resolve;
          }),
      ),
    });

    const first = manager.verifyInstalledEngine('windows-x86_64-directml-demo');
    expect(get(manager.engineActionBusy)).toBe(true);
    // Re-entrant call while busy is ignored.
    await manager.verifyInstalledEngine('windows-x86_64-directml-demo');
    expect(api.verifyEngine).toHaveBeenCalledTimes(1);

    resolveVerify();
    await first;

    expect(get(manager.engineActionBusy)).toBe(false);
    expect(get(manager.engineVerifiedBackend)).toBe('directml');
    expect(get(manager.engineError)).toEqual({ message: '', backend: '', action: '' });
    expect(refresh).toHaveBeenCalledTimes(1);

    // Failed verification clears verifiedBackend, reports action='verify', and still refreshes.
    vi.mocked(api.verifyEngine).mockRejectedValueOnce('Checksum mismatch');
    refresh.mockRejectedValueOnce(new Error('refresh failed'));
    await manager.verifyInstalledEngine('windows-x86_64-directml-demo');

    expect(get(manager.engineActionBusy)).toBe(false);
    expect(get(manager.engineVerifiedBackend)).toBe('');
    expect(get(manager.engineError)).toEqual({
      message: 'Checksum mismatch',
      backend: 'directml',
      action: 'verify',
    });
    expect(refresh).toHaveBeenCalledTimes(2);
  });

  it('opens, auto-refreshes an empty catalog via onSnapshot, and clears state on close', async () => {
    const snapshot = makeSnapshot();
    snapshot.engines!.catalog = [];
    snapshot.engines!.catalog_error = 'stale error';
    const fetchedCatalog: EngineCatalogEntry[] = [
      {
        backend: 'cuda',
        engine_id: 'windows-x86_64-cuda-new',
        version: '0.8.0',
        size: 1234,
        manifest_url: 'https://example.com/cuda.json',
        parts_count: 1,
        installed: false,
        active: false,
      },
    ];

    let resolveCatalog: (entries: EngineCatalogEntry[]) => void = () => undefined;
    const { manager, api, refresh, onSnapshot, getSnapshot, setSnapshot } = createHarness(
      snapshot,
      {
        refreshEngineCatalog: vi.fn<EngineManagerApi['refreshEngineCatalog']>(
          () =>
            new Promise<EngineCatalogEntry[]>((resolve) => {
              resolveCatalog = resolve;
            }),
        ),
      },
    );

    const openPromise = manager.openEngineManager();
    expect(get(manager.engineDialogOpen)).toBe(true);
    expect(get(manager.engineRefreshingCatalog)).toBe(true);

    // Concurrent refresh while already refreshing is ignored.
    await manager.refreshEngineCatalogList();
    expect(api.refreshEngineCatalog).toHaveBeenCalledTimes(1);

    // Simulate another snapshot update arriving mid-flight; onSnapshot must merge onto latest.
    setSnapshot({ ...getSnapshot(), app_version: '0.8.0-updated' });

    resolveCatalog(fetchedCatalog);
    await openPromise;

    expect(get(manager.engineRefreshingCatalog)).toBe(false);
    expect(onSnapshot).toHaveBeenCalledTimes(1);
    expect(getSnapshot().app_version).toBe('0.8.0-updated');
    expect(getSnapshot().engines?.catalog).toEqual(fetchedCatalog);
    expect(getSnapshot().engines?.catalog_error).toBeNull();
    expect(refresh).toHaveBeenCalledTimes(1);

    // Close resets dialog open flag, error, and verified backend.
    vi.mocked(api.refreshEngineCatalog).mockRejectedValueOnce('Catalog unreachable');
    await manager.refreshEngineCatalogList();
    expect(get(manager.engineError).message).toBe('Catalog unreachable');

    manager.closeEngineManager();
    expect(get(manager.engineDialogOpen)).toBe(false);
    expect(get(manager.engineError)).toEqual({ message: '', backend: '', action: '' });
    expect(get(manager.engineVerifiedBackend)).toBe('');
  });

  it('activates, removes, and imports engines with proper busy guards and error reporting', async () => {
    const snapshot = makeSnapshot();
    snapshot.engines!.installed.push({
      id: 'windows-x86_64-directml-demo',
      backend: 'directml',
      bundled: false,
      active: false,
      path: '/engines/directml',
    });
    const { manager, api, refresh } = createHarness(snapshot);

    await manager.activateEngine('directml');
    expect(api.useEngine).toHaveBeenCalledWith('directml');
    expect(refresh).toHaveBeenCalledTimes(1);

    vi.mocked(api.useEngine).mockRejectedValueOnce('Driver too old');
    await manager.activateEngine('cuda');
    expect(get(manager.engineError)).toEqual({
      message: 'Driver too old',
      backend: 'cuda',
      action: 'use',
    });

    vi.mocked(api.removeEngine).mockRejectedValueOnce('In use');
    await manager.deleteEngine('windows-x86_64-directml-demo');
    expect(get(manager.engineError)).toEqual({
      message: 'In use',
      backend: 'directml',
      action: 'remove',
    });

    await manager.deleteEngine('windows-x86_64-directml-demo');
    expect(get(manager.engineError)).toEqual({ message: '', backend: '', action: '' });
    expect(refresh).toHaveBeenCalledTimes(2);

    // Import cancelled by file picker does not call importEngine.
    vi.mocked(api.chooseEngineManifest).mockResolvedValueOnce(null);
    await manager.importEngineFromFile();
    expect(api.importEngine).not.toHaveBeenCalled();

    // Picker failure records message and stops.
    vi.mocked(api.chooseEngineManifest).mockRejectedValueOnce('Dialog failed');
    await manager.importEngineFromFile();
    expect(get(manager.engineError).message).toBe('Dialog failed');
    expect(api.importEngine).not.toHaveBeenCalled();

    // Valid pick imports and refreshes.
    vi.mocked(api.chooseEngineManifest).mockResolvedValueOnce('/tmp/engine.json');
    await manager.importEngineFromFile();
    expect(api.importEngine).toHaveBeenCalledWith('/tmp/engine.json');
    expect(get(manager.engineError)).toEqual({ message: '', backend: '', action: '' });
    expect(refresh).toHaveBeenCalledTimes(3);

    // Import failure records message.
    vi.mocked(api.chooseEngineManifest).mockResolvedValueOnce('/tmp/bad.json');
    vi.mocked(api.importEngine).mockRejectedValueOnce('Corrupt manifest');
    await manager.importEngineFromFile();
    expect(get(manager.engineError).message).toBe('Corrupt manifest');
    expect(get(manager.engineActionBusy)).toBe(false);
  });

  it('keeps C23 unreachable host and portable_url details and clears them on clearEngineError', async () => {
    const { manager, api } = createHarness();
    const coded = {
      code: 'unreachable' as const,
      hosts: ['localsr.com', 'github.com'],
      portable_url: 'https://localsr.com/download/#portable',
    };
    vi.mocked(api.installEngine).mockRejectedValueOnce(coded);
    await manager.downloadEngine('cuda');
    expect(get(manager.engineError)).toEqual({
      message:
        'Could not reach localsr.com or github.com. Check your connection, or a firewall or antivirus that blocks them.',
      backend: 'cuda',
      action: 'download',
      unreachable: coded,
    });
    manager.clearEngineError();
    expect(get(manager.engineError)).toEqual({ message: '', backend: '', action: '' });
  });
});

describe('GUI campaign (lane 452)', () => {
  it('starts one install when Download is pressed twice before it answers (D-11)', async () => {
    let finish: () => void = () => undefined;
    const { manager, api } = createHarness(makeSnapshot(), {
      installEngine: vi.fn<EngineManagerApi['installEngine']>(
        () =>
          new Promise<void>((resolve) => {
            finish = resolve;
          }),
      ),
    });
    const first = manager.downloadEngine('cuda');
    await manager.downloadEngine('cuda');
    expect(api.installEngine).toHaveBeenCalledTimes(1);
    finish();
    await first;
    // A later press, after the first install ended, installs again.
    const again = manager.downloadEngine('cuda');
    finish();
    await again;
    expect(api.installEngine).toHaveBeenCalledTimes(2);
  });
});
