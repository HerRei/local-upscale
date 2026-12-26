// @vitest-environment jsdom
import { cleanup, render, screen, waitFor, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it, onTestFinished, vi } from 'vitest';
import UpdatePanel from './UpdatePanel.svelte';
import { resetLocaleForTests, setLocalePreference } from './lib/i18n';
import { updateDialogOpen, updateError, updateState } from './lib/updates';
const api = vi.hoisted(() => ({
  updateStatus: vi.fn(),
  listenForUpdates: vi.fn(async () => () => {}),
  openStoreUpdates: vi.fn(async () => {}),
  installUpdate: vi.fn(async () => {}),
  checkUpdate: vi.fn(),
  downloadUpdate: vi.fn(),
  discardUpdate: vi.fn(),
  setUpdateChannel: vi.fn(async () => {}),
  cancelUpdate: vi.fn(),
  recoverUpdateSettings: vi.fn(),
  openDownloadPage: vi.fn(async () => {}),
}));
vi.mock('./lib/api', () => api);
afterEach(cleanup);
beforeEach(() => {
  vi.clearAllMocks();
  updateDialogOpen.set(true);
  api.updateStatus.mockResolvedValue({
    configured: true,
    channel: 'beta',
    target: 'linux-x86_64-rocm-portable',
    stage: 'downloaded',
    version: '0.0.13-beta.2',
    notes: 'Cancellation fixes',
    size: 1024,
    downloaded: 1024,
    message: 'Signature verified.',
    settings_recovery: false,
  });
});
it('keeps install disabled throughout processing and cancellation', async () => {
  const user = userEvent.setup();
  const view = render(UpdatePanel, { processing: true });
  const install = await screen.findByRole('button', { name: 'Install and restart' });
  expect(install.matches(':disabled')).toBe(true);
  await user.click(install);
  expect(api.installUpdate).not.toHaveBeenCalled();
  await view.rerender({ processing: false });
  await user.click(install);
  await waitFor(() => expect(api.installUpdate).toHaveBeenCalledTimes(1));
});
it('explains an unconfigured feed without pretending the preview is current', async () => {
  api.updateStatus.mockResolvedValue({
    configured: false,
    channel: 'beta',
    stage: 'idle',
    message: 'Updates are not published for this preview yet.',
    settings_recovery: false,
  });
  const user = userEvent.setup();
  render(UpdatePanel);
  await screen.findByText('Updates are not published for this preview yet.');
  expect(screen.getByRole('button', { name: 'Check for updates' }).matches(':disabled')).toBe(true);
  expect(api.checkUpdate).not.toHaveBeenCalled();
});

it('uses Store updates and waits for the active queue to finish', async () => {
  api.updateStatus.mockResolvedValue({
    managed_by_store: true,
    configured: false,
    channel: '',
    stage: 'store',
    message: 'App and inference engine updates are provided together through Microsoft Store.',
    settings_recovery: false,
  });
  const user = userEvent.setup();
  const view = render(UpdatePanel, { processing: true });
  const button = await screen.findByRole('button', { name: 'Open Microsoft Store updates' });
  expect(button.matches(':disabled')).toBe(true);
  expect(screen.queryByLabelText('Release channel')).toBeNull();
  expect(screen.queryByRole('button', { name: 'Check for updates' })).toBeNull();
  expect(screen.queryByRole('button', { name: 'Install and restart' })).toBeNull();
  await user.click(button);
  expect(api.openStoreUpdates).not.toHaveBeenCalled();
  await view.rerender({ processing: false });
  await user.click(button);
  await waitFor(() => expect(api.openStoreUpdates).toHaveBeenCalledTimes(1));
  expect(api.checkUpdate).not.toHaveBeenCalled();
  expect(api.downloadUpdate).not.toHaveBeenCalled();
  expect(api.installUpdate).not.toHaveBeenCalled();
});

it('names the app licence and its missing warranty beside the FFmpeg notice', async () => {
  render(UpdatePanel);
  const notice = await screen.findByText(/FFmpeg project under the LGPLv2.1/);
  expect(notice.textContent).toMatch(
    /LocalSR is free software under the GNU AGPL v3 with the additional terms in\s+LICENSE-EXCEPTIONS, and comes with no warranty\./,
  );
});

