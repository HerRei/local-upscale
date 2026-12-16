import { get, writable } from 'svelte/store';
import * as api from './api';
import { extractFeedUnreachableError } from './engines';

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

/** The one update state shared by the launch notice, the app menu and the update dialog. */
export const updateState = writable<api.UpdateStatus>(emptyUpdateStatus);
export const updateDialogOpen = writable(false);
export const updateError = writable<unknown>('');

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
export async function updateNow(processing: boolean): Promise<void> {
  updateError.set('');
  try {
    let status = get(updateState);
    if (status.stage === 'available') {
      await api.downloadUpdate();
      status = await refreshUpdateStatus();
    }
    if (status.stage === 'downloaded' && !processing && !status.settings_recovery) {
      await api.installUpdate();
    }
  } catch (error) {
    updateError.set(normalizeUpdateError(error));
    await refreshUpdateStatus().catch(() => undefined);
  }
}
