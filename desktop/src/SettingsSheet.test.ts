// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';

const api = vi.hoisted(() => ({
  checkExternalFFmpeg: vi.fn<
    (path: string) => Promise<{
      ok: boolean;
      path: string;
      version: string;
      h264: boolean;
      hevc: boolean;
      prores: boolean;
      error: string;
    }>
  >(async (path) => ({
    ok: true,
    path,
    version: '7.1',
    h264: true,
    hevc: true,
    prores: true,
    error: '',
  })),
  chooseExternalFFmpeg: vi.fn<() => Promise<string | null>>(async () => null),
  nvidiaPackStatus: vi.fn(async () => ({
    supported: true,
    present: false,
    installed: false,
    size: 1912137577,
    consent: 'TensorRT-SLA-10.16.1.11',
  })),
  changeNvidiaPack: vi.fn<(action: string, consent?: string) => Promise<void>>(
    async () => undefined,
  ),
  cancelNvidiaPackInstall: vi.fn(async () => undefined),
  listenForNvidiaPackProgress: vi.fn(
    async (_handler: (progress: { downloaded: number; total: number }) => void) => () => {},
  ),
  openNvidiaLicence: vi.fn(async () => undefined),
  detectExternalFFmpeg: vi.fn<() => Promise<string[]>>(async () => []),
  updateStatus: vi.fn(async () => ({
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
  })),
  listenForUpdates: vi.fn(async () => () => {}),
}));
vi.mock('./lib/api', () => api);

import SettingsSheet from './SettingsSheet.svelte';
import { demoSnapshot } from './lib/demo';
import { isLocaleComplete, resetLocaleForTests, setLocalePreference } from './lib/i18n';
import type { CapabilityInfo, SettingsSection, UiSettings } from './lib/types';

afterEach(() => {
  cleanup();
  localStorage.removeItem('localsr.i18n.pseudo');
  resetLocaleForTests();
});

function withPlatform(platform: string, userAgent?: string): () => void {
  const platformDesc = Object.getOwnPropertyDescriptor(navigator, 'platform');
  const uaDesc = Object.getOwnPropertyDescriptor(navigator, 'userAgent');
  Object.defineProperty(navigator, 'platform', { value: platform, configurable: true });
  if (userAgent !== undefined) {
    Object.defineProperty(navigator, 'userAgent', { value: userAgent, configurable: true });
  }
  return () => {
    if (platformDesc) Object.defineProperty(navigator, 'platform', platformDesc);
    else delete (navigator as unknown as Record<string, unknown>).platform;
    if (uaDesc) Object.defineProperty(navigator, 'userAgent', uaDesc);
    else delete (navigator as unknown as Record<string, unknown>).userAgent;
  };
}

const macCapabilities: CapabilityInfo = {
  ...demoSnapshot().capabilities,
  devices: [
    {
      id: 'mps',
      type: 'mps',
      name: 'Apple GPU (Metal)',
      total_memory: 16 * 1024 ** 3,
      free_memory: 12 * 1024 ** 3,
      supports_fp16: true,
      is_integrated: true,
      recommended_tile_sizes: [128, 256],
      neural_engine: true,
    },
    ...demoSnapshot().capabilities.devices,
  ],
  media: {
    system_codecs: {
      label: 'macOS',
      decode: ['h264', 'hevc'],
      encode: ['h264', 'hevc', 'prores'],
      containers: ['mp4', 'mov'],
    },
    image_output: ['heic'],
    external_ffmpeg: { detected: [], candidates: [] },
  },
};

function renderSheet(overrides: Record<string, unknown> = {}) {
  const snapshot = demoSnapshot();
  const props = {
    settings: { ...snapshot.settings },
    capabilities: macCapabilities,
    engines: snapshot.engines,
    updateStatus: {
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
    },
    section: 'general' as SettingsSection,
    focusTarget: null as 'hardware' | 'ffmpeg' | null,
    settingsLocked: false,
    defaultModelDirectory: '/Users/demo/Library/Application Support/LocalSR/models',
    modelDirectoryMissing: false,
    movingModels: false,
    modelMoveProgress: null,
    cacheSize: 2048,
    cacheBusy: false,
    linuxMenuAvailable: false,
    linuxMenuOffer: false,
    linuxMenuInstalled: false,
    linuxMenuBusy: false,
    setPreference: vi.fn(),
    updateSettings: vi.fn(),
    chooseModelFolder: vi.fn(async () => undefined),
    resetModelFolder: vi.fn(async () => undefined),
    clearCache: vi.fn(async () => undefined),
    loadCacheSize: vi.fn(),
    refreshCapabilities: vi.fn(async () => true),
    onOpenEngineManager: vi.fn(),
    onOpenIntegrations: vi.fn(),
    onOpenUpdates: vi.fn(),
    onInstallLinuxMenu: vi.fn(async () => undefined),
    onUninstallLinuxMenu: vi.fn(async () => undefined),
    onClose: vi.fn(),
    ...overrides,
  };
  return { ...render(SettingsSheet, props), props };
}

const stick = {
  data_directory: 'E:\\LocalSR\\LocalSR-Data',
  folder_name: 'LocalSR-Data',
  free_bytes: 41_000_000_000,
};

