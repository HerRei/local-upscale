import { beforeEach, expect, it, vi } from 'vitest';

const api = vi.hoisted(() => ({
  isTauri: vi.fn(() => true),
  updateStatus: vi.fn(),
  listenForUpdates: vi.fn(async () => () => {}),
  checkUpdateAtLaunch: vi.fn(),
  downloadUpdate: vi.fn(async () => {}),
  installUpdate: vi.fn(async () => {}),
}));
vi.mock('./api', () => api);

import { get } from 'svelte/store';
import {
  consumeDeferredUpdateInstall,
  deferredUpdateInstall,
  emptyUpdateStatus,
  invalidateUpdateAttempt,
  startUpdateWatcher,
  updateNow,
  updateState,
} from './updates';

beforeEach(() => {
  vi.clearAllMocks();
  invalidateUpdateAttempt();
  updateState.set(emptyUpdateStatus);
  api.updateStatus.mockResolvedValue({
    configured: true,
    managed_by_store: false,
    managed_by_package_manager: false,
    channel: 'beta',
    target: 'darwin-aarch64-mps-native',
    stage: 'idle',
    version: '',
    notes: '',
    size: 0,
    downloaded: 0,
    message: '',
    settings_recovery: false,
  });
  api.checkUpdateAtLaunch.mockResolvedValue({ stage: 'idle' });
});

it('checks the feed at launch only while the setting is on', async () => {
  await startUpdateWatcher(false);
  expect(api.checkUpdateAtLaunch).not.toHaveBeenCalled();
  // It still follows progress, so Check for Updates… keeps working.
  expect(api.listenForUpdates).toHaveBeenCalledTimes(1);

  await startUpdateWatcher(true);
  expect(api.checkUpdateAtLaunch).toHaveBeenCalledWith('beta');
});

it('returns before the launch check resolves and updates state when it finishes', async () => {
  let resolveCheck!: (value: { stage: string; version: string }) => void;
  api.checkUpdateAtLaunch.mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        resolveCheck = resolve;
      }),
  );
  const onLaunchCheck = vi.fn();
  const stop = await startUpdateWatcher(true, onLaunchCheck);
  expect(typeof stop).toBe('function');
  expect(api.checkUpdateAtLaunch).toHaveBeenCalledWith('beta');
  expect(onLaunchCheck).not.toHaveBeenCalled();

  resolveCheck({ stage: 'available', version: '0.6.3' });
  await Promise.resolve();
  await Promise.resolve();
  expect(get(updateState)).toMatchObject({ stage: 'available', version: '0.6.3' });
  expect(onLaunchCheck).toHaveBeenCalledOnce();
});

it.each([
  'windows-x86_64-cuda-native',
  'windows-x86_64-directml-native',
  'linux-x86_64-rocm-native',
])('a %s build follows the launch-check setting as the Mac build does', async (target) => {
  api.updateStatus.mockResolvedValue({ ...(await api.updateStatus()), target });
  await startUpdateWatcher(false);
  expect(api.checkUpdateAtLaunch).not.toHaveBeenCalled();
  await startUpdateWatcher(true);
  expect(api.checkUpdateAtLaunch).toHaveBeenCalledWith('beta');
});

it('checks live processing state after download, arms deferred install, and consumes it once', async () => {
  const offer = {
    ...emptyUpdateStatus,
    configured: true,
    channel: 'beta',
    stage: 'available',
    version: '0.8.0',
  };
  const downloaded = { ...offer, stage: 'downloaded' };
  let processing = false;
  let resolveDownload!: () => void;
  api.downloadUpdate.mockImplementationOnce(
    () =>
      new Promise<void>((resolve) => {
        resolveDownload = resolve;
      }),
  );
  api.updateStatus.mockResolvedValue(downloaded);
  updateState.set(offer);

  const pending = updateNow(() => processing);
  // Concurrent Update Now call while the first is in flight is ignored.
  await updateNow(() => processing);
  expect(api.downloadUpdate).toHaveBeenCalledTimes(1);

  // Processing begins while the download is still running.
  processing = true;
  resolveDownload();
  await pending;

  expect(api.installUpdate).not.toHaveBeenCalled();
  const armed = get(deferredUpdateInstall);
  expect(armed).toMatchObject({ channel: 'beta', version: '0.8.0' });

  // While processing is still true, consuming refuses without clearing the armed request.
  expect(await consumeDeferredUpdateInstall(armed!.id, () => processing)).toBe(false);
  expect(api.installUpdate).not.toHaveBeenCalled();
  expect(get(deferredUpdateInstall)).toEqual(armed);

  // Once processing finishes, consuming installs once and clears the request.
  processing = false;
  expect(await consumeDeferredUpdateInstall(armed!.id, () => processing)).toBe(true);
  expect(api.installUpdate).toHaveBeenCalledTimes(1);
  expect(get(deferredUpdateInstall)).toBeNull();

  // A second consume for the same attempt does nothing.
  expect(await consumeDeferredUpdateInstall(armed!.id, () => processing)).toBe(false);
  expect(api.installUpdate).toHaveBeenCalledTimes(1);
});

it('does not arm or install when invalidated during download even if download resolves', async () => {
  const offer = {
    ...emptyUpdateStatus,
    configured: true,
    channel: 'beta',
    stage: 'available',
    version: '0.8.0',
  };
  let resolveDownload!: () => void;
  api.downloadUpdate.mockImplementationOnce(
    () =>
      new Promise<void>((resolve) => {
        resolveDownload = resolve;
      }),
  );
  api.updateStatus.mockResolvedValue({ ...offer, stage: 'downloaded' });
  updateState.set(offer);

  const pending = updateNow(() => false);
  // Cancel / discard invalidates the active attempt before download resolves.
  invalidateUpdateAttempt();
  resolveDownload();
  await pending;

  expect(api.installUpdate).not.toHaveBeenCalled();
  expect(get(deferredUpdateInstall)).toBeNull();
});

it('never arms deferred install on download failure or settings recovery', async () => {
  const offer = {
    ...emptyUpdateStatus,
    configured: true,
    channel: 'beta',
    stage: 'available',
    version: '0.8.0',
  };
  api.downloadUpdate.mockRejectedValueOnce('cancelled');
  api.updateStatus.mockResolvedValue(offer);
  updateState.set(offer);

  await updateNow(() => true);
  expect(get(deferredUpdateInstall)).toBeNull();

  // Settings recovery also blocks both immediate and deferred install.
  api.downloadUpdate.mockResolvedValueOnce(undefined);
  api.updateStatus.mockResolvedValue({
    ...offer,
    stage: 'downloaded',
    settings_recovery: true,
  });
  await updateNow(() => true);
  expect(api.installUpdate).not.toHaveBeenCalled();
  expect(get(deferredUpdateInstall)).toBeNull();
});