it('keeps the release channel select without update or sound switches', async () => {
  render(UpdatePanel);
  await screen.findByText('Software update');
  expect(screen.getByLabelText('Release channel')).toBeTruthy();
  expect(screen.queryByLabelText('Check for updates when LocalSR starts')).toBeNull();
  expect(screen.queryByLabelText(/anonymous count/i)).toBeNull();
  expect(screen.queryByLabelText(/Play a sound/i)).toBeNull();
});
it('shows the host message when cancelling the download is refused', async () => {
  api.updateStatus.mockResolvedValue({
    configured: true,
    channel: 'beta',
    target: 'linux-x86_64-rocm-portable',
    stage: 'downloading',
    version: '0.0.13-beta.2',
    notes: '',
    size: 1024,
    downloaded: 100,
    message: '',
    settings_recovery: false,
  });
  api.cancelUpdate.mockRejectedValueOnce('The update could not be cancelled.');
  const user = userEvent.setup();
  render(UpdatePanel);
  await user.click(await screen.findByRole('button', { name: 'Cancel download' }));
  expect((await screen.findByRole('alert')).textContent).toContain('could not be cancelled');
});

it('offers a .deb install the download page, never a download inside the app', async () => {
  api.updateStatus.mockResolvedValue({
    configured: true,
    managed_by_package_manager: true,
    channel: 'beta',
    target: 'linux-x86_64-cpu-deb',
    stage: 'available',
    version: '0.6.0-beta',
    notes: 'Debian package',
    size: 0,
    downloaded: 0,
    message: 'Install it with apt.',
    settings_recovery: false,
  });
  const user = userEvent.setup();
  render(UpdatePanel);
  await user.click(await screen.findByRole('button', { name: 'Open download page' }));
  await waitFor(() => expect(api.openDownloadPage).toHaveBeenCalledTimes(1));
  expect(screen.getByRole('heading', { name: '0.6.0-beta' })).toBeTruthy();
  expect(screen.queryByRole('button', { name: /Download update/ })).toBeNull();
  expect(api.downloadUpdate).not.toHaveBeenCalled();
});

const portableParagraph =
  'This is a portable copy, so LocalSR does not replace it by itself. To update: download the new zip, unpack it, quit LocalSR, and move the folder LocalSR-Data from this folder into the new one. Your settings, recipes, queue, models and engines are in LocalSR-Data. LocalSR backs up your profile on the first launch of the new version.';
const portableStatus = {
  configured: true,
  managed_by_store: false,
  managed_by_package_manager: false,
  portable: true,
  channel: 'beta',
  target: 'windows-x86_64-cpu-native',
  stage: 'available',
  version: '0.7.1-beta',
  notes: 'Portable notes',
  size: 0,
  downloaded: 0,
  message:
    'This is a portable copy of LocalSR. Download the new zip from the download page and move the folder LocalSR-Data into it.',
  settings_recovery: false,
};

it('tells a portable copy how to update by hand and opens the download page', async () => {
  api.updateStatus.mockResolvedValue(portableStatus);
  const user = userEvent.setup();
  render(UpdatePanel, { portableFolder: 'LocalSR-Data' });
  expect(await screen.findByText(portableParagraph)).toBeTruthy();
  expect(
    screen.getByText('Installed build: windows-x86_64-cpu-native · portable copy'),
  ).toBeTruthy();
  expect(screen.getByRole('combobox', { name: 'Release channel' })).toBeTruthy();
  expect(screen.queryByText(/LocalSR backs up your profile before installation/)).toBeNull();
  expect(screen.queryByRole('button', { name: /Download update/ })).toBeNull();
  expect(screen.queryByRole('button', { name: 'Install and restart' })).toBeNull();
  await user.click(screen.getByRole('button', { name: 'Open download page' }));
  await waitFor(() => expect(api.openDownloadPage).toHaveBeenCalledTimes(1));
  expect(api.downloadUpdate).not.toHaveBeenCalled();
});

it('shows the portable paragraph and Check for updates before a version is found', async () => {
  api.updateStatus.mockResolvedValue({
    ...portableStatus,
    stage: 'idle',
    version: '',
    notes: '',
    message: '',
  });
  render(UpdatePanel, { portableFolder: 'LocalSR-Data' });
  expect(await screen.findByText(portableParagraph)).toBeTruthy();
  expect(screen.getByRole('button', { name: 'Check for updates' })).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Open download page' })).toBeNull();
});

