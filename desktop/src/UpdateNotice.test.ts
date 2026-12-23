// @vitest-environment jsdom
import { cleanup, render, screen, waitFor, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it, onTestFinished, vi } from 'vitest';
import UpdateNotice from './UpdateNotice.svelte';
import UpdatePanel from './UpdatePanel.svelte';
import {
  emptyUpdateStatus,
  invalidateUpdateAttempt,
  startUpdateWatcher,
  updateDialogOpen,
  updateError,
  updateState,
} from './lib/updates';

const api = vi.hoisted(() => ({
  isTauri: vi.fn(() => true),
  updateStatus: vi.fn(),
  listenForUpdates: vi.fn(async () => () => {}),
  checkUpdateAtLaunch: vi.fn(),
  checkUpdate: vi.fn(),
  skipUpdate: vi.fn(),
  openUpdateDiscover: vi.fn(),
  openDownloadPage: vi.fn(async () => {}),
  openStoreUpdates: vi.fn(async () => {}),
  downloadUpdate: vi.fn(async () => {}),
  installUpdate: vi.fn(async () => {}),
  cancelUpdate: vi.fn(async () => {}),
  discardUpdate: vi.fn(async () => {}),
  recoverUpdateSettings: vi.fn(async () => {}),
}));
vi.mock('./lib/api', () => api);

const available = {
  ...emptyUpdateStatus,
  configured: true,
  stage: 'available',
  version: '0.0.13-beta.2',
  size: 300 * 1024 ** 2,
};

afterEach(cleanup);
beforeEach(() => {
  vi.clearAllMocks();
  window.localStorage?.clear();
  updateState.set(emptyUpdateStatus);
  updateDialogOpen.set(false);
});

it('checks the feed once at launch and stays quiet when nothing is configured', async () => {
  api.updateStatus.mockResolvedValue({ ...emptyUpdateStatus, configured: false });
  await startUpdateWatcher();
  expect(api.checkUpdateAtLaunch).not.toHaveBeenCalled();
  render(UpdateNotice);
  expect(screen.queryByRole('status')).toBeNull();
});

it('announces an available update at launch and updates now', async () => {
  api.updateStatus
    .mockResolvedValueOnce({ ...emptyUpdateStatus, configured: true })
    .mockResolvedValue({ ...available, stage: 'downloaded', downloaded: available.size });
  api.checkUpdateAtLaunch.mockResolvedValue(available);
  await startUpdateWatcher();
  expect(api.checkUpdateAtLaunch).toHaveBeenCalledWith('beta');
  const user = userEvent.setup();
  render(UpdateNotice);
  expect(await screen.findByText('LocalSR 0.0.13-beta.2 is available')).toBeTruthy();
  await user.click(screen.getByRole('button', { name: 'Update' }));
  await waitFor(() => expect(api.installUpdate).toHaveBeenCalledTimes(1));
  expect(api.downloadUpdate).toHaveBeenCalledTimes(1);
});

it('does not promise an install by itself for a download that Update did not start', async () => {
  // Downloaded from Settings or an earlier session: nothing installs it when the queue ends.
  invalidateUpdateAttempt();
  updateState.set({ ...available, stage: 'downloaded', downloaded: available.size });
  render(UpdateNotice, { processing: true });
  expect(
    await screen.findByText('Restart to update once the current queue finishes.'),
  ).toBeTruthy();
  expect(screen.queryByText('It installs as soon as the current queue finishes.')).toBeNull();
});

it('downloads during processing and installs once the queue finishes', async () => {
  updateState.set(available);
  api.updateStatus.mockResolvedValue({ ...available, stage: 'downloaded' });
  const user = userEvent.setup();
  const view = render(UpdateNotice, { processing: true });
  await user.click(screen.getByRole('button', { name: 'Update' }));
  await waitFor(() => expect(api.downloadUpdate).toHaveBeenCalledTimes(1));
  expect(
    await screen.findByText('It installs as soon as the current queue finishes.'),
  ).toBeTruthy();
  expect(api.installUpdate).not.toHaveBeenCalled();
  await view.rerender({ processing: false });
  await waitFor(() => expect(api.installUpdate).toHaveBeenCalledTimes(1));
});

