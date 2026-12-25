import { get, writable, type Readable } from 'svelte/store';
import * as defaultApi from './api';
import { extractFeedUnreachableError, plainEngineError } from './engines';
import { translate } from './i18n';
import type {
  AppSnapshot,
  EngineCatalogEntry,
  EngineDownloadStatus,
  FeedUnreachableError,
} from './types';

type EngineErrorAction = 'download' | 'use' | 'remove' | 'verify' | '';

interface EngineErrorState {
  message: string;
  backend: string;
  action: EngineErrorAction;
  unreachable?: FeedUnreachableError;
}

const EMPTY_ENGINE_ERROR: EngineErrorState = {
  message: '',
  backend: '',
  action: '',
};

function makeEngineError(
  raw: unknown,
  backend: string,
  action: EngineErrorAction,
  fallbackMessage?: string,
): EngineErrorState {
  const unreachable = raw ? extractFeedUnreachableError(raw) : null;
  const message = raw
    ? plainEngineError(raw)
    : (fallbackMessage ?? translate('engine.error.installFailed'));
  return unreachable ? { message, backend, action, unreachable } : { message, backend, action };
}

export interface EngineManagerApi {
  refreshEngineCatalog: (channel?: string | null) => Promise<EngineCatalogEntry[]>;
  installEngine: (backend: string) => Promise<void>;
  cancelEngineInstall: () => Promise<void>;
  useEngine: (backend: string) => Promise<void>;
  verifyEngine: (id: string) => Promise<void>;
  removeEngine: (id: string) => Promise<void>;
  chooseEngineManifest: () => Promise<string | null>;
  importEngine: (path: string) => Promise<void>;
}

interface EngineManagerOptions {
  api?: EngineManagerApi;
  getSnapshot: () => AppSnapshot;
  refresh: () => Promise<void>;
  onSnapshot: (next: AppSnapshot) => void;
}

