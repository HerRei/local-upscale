// @vitest-environment jsdom
import { cleanup, render, screen, waitFor, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it, onTestFinished, vi } from 'vitest';
import UpdateNotice from './UpdateNotice.svelte';
import {
  emptyUpdateStatus,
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
  skipUpdate: vi.fn(),
  openUpdateDiscover: vi.fn(),
  openDownloadPage: vi.fn(async () => {}),
  downloadUpdate: vi.fn(async () => {}),
  installUpdate: vi.fn(async () => {}),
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
    (screen.getByRole('button', { name: 'Restart to Update' }) as HTMLButtonElement).disabled,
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
      'A portable copy is updated by hand: download the new zip and move LocalSR-Data into it.',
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