describe('SettingsSheet', () => {
  it('downloads the NVIDIA pack only after the user agrees to NVIDIA terms', async () => {
    const user = userEvent.setup();
    renderSheet({
      section: 'performance',
      capabilities: {
        ...macCapabilities,
        devices: [
          ...macCapabilities.devices,
          {
            id: 'cuda:0',
            type: 'cuda',
            name: 'NVIDIA RTX',
            supports_fp16: true,
            total_memory: 16 * 1024 ** 3,
            free_memory: 12 * 1024 ** 3,
            is_integrated: false,
            recommended_tile_sizes: [128, 256],
          },
        ],
      },
    });
    const button = await screen.findByRole('button', { name: 'Agree and install' });
    expect((button as HTMLButtonElement).disabled).toBe(true);
    expect(api.changeNvidiaPack).not.toHaveBeenCalled();
    expect(screen.getByText('TensorRT acceleration (NVIDIA GPUs)')).toBeTruthy();
    expect(screen.queryByText('NVIDIA acceleration pack')).toBeNull();
    expect(
      screen.getByText(
        /NVIDIA and TensorRT are trademarks of NVIDIA Corporation\. LocalSR is not affiliated with or endorsed by NVIDIA\./,
      ),
    ).toBeTruthy();
    await user.click(
      screen.getByRole('button', { name: /NVIDIA TensorRT SDK license agreement/i }),
    );
    expect(api.openNvidiaLicence).toHaveBeenCalledOnce();
    await user.click(
      screen.getByRole('checkbox', {
        name: 'I have read and accept the NVIDIA TensorRT SDK License Agreement and the NVIDIA Software License Agreement for the TensorRT wheels linked above, and confirm I am of legal age and have authority to accept them.',
      }),
    );
    expect((button as HTMLButtonElement).disabled).toBe(false);
    api.nvidiaPackStatus.mockResolvedValueOnce({
      supported: true,
      present: true,
      installed: true,
      size: 1912137577,
      consent: 'TensorRT-SLA-10.16.1.11',
    });
    await user.click(button);
    expect(api.changeNvidiaPack).toHaveBeenCalledWith('install', 'TensorRT-SLA-10.16.1.11');
    const remove = await screen.findByRole('button', { name: 'Remove' });
    await user.click(remove);
    expect(api.changeNvidiaPack).toHaveBeenCalledWith('remove', undefined);
  });

  it('shows NVIDIA pack download progress and cancels it without an error', async () => {
    const user = userEvent.setup();
    let report: ((progress: { downloaded: number; total: number }) => void) | null = null;
    api.listenForNvidiaPackProgress.mockImplementationOnce(async (handler) => {
      report = handler;
      return () => {};
    });
    let fail: ((error: Error) => void) | null = null;
    api.changeNvidiaPack.mockImplementationOnce(
      () =>
        new Promise<void>((_resolve, reject) => {
          fail = reject;
        }),
    );
    api.cancelNvidiaPackInstall.mockImplementationOnce(async () => {
      fail?.(new Error('NVIDIA acceleration pack download cancelled'));
    });
    renderSheet({
      section: 'performance',
      capabilities: {
        ...macCapabilities,
        devices: [
          ...macCapabilities.devices,
          {
            id: 'cuda:0',
            type: 'cuda',
            name: 'NVIDIA RTX',
            supports_fp16: true,
            total_memory: 16 * 1024 ** 3,
            free_memory: 12 * 1024 ** 3,
            is_integrated: false,
            recommended_tile_sizes: [128, 256],
          },
        ],
      },
    });
    const install = await screen.findByRole('button', { name: 'Agree and install' });
    await user.click(screen.getByRole('checkbox', { name: /I have read and accept/ }));
    await user.click(install);
    await waitFor(() => expect(report).not.toBeNull());
    report!({ downloaded: 512 * 1024 ** 2, total: 1912137577 });
    expect(
      await screen.findByText(/Downloading TensorRT from NVIDIA: .+ of .+\. LocalSR keeps working/),
    ).toBeTruthy();
    await user.click(screen.getByRole('button', { name: 'Cancel download' }));
    expect(api.cancelNvidiaPackInstall).toHaveBeenCalledOnce();
    await waitFor(() => expect(screen.queryByText(/Downloading TensorRT/)).toBeNull());
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('tells a portable copy that it adds no file-manager actions', () => {
    renderSheet({ section: 'general', portable: stick });
    expect(screen.getByText(/A portable copy adds no file-manager actions or menus/)).toBeTruthy();
    expect(screen.queryByText('Optional right-click actions for your file manager.')).toBeNull();
  });

  it('shows a portable copy its data folder first in Storage, with Reveal also while locked', async () => {
    const restore = withPlatform('Win32', 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)');
    try {
      const user = userEvent.setup();
      const revealDataFolder = vi.fn(async () => undefined);
      const loadDataFolder = vi.fn();
      renderSheet({
        section: 'storage',
        portable: stick,
        settingsLocked: true,
        defaultModelDirectory: 'E:\\LocalSR\\LocalSR-Data\\models',
        revealDataFolder,
        loadDataFolder,
      });
      const panel = screen.getByRole('tabpanel');
      const labels = [...panel.querySelectorAll('.setting-block > .setting-label')].map(
        (label) => label.textContent,
      );
      expect(labels.slice(0, 2)).toEqual(['Data folder', 'Model folder']);
      expect(
        screen.getByText(
          'This is a portable copy. LocalSR keeps its settings, recipes, queue, models, engines, logs and caches in this folder beside the app. Results are saved where you choose.',
        ),
      ).toBeTruthy();
      const reveal = screen.getByRole('button', { name: 'Show the data folder in File Explorer' });
      expect(reveal.getAttribute('title')).toBe('Show the data folder in File Explorer');
      const field = reveal.closest('.directory-field') as HTMLElement;
      expect(within(field).getByText('Reveal')).toBeTruthy();
      expect(field.querySelector('.file-name')?.getAttribute('title')).toBe(
        'E:\\LocalSR\\LocalSR-Data',
      );
      expect(screen.getByText('41.0 GB free on this drive')).toBeTruthy();
      expect(loadDataFolder).toHaveBeenCalledTimes(1);
      // Changing settings is locked while a job runs; showing the folder is not.
      expect(
        (screen.getByRole('button', { name: /^Model folder / }) as HTMLButtonElement).disabled,
      ).toBe(true);
      expect((reveal as HTMLButtonElement).disabled).toBe(false);
      await user.click(reveal);
      expect(revealDataFolder).toHaveBeenCalledTimes(1);
      expect(document.getElementById('settings-model-folder-desc')?.textContent?.trim()).toBe(
        'Where downloaded models are stored. Changing it moves installed models there. A folder outside the data folder does not travel with this copy.',
      );
    } finally {
      restore();
    }
  });

  it('names Finder on a Mac, leaves out the free space the host cannot read, and has no block in an installed copy', async () => {
    const restore = withPlatform('MacIntel', 'Mozilla/5.0 (Macintosh; Intel Mac OS X)');
    try {
      const view = renderSheet({ section: 'storage', portable: { ...stick, free_bytes: null } });
      expect(screen.getByRole('button', { name: 'Show the data folder in Finder' })).toBeTruthy();
      expect(screen.queryByText(/free on this drive/)).toBeNull();
      view.unmount();
      const loadDataFolder = vi.fn();
      renderSheet({ section: 'storage', loadDataFolder });
      expect(screen.queryByText('Data folder')).toBeNull();
      expect(screen.queryByRole('button', { name: /Show the data folder/ })).toBeNull();
      expect(loadDataFolder).not.toHaveBeenCalled();
      expect(document.getElementById('settings-model-folder-desc')?.textContent?.trim()).toBe(
        'Where downloaded models are stored. Changing it moves installed models there.',
      );
    } finally {
      restore();
    }
  });

  describe('the Preview on photo row', () => {
    const row = () => screen.getByLabelText('Preview on photo') as HTMLSelectElement;

    it('has two options, Automatic and When I click', () => {
      renderSheet();
      expect([...row().options].map((option) => option.textContent)).toEqual([
        'Automatic',
        'When I click',
      ]);
      expect([...row().options].map((option) => option.value)).toEqual(['auto', 'manual']);
      expect(row().value).toBe('auto');
    });

    it('shows a stored off as When I click and a stored live as Automatic', () => {
      const snapshot = demoSnapshot();
      const first = renderSheet({ settings: { ...snapshot.settings, preview_patch: 'off' } });
      expect(row().value).toBe('manual');
      first.unmount();
      const second = renderSheet({ settings: { ...snapshot.settings, preview_patch: 'live' } });
      expect(row().value).toBe('auto');
      second.unmount();
      renderSheet({ settings: { ...snapshot.settings, preview_patch: 'manual' } });
      expect(row().value).toBe('manual');
    });

    it('the description names Reflections and Kandinsky ImageSR', () => {
      renderSheet();
      const text = document.getElementById('settings-preview-patch-desc')?.textContent ?? '';
      expect(text.replace(/\s+/g, ' ').trim()).toBe(
        'Shows what the ticked fixes and the size do on a part of the open photo before you start. Automatic updates the square by itself when that takes about 5 seconds or less on this computer. It waits for a click when it takes longer, always for Reflections, and for Kandinsky ImageSR until it has been timed here.',
      );
      expect(text).toContain('Reflections');
      expect(text).toContain('Kandinsky ImageSR');
      expect(row().getAttribute('aria-describedby')).toBe('settings-preview-patch-desc');
    });
  });

  it('says in Privacy & updates that a portable copy is updated by hand', () => {
    const view = renderSheet({ section: 'privacy', portable: stick });
    expect(document.getElementById('settings-software-update-desc')?.textContent?.trim()).toBe(
      'Checks for a new version. A portable copy is updated by hand with the new zip from the download page.',
    );
    expect(screen.getByRole('button', { name: 'Check for Updates…' })).toBeTruthy();
    view.unmount();
    renderSheet({ section: 'privacy' });
    expect(document.getElementById('settings-software-update-desc')?.textContent?.trim()).toBe(
      'Opens the updater, where you also choose the release channel.',
    );
  });

  it('calls the right setters across every section including auto_cache_cleanup', async () => {
    const restore = withPlatform('MacIntel', 'Mozilla/5.0 (Macintosh; Intel Mac OS X)');
    try {
      const user = userEvent.setup();
      const { props } = renderSheet({
        settings: {
          ...demoSnapshot().settings,
          model_directory: '/Volumes/SSD/models',
          external_ffmpeg_path: '/opt/bin/ffmpeg',
        },
      });

      // General
      await user.click(screen.getByRole('switch', { name: 'Show LocalSR in the menu bar' }));
      expect(props.setPreference).toHaveBeenCalledWith('show_in_menu_bar', false);

      await user.click(screen.getByRole('switch', { name: 'Monochrome menu bar icon' }));
      expect(props.setPreference).toHaveBeenCalledWith('menu_bar_icon_monochrome', false);

      await user.click(screen.getByRole('switch', { name: 'Notify when a file finishes' }));
      expect(props.setPreference).toHaveBeenCalledWith('notify_on_finish', false);

      await user.click(screen.getByRole('switch', { name: 'Play a sound with the notification' }));
      expect(props.setPreference).toHaveBeenCalledWith('completion_sound', true);

      await user.click(screen.getByRole('switch', { name: 'Show previews while a job runs' }));
      expect(props.updateSettings).toHaveBeenCalledWith({ enable_live_preview: false });

      const patch = screen.getByLabelText('Preview on photo') as HTMLSelectElement;
      expect(patch.value).toBe('auto');
      await user.selectOptions(patch, 'manual');
      expect(props.setPreference).toHaveBeenCalledWith('preview_patch', 'manual');
      await user.selectOptions(patch, 'auto');
      expect(props.setPreference).toHaveBeenCalledWith('preview_patch', 'auto');

      await user.click(screen.getByRole('button', { name: 'Manage…' }));
      expect(props.onOpenIntegrations).toHaveBeenCalledTimes(1);

      // Appearance
      await user.click(screen.getByRole('tab', { name: 'Appearance' }));
      await user.click(screen.getByRole('radio', { name: 'Light' }));
      expect(props.setPreference).toHaveBeenCalledWith('appearance', 'light');

      await user.selectOptions(screen.getByLabelText('Viewer background'), 'grey');
      expect(props.setPreference).toHaveBeenCalledWith('viewer_background', 'grey');

      // Accessibility
      await user.click(screen.getByRole('tab', { name: 'Accessibility' }));
      await user.click(screen.getByRole('switch', { name: 'Colour-blind friendly colours' }));
      expect(props.setPreference).toHaveBeenCalledWith('colour_blind_palette', true);

      await user.click(screen.getByRole('switch', { name: 'High contrast' }));
      expect(props.setPreference).toHaveBeenCalledWith('contrast', 'high');

      await user.selectOptions(screen.getByLabelText('Interface text'), '125');
      expect(props.setPreference).toHaveBeenCalledWith('interface_scale', 125);

      // Performance
      await user.click(screen.getByRole('tab', { name: 'Performance' }));
      await user.selectOptions(screen.getByLabelText('Hardware'), 'neural-engine');
      expect(props.updateSettings).toHaveBeenCalledWith({
        device_id: 'mps',
        neural_engine: true,
      });

      await user.click(screen.getByRole('button', { name: 'Refresh' }));
      expect(props.refreshCapabilities).toHaveBeenCalledTimes(1);

      await user.click(screen.getByRole('button', { name: 'Change…' }));
      expect(props.onOpenEngineManager).toHaveBeenCalledTimes(1);

      await user.click(screen.getByRole('switch', { name: 'Run at low priority' }));
      expect(props.setPreference).toHaveBeenCalledWith('low_priority', true);

      await user.click(
        screen.getByRole('switch', { name: 'Keep the computer awake while working' }),
      );
      expect(props.setPreference).toHaveBeenCalledWith('keep_awake', false);

      // Storage
      await user.click(screen.getByRole('tab', { name: 'Storage' }));
      expect(props.loadCacheSize).toHaveBeenCalled();

      await user.click(screen.getByRole('button', { name: /^Model folder / }));
      expect(props.chooseModelFolder).toHaveBeenCalledTimes(1);

      await user.click(screen.getByRole('button', { name: 'Reset to default' }));
      expect(props.resetModelFolder).toHaveBeenCalledTimes(1);

      api.detectExternalFFmpeg.mockResolvedValueOnce(['/usr/local/bin/ffmpeg']);
      await user.click(screen.getByRole('button', { name: 'Find installed' }));
      expect(props.updateSettings).toHaveBeenCalledWith({
        external_ffmpeg_path: '/usr/local/bin/ffmpeg',
      });

      await user.click(screen.getByRole('button', { name: 'Don’t use' }));
      expect(props.updateSettings).toHaveBeenCalledWith({ external_ffmpeg_path: '' });

      await user.click(screen.getByRole('button', { name: 'Clear cache' }));
      expect(props.clearCache).toHaveBeenCalledTimes(1);

      await user.click(screen.getByRole('switch', { name: 'Remove unused caches automatically' }));
      expect(props.setPreference).toHaveBeenCalledWith('auto_cache_cleanup', false);

      // Privacy & updates
      await user.click(screen.getByRole('tab', { name: 'Privacy & updates' }));
      await user.click(
        screen.getByRole('switch', { name: 'Check for updates when LocalSR starts' }),
      );
      expect(props.setPreference).toHaveBeenCalledWith('check_updates_at_launch', false);

      await user.click(
        screen.getByRole('switch', { name: 'Send an anonymous daily count with update checks' }),
      );
      expect(props.setPreference).toHaveBeenCalledWith('anonymous_update_count', true);

      await user.click(screen.getByRole('button', { name: 'Check for Updates…' }));
      expect(props.onOpenUpdates).toHaveBeenCalledTimes(1);

      await user.click(screen.getByRole('switch', { name: 'Offer to report crashes' }));
      expect(props.setPreference).toHaveBeenCalledWith('crash_reports', true);
    } finally {
      restore();
    }
  });

  it('disables idle-only rows when locked with aria-describedby, while low-priority and auto-cleanup stay enabled', async () => {
    const user = userEvent.setup();
    renderSheet({
      settingsLocked: true,
      settings: { ...demoSnapshot().settings, model_directory: '/Volumes/SSD/models' },
    });

    const lockNote = screen.getByRole('status');
    expect(lockNote.textContent).toContain('Some settings are locked while the queue runs.');

    const livePreview = screen.getByRole('switch', {
      name: 'Show previews while a job runs',
    }) as HTMLInputElement;
    expect(livePreview.disabled).toBe(true);
    expect(livePreview.getAttribute('aria-describedby')).toContain(lockNote.id);

    await user.click(screen.getByRole('tab', { name: 'Performance' }));
    const hardware = screen.getByLabelText('Hardware') as HTMLSelectElement;
    expect(hardware.disabled).toBe(true);
    expect(hardware.getAttribute('aria-describedby')).toContain(lockNote.id);
    expect(
      (screen.getByRole('switch', { name: 'Run at low priority' }) as HTMLInputElement).disabled,
    ).toBe(false);
    const keepAwake = screen.getByRole('switch', {
      name: 'Keep the computer awake while working',
    }) as HTMLInputElement;
    expect(keepAwake.disabled).toBe(false);
    expect(keepAwake.checked).toBe(true);

    await user.click(screen.getByRole('tab', { name: 'Storage' }));
    const modelFolder = screen.getByRole('button', { name: /^Model folder / }) as HTMLButtonElement;
    expect(modelFolder.disabled).toBe(true);
    expect(modelFolder.getAttribute('aria-describedby')).toContain(lockNote.id);
    expect(
      (screen.getByRole('button', { name: 'Choose FFmpeg' }) as HTMLButtonElement).disabled,
    ).toBe(true);
    expect(
      (screen.getByRole('button', { name: 'Clear cache' }) as HTMLButtonElement).disabled,
    ).toBe(true);
    expect(
      (
        screen.getByRole('switch', {
          name: 'Remove unused caches automatically',
        }) as HTMLInputElement
      ).disabled,
    ).toBe(false);

    await user.click(screen.getByRole('tab', { name: 'Appearance' }));
    expect((screen.getByLabelText('Viewer background') as HTMLSelectElement).disabled).toBe(false);

    await user.click(screen.getByRole('tab', { name: 'Accessibility' }));
    expect(
      (screen.getByRole('switch', { name: 'High contrast' }) as HTMLInputElement).disabled,
    ).toBe(false);

    cleanup();
    const missingSettings = { ...demoSnapshot().settings };
    delete missingSettings.keep_awake;
    renderSheet({ settings: missingSettings, section: 'performance' });
    expect(
      (
        screen.getByRole('switch', {
          name: 'Keep the computer awake while working',
        }) as HTMLInputElement
      ).checked,
    ).toBe(true);
  });

  it('explains next to Keep the computer awake that closing the lid still puts the computer to sleep', () => {
    renderSheet({ section: 'performance' });
    const keepAwake = screen.getByRole('switch', {
      name: 'Keep the computer awake while working',
    });
    const descId = keepAwake.getAttribute('aria-describedby');
    expect(descId).toBeTruthy();
    const desc = document.getElementById(descId!);
    expect(desc?.textContent).toContain('Closing the lid still puts the computer to sleep.');
  });

  it('defaults High contrast and Viewer background when fields are missing, turns High contrast off to system, and shows the background tip', async () => {
    const user = userEvent.setup();
    const settings = { ...demoSnapshot().settings };
    delete settings.contrast;
    delete settings.viewer_background;
    renderSheet({ settings, section: 'appearance' });

    const backgroundSelect = screen.getByLabelText('Viewer background') as HTMLSelectElement;
    expect(backgroundSelect.value).toBe('checker');

    const tipButton = screen.getByRole('button', { name: 'About Viewer background' });
    await user.click(tipButton);
    expect(screen.getByRole('tooltip').textContent).toContain(
      'Background behind pictures in the viewer and Compare. Grey is neutral for judging brightness and colour; Checkerboard shows transparency. Saved files are unchanged.',
    );

    await user.click(screen.getByRole('tab', { name: 'Accessibility' }));
    const contrastSwitch = screen.getByRole('switch', {
      name: 'High contrast',
    }) as HTMLInputElement;
    expect(contrastSwitch.checked).toBe(false);

    cleanup();
    const highSettings = { ...demoSnapshot().settings, contrast: 'high' as const };
    const { props: highProps } = renderSheet({ settings: highSettings, section: 'accessibility' });
    const onSwitch = screen.getByRole('switch', { name: 'High contrast' }) as HTMLInputElement;
    expect(onSwitch.checked).toBe(true);
    await user.click(onSwitch);
    expect(highProps.setPreference).toHaveBeenCalledWith('contrast', 'system');
  });

  it('shows monochrome only on macOS, disables it when menu bar is off, and disables sound when notify is off', () => {
    const restoreWin = withPlatform('Win32', 'Mozilla/5.0 (Windows NT 10.0)');
    try {
      renderSheet();
      expect(screen.getByRole('switch', { name: 'Show LocalSR in the system tray' })).toBeTruthy();
      expect(screen.queryByRole('switch', { name: 'Monochrome menu bar icon' })).toBeNull();
    } finally {
      restoreWin();
    }
    cleanup();

    const restoreMac = withPlatform('MacIntel', 'Mozilla/5.0 (Macintosh; Intel Mac OS X)');
    try {
      renderSheet({
        settings: {
          ...demoSnapshot().settings,
          show_in_menu_bar: false,
          notify_on_finish: false,
        },
      });
      const mono = screen.getByRole('switch', {
        name: 'Monochrome menu bar icon',
      }) as HTMLInputElement;
      expect(mono.disabled).toBe(true);
      const sound = screen.getByRole('switch', {
        name: 'Play a sound with the notification',
      }) as HTMLInputElement;
      expect(sound.disabled).toBe(true);
      expect(
        screen.getByText(/Turn on "Notify when a file finishes" to play a sound/),
      ).toBeTruthy();
    } finally {
      restoreMac();
    }
  });

  it('hides updater rows and Software update on store builds and renames the tab to Privacy', async () => {
    const user = userEvent.setup();
    renderSheet({
      updateStatus: {
        configured: false,
        managed_by_store: true,
        managed_by_package_manager: false,
        channel: '',
        target: '',
        stage: 'store',
        version: '',
        notes: '',
        size: 0,
        downloaded: 0,
        message: '',
        settings_recovery: false,
      },
    });

    const privacyTab = screen.getByRole('tab', { name: 'Privacy' });
    expect(screen.queryByRole('tab', { name: 'Privacy & updates' })).toBeNull();
    await user.click(privacyTab);
    expect(
      screen.queryByRole('switch', { name: 'Check for updates when LocalSR starts' }),
    ).toBeNull();
    expect(
      screen.queryByRole('switch', { name: 'Send an anonymous daily count with update checks' }),
    ).toBeNull();
    expect(screen.queryByRole('button', { name: 'Check for Updates…' })).toBeNull();
    expect(screen.getByRole('switch', { name: 'Offer to report crashes' })).toBeTruthy();
  });

  it('shows the update switches disabled with a note in a build without an update feed', async () => {
    const user = userEvent.setup();
    renderSheet({
      updateStatus: {
        configured: false,
        managed_by_store: false,
        managed_by_package_manager: false,
        channel: '',
        target: '',
        stage: 'idle',
        version: '',
        notes: '',
        size: 0,
        downloaded: 0,
        message: '',
        settings_recovery: false,
      },
    });
    await user.click(screen.getByRole('tab', { name: 'Privacy & updates' }));
    const check = screen.getByRole('switch', { name: 'Check for updates when LocalSR starts' });
    const count = screen.getByRole('switch', {
      name: 'Send an anonymous daily count with update checks',
    });
    expect((check as HTMLInputElement).disabled).toBe(true);
    expect((count as HTMLInputElement).disabled).toBe(true);
    expect((check as HTMLInputElement).checked).toBe(false);
    expect((count as HTMLInputElement).checked).toBe(false);
    expect(screen.getByText(/made without an update feed, so these two stay off/)).toBeTruthy();
  });

  it('supports Esc, HelpTip Esc priority, focus return, rail arrow keys, scroll reset, and focusTarget', async () => {
    const opener = document.createElement('button');
    opener.textContent = 'Open';
    document.body.appendChild(opener);
    opener.focus();

    const user = userEvent.setup();
    const { props, unmount } = renderSheet();

    const tablist = screen.getByRole('tablist', { name: 'Settings sections' });
    expect(tablist.getAttribute('aria-orientation')).toBe('vertical');
    const generalTab = within(tablist).getByRole('tab', { name: 'General' });
    expect(generalTab.getAttribute('aria-selected')).toBe('true');
    expect(generalTab.tabIndex).toBe(0);
    expect(document.activeElement).toBe(generalTab);

    const panel = screen.getByRole('tabpanel') as HTMLElement;
    panel.scrollTop = 120;

    await user.keyboard('{ArrowDown}');
    const appearanceTab = within(tablist).getByRole('tab', { name: 'Appearance' });
    expect(appearanceTab.getAttribute('aria-selected')).toBe('true');
    expect(appearanceTab.tabIndex).toBe(0);
    expect(generalTab.tabIndex).toBe(-1);
    expect(document.activeElement).toBe(appearanceTab);
    expect(screen.getByRole('tabpanel').scrollTop).toBe(0);

    await user.keyboard('{End}');
    expect(within(tablist).getByRole('tab', { name: 'Privacy & updates' }).tabIndex).toBe(0);
    await user.keyboard('{Home}');
    expect(generalTab.tabIndex).toBe(0);

    // Performance HelpTip takes Esc before Settings closes.
    await user.click(within(tablist).getByRole('tab', { name: 'Performance' }));
    const tipButton = screen.getByRole('button', { name: 'About Hardware' });
    await user.click(tipButton);
    const tooltip = screen.getByRole('tooltip');
    expect(tooltip.hidden).toBe(false);
    await fireEvent.keyDown(tipButton, { key: 'Escape' });
    expect(tooltip.hidden).toBe(true);
    expect(props.onClose).not.toHaveBeenCalled();

    // Esc now closes the sheet; unmount returns focus to opener.
    await user.keyboard('{Escape}');
    expect(props.onClose).toHaveBeenCalledTimes(1);
    unmount();
    expect(document.activeElement).toBe(opener);
    opener.remove();

    // Opening via a Change… shortcut focuses the target control instead of the tab.
    renderSheet({ section: 'performance', focusTarget: 'hardware' });
    expect(document.activeElement).toBe(screen.getByLabelText('Hardware'));
  });

  it('shows a help line on every row in every section', async () => {
    const restoreMac = withPlatform('MacIntel', 'Mozilla/5.0 (Macintosh; Intel Mac OS X)');
    try {
      const user = userEvent.setup();
      renderSheet({ linuxMenuAvailable: true, portable: stick });
      const tabs = screen.getAllByRole('tab');
      for (const tab of tabs) {
        await user.click(tab);
        const panel = screen.getByRole('tabpanel');
        const rows = panel.querySelectorAll('.setting-row, .setting-block');
        expect(rows.length).toBeGreaterThan(0);
        for (const row of rows) {
          const desc = row.querySelector('.setting-desc');
          expect(desc?.textContent?.trim()).not.toBe('');
        }
      }
    } finally {
      restoreMac();
    }
  });

  it('shows host errors for External FFmpeg detection/pick and moving progress for Model folder', async () => {
    const user = userEvent.setup();
    const view = renderSheet({
      section: 'storage',
      settings: {
        ...demoSnapshot().settings,
        model_directory: '/Volumes/SSD/models',
        external_ffmpeg_path: '/usr/bin/ffmpeg',
      },
      movingModels: true,
      modelMoveProgress: {
        moved_bytes: 50,
        total_bytes: 100,
        moved_files: 1,
        total_files: 2,
        progress: 50,
        current_file: 'a.pth',
      },
      cacheSize: 1024,
      cacheBusy: false,
    });

    expect(screen.getByText('Moving 1 of 2 files…')).toBeTruthy();
    expect(screen.getByText('50%')).toBeTruthy();
    const progress = document.querySelector('[role="progressbar"].download-progress');
    expect(progress?.getAttribute('aria-valuenow')).toBe('50');
    expect(
      (screen.getByRole('button', { name: /^Model folder / }) as HTMLButtonElement).disabled,
    ).toBe(true);
    expect(
      (screen.getByRole('button', { name: 'Close settings' }) as HTMLButtonElement).disabled,
    ).toBe(true);
    expect(screen.queryByRole('button', { name: /^Done$/ })).toBeNull();
    expect(screen.getByText('Wait for the model move to finish.')).toBeTruthy();

    api.detectExternalFFmpeg.mockRejectedValueOnce('The search was refused.');
    await user.click(screen.getByRole('button', { name: 'Find installed' }));
    expect(await screen.findByText(/The search was refused\./)).toBeTruthy();

    api.chooseExternalFFmpeg.mockRejectedValueOnce('The file picker failed.');
    await user.click(screen.getByRole('button', { name: 'Choose FFmpeg' }));
    expect(await screen.findByText(/The file picker failed\./)).toBeTruthy();

    api.chooseExternalFFmpeg.mockResolvedValueOnce('C:\\Videos\\clip.mp4');
    api.checkExternalFFmpeg.mockResolvedValueOnce({
      ok: false,
      path: 'C:\\Videos\\clip.mp4',
      version: '',
      h264: false,
      hevc: false,
      prores: false,
      error: 'The selected file is not a valid Windows FFmpeg program (C:\\Videos\\clip.mp4).',
    });
    await user.click(screen.getByRole('button', { name: 'Choose FFmpeg' }));
    expect(await screen.findByText(/not a valid Windows FFmpeg program/)).toBeTruthy();
    expect(view.props.updateSettings).not.toHaveBeenCalledWith({
      external_ffmpeg_path: 'C:\\Videos\\clip.mp4',
    });

    api.chooseExternalFFmpeg.mockResolvedValueOnce('C:\\ffmpeg\\bin\\ffmpeg.exe');
    await user.click(screen.getByRole('button', { name: 'Choose FFmpeg' }));
    await waitFor(() =>
      expect(view.props.updateSettings).toHaveBeenCalledWith({
        external_ffmpeg_path: 'C:\\ffmpeg\\bin\\ffmpeg.exe',
      }),
    );

    api.chooseExternalFFmpeg.mockResolvedValueOnce('C:\\ffmpeg\\bin\\ffmpeg-booting.exe');
    api.checkExternalFFmpeg.mockRejectedValueOnce({
      code: 'errors.host.engineNotStarted',
      detail: 'The inference engine has not started yet. Try again shortly.',
    });
    await user.click(screen.getByRole('button', { name: 'Choose FFmpeg' }));
    await waitFor(() =>
      expect(view.props.updateSettings).toHaveBeenCalledWith({
        external_ffmpeg_path: 'C:\\ffmpeg\\bin\\ffmpeg-booting.exe',
      }),
    );
    expect(await screen.findByText(/engine has not started yet/i)).toBeTruthy();
    expect(screen.queryByText(/\[object Object\]/)).toBeNull();

    let resolveFind!: (paths: string[]) => void;
    api.detectExternalFFmpeg.mockReturnValueOnce(
      new Promise<string[]>((resolve) => {
        resolveFind = resolve;
      }),
    );
    const findClick = user.click(screen.getByRole('button', { name: 'Find installed' }));
    await waitFor(() =>
      expect(
        (screen.getByRole('button', { name: 'Choose FFmpeg' }) as HTMLButtonElement).disabled,
      ).toBe(true),
    );
    expect((screen.getByRole('button', { name: /Don.?t use/ }) as HTMLButtonElement).disabled).toBe(
      true,
    );
    resolveFind([]);
    await findClick;

    expect(screen.getByText(/1 KB/)).toBeTruthy();
    await view.rerender({
      section: 'storage',
      settings: { ...demoSnapshot().settings },
      capabilities: macCapabilities,
      setPreference: vi.fn(),
      updateSettings: vi.fn(),
      onClose: vi.fn(),
      cacheSize: 1024,
      cacheBusy: true,
    });
    expect(
      (screen.getByRole('button', { name: 'Clear cache' }) as HTMLButtonElement).disabled,
    ).toBe(true);
  });

  it('shows Engine row on supported builds and hides on unsupported or Store builds', async () => {
    const engines = structuredClone(demoSnapshot().engines!);
    const view = renderSheet({ section: 'performance', engines });
    expect(screen.getByText('Engine')).toBeTruthy();
    expect(screen.getByText('CPU')).toBeTruthy();

    await view.rerender({
      section: 'performance',
      settings: { ...demoSnapshot().settings },
      capabilities: macCapabilities,
      engines: { ...engines, active_backend: 'rocm' },
      setPreference: vi.fn(),
      updateSettings: vi.fn(),
      onClose: vi.fn(),
    });
    expect(screen.getByText('AMD ROCm')).toBeTruthy();

    await view.rerender({
      section: 'performance',
      settings: { ...demoSnapshot().settings },
      capabilities: macCapabilities,
      engines: { ...engines, supported: false },
      setPreference: vi.fn(),
      updateSettings: vi.fn(),
      onClose: vi.fn(),
    });
    expect(screen.queryByText('Engine')).toBeNull();

    await view.rerender({
      section: 'performance',
      settings: { ...demoSnapshot().settings },
      capabilities: macCapabilities,
      engines: { ...engines, supported: true, managed_by_store: true },
      setPreference: vi.fn(),
      updateSettings: vi.fn(),
      onClose: vi.fn(),
    });
    expect(screen.queryByText('Engine')).toBeNull();
  });

  it('cannot be closed by Esc, backdrop click, or close button while moving models, and resets scroll on section change', async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    renderSheet({
      section: 'storage',
      movingModels: true,
      cacheSize: 1024,
      onClose,
    });

    await user.keyboard('{Escape}');
    const backdrop = document.querySelector('.settings-backdrop') as HTMLElement;
    await fireEvent.click(backdrop);
    const closeBtn = screen.getByRole('button', { name: 'Close settings' }) as HTMLButtonElement;
    expect(closeBtn.disabled).toBe(true);
    await user.click(closeBtn);
    expect(onClose).not.toHaveBeenCalled();
    expect(screen.getByText('Wait for the model move to finish.')).toBeTruthy();

    // When cacheBusy is true but settingsLocked is false, Clear cache must not point at an absent lock note.
    const cacheBtn = screen.getByRole('button', { name: 'Clear cache' });
    expect(cacheBtn.getAttribute('aria-describedby')).toBe('settings-cache-desc');

    const panel = document.querySelector('.settings-panel') as HTMLElement;
    panel.scrollTop = 180;
    await user.click(screen.getByRole('tab', { name: 'General' }));
    expect((document.querySelector('.settings-panel') as HTMLElement).scrollTop).toBe(0);
  });

  it('shows When you stop a job in General and saves stopped_job_result via setPreference even while locked', async () => {
    const user = userEvent.setup();
    const { props } = renderSheet({ settingsLocked: true });
    const select = screen.getByLabelText('When you stop a job') as HTMLSelectElement;
    expect(select.disabled).toBe(false);
    expect(select.value).toBe('ask');
    expect([...select.options].map((option) => option.textContent)).toEqual([
      'Ask',
      'Keep the finished part',
      'Discard',
    ]);
    expect(
      screen.getByText(
        /A video keeps its finished frames as a playable video; a photo keeps its finished tiles, with the rest left as in the original\. Both are marked Unfinished\. A stopped edit is always discarded; finished files in a queue always stay\./,
      ),
    ).toBeTruthy();

    await user.selectOptions(select, 'keep');
    expect(props.setPreference).toHaveBeenCalledWith('stopped_job_result', 'keep');
    await user.selectOptions(select, 'discard');
    expect(props.setPreference).toHaveBeenCalledWith('stopped_job_result', 'discard');
  });

  it('shows Ask before moving an output to the Trash in General and saves confirm_trash_output via setPreference', async () => {
    const user = userEvent.setup();
    const { props } = renderSheet({ settingsLocked: true });
    const toggle = screen.getByRole('switch', {
      name: /Ask before moving an output to the (Trash|Recycle Bin)/,
    }) as HTMLInputElement;
    expect(toggle.disabled).toBe(false);
    expect(toggle.checked).toBe(true);
    expect(screen.getByText('“Move all” always asks.')).toBeTruthy();

    await user.click(toggle);
    expect(props.setPreference).toHaveBeenCalledWith('confirm_trash_output', false);
  });

  describe('Labs', () => {
    it('is not offered by an engine that cannot check photos', () => {
      renderSheet();
      expect(screen.queryByRole('tab', { name: 'Labs' })).toBeNull();
    });

    it('offers opt-in hardware video preferences on a supporting engine', async () => {
      const user = userEvent.setup();
      const snapshot = demoSnapshot();
      snapshot.engine = {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: 'test',
        engine_version: '0.8.0',
        features: ['hardware_video_encode_labs', 'hardware_video_decode_labs'],
        model_formats: [],
        video_engines: [],
      };
      const { props } = renderSheet({ section: 'labs', snapshot });
      const encoder = screen.getByRole('switch', {
        name: 'Hardware AV1 encoding',
      }) as HTMLInputElement;
      const decoder = screen.getByRole('switch', {
        name: 'Hardware video decoding',
      }) as HTMLInputElement;
      expect(encoder.checked).toBe(false);
      expect(decoder.checked).toBe(false);
      await user.click(encoder);
      await user.click(decoder);
      expect(props.setPreference).toHaveBeenCalledWith('hardware_video_encode', true);
      expect(props.setPreference).toHaveBeenCalledWith('hardware_video_decode', true);
    });

    it('offers Suggestions, on by default, keeps auto-Suggest on open off by default, and saves the switch as a host preference', async () => {
      const user = userEvent.setup();
      const { props } = renderSheet({ section: 'labs', suggestionsAvailable: true });
      expect(screen.getByRole('tab', { name: 'Labs' })).toBeTruthy();
      const row = screen.getByRole('switch', { name: 'Suggestions' }) as HTMLInputElement;
      const autoOpen = screen.getByRole('switch', {
        name: 'Run Suggest automatically on open',
      }) as HTMLInputElement;
      expect(row.checked).toBe(true);
      expect(autoOpen.checked).toBe(false);
      await user.click(row);
      expect(props.setPreference).toHaveBeenCalledWith('suggestions', false);
    });

    it('hides Suggestions when the engine cannot check photos even with the default on, including after switching engines', async () => {
      renderSheet({
        section: 'labs',
        suggestionsAvailable: false,
        settings: { ...demoSnapshot().settings, suggestions: true },
      });
      expect(screen.queryByRole('tab', { name: 'Labs' })).toBeNull();
      expect(screen.queryByRole('switch', { name: 'Suggestions' })).toBeNull();
      cleanup();

      const supporting = demoSnapshot();
      supporting.engine = {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: 'cuda-engine',
        engine_version: '0.8.1-beta',
        features: ['diagnosis', 'hardware_video_encode_labs'],
        model_formats: [],
        video_engines: [],
      };
      const view = renderSheet({
        section: 'labs',
        suggestionsAvailable: true,
        snapshot: supporting,
      });
      expect(screen.getByRole('switch', { name: 'Suggestions' })).toBeTruthy();

      const withoutDiagnosis = demoSnapshot();
      withoutDiagnosis.engine = {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: 'minimal-engine',
        engine_version: '0.8.1-beta',
        features: ['hardware_video_encode_labs'],
        model_formats: [],
        video_engines: [],
      };
      await view.rerender({
        ...view.props,
        section: 'labs',
        suggestionsAvailable: false,
        snapshot: withoutDiagnosis,
      });
      expect(screen.getByRole('tab', { name: 'Labs' })).toBeTruthy();
      expect(screen.queryByRole('switch', { name: 'Suggestions' })).toBeNull();
      expect(
        screen.queryByRole('switch', { name: 'Run Suggest automatically on open' }),
      ).toBeNull();

      const noLabsEngine = demoSnapshot();
      noLabsEngine.engine = {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: 'legacy-engine',
        engine_version: '0.8.1-beta',
        features: [],
        model_formats: [],
        video_engines: [],
      };
      await view.rerender({
        ...view.props,
        suggestionsAvailable: false,
        snapshot: noLabsEngine,
      });
      expect(screen.queryByRole('tab', { name: 'Labs' })).toBeNull();
      expect(screen.getByRole('tab', { name: 'General' }).getAttribute('aria-selected')).toBe(
        'true',
      );
    });

    it('offers Recover, on by default, where the engine runs it, and saves the switch', async () => {
      const user = userEvent.setup();
      const snapshot = demoSnapshot();
      snapshot.engine = {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: 'test',
        engine_version: '0.8.0',
        features: ['image_seedvr2_recover_labs'],
        model_formats: [],
        video_engines: ['seedvr2'],
      };
      const { props } = renderSheet({ section: 'labs', snapshot });
      expect(screen.getByRole('tab', { name: 'Labs' })).toBeTruthy();
      const row = screen.getByRole('switch', {
        name: 'Recover damaged photos',
      }) as HTMLInputElement;
      expect(row.checked).toBe(true);
      expect(screen.getByText(/SeedVR2-3B Q4/)).toBeTruthy();
      await user.click(row);
      expect(props.setPreference).toHaveBeenCalledWith('photo_recover', false);
    });

    it('says on Recover, Flash and Expand that a computer without a usable GPU cannot run them, separated by a space (GUI R2 C2-12, C3-09)', () => {
      const restore = withPlatform('Linux x86_64');
      try {
        const snapshot = demoSnapshot();
        snapshot.engine = {
          protocol_version: 1,
          minimum_protocol_version: 1,
          engine_id: 'test',
          engine_version: '0.8.0',
          features: [
            'image_seedvr2_recover_labs',
            'image_kandinsky_sr',
            'image_kandinsky_sr_flash_labs',
            'edit_expand',
          ],
          model_formats: [],
          video_engines: ['seedvr2'],
        };
        const cpuOnly: CapabilityInfo = {
          ...macCapabilities,
          devices: macCapabilities.devices.filter((device) => device.id === 'cpu'),
        };
        renderSheet({ section: 'labs', snapshot, capabilities: cpuOnly });
        const recover = (document.getElementById('settings-photo-recover-desc')!.textContent ?? '')
          .replace(/\s+/g, ' ')
          .trim();
        const flash = (document.getElementById('settings-photo-flash-desc')!.textContent ?? '')
          .replace(/\s+/g, ' ')
          .trim();
        const expand = (document.getElementById('settings-expand-desc')!.textContent ?? '')
          .replace(/\s+/g, ' ')
          .trim();
        const none = 'This computer has no GPU it can run on, so it won’t run here.';
        expect(recover).toContain(
          `It needs an NVIDIA or AMD graphics card with 6 GB of memory. ${none}`,
        );
        expect(flash).toContain(`AMD ROCm. ${none}`);
        expect(expand).toContain(`AI composite. ${none}`);

        cleanup();
        setLocalePreference('de');
        renderSheet({ section: 'labs', snapshot, capabilities: cpuOnly });
        const recoverDe = (
          document.getElementById('settings-photo-recover-desc')!.textContent ?? ''
        )
          .replace(/\s+/g, ' ')
          .trim();
        const expandDe = (document.getElementById('settings-expand-desc')!.textContent ?? '')
          .replace(/\s+/g, ' ')
          .trim();
        expect(recoverDe).toContain('6 GB Speicher. Dieser Computer');
        expect(expandDe).toContain('KI-Komposit markiert. Dieser Computer');
      } finally {
        restore();
      }
    });

    it('offers Kandinsky ImageSR Flash and Expand, on by default, where the engine runs them, and saves the switches', async () => {
      const user = userEvent.setup();
      const snapshot = demoSnapshot();
      snapshot.engine = {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: 'test',
        engine_version: '0.8.0',
        features: ['image_kandinsky_sr', 'image_kandinsky_sr_flash_labs', 'edit_expand'],
        model_formats: [],
        video_engines: [],
      };
      const { props } = renderSheet({ section: 'labs', snapshot });
      expect(screen.getByRole('tab', { name: 'Labs' })).toBeTruthy();
      const row = screen.getByRole('switch', {
        name: 'Fast generative upscaling (Flash)',
      }) as HTMLInputElement;
      const expandRow = screen.getByRole('switch', { name: 'Expand' }) as HTMLInputElement;
      expect(row.checked).toBe(true);
      expect(expandRow.checked).toBe(true);
      expect(screen.getByText(/Kandinsky ImageSR 2\.0 Flash in the photo models/)).toBeTruthy();
      await user.click(row);
      expect(props.setPreference).toHaveBeenCalledWith('photo_flash', false);
      await user.click(expandRow);
      expect(props.setPreference).toHaveBeenCalledWith('expand', false);
    });

    it('does not offer Flash or Expand on an engine without them', () => {
      renderSheet({
        section: 'labs',
        suggestionsAvailable: true,
        settings: { ...demoSnapshot().settings, photo_flash: true, expand: true },
      });
      expect(
        screen.queryByRole('switch', { name: 'Fast generative upscaling (Flash)' }),
      ).toBeNull();
      expect(screen.queryByRole('switch', { name: 'Expand' })).toBeNull();
    });

    it('does not offer Recover on an engine without SeedVR2', () => {
      renderSheet({
        section: 'labs',
        suggestionsAvailable: true,
        settings: { ...demoSnapshot().settings, photo_recover: true },
      });
      expect(screen.queryByRole('switch', { name: 'Recover damaged photos' })).toBeNull();
    });

    it('offers Live ×2, on by default, where the engine runs it, and saves the switch', async () => {
      const user = userEvent.setup();
      const snapshot = demoSnapshot();
      snapshot.engine = {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: 'test',
        engine_version: '0.8.0',
        features: ['video_live_ane_labs'],
        model_formats: [],
        video_engines: ['spandrel_image'],
      };
      const { props } = renderSheet({ section: 'labs', snapshot });
      expect(screen.getByRole('tab', { name: 'Labs' })).toBeTruthy();
      const row = screen.getByRole('switch', { name: 'Live ×2 for videos' }) as HTMLInputElement;
      expect(row.checked).toBe(true);
      expect(screen.getByText(/Neural Engine/)).toBeTruthy();
      await user.click(row);
      expect(props.setPreference).toHaveBeenCalledWith('live_video', false);
    });

    it('does not offer Live ×2 on an engine without it', () => {
      renderSheet({
        section: 'labs',
        suggestionsAvailable: true,
        settings: { ...demoSnapshot().settings, live_video: true },
      });
      expect(screen.queryByRole('switch', { name: 'Live ×2 for videos' })).toBeNull();
    });

    it('says what Suggestions do in the copy words', () => {
      renderSheet({ section: 'labs', suggestionsAvailable: true });
      expect(
        screen.getByText(/Inspects photos and videos.*Nothing changes until you press Use\./),
      ).toBeTruthy();
    });

    it('offers new General, Performance, Appearance Christmas theme, and Labs switches without hold-compare', async () => {
      const user = userEvent.setup();
      const general = renderSheet({ section: 'general' });
      expect(document.getElementById('settings-hold-compare')).toBeNull();
      await user.click(screen.getByRole('switch', { name: 'Auto-detect content type' }));
      expect(general.props.setPreference).toHaveBeenCalledWith('auto_detect_content', false);
      general.unmount();

      const perf = renderSheet({ section: 'performance' });
      await user.click(
        screen.getByRole('switch', { name: 'Tune Quick & Best presets for your hardware' }),
      );
      expect(perf.props.setPreference).toHaveBeenCalledWith('hardware_aware_presets', false);
      await user.click(
        screen.getByRole('switch', { name: 'GPU-accelerated video split comparison' }),
      );
      expect(perf.props.setPreference).toHaveBeenCalledWith('video_compare_webgl', false);
      perf.unmount();

      const appearance = renderSheet({
        section: 'appearance',
        settings: { ...demoSnapshot().settings, appearance: 'christmas' },
      });
      expect(screen.getByRole('radio', { name: 'Christmas' })).toBeTruthy();
      await user.click(screen.getByRole('switch', { name: 'Gentle snowfall' }));
      expect(appearance.props.setPreference).toHaveBeenCalledWith('festive_snow', false);
      appearance.unmount();
    });

    it('shows the switch on when the host says so', () => {
      renderSheet({
        section: 'labs',
        suggestionsAvailable: true,
        settings: { ...demoSnapshot().settings, suggestions: true },
      });
      expect(
        (screen.getByRole('switch', { name: 'Suggestions' }) as HTMLInputElement).checked,
      ).toBe(true);
    });

    it('gives Labs switches explicit aria-label names and requests focusVisible on tab navigation', async () => {
      const user = userEvent.setup();
      const focusSpy = vi.spyOn(HTMLElement.prototype, 'focus');
      try {
        renderSheet({ section: 'labs', suggestionsAvailable: true });
        const activeTab = screen.getByRole('tab', { name: 'Labs' });
        expect(focusSpy).toHaveBeenCalledWith({ focusVisible: true });
        expect(document.activeElement).toBe(activeTab);

        const suggestionsSwitch = document.getElementById(
          'settings-suggestions',
        ) as HTMLInputElement;
        const autoOpenSwitch = document.getElementById(
          'settings-auto-recipe-open',
        ) as HTMLInputElement;
        expect(suggestionsSwitch.getAttribute('aria-label')).toBe('Suggestions');
        expect(autoOpenSwitch.getAttribute('aria-label')).toBe('Run Suggest automatically on open');

        focusSpy.mockClear();
        await user.keyboard('{ArrowUp}');
        expect(focusSpy).toHaveBeenCalledWith({ focusVisible: true });
      } finally {
        focusSpy.mockRestore();
      }
    });
  });

  it('treats the section rail tablist as one Tab stop with roving tabindex', async () => {
    const user = userEvent.setup();
    renderSheet({ suggestionsAvailable: true });
    const tablist = screen.getByRole('tablist', { name: 'Settings sections' });
    const tabs = within(tablist).getAllByRole('tab');
    expect(tabs).toHaveLength(8);
    expect(document.activeElement).toBe(tabs[0]);

    await user.keyboard('{Tab}');
    expect(tablist.contains(document.activeElement)).toBe(false);
    expect(screen.getByRole('tabpanel').contains(document.activeElement)).toBe(true);

    await user.keyboard('{Shift>}{Tab}{/Shift}');
    expect(document.activeElement).toBe(tabs[0]);

    await user.keyboard('{ArrowDown}');
    expect(document.activeElement).toBe(tabs[1]);
    await user.keyboard('{Tab}');
    expect(tablist.contains(document.activeElement)).toBe(false);
    expect(screen.getByRole('tabpanel').contains(document.activeElement)).toBe(true);
  });

  it('the NPU note lists what the engine says it runs', () => {
    const qnnCapabilities: CapabilityInfo = {
      ...demoSnapshot().capabilities,
      devices: [
        {
          id: 'qnn:0',
          type: 'npu',
          name: 'Snapdragon X Elite NPU (QNN)',
          total_memory: 16 * 1024 ** 3,
          free_memory: 12 * 1024 ** 3,
          supports_fp16: true,
          is_integrated: true,
          recommended_tile_sizes: [128, 256],
        },
        {
          id: 'directml:0',
          type: 'directml',
          name: 'Qualcomm Adreno X1-85 GPU (DirectML)',
          total_memory: 16 * 1024 ** 3,
          free_memory: 12 * 1024 ** 3,
          supports_fp16: false,
          is_integrated: true,
          recommended_tile_sizes: [128, 256],
        },
        {
          id: 'cpu',
          type: 'cpu',
          name: 'CPU',
          total_memory: 16 * 1024 ** 3,
          free_memory: 12 * 1024 ** 3,
          supports_fp16: false,
          is_integrated: false,
          recommended_tile_sizes: [128, 256],
        },
      ],
      npu_architectures: ['SPAN', 'ESRGAN', 'NAFNet'],
    };

    const withField = renderSheet({
      section: 'performance',
      capabilities: qnnCapabilities,
      settings: { ...demoSnapshot().settings, device_id: 'qnn:0' },
    });
    const select = screen.getByLabelText('Hardware') as HTMLSelectElement;
    expect([...select.options].map((option) => option.textContent)).toEqual([
      'Snapdragon X Elite NPU',
      'Qualcomm Adreno X1-85 GPU',
      'CPU',
    ]);
    expect(
      screen.getByText(
        "The NPU runs SPAN, Real-ESRGAN and NAFNet models; others run on the CPU. LocalSR prepares a model once for the NPU, which can take a few minutes, and checks once that its result matches the CPU's.",
      ),
    ).toBeTruthy();
    expect(document.getElementById('help-hardware')?.textContent).toContain(
      ' On a Snapdragon PC the NPU runs supported models like Quick.',
    );
    withField.unmount();

    const withoutFieldCaps: CapabilityInfo = { ...qnnCapabilities };
    delete withoutFieldCaps.npu_architectures;
    renderSheet({
      section: 'performance',
      capabilities: withoutFieldCaps,
      settings: { ...demoSnapshot().settings, device_id: 'qnn:0' },
    });
    expect(
      screen.getByText(
        "The NPU runs SPAN, PULSE, Real-ESRGAN, FBCNN and NAFNet models; others run on the CPU. LocalSR compiles a model once for the NPU, which can take a minute, and checks once that its result matches the CPU's.",
      ),
    ).toBeTruthy();
  });

  it('the CPU-was-faster note names the slower GPU', async () => {
    const user = userEvent.setup();
    const slowGpuCaps: CapabilityInfo = {
      ...demoSnapshot().capabilities,
      devices: [
        {
          id: 'directml:0',
          type: 'directml',
          name: 'NVIDIA GeForce GT 1030 (DirectML)',
          total_memory: 2 * 1024 ** 3,
          free_memory: 1.5 * 1024 ** 3,
          supports_fp16: false,
          is_integrated: false,
          recommended_tile_sizes: [128, 256],
        },
        {
          id: 'cpu',
          type: 'cpu',
          name: 'CPU',
          total_memory: 16 * 1024 ** 3,
          free_memory: 10 * 1024 ** 3,
          supports_fp16: false,
          is_integrated: false,
          recommended_tile_sizes: [128, 256],
        },
      ],
      device_choice: {
        device_id: 'cpu',
        code: 'cpu_faster',
        slower_name: 'GT 1030',
      },
    };
    const view = renderSheet({
      section: 'performance',
      capabilities: slowGpuCaps,
      settings: { ...demoSnapshot().settings, device_id: 'cpu' },
    });
    expect(
      screen.getByText('LocalSR uses the CPU: it was faster than the GT 1030 in the speed check.'),
    ).toBeTruthy();

    await user.selectOptions(screen.getByLabelText('Hardware'), 'directml:0');
    expect(
      screen.queryByText(
        'LocalSR uses the CPU: it was faster than the GT 1030 in the speed check.',
      ),
    ).toBeNull();
    view.unmount();

    // Absent when a manual non-CPU pick is already saved.
    renderSheet({
      section: 'performance',
      capabilities: slowGpuCaps,
      settings: { ...demoSnapshot().settings, device_id: 'directml:0' },
    });
    expect(
      screen.queryByText(
        'LocalSR uses the CPU: it was faster than the GT 1030 in the speed check.',
      ),
    ).toBeNull();
  });

  it('shows the auto-skipped crashed device note with a Try again button in Automatic mode', async () => {
    const user = userEvent.setup();
    const onRetrySkippedDevice = vi.fn(async () => undefined);
    const skippedCaps = {
      ...demoSnapshot().capabilities,
      devices: [
        {
          id: 'openvino:0',
          type: 'openvino',
          name: 'Intel(R) UHD Graphics 620 (iGPU) (OpenVINO)',
          total_memory: 8 * 1024 ** 3,
          free_memory: 4 * 1024 ** 3,
          supports_fp16: false,
          is_integrated: true,
          recommended_tile_sizes: [128, 256],
        },
        {
          id: 'directml:0',
          type: 'directml',
          name: 'Intel(R) UHD Graphics 620 (DirectML)',
          total_memory: 8 * 1024 ** 3,
          free_memory: 4 * 1024 ** 3,
          supports_fp16: false,
          is_integrated: true,
          recommended_tile_sizes: [128, 256],
        },
        {
          id: 'cpu',
          type: 'cpu',
          name: 'CPU',
          total_memory: 16 * 1024 ** 3,
          free_memory: 10 * 1024 ** 3,
          supports_fp16: false,
          is_integrated: false,
          recommended_tile_sizes: [128, 256],
        },
      ],
      device_choice: {
        device_id: 'directml:0',
        code: 'picked' as const,
        skipped_device_id: 'openvino:0',
        skipped_name: 'Intel UHD Graphics 620 (OpenVINO)',
        skipped_recorded: '2026-12-21T23:00:00+00:00',
      },
    };

    const view = renderSheet({
      section: 'performance',
      capabilities: skippedCaps,
      settings: {
        ...demoSnapshot().settings,
        device_id: 'directml:0',
        automatic_device: true,
      },
      onRetrySkippedDevice,
    });
    expect(
      screen.getByText(
        'Automatic skipped Intel UHD Graphics 620 (OpenVINO) after it crashed last time.',
      ),
    ).toBeTruthy();

    await user.click(screen.getByRole('button', { name: 'Try again' }));
    expect(onRetrySkippedDevice).toHaveBeenCalledTimes(1);
    expect(onRetrySkippedDevice).toHaveBeenCalledWith('openvino:0', undefined);
    view.unmount();
  });

  it('says so when the graphics card that was picked is gone and LocalSR is on Automatic', () => {
    const view = renderSheet({
      section: 'performance',
      settings: {
        ...demoSnapshot().settings,
        device_id: 'cpu',
        automatic_device: true,
        device_pick_lost: 'NVIDIA GeForce GTX 850M',
      },
    });
    expect(
      screen.getByText(
        'The graphics card you picked, NVIDIA GeForce GTX 850M, is no longer available, so LocalSR switched back to Automatic.',
      ),
    ).toBeTruthy();
    view.unmount();
    const clean = renderSheet({ section: 'performance' });
    expect(screen.queryByTestId('hardware-pick-lost')).toBeNull();
    clean.unmount();
  });

  it('the engine row carries Labs on the ARM build', async () => {
    const user = userEvent.setup();
    const snap = demoSnapshot({ armQnn: true });
    snap.app_version = '0.8.0-beta';
    const qnnEngines = {
      supported: true,
      managed_by_store: false,
      configured: true,
      active_backend: 'qnn',
      active_engine_id: 'windows-arm64-qnn-080',
      bundled_backend: 'qnn',
      installed: [
        {
          id: 'windows-arm64-qnn-080',
          backend: 'qnn',
          bundled: true,
          active: true,
          path: '/engines/qnn',
        },
      ],
      recommendation: { backend: 'qnn', adapter_name: 'Snapdragon X Elite NPU' },
      catalog: [],
      download: { stage: 'idle', backend: '', engine_id: '', downloaded: 0, total: 0 },
    };
    renderSheet({
      section: 'performance',
      snapshot: snap,
      capabilities: snap.capabilities,
      settings: snap.settings,
      engines: qnnEngines,
    });

    const engineLabel = screen.getByText('Snapdragon (QNN)');
    const engineRow = engineLabel.closest('.setting-row') as HTMLElement;
    const enginePill = within(engineRow).getByText('Labs');
    expect(enginePill.classList.contains('pill')).toBe(true);
    expect(enginePill.getAttribute('title')).toBe('A trial build. Tested on few devices so far.');

    await user.click(screen.getByRole('tab', { name: 'Privacy & updates' }));
    const versionText = screen.getByText('0.8.0-beta · Windows on ARM');
    const versionRow = versionText.closest('.setting-row') as HTMLElement;
    const versionPill = within(versionRow).getByText('Labs');
    expect(versionPill.getAttribute('title')).toBe('A trial build. Tested on few devices so far.');
  });

  it('shows Intel Mac and the Labs pill tooltip in Privacy & updates on the Intel Mac edition', () => {
    const snap = demoSnapshot();
    snap.app_version = '0.8.0-beta';
    snap.build = { arch: 'x64', labs: true, emulated: false, edition: 'macos-intel' };
    renderSheet({
      section: 'privacy',
      snapshot: snap,
      capabilities: snap.capabilities,
      settings: snap.settings,
    });

    const versionText = screen.getByText('0.8.0-beta · Intel Mac');
    const versionRow = versionText.closest('.setting-row') as HTMLElement;
    const versionPill = within(versionRow).getByText('Labs');
    expect(versionPill.classList.contains('pill')).toBe(true);
    expect(versionPill.getAttribute('title')).toBe(
      'A trial build. It gets fewer features and may get updates later than the main editions.',
    );
  });

  it('Folders of numbered pictures has three choices', async () => {
    const user = userEvent.setup();
    const { props } = renderSheet({ section: 'general' });
    const select = screen.getByLabelText('Folders of numbered pictures') as HTMLSelectElement;
    expect([...select.options].map((option) => option.textContent)).toEqual([
      'Ask',
      'Add as one sequence',
      'Add as photos',
    ]);
    expect([...select.options].map((option) => option.value)).toEqual([
      'ask',
      'sequence',
      'photos',
    ]);
    expect(select.value).toBe('ask');
    await user.selectOptions(select, 'sequence');
    expect(props.setPreference).toHaveBeenCalledWith('folder_frames', 'sequence');
    await user.selectOptions(select, 'photos');
    expect(props.setPreference).toHaveBeenCalledWith('folder_frames', 'photos');
  });

  it('Language choice lists System default and complete catalogs with machine-translated labels', async () => {
    const user = userEvent.setup();
    const { props } = renderSheet({ section: 'general' });
    const select = screen.getByLabelText('Language') as HTMLSelectElement;
    const jaComplete = isLocaleComplete('ja');
    const ruComplete = isLocaleComplete('ru');
    expect([...select.options].map((option) => option.textContent)).toEqual([
      'System default',
      'English',
      'Deutsch (maschinell übersetzt)',
      '简体中文（机器翻译）',
      ...(jaComplete ? ['日本語（機械翻訳）'] : []),
      ...(ruComplete ? ['Русский'] : []),
    ]);
    expect([...select.options].map((option) => option.value)).toEqual([
      'system',
      'en',
      'de',
      'zh-CN',
      ...(jaComplete ? ['ja'] : []),
      ...(ruComplete ? ['ru'] : []),
    ]);
    expect(select.value).toBe('system');
    await user.selectOptions(select, 'en');
    expect(props.setPreference).toHaveBeenCalledWith('language', 'en');
    await user.selectOptions(select, 'zh-CN');
    expect(props.setPreference).toHaveBeenCalledWith('language', 'zh-CN');
    await user.selectOptions(select, 'de');
    expect(props.setPreference).toHaveBeenCalledWith('language', 'de');
    if (jaComplete) {
      await user.selectOptions(select, 'ja');
      expect(props.setPreference).toHaveBeenCalledWith('language', 'ja');
    }
    await user.selectOptions(select, 'system');
    expect(props.setPreference).toHaveBeenCalledWith('language', 'system');
  });

  it('hides the pseudo-locale by default, and shows it when the dev flag is enabled', async () => {
    const user = userEvent.setup();
    const first = renderSheet({ section: 'general' });
    const closedSelect = screen.getByLabelText('Language') as HTMLSelectElement;
    expect([...closedSelect.options].some((o) => o.value === 'pseudo')).toBe(false);
    expect([...closedSelect.options].some((o) => o.value === 'de')).toBe(true);
    expect([...closedSelect.options].some((o) => o.value === 'zh-CN')).toBe(true);
    first.unmount();

    localStorage.setItem('localsr.i18n.pseudo', '1');
    const { props } = renderSheet({ section: 'general' });
    const select = screen.getByLabelText('Language') as HTMLSelectElement;
    expect([...select.options].map((option) => option.textContent)).toEqual([
      'System default',
      'English',
      'Deutsch (maschinell übersetzt)',
      '简体中文（机器翻译）',
      '日本語（機械翻訳）',
      'Русский',
      'Pseudo [Þšëüðö]',
    ]);
    expect([...select.options].map((option) => option.value)).toEqual([
      'system',
      'en',
      'de',
      'zh-CN',
      'ja',
      'ru',
      'pseudo',
    ]);
    await user.selectOptions(select, 'zh-CN');
    expect(props.setPreference).toHaveBeenCalledWith('language', 'zh-CN');
    await user.selectOptions(select, 'de');
    expect(props.setPreference).toHaveBeenCalledWith('language', 'de');
    await user.selectOptions(select, 'ja');
    expect(props.setPreference).toHaveBeenCalledWith('language', 'ja');
    await user.selectOptions(select, 'pseudo');
    expect(props.setPreference).not.toHaveBeenCalledWith('language', 'pseudo');
    expect(document.getElementById('settings-title')?.textContent).toMatch(/^\[.+\]$/);
  });

  it('shows machine-translated option labels in every UI language and shows the machineNote only when the resolved locale is machine translated', async () => {
    const user = userEvent.setup();
    const originalLanguages = Object.getOwnPropertyDescriptor(Navigator.prototype, 'languages');
    const jaComplete = isLocaleComplete('ja');
    const ruComplete = isLocaleComplete('ru');
    const extraLabels = [
      ...(jaComplete ? ['日本語（機械翻訳）'] : []),
      ...(ruComplete ? ['Русский'] : []),
    ];
    try {
      // English active: no machineNote, aria-describedby only references main desc.
      setLocalePreference('en');
      const view = renderSheet({
        section: 'general',
        settings: { ...demoSnapshot().settings, language: 'en' },
      });
      const select = screen.getByLabelText('Language') as HTMLSelectElement;
      expect([...select.options].map((option) => option.textContent)).toEqual([
        'System default',
        'English',
        'Deutsch (maschinell übersetzt)',
        '简体中文（机器翻译）',
        ...extraLabels,
      ]);
      expect(document.getElementById('settings-language-machine-note')).toBeNull();
      expect(select.getAttribute('aria-describedby')).toBe('settings-language-desc');

      // Explicit German: shows German machineNote, added to aria-describedby, option labels stay native.
      await user.selectOptions(select, 'de');
      const deNote = document.getElementById('settings-language-machine-note');
      expect(deNote?.textContent?.trim()).toBe(
        'Maschinell übersetzt. Manche Formulierungen können ungenau sein.',
      );
      expect(deNote?.classList.contains('setting-desc')).toBe(true);
      expect(select.getAttribute('aria-describedby')).toBe(
        'settings-language-desc settings-language-machine-note',
      );
      expect([...select.options].map((option) => option.textContent)).toEqual([
        'Systemstandard',
        'English',
        'Deutsch (maschinell übersetzt)',
        '简体中文（机器翻译）',
        ...extraLabels,
      ]);

      // Explicit Simplified Chinese: shows Chinese machineNote, option labels stay native.
      await user.selectOptions(select, 'zh-CN');
      const zhNote = document.getElementById('settings-language-machine-note');
      expect(zhNote?.textContent?.trim()).toBe('界面文本由机器翻译生成，部分措辞可能不准确。');
      expect(select.getAttribute('aria-describedby')).toBe(
        'settings-language-desc settings-language-machine-note',
      );
      expect([...select.options].map((option) => option.textContent)).toEqual([
        '系统默认',
        'English',
        'Deutsch (maschinell übersetzt)',
        '简体中文（机器翻译）',
        ...extraLabels,
      ]);
      view.unmount();

      // System default on a German computer: resolved active language is de -> shows machineNote.
      Object.defineProperty(navigator, 'languages', {
        configurable: true,
        get: () => ['de-DE'],
      });
      setLocalePreference('system');
      const sysDe = renderSheet({
        section: 'general',
        settings: { ...demoSnapshot().settings, language: 'system' },
      });
      const sysDeSelect = document.getElementById('settings-language') as HTMLSelectElement;
      expect(sysDeSelect.value).toBe('system');
      expect(document.getElementById('settings-language-machine-note')?.textContent?.trim()).toBe(
        'Maschinell übersetzt. Manche Formulierungen können ungenau sein.',
      );
      expect(sysDeSelect.getAttribute('aria-describedby')).toBe(
        'settings-language-desc settings-language-machine-note',
      );
      sysDe.unmount();

      // System default on a Chinese computer: resolved active language is zh-CN -> shows machineNote.
      Object.defineProperty(navigator, 'languages', {
        configurable: true,
        get: () => ['zh-CN'],
      });
      setLocalePreference('system');
      const sysZh = renderSheet({
        section: 'general',
        settings: { ...demoSnapshot().settings, language: 'system' },
      });
      const sysZhSelect = document.getElementById('settings-language') as HTMLSelectElement;
      expect(sysZhSelect.value).toBe('system');
      expect(document.getElementById('settings-language-machine-note')?.textContent?.trim()).toBe(
        '界面文本由机器翻译生成，部分措辞可能不准确。',
      );
      expect(sysZhSelect.getAttribute('aria-describedby')).toBe(
        'settings-language-desc settings-language-machine-note',
      );
      sysZh.unmount();

      // System default on an English computer: resolved active language is en -> hides machineNote.
      Object.defineProperty(navigator, 'languages', {
        configurable: true,
        get: () => ['en-US'],
      });
      setLocalePreference('system');
      const sysEn = renderSheet({
        section: 'general',
        settings: { ...demoSnapshot().settings, language: 'system' },
      });
      const sysEnSelect = document.getElementById('settings-language') as HTMLSelectElement;
      expect(sysEnSelect.value).toBe('system');
      expect(document.getElementById('settings-language-machine-note')).toBeNull();
      expect(sysEnSelect.getAttribute('aria-describedby')).toBe('settings-language-desc');
      sysEn.unmount();
    } finally {
      if (originalLanguages) {
        Object.defineProperty(Navigator.prototype, 'languages', originalLanguages);
      } else {
        delete (navigator as unknown as Record<string, unknown>).languages;
      }
    }
  });

  it('Font has three choices and writes interface_font', async () => {
    const user = userEvent.setup();
    const { props } = renderSheet({ section: 'accessibility' });
    const select = screen.getByLabelText('Font') as HTMLSelectElement;
    expect(document.getElementById('settings-interface-font-desc')?.textContent?.trim()).toBe(
      'Atkinson Hyperlegible has letter shapes that are harder to mix up; Lexend spaces letters wider for dyslexia.',
    );
    expect([...select.options].map((option) => [option.value, option.textContent])).toEqual([
      ['plex', 'IBM Plex Sans'],
      ['legible', 'Atkinson Hyperlegible · easier to read'],
      ['lexend', 'Lexend · dyslexia-friendly · Labs'],
    ]);
    expect(select.value).toBe('plex');
    await user.selectOptions(select, 'legible');
    expect(props.setPreference).toHaveBeenCalledWith('interface_font', 'legible');
    await user.selectOptions(select, 'lexend');
    expect(props.setPreference).toHaveBeenCalledWith('interface_font', 'lexend');
    await user.selectOptions(select, 'plex');
    expect(props.setPreference).toHaveBeenCalledWith('interface_font', 'plex');
  });

  it('offers Black appearance and 150% interface text scale', async () => {
    const user = userEvent.setup();
    const { props } = renderSheet({ section: 'appearance' });
    await user.click(screen.getByRole('radio', { name: 'Black' }));
    expect(props.setPreference).toHaveBeenCalledWith('appearance', 'black');

    await user.click(screen.getByRole('tab', { name: 'Accessibility' }));
    const scale = screen.getByLabelText('Interface text') as HTMLSelectElement;
    expect([...scale.options].map((option) => option.value)).toEqual(['100', '110', '125', '150']);
    await user.selectOptions(scale, '150');
    expect(props.setPreference).toHaveBeenCalledWith('interface_scale', 150);
  });

  it('Accent colour row offers System, LocalSR blue, Custom with swatches and live colour input', async () => {
    const user = userEvent.setup();
    const snapshot = demoSnapshot();
    const { props, unmount } = renderSheet({
      section: 'appearance',
      settings: { ...snapshot.settings, accent: 'system' },
    });

    const select = screen.getByLabelText('Accent colour') as HTMLSelectElement;
    expect([...select.options].map((option) => [option.value, option.textContent])).toEqual([
      ['system', 'System'],
      ['localsr', 'LocalSR blue'],
      ['custom', 'Custom'],
    ]);
    expect(select.value).toBe('system');
    expect(screen.queryByLabelText('Pick a custom accent colour')).toBeNull();

    await user.selectOptions(select, 'custom');
    expect(props.setPreference).toHaveBeenCalledWith('accent', 'custom');
    unmount();

    const customView = renderSheet({
      section: 'appearance',
      settings: {
        ...snapshot.settings,
        accent: 'custom' as UiSettings['accent'],
        accent_custom: '#2968de',
      } as UiSettings,
    });
    const swatchesGroup = screen.getByRole('group', { name: 'Custom accent colours' });
    const swatches = within(swatchesGroup).getAllByRole('button');
    expect(swatches.length).toBeGreaterThanOrEqual(6);
    expect(swatches.length).toBeLessThanOrEqual(8);

    await user.click(within(swatchesGroup).getByRole('button', { name: 'Orange' }));
    expect(customView.props.setPreference).toHaveBeenCalledWith('accent_custom', '#f37513');

    const picker = screen.getByLabelText('Pick a custom accent colour') as HTMLInputElement;
    expect(picker.type).toBe('color');
    await fireEvent.input(picker, { target: { value: '#c026d3' } });
    expect(customView.props.setPreference).toHaveBeenCalledWith('accent_custom', '#c026d3');
  });

  it('places Accessibility after Appearance with readability controls while Appearance keeps Theme, Accent and Viewer background', async () => {
    const user = userEvent.setup();
    renderSheet({ section: 'appearance' });
    const tabs = screen.getAllByRole('tab').map((tab) => tab.textContent?.trim());
    const appearanceIndex = tabs.indexOf('Appearance');
    const accessibilityIndex = tabs.indexOf('Accessibility');
    expect(appearanceIndex).toBeGreaterThan(-1);
    expect(accessibilityIndex).toBe(appearanceIndex + 1);

    // Appearance keeps Theme, Accent colour, and Viewer background; readability controls moved out.
    expect(screen.getByText('Theme')).toBeTruthy();
    expect(screen.getByLabelText('Accent colour')).toBeTruthy();
    expect(screen.getByLabelText('Viewer background')).toBeTruthy();
    expect(screen.queryByRole('switch', { name: 'Colour-blind friendly colours' })).toBeNull();
    expect(screen.queryByRole('switch', { name: 'High contrast' })).toBeNull();
    expect(screen.queryByLabelText('Interface text')).toBeNull();
    expect(screen.queryByLabelText('Font')).toBeNull();

    // Accessibility holds colour-blind palette, high contrast, interface text scale, and font.
    await user.click(screen.getByRole('tab', { name: 'Accessibility' }));
    expect(screen.getByRole('switch', { name: 'Colour-blind friendly colours' })).toBeTruthy();
    expect(screen.getByRole('switch', { name: 'High contrast' })).toBeTruthy();
    expect(screen.getByLabelText('Interface text')).toBeTruthy();
    expect(screen.getByLabelText('Font')).toBeTruthy();
  });

  it('Font in Accessibility offers Plex, Atkinson Hyperlegible, and Lexend (Labs) with HelpTip and Labs note', async () => {
    const user = userEvent.setup();
    const { props, unmount } = renderSheet({ section: 'accessibility' });
    const select = screen.getByLabelText('Font') as HTMLSelectElement;
    expect([...select.options].map((option) => [option.value, option.textContent])).toEqual([
      ['plex', 'IBM Plex Sans'],
      ['legible', 'Atkinson Hyperlegible · easier to read'],
      ['lexend', 'Lexend · dyslexia-friendly · Labs'],
    ]);
    await user.selectOptions(select, 'lexend');
    expect(props.setPreference).toHaveBeenCalledWith('interface_font', 'lexend');

    const tipButton = screen.getByRole('button', { name: 'About Font' });
    await user.click(tipButton);
    expect(screen.getByRole('tooltip').textContent).toContain('Lexend');
    expect(screen.getByRole('tooltip').textContent).toContain('Labs');
    expect(document.getElementById('settings-interface-font-labs-desc')).toBeNull();
    unmount();

    renderSheet({
      section: 'accessibility',
      settings: {
        ...demoSnapshot().settings,
        interface_font: 'lexend',
      },
    });
    const labsNote = document.getElementById('settings-interface-font-labs-desc');
    expect(labsNote?.textContent?.trim()).toContain('Not fully tested yet');
    expect(
      (screen.getByLabelText('Font') as HTMLSelectElement).getAttribute('aria-describedby'),
    ).toContain('settings-interface-font-labs-desc');
  });
});