it('shows size and time left while an update downloads without MB downloaded', async () => {
  onTestFinished(() => {
    vi.useRealTimers();
  });
  vi.useFakeTimers();

  const size = 310_000_000;
  const base = {
    configured: true,
    managed_by_store: false,
    managed_by_package_manager: false,
    channel: 'beta',
    target: 'linux-x86_64-rocm-portable',
    stage: 'downloading' as const,
    version: '0.7.1',
    notes: '',
    size,
    downloaded: 100_000_000,
    message: '',
    settings_recovery: false,
  };
  api.updateStatus.mockResolvedValue(base);
  render(UpdatePanel);
  await screen.findByText('100 of 310 MB');

  for (let sec = 1; sec <= 4; sec += 1) {
    vi.advanceTimersByTime(1000);
    updateState.set({ ...base, downloaded: 100_000_000 + sec * 3_000_000 });
  }

  expect(await screen.findByText('112 of 310 MB · about 1 min left')).toBeTruthy();
  expect(screen.queryByText(/MB downloaded/)).toBeNull();
});

it('locks channel switching and update checks while swap recovery restart is pending', async () => {
  api.updateStatus.mockResolvedValue({
    configured: true,
    managed_by_store: false,
    managed_by_package_manager: false,
    channel: 'beta',
    target: 'macos-arm64-mps',
    stage: 'error',
    version: '0.7.1',
    notes: '',
    size: 0,
    downloaded: 0,
    message:
      'Update was interrupted during bundle swap; restart LocalSR to finish recovery. io error',
    settings_recovery: false,
    recovery_restart_required: true,
  });
  render(UpdatePanel);
  await screen.findByText(/restart LocalSR to finish recovery/i);
  expect(screen.getByLabelText('Release channel').matches(':disabled')).toBe(true);
  expect(screen.getByRole('button', { name: 'Check for updates' }).matches(':disabled')).toBe(true);
  expect(api.discardUpdate).not.toHaveBeenCalled();
});

it('shows an update failure as a plain inline message with Copy details', async () => {
  updateError.set('Error: signature check failed');
  onTestFinished(() => updateError.set(''));
  render(UpdatePanel);
  const alert = await screen.findByRole('alert');
  expect(alert.textContent).toContain('signature check failed');
  expect(alert.textContent).not.toContain('Error:');
  expect(within(alert).getByRole('button', { name: 'Copy details' })).toBeTruthy();
});

it('the same for an update', async () => {
  const portableUrl = 'https://localsr.com/download/#portable';
  const coded = {
    code: 'unreachable' as const,
    hosts: ['localsr.com', 'github.com'],
    portable_url: portableUrl,
  };
  api.updateStatus.mockResolvedValue({
    configured: true,
    managed_by_store: false,
    managed_by_package_manager: false,
    channel: 'beta',
    target: 'windows-x86_64-cpu-native',
    stage: 'idle',
    version: '',
    notes: '',
    size: 0,
    downloaded: 0,
    message: '',
    settings_recovery: false,
  });
  api.checkUpdate.mockRejectedValueOnce(coded);
  onTestFinished(() => updateError.set(''));
  const user = userEvent.setup();
  render(UpdatePanel);

  await user.click(await screen.findByRole('button', { name: 'Check for updates' }));

  expect(await screen.findByText('Could not reach localsr.com or github.com.')).toBeTruthy();
  expect(
    screen.getByText('Check your connection, or a firewall or antivirus that blocks them.'),
  ).toBeTruthy();
  const portable = screen.getByRole('button', { name: 'Portable download' });
  expect(portable.getAttribute('title')).toBe(
    'Opens the download page for the portable copy, which has its engine inside.',
  );
  await user.click(portable);
  await waitFor(() => expect(api.openDownloadPage).toHaveBeenCalledWith(portableUrl));

  api.openDownloadPage.mockRejectedValueOnce({
    code: 'no_handler',
    path_or_url: portableUrl,
  });
  await user.click(portable);
  expect(await screen.findByText('No web browser is set up on this system.')).toBeTruthy();
  expect(screen.getByRole('button', { name: 'Copy link' })).toBeTruthy();

  api.checkUpdate.mockResolvedValueOnce({
    configured: true,
    managed_by_store: false,
    managed_by_package_manager: false,
    channel: 'beta',
    target: 'windows-x86_64-cpu-native',
    stage: 'idle',
    version: '',
    notes: '',
    size: 0,
    downloaded: 0,
    message: 'LocalSR is up to date.',
    settings_recovery: false,
  });
  expect(screen.getByRole('button', { name: 'Not now' })).toBeTruthy();
  await user.click(screen.getByRole('button', { name: 'Try again' }));
  await waitFor(() => expect(api.checkUpdate).toHaveBeenCalledTimes(2));
});