it('hides a dismissed version until a newer one appears', async () => {
  updateState.set(available);
  const user = userEvent.setup();
  render(UpdateNotice);
  await user.click(screen.getByRole('button', { name: 'Close update notice' }));
  expect(screen.queryByText('LocalSR 0.0.13-beta.2 is available')).toBeNull();
  updateState.set({ ...available, version: '0.0.13-beta.3' });
  expect(await screen.findByText('LocalSR 0.0.13-beta.3 is available')).toBeTruthy();
});

it('skips only the selected version and hides behind the update dialog', async () => {
  updateState.set({ ...available, version: '1.0.0' });
  api.skipUpdate.mockResolvedValue({ ...available, version: '1.0.0', skipped_version: '1.0.0' });
  const user = userEvent.setup();
  render(UpdateNotice);
  await user.click(screen.getByRole('button', { name: 'Skip this version' }));
  await waitFor(() => expect(screen.queryByText('LocalSR 1.0.0 is available')).toBeNull());
  updateState.set({ ...available, version: '1.1.0', skipped_version: '1.0.0' });
  expect(await screen.findByText('LocalSR 1.1.0 is available')).toBeTruthy();
  updateDialogOpen.set(true);
  await waitFor(() => expect(screen.queryByText('LocalSR 1.1.0 is available')).toBeNull());
});

it('explains how to recover unreadable settings before updating', () => {
  updateState.set({ ...available, stage: 'downloaded', settings_recovery: true });
  render(UpdateNotice);
  expect(
    screen.getByText('Settings could not be read. Open Details to recover them before updating.'),
  ).toBeTruthy();
  expect(
    (screen.getByRole('button', { name: 'Restart to update' }) as HTMLButtonElement).disabled,
  ).toBe(true);
});

it('sends a .deb install to the download page instead of updating itself', async () => {
  updateState.set({
    ...available,
    // An earlier test dismissed the fixture's version for this module.
    version: '0.6.0-beta',
    size: 0,
    managed_by_package_manager: true,
    target: 'linux-x86_64-cpu-deb',
  });
  const user = userEvent.setup();
  render(UpdateNotice);
  expect(await screen.findByText('LocalSR 0.6.0-beta is available')).toBeTruthy();
  expect(screen.getByText('Download the new .deb and install it with apt.')).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Update' })).toBeNull();
  await user.click(screen.getByRole('button', { name: 'Download' }));
  expect(api.openDownloadPage).toHaveBeenCalledTimes(1);
  expect(api.downloadUpdate).not.toHaveBeenCalled();
  expect(api.installUpdate).not.toHaveBeenCalled();
});

it('sends a portable copy to the download page with the folder to move, never updating itself', async () => {
  updateState.set({
    ...available,
    // An earlier test dismissed the fixture's version for this module.
    version: '0.7.1-beta',
    size: 0,
    portable: true,
    target: 'windows-x86_64-cpu-native',
    message:
      'This is a portable copy of LocalSR. Download the new zip from the download page and move the folder LocalSR-Data into it.',
  });
  const user = userEvent.setup();
  render(UpdateNotice, { portableFolder: 'LocalSR-Data' });
  expect(await screen.findByText('LocalSR 0.7.1-beta is available')).toBeTruthy();
  expect(
    screen.getByText(
      'A portable copy is updated by hand: unpack the new zip, quit LocalSR, and move LocalSR-Data into the new folder.',
    ),
  ).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Update' })).toBeNull();
  expect(screen.getByRole('button', { name: "What's new" })).toBeTruthy();
  expect(screen.getByRole('button', { name: 'Close update notice' })).toBeTruthy();
  await user.click(screen.getByRole('button', { name: 'Download' }));
  expect(api.openDownloadPage).toHaveBeenCalledTimes(1);
  expect(api.downloadUpdate).not.toHaveBeenCalled();
  expect(api.installUpdate).not.toHaveBeenCalled();
  api.skipUpdate.mockResolvedValue({
    ...available,
    version: '0.7.1-beta',
    portable: true,
    skipped_version: '0.7.1-beta',
  });
  await user.click(screen.getByRole('button', { name: 'Skip this version' }));
  expect(api.skipUpdate).toHaveBeenCalledTimes(1);
  await waitFor(() => expect(screen.queryByText('LocalSR 0.7.1-beta is available')).toBeNull());
});

