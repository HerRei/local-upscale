import { get, readonly, writable, type Writable } from 'svelte/store';
import * as api from './api';
import { extractFeedUnreachableError } from './engines';

export interface UpdateAttempt {
  id: number;
  channel: string;
  version: string;
}

interface ActiveUpdateAttempt extends UpdateAttempt {
  sawDownloading: boolean;
}

export const emptyUpdateStatus: api.UpdateStatus = {
  configured: false,
  managed_by_store: false,
  managed_by_package_manager: false,
  channel: 'beta',
  target: '',
  stage: 'idle',
  version: '',
  notes: '',
  size: 0,
  downloaded: 0,
  message: '',
  settings_recovery: false,
};

let nextUpdateAttemptId = 0;
let activeUpdateAttempt: ActiveUpdateAttempt | null = null;
let updateNowInFlight = false;
const deferredInstallStore = writable<UpdateAttempt | null>(null);
const updateStateStore = writable<api.UpdateStatus>(emptyUpdateStatus);

function matchesAttempt(status: api.UpdateStatus, attempt: UpdateAttempt): boolean {
  return (
    Boolean(attempt.version) &&
    status.channel === attempt.channel &&
    status.version === attempt.version
  );
}

function reconcileUpdateAttempts(next: api.UpdateStatus): void {
  const armed = get(deferredInstallStore);
  if (
    armed &&
    (next.stage !== 'downloaded' || next.settings_recovery || !matchesAttempt(next, armed))
  ) {
    deferredInstallStore.set(null);
  }
  if (activeUpdateAttempt) {
    if (!matchesAttempt(next, activeUpdateAttempt)) {
      activeUpdateAttempt = null;
    } else if (next.stage === 'downloading') {
      activeUpdateAttempt = { ...activeUpdateAttempt, sawDownloading: true };
    } else if (next.stage === 'available') {
      if (activeUpdateAttempt.sawDownloading) {
        activeUpdateAttempt = null;
      }
    } else if (next.stage !== 'downloaded') {
      activeUpdateAttempt = null;
    }
  }
}

/** The one update state shared by the launch notice, the app menu and the update dialog. */
export const updateState: Writable<api.UpdateStatus> = {
  subscribe: updateStateStore.subscribe,
  set(next: api.UpdateStatus): void {
    reconcileUpdateAttempts(next);
    updateStateStore.set(next);
  },
  update(updater: (value: api.UpdateStatus) => api.UpdateStatus): void {
    const next = updater(get(updateStateStore));
    reconcileUpdateAttempts(next);
    updateStateStore.set(next);
  },
};
export const updateDialogOpen = writable(false);
export const updateError = writable<unknown>('');
/** Pending deferred install armed only after an Update Now attempt finishes downloading. */
export const deferredUpdateInstall = readonly(deferredInstallStore);

export function invalidateUpdateAttempt(): void {
  activeUpdateAttempt = null;
  if (get(deferredInstallStore) !== null) {
    deferredInstallStore.set(null);
  }
}

export function normalizeUpdateError(error: unknown): unknown {
  return extractFeedUnreachableError(error) ?? String(error);
}

let dismissed = '';
export function dismissedVersion(): string {
  return dismissed;
}
export function dismissVersion(version: string): void {
  dismissed = version;
}

export async function refreshUpdateStatus(): Promise<api.UpdateStatus> {
  const status = await api.updateStatus();
  updateState.set(status);
  return status;
}

/**
 * Follow update progress and, unless the user turned it off, check the feed once at
 * launch. A launch check is silent: being offline or unconfigured must never interrupt
 * the user.
 */
export async function startUpdateWatcher(
  checkAtLaunch = true,
  onLaunchCheck?: () => void,
): Promise<() => void> {
  if (!api.isTauri()) return () => {};
  const stop = await api.listenForUpdates((status) => updateState.set(status));
  try {
    const status = await refreshUpdateStatus();
    if (checkAtLaunch && status.configured && !status.managed_by_store && status.stage === 'idle') {
      // Fire without awaiting so offline or slow update feeds never stall startup.
      void api
        .checkUpdateAtLaunch(status.channel)
        .then((next) => {
          updateState.set(next);
          onLaunchCheck?.();
        })
        .catch(() => {
          // Offline or feed unavailable; "Check for Updates…" reports errors explicitly.
        });
    }
  } catch {
    // Offline or feed unavailable; "Check for Updates…" reports errors explicitly.
  }
  return stop;
}

/** Download the available update if needed, then install it and restart. */
export async function updateNow(processing: boolean | (() => boolean)): Promise<void> {
  if (updateNowInFlight) return;
  const checkProcessing = typeof processing === 'function' ? processing : () => processing;
  updateNowInFlight = true;
  updateError.set('');
  let attempt: UpdateAttempt | null = null;
  try {
    let status = get(updateState);
    if (status.stage === 'available') {
      if (!status.version) return;
      nextUpdateAttemptId += 1;
      attempt = { id: nextUpdateAttemptId, channel: status.channel, version: status.version };
      deferredInstallStore.set(null);
      activeUpdateAttempt = { ...attempt, sawDownloading: false };
      await api.downloadUpdate();
      status = await refreshUpdateStatus();
      const stillCurrent = activeUpdateAttempt?.id === attempt.id;
      if (stillCurrent) activeUpdateAttempt = null;
      if (
        !stillCurrent ||
        status.stage !== 'downloaded' ||
        !matchesAttempt(status, attempt) ||
        status.settings_recovery
      ) {
        return;
      }
      if (checkProcessing()) {
        deferredInstallStore.set(attempt);
        return;
      }
      await api.installUpdate();
      return;
    }
    if (status.stage === 'downloaded') {
      invalidateUpdateAttempt();
      if (!checkProcessing() && !status.settings_recovery) {
        await api.installUpdate();
      }
    }
  } catch (error) {
    if (attempt && activeUpdateAttempt?.id === attempt.id) {
      activeUpdateAttempt = null;
    }
    if (attempt && get(deferredInstallStore)?.id === attempt.id) {
      deferredInstallStore.set(null);
    }
    updateError.set(normalizeUpdateError(error));
    await refreshUpdateStatus().catch(() => undefined);
  } finally {
    updateNowInFlight = false;
  }
}

/** Consume an armed Update Now attempt once and install it if still eligible. */
export async function consumeDeferredUpdateInstall(
  attemptId: number,
  processing: boolean | (() => boolean),
): Promise<boolean> {
  const checkProcessing = typeof processing === 'function' ? processing : () => processing;
  const armed = get(deferredInstallStore);
  const status = get(updateState);
  if (
    !armed ||
    armed.id !== attemptId ||
    updateNowInFlight ||
    status.stage !== 'downloaded' ||
    !matchesAttempt(status, armed) ||
    status.settings_recovery ||
    checkProcessing()
  ) {
    return false;
  }
  deferredInstallStore.set(null);
  updateNowInFlight = true;
  updateError.set('');
  try {
    await api.installUpdate();
    return true;
  } catch (error) {
    updateError.set(normalizeUpdateError(error));
    await refreshUpdateStatus().catch(() => undefined);
    return false;
  } finally {
    updateNowInFlight = false;
  }
}
