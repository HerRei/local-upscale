// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import ArmNotice from './ArmNotice.svelte';
import type { CapabilityInfo } from './lib/types';

const storage = new Map<string, string>();

const snapdragonCaps: CapabilityInfo = {
  system_ram_total: 16 * 1024 ** 3,
  system_ram_available: 12 * 1024 ** 3,
  system_memory_pressure_percent: 25,
  system_memory_pressure_level: 'normal',
  system_compressed_memory: 0,
  system_swap_total: 0,
  system_swap_used: 0,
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
  device_choice: {
    device_id: 'qnn:0',
    code: 'picked',
  },
};

beforeEach(() => {
  storage.clear();
  vi.stubGlobal('localStorage', {
    getItem: (key: string) => storage.get(key) ?? null,
    setItem: (key: string, value: string) => storage.set(key, value),
  });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('ArmNotice', () => {
  it('the ARM build says Labs and names the chosen device once', async () => {
    const user = userEvent.setup();
    const onOpenHardware = vi.fn();

    render(ArmNotice, {
      build: { arch: 'arm64', labs: true, emulated: false },
      capabilities: snapdragonCaps,
      appVersion: '0.8.0-beta',
      onOpenHardware,
      onOpenDownloadPage: vi.fn(async () => undefined),
    });

    expect(
      screen.getByText(
        'LocalSR for Snapdragon PCs is a Labs build. It runs on the Snapdragon X Elite NPU here.',
      ),
    ).toBeTruthy();

    await user.click(screen.getByRole('button', { name: 'Hardware…' }));
    expect(onOpenHardware).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole('button', { name: 'OK' }));
    expect(screen.queryByRole('status')).toBeNull();
    cleanup();

    // Second mount shows nothing once acknowledged.
    render(ArmNotice, {
      build: { arch: 'arm64', labs: true, emulated: false },
      capabilities: snapdragonCaps,
      appVersion: '0.8.0-beta',
      onOpenHardware,
      onOpenDownloadPage: vi.fn(async () => undefined),
    });
    expect(screen.queryByText(/LocalSR for Snapdragon PCs is a Labs build/)).toBeNull();
  });

  it('names CPU when the automatic choice fell back to CPU', () => {
    render(ArmNotice, {
      build: { arch: 'arm64', labs: true, emulated: false },
      capabilities: {
        ...snapdragonCaps,
        device_choice: { device_id: 'cpu', code: 'only_device' },
      },
      appVersion: '0.8.0-beta',
      onOpenHardware: vi.fn(),
      onOpenDownloadPage: vi.fn(async () => undefined),
    });

    expect(
      screen.getByText('LocalSR for Snapdragon PCs is a Labs build. It runs on the CPU here.'),
    ).toBeTruthy();
  });

  it('the emulated x64 build points to the download page', async () => {
    const user = userEvent.setup();
    const onOpenDownloadPage = vi.fn(async () => undefined);

    render(ArmNotice, {
      build: { arch: 'x64', labs: false, emulated: true },
      capabilities: snapdragonCaps,
      appVersion: '0.8.0-beta',
      onOpenHardware: vi.fn(),
      onOpenDownloadPage,
    });

    expect(
      screen.getByText(
        'This is the Intel/AMD build, running in emulation. The Snapdragon build is faster and can use the NPU.',
      ),
    ).toBeTruthy();

    await user.click(screen.getByRole('button', { name: 'Open download page' }));
    expect(onOpenDownloadPage).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole('button', { name: 'Not now' }));
    expect(screen.queryByText(/running in emulation/)).toBeNull();
    cleanup();

    // Remembered for the same installed version.
    render(ArmNotice, {
      build: { arch: 'x64', labs: false, emulated: true },
      capabilities: snapdragonCaps,
      appVersion: '0.8.0-beta',
      onOpenHardware: vi.fn(),
      onOpenDownloadPage,
    });
    expect(screen.queryByText(/running in emulation/)).toBeNull();
    cleanup();

    // Returns when a newer version is installed.
    render(ArmNotice, {
      build: { arch: 'x64', labs: false, emulated: true },
      capabilities: snapdragonCaps,
      appVersion: '0.8.1-beta',
      onOpenHardware: vi.fn(),
      onOpenDownloadPage,
    });
    expect(screen.getByText(/running in emulation/)).toBeTruthy();
  });
});