it('shows size and time left under the title while keeping the percentage on the right', async () => {
  onTestFinished(() => {
    vi.useRealTimers();
  });
  vi.useFakeTimers();

  const size = 310_000_000;
  const base = {
    ...available,
    stage: 'downloading' as const,
    version: '0.7.1',
    size,
    downloaded: 100_000_000,
  };
  updateState.set(base);
  render(UpdateNotice);
  expect(screen.getByText('Downloading LocalSR 0.7.1…')).toBeTruthy();
  expect(screen.getByText('100 of 310 MB')).toBeTruthy();

  for (let sec = 1; sec <= 4; sec += 1) {
    vi.advanceTimersByTime(1000);
    updateState.set({ ...base, downloaded: 100_000_000 + sec * 3_000_000 });
  }

  expect(await screen.findByText('112 of 310 MB · about 1 min left')).toBeTruthy();
  expect(screen.getByText('36%')).toBeTruthy();
});

it('shows an update failure as a plain inline message with Copy details', async () => {
  updateState.set({ ...available, version: '2.0.0' });
  updateError.set('Error: download interrupted');
  onTestFinished(() => updateError.set(''));
  render(UpdateNotice);
  const alert = await screen.findByRole('alert');
  expect(alert.textContent).toContain('download interrupted');
  expect(alert.textContent).not.toContain('Error:');
  expect(within(alert).getByRole('button', { name: 'Copy details' })).toBeTruthy();
});

it('does not auto-install after a cancelled Update Now followed by a manual download of the same version', async () => {
  const offer = { ...available, version: '0.8.0-rc.2', channel: 'beta' };
  const downloaded = { ...offer, stage: 'downloaded', downloaded: offer.size };
  let rejectFirstDownload!: (error: unknown) => void;
  api.downloadUpdate
    .mockImplementationOnce(
      () =>
        new Promise<void>((_resolve, reject) => {
          rejectFirstDownload = reject;
        }),
    )
    .mockResolvedValueOnce(undefined);
  api.updateStatus.mockResolvedValue(offer);
  updateState.set(offer);

  const user = userEvent.setup();
  const notice = render(UpdateNotice, { processing: true });
  const panel = render(UpdatePanel, { processing: true });

  await user.click(screen.getByRole('button', { name: 'Update' }));
  await waitFor(() => expect(api.downloadUpdate).toHaveBeenCalledTimes(1));

  // Cancel the in-flight Update Now download from UpdatePanel.
  updateState.set({ ...offer, stage: 'downloading', downloaded: offer.size / 2 });
  updateDialogOpen.set(true);
  await user.click(await screen.findByRole('button', { name: 'Cancel download' }));
  expect(api.cancelUpdate).toHaveBeenCalledTimes(1);
  rejectFirstDownload('Download cancelled');
  await waitFor(() => expect(screen.getByRole('button', { name: /Download update/ })).toBeTruthy());

  // Later, manually download the exact same version from UpdatePanel and let processing finish.
  api.updateStatus.mockResolvedValue(downloaded);
  await user.click(screen.getByRole('button', { name: /Download update/ }));
  await waitFor(() => expect(api.downloadUpdate).toHaveBeenCalledTimes(2));
  await waitFor(() =>
    expect(screen.getByRole('button', { name: 'Install and restart' })).toBeTruthy(),
  );

  updateDialogOpen.set(false);
  await notice.rerender({ processing: false });
  await panel.rerender({ processing: false });
  await Promise.resolve();
  await Promise.resolve();

  expect(api.installUpdate).not.toHaveBeenCalled();
});

it('does not auto-install after a failed Update Now followed by a manual download of the same version', async () => {
  const offer = { ...available, version: '0.8.0-rc.3', channel: 'beta' };
  api.downloadUpdate.mockRejectedValueOnce('network error');
  api.updateStatus.mockResolvedValue(offer);
  updateState.set(offer);

  const user = userEvent.setup();
  const view = render(UpdateNotice, { processing: true });
  await user.click(screen.getByRole('button', { name: 'Update' }));
  await waitFor(() => expect(api.downloadUpdate).toHaveBeenCalledTimes(1));
  await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('network error'));

  // Later manual download completes for the same version, then processing ends.
  updateState.set({ ...offer, stage: 'downloaded', downloaded: offer.size });
  await view.rerender({ processing: false });
  await Promise.resolve();
  await Promise.resolve();

  expect(api.installUpdate).not.toHaveBeenCalled();
});