export function createEngineManager({
  api = defaultApi,
  getSnapshot,
  refresh,
  onSnapshot,
}: EngineManagerOptions): {
  engineDialogOpen: Readable<boolean>;
  engineActionBusy: Readable<boolean>;
  engineRefreshingCatalog: Readable<boolean>;
  engineError: Readable<EngineErrorState>;
  engineVerifiedBackend: Readable<string>;
  handleEngineStatus: (status: EngineDownloadStatus) => void;
  refreshEngineCatalogList: () => Promise<void>;
  openEngineManager: () => Promise<void>;
  closeEngineManager: () => void;
  clearEngineError: () => void;
  downloadEngine: (backend: string) => Promise<void>;
  cancelEngineDownload: () => Promise<void>;
  activateEngine: (backend: string) => Promise<void>;
  verifyInstalledEngine: (id: string) => Promise<void>;
  deleteEngine: (id: string) => Promise<void>;
  importEngineFromFile: () => Promise<void>;
} {
  const dialogOpenStore = writable(false);
  const actionBusyStore = writable(false);
  const refreshingCatalogStore = writable(false);
  const errorStore = writable<EngineErrorState>(EMPTY_ENGINE_ERROR);
  const verifiedBackendStore = writable('');

  function handleEngineStatus(status: EngineDownloadStatus): void {
    const current = getSnapshot();
    if (!current.engines) return;
    onSnapshot({
      ...current,
      engines: {
        ...current.engines,
        download: status,
      },
    });
    if (status.stage === 'error') {
      errorStore.set(
        makeEngineError(
          status.error,
          status.backend,
          'download',
          translate('engine.error.installFailed'),
        ),
      );
    } else if (status.stage === 'cancelled' || status.stage === 'downloading') {
      errorStore.set(EMPTY_ENGINE_ERROR);
    } else if (status.stage === 'installed') {
      errorStore.set(EMPTY_ENGINE_ERROR);
      void refresh();
    }
  }

  async function refreshEngineCatalogList(): Promise<void> {
    if (get(refreshingCatalogStore)) return;
    refreshingCatalogStore.set(true);
    errorStore.set(EMPTY_ENGINE_ERROR);
    try {
      const catalog = await api.refreshEngineCatalog();
      const current = getSnapshot();
      if (current.engines) {
        onSnapshot({
          ...current,
          engines: {
            ...current.engines,
            catalog,
            catalog_error: null,
          },
        });
      }
      await refresh();
    } catch (error) {
      const unreachable = extractFeedUnreachableError(error);
      errorStore.update((prev) => ({
        ...prev,
        message: plainEngineError(error),
        ...(unreachable ? { unreachable } : {}),
      }));
    } finally {
      refreshingCatalogStore.set(false);
    }
  }

  async function openEngineManager(): Promise<void> {
    errorStore.set(EMPTY_ENGINE_ERROR);
    verifiedBackendStore.set('');
    dialogOpenStore.set(true);
    const engines = getSnapshot().engines;
    if (engines?.supported && engines.configured && !engines.catalog.length) {
      await refreshEngineCatalogList();
    }
  }

  function closeEngineManager(): void {
    dialogOpenStore.set(false);
    errorStore.set(EMPTY_ENGINE_ERROR);
    verifiedBackendStore.set('');
  }

  function clearEngineError(): void {
    errorStore.set(EMPTY_ENGINE_ERROR);
    const current = getSnapshot();
    if (current.engines && current.engines.download.stage === 'error') {
      onSnapshot({
        ...current,
        engines: {
          ...current.engines,
          download: {
            ...current.engines.download,
            stage: 'idle',
            error: null,
          },
        },
      });
    }
  }

  // One install at a time from this window: a second press of Download before the first
  // progress event would only meet the host's busy guard and show its error (GUI campaign D-11).
  let installing = false;
  async function downloadEngine(backend: string): Promise<void> {
    if (installing) return;
    installing = true;
    errorStore.set(EMPTY_ENGINE_ERROR);
    try {
      await api.installEngine(backend);
      await refresh();
    } catch (error) {
      if (
        getSnapshot().engines?.download.stage !== 'cancelled' &&
        !/cancelled/i.test(String(error))
      ) {
        errorStore.set(makeEngineError(error, backend, 'download'));
      }
      await refresh().catch(() => undefined);
    } finally {
      installing = false;
    }
  }

  async function cancelEngineDownload(): Promise<void> {
    try {
      await api.cancelEngineInstall();
    } catch (error) {
      errorStore.update((prev) => ({ ...prev, message: plainEngineError(error) }));
    }
  }

  async function activateEngine(backend: string): Promise<void> {
    if (get(actionBusyStore)) return;
    actionBusyStore.set(true);
    errorStore.set(EMPTY_ENGINE_ERROR);
    verifiedBackendStore.set('');
    try {
      await api.useEngine(backend);
      await refresh();
    } catch (error) {
      errorStore.set({
        message: plainEngineError(error),
        backend,
        action: 'use',
      });
    } finally {
      actionBusyStore.set(false);
    }
  }

  async function verifyInstalledEngine(id: string): Promise<void> {
    if (get(actionBusyStore)) return;
    const targetBackend =
      getSnapshot().engines?.installed.find((item) => item.id === id)?.backend ?? '';
    actionBusyStore.set(true);
    errorStore.set(EMPTY_ENGINE_ERROR);
    verifiedBackendStore.set('');
    try {
      await api.verifyEngine(id);
      verifiedBackendStore.set(targetBackend);
      await refresh();
    } catch (error) {
      errorStore.set({
        message: plainEngineError(error),
        backend: targetBackend,
        action: 'verify',
      });
      await refresh().catch(() => undefined);
    } finally {
      actionBusyStore.set(false);
    }
  }

  async function deleteEngine(id: string): Promise<void> {
    if (get(actionBusyStore)) return;
    const targetBackend =
      getSnapshot().engines?.installed.find((item) => item.id === id)?.backend ?? '';
    actionBusyStore.set(true);
    errorStore.set(EMPTY_ENGINE_ERROR);
    verifiedBackendStore.set('');
    try {
      await api.removeEngine(id);
      await refresh();
    } catch (error) {
      errorStore.set({
        message: plainEngineError(error),
        backend: targetBackend,
        action: 'remove',
      });
    } finally {
      actionBusyStore.set(false);
    }
  }

  async function importEngineFromFile(): Promise<void> {
    if (get(actionBusyStore)) return;
    errorStore.set(EMPTY_ENGINE_ERROR);
    let path: string | null = null;
    try {
      path = await api.chooseEngineManifest();
    } catch (error) {
      errorStore.update((prev) => ({ ...prev, message: plainEngineError(error) }));
      return;
    }
    if (!path) return;
    actionBusyStore.set(true);
    try {
      await api.importEngine(path);
      await refresh();
    } catch (error) {
      const unreachable = extractFeedUnreachableError(error);
      errorStore.update((prev) => ({
        ...prev,
        message: plainEngineError(error),
        ...(unreachable ? { unreachable } : {}),
      }));
    } finally {
      actionBusyStore.set(false);
    }
  }

  return {
    engineDialogOpen: { subscribe: dialogOpenStore.subscribe },
    engineActionBusy: { subscribe: actionBusyStore.subscribe },
    engineRefreshingCatalog: { subscribe: refreshingCatalogStore.subscribe },
    engineError: { subscribe: errorStore.subscribe },
    engineVerifiedBackend: { subscribe: verifiedBackendStore.subscribe },
    handleEngineStatus,
    refreshEngineCatalogList,
    openEngineManager,
    closeEngineManager,
    clearEngineError,
    downloadEngine,
    cancelEngineDownload,
    activateEngine,
    verifyInstalledEngine,
    deleteEngine,
    importEngineFromFile,
  };
}