it.each([
  [
    'available',
    'A compatible signed update is available.',
    'Ein kompatibles signiertes Update ist verfügbar.',
  ],
  [
    'current',
    'No newer compatible release is available in this channel.',
    'In diesem Kanal ist keine neuere kompatible Version verfügbar.',
  ],
  [
    'downloaded',
    'Signature verified. Install when your queue has finished.',
    'Signatur geprüft. Installiere das Update, sobald deine Warteschlange fertig ist.',
  ],
  [
    'installing',
    'Backing up data and preparing the verified update…',
    'Daten werden gesichert und das geprüfte Update wird vorbereitet …',
  ],
])('localizes the host update status %s in German', async (stage, message, expected) => {
  setLocalePreference('de');
  onTestFinished(resetLocaleForTests);
  api.updateStatus.mockResolvedValue({
    configured: true,
    channel: 'beta',
    stage,
    version: '0.8.1',
    message,
    settings_recovery: false,
  });
  render(UpdatePanel);
  await screen.findByText(expected);
});

it('keeps a coded host refusal localizable in the German update panel', async () => {
  setLocalePreference('de');
  onTestFinished(resetLocaleForTests);
  api.cancelUpdate.mockRejectedValue({
    code: 'errors.host.updateInstalling',
    detail: 'An update is being installed',
  });
  api.updateStatus.mockResolvedValue({
    configured: true,
    channel: 'beta',
    stage: 'downloading',
    version: '0.8.1',
    message: '',
    settings_recovery: false,
  });
  const user = userEvent.setup();
  render(UpdatePanel);
  await user.click(await screen.findByRole('button', { name: /Download abbrechen/ }));
  await screen.findByText('Ein Update wird gerade installiert.');
  expect(screen.queryByText('[object Object]')).toBeNull();
});

it('shows edition-not-ready status cleanly in English and German without unreachable error and keeps Check for updates enabled', async () => {
  updateError.set('');
  const status = {
    configured: true,
    managed_by_store: false,
    managed_by_package_manager: false,
    channel: 'beta',
    target: 'linux-x86_64-xpu-native',
    stage: 'unavailable',
    version: '',
    notes: '',
    size: 0,
    downloaded: 0,
    message: "A newer LocalSR is out, but the build for this edition isn't ready yet.",
    settings_recovery: false,
  };
  api.updateStatus.mockResolvedValue(status);
  const view = render(UpdatePanel);
  await screen.findByText(
    "A newer LocalSR is out, but the build for this edition isn't ready yet.",
  );
  expect(screen.queryByRole('alert')).toBeNull();
  expect(screen.queryByText(/Could not reach/i)).toBeNull();
  const checkButton = screen.getByRole('button', { name: 'Check for updates' });
  expect(checkButton.matches(':disabled')).toBe(false);
  view.unmount();

  setLocalePreference('de');
  onTestFinished(resetLocaleForTests);
  render(UpdatePanel);
  await screen.findByText(
    'Eine neuere Version von LocalSR ist erschienen, aber der Build für diese Edition ist noch nicht fertig.',
  );
  expect(screen.queryByRole('alert')).toBeNull();
  expect(screen.getByRole('button', { name: 'Nach Updates suchen' }).matches(':disabled')).toBe(
    false,
  );
});

it('saves a chosen release channel at once, without a check (bug hunt F7)', async () => {
  const user = userEvent.setup();
  const idle = {
    configured: true,
    channel: 'beta',
    target: 'macos-arm64-mps',
    stage: 'idle',
    version: '',
    notes: '',
    size: 0,
    downloaded: 0,
    message: '',
    settings_recovery: false,
  };
  api.updateStatus.mockResolvedValue(idle);
  api.discardUpdate.mockResolvedValue(undefined);
  render(UpdatePanel);
  const select = await screen.findByLabelText('Release channel');
  await waitFor(() => expect(select.matches(':disabled')).toBe(false));
  api.updateStatus.mockResolvedValue({ ...idle, channel: 'stable' });
  await user.selectOptions(select, 'stable');
  await waitFor(() => expect(api.setUpdateChannel).toHaveBeenCalledWith('stable'));
  expect(api.discardUpdate).toHaveBeenCalledTimes(1);
  expect(api.discardUpdate.mock.invocationCallOrder[0]).toBeLessThan(
    api.setUpdateChannel.mock.invocationCallOrder[0],
  );
  expect(api.checkUpdate).not.toHaveBeenCalled();
  expect((select as HTMLSelectElement).value).toBe('stable');
});