it('defers and installs exactly once when a job starts during an Update Now download', async () => {
  const offer = { ...available, version: '0.8.0-rc.4', channel: 'beta' };
  const downloaded = { ...offer, stage: 'downloaded', downloaded: offer.size };
  let resolveDownload!: () => void;
  api.downloadUpdate.mockImplementationOnce(
    () =>
      new Promise<void>((resolve) => {
        resolveDownload = resolve;
      }),
  );
  api.updateStatus.mockResolvedValue(downloaded);
  updateState.set(offer);

  const user = userEvent.setup();
  const view = render(UpdateNotice, { processing: false });
  await user.click(screen.getByRole('button', { name: 'Update' }));
  await waitFor(() => expect(api.downloadUpdate).toHaveBeenCalledTimes(1));

  // A job starts while the download is still running.
  await view.rerender({ processing: true });
  resolveDownload();

  expect(
    await screen.findByText('It installs as soon as the current queue finishes.'),
  ).toBeTruthy();
  expect(api.installUpdate).not.toHaveBeenCalled();

  await view.rerender({ processing: false });
  await waitFor(() => expect(api.installUpdate).toHaveBeenCalledTimes(1));

  // Consumed once: subsequent state cycles must not trigger a second install.
  await view.rerender({ processing: true });
  await view.rerender({ processing: false });
  await Promise.resolve();
  await Promise.resolve();
  expect(api.installUpdate).toHaveBeenCalledTimes(1);
});

it('invalidates an armed deferred install on discard, replacement, or channel change', async () => {
  const user = userEvent.setup();

  // 1. Discard followed by a fresh download of the same version.
  const discardOffer = { ...available, version: '0.8.0-rc.5', channel: 'beta' };
  const discardDownloaded = { ...discardOffer, stage: 'downloaded', downloaded: discardOffer.size };
  api.updateStatus.mockResolvedValue(discardDownloaded);
  updateState.set(discardOffer);
  let view = render(UpdateNotice, { processing: true });
  await user.click(screen.getByRole('button', { name: 'Update' }));
  await waitFor(() =>
    expect(screen.getByText('LocalSR 0.8.0-rc.5 is ready to install')).toBeTruthy(),
  );
  updateState.set({ ...emptyUpdateStatus, configured: true, stage: 'idle' });
  updateState.set(discardDownloaded);
  await view.rerender({ processing: false });
  await Promise.resolve();
  await Promise.resolve();
  expect(api.installUpdate).not.toHaveBeenCalled();
  view.unmount();

  // 2. Replacement by a different version.
  const replaceOffer = { ...available, version: '0.8.0-rc.6', channel: 'beta' };
  api.updateStatus.mockResolvedValue({ ...replaceOffer, stage: 'downloaded' });
  updateState.set(replaceOffer);
  view = render(UpdateNotice, { processing: true });
  await user.click(screen.getByRole('button', { name: 'Update' }));
  await waitFor(() =>
    expect(screen.getByText('LocalSR 0.8.0-rc.6 is ready to install')).toBeTruthy(),
  );
  updateState.set({ ...replaceOffer, version: '0.8.0-rc.7', stage: 'downloaded' });
  await view.rerender({ processing: false });
  await Promise.resolve();
  await Promise.resolve();
  expect(api.installUpdate).not.toHaveBeenCalled();
  view.unmount();

  // 3. Channel change with the same version.
  const channelOffer = { ...available, version: '0.8.0-rc.8', channel: 'beta' };
  api.updateStatus.mockResolvedValue({ ...channelOffer, stage: 'downloaded' });
  updateState.set(channelOffer);
  view = render(UpdateNotice, { processing: true });
  await user.click(screen.getByRole('button', { name: 'Update' }));
  await waitFor(() =>
    expect(screen.getByText('LocalSR 0.8.0-rc.8 is ready to install')).toBeTruthy(),
  );
  updateState.set({ ...channelOffer, channel: 'stable', stage: 'downloaded' });
  await view.rerender({ processing: false });
  await Promise.resolve();
  await Promise.resolve();
  expect(api.installUpdate).not.toHaveBeenCalled();
});

it('guards Update and Skip while their invocations are pending', async () => {
  const offer = { ...available, version: '0.8.0-rc.9', channel: 'beta' };
  let resolveDownload!: () => void;
  api.downloadUpdate.mockImplementationOnce(
    () =>
      new Promise<void>((resolve) => {
        resolveDownload = resolve;
      }),
  );
  api.updateStatus.mockResolvedValue({ ...offer, stage: 'downloaded' });
  updateState.set(offer);

  const user = userEvent.setup();
  const view = render(UpdateNotice, { processing: true });
  const updateButton = screen.getByRole('button', { name: 'Update' }) as HTMLButtonElement;
  const skipButton = screen.getByRole('button', { name: 'Skip this version' }) as HTMLButtonElement;

  await user.click(updateButton);
  expect(updateButton.disabled).toBe(true);
  expect(skipButton.disabled).toBe(true);
  await user.click(updateButton);
  await user.click(skipButton);
  expect(api.downloadUpdate).toHaveBeenCalledTimes(1);
  expect(api.skipUpdate).not.toHaveBeenCalled();

  resolveDownload();
  await waitFor(() =>
    expect(screen.getByText('LocalSR 0.8.0-rc.9 is ready to install')).toBeTruthy(),
  );
  view.unmount();

  // Now guard Skip while api.skipUpdate is pending.
  const skipOffer = { ...available, version: '0.8.0-rc.10', channel: 'beta' };
  let resolveSkip!: (value: typeof skipOffer) => void;
  api.skipUpdate.mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        resolveSkip = resolve;
      }),
  );
  updateState.set(skipOffer);
  render(UpdateNotice);
  const nextUpdate = screen.getByRole('button', { name: 'Update' }) as HTMLButtonElement;
  const nextSkip = screen.getByRole('button', { name: 'Skip this version' }) as HTMLButtonElement;

  await user.click(nextSkip);
  expect(nextSkip.disabled).toBe(true);
  expect(nextUpdate.disabled).toBe(true);
  await user.click(nextSkip);
  await user.click(nextUpdate);
  expect(api.skipUpdate).toHaveBeenCalledTimes(1);
  expect(api.downloadUpdate).toHaveBeenCalledTimes(1);

  resolveSkip({ ...skipOffer, skipped_version: skipOffer.version });
  await waitFor(() => expect(screen.queryByText('LocalSR 0.8.0-rc.10 is available')).toBeNull());
});

it('keeps settings-recovery restrictions when Update Now finishes downloading during processing', async () => {
  const offer = { ...available, version: '0.8.0-rc.11', channel: 'beta' };
  const recoveredNeeded = {
    ...offer,
    stage: 'downloaded',
    downloaded: offer.size,
    settings_recovery: true,
  };
  api.updateStatus.mockResolvedValue(recoveredNeeded);
  updateState.set(offer);

  const user = userEvent.setup();
  const view = render(UpdateNotice, { processing: true });
  await user.click(screen.getByRole('button', { name: 'Update' }));
  expect(
    await screen.findByText(
      'Settings could not be read. Open Details to recover them before updating.',
    ),
  ).toBeTruthy();

  await view.rerender({ processing: false });
  await Promise.resolve();
  await Promise.resolve();
  expect(api.installUpdate).not.toHaveBeenCalled();

  // Even after settings are recovered, the user must confirm restart explicitly.
  updateState.set({ ...recoveredNeeded, settings_recovery: false });
  await Promise.resolve();
  await Promise.resolve();
  expect(api.installUpdate).not.toHaveBeenCalled();
});

it('installs immediately once when processing finishes during an Update Now download', async () => {
  const offer = { ...available, version: '0.8.0-rc.12', channel: 'beta' };
  let resolveDownload!: () => void;
  api.downloadUpdate.mockImplementationOnce(
    () =>
      new Promise<void>((resolve) => {
        resolveDownload = resolve;
      }),
  );
  api.updateStatus.mockResolvedValue({ ...offer, stage: 'downloaded', downloaded: offer.size });
  updateState.set(offer);

  const user = userEvent.setup();
  const view = render(UpdateNotice, { processing: true });
  await user.click(screen.getByRole('button', { name: 'Update' }));
  await waitFor(() => expect(api.downloadUpdate).toHaveBeenCalledTimes(1));

  // Processing ends before the download completes.
  await view.rerender({ processing: false });
  resolveDownload();
  await waitFor(() => expect(api.installUpdate).toHaveBeenCalledTimes(1));

  // No duplicate install on later updates.
  await view.rerender({ processing: true });
  await view.rerender({ processing: false });
  await Promise.resolve();
  expect(api.installUpdate).toHaveBeenCalledTimes(1);
});
