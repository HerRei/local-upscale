// @vitest-environment jsdom
import { render, screen } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import AutoSkippedDeviceNotice from './AutoSkippedDeviceNotice.svelte';
import { autoSkippedCrashedNote } from './lib/hardwareRoutes';
import { resetLocaleForTests, setLocalePreference, translate } from './lib/i18n';
import type { CapabilityInfo } from './lib/types';

function skippedCaps(overrides: Partial<CapabilityInfo['device_choice']> = {}): CapabilityInfo {
  return {
    system_ram_total: 16 * 1024 ** 3,
    system_ram_available: 10 * 1024 ** 3,
    system_memory_pressure_percent: 25,
    system_memory_pressure_level: 'low',
    system_compressed_memory: 0,
    system_swap_total: 0,
    system_swap_used: 0,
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
      code: 'picked',
      skipped_device_id: 'openvino:0',
      skipped_name: 'Intel UHD Graphics 620 (OpenVINO)',
      skipped_recorded: '2026-12-21T23:00:00+00:00',
      ...overrides,
    },
  };
}

describe('AutoSkippedDeviceNotice', () => {
  beforeEach(() => {
    window.localStorage.clear();
    resetLocaleForTests();
    setLocalePreference('en');
  });

  it('says once plainly why Auto moved and stays dismissed for the same crash', async () => {
    const user = userEvent.setup();
    const onRetry = vi.fn();
    const caps = skippedCaps();

    const first = render(AutoSkippedDeviceNotice, {
      capabilities: caps,
      automaticDevice: true,
      onRetry,
    });
    expect(
      screen.getByText(
        'Automatic skipped Intel UHD Graphics 620 (OpenVINO) after it crashed last time.',
      ),
    ).toBeTruthy();

    await user.click(screen.getByRole('button', { name: 'OK' }));
    expect(
      screen.queryByText(
        'Automatic skipped Intel UHD Graphics 620 (OpenVINO) after it crashed last time.',
      ),
    ).toBeNull();
    first.unmount();

    // Remounting with the same recorded crash does not repeat the notice.
    const second = render(AutoSkippedDeviceNotice, {
      capabilities: caps,
      automaticDevice: true,
      onRetry,
    });
    expect(
      screen.queryByText(
        'Automatic skipped Intel UHD Graphics 620 (OpenVINO) after it crashed last time.',
      ),
    ).toBeNull();
    second.unmount();

    // A later crash (new timestamp) shows once again.
    render(AutoSkippedDeviceNotice, {
      capabilities: skippedCaps({ skipped_recorded: '2026-12-22T01:00:00+00:00' }),
      automaticDevice: true,
      onRetry,
    });
    expect(
      screen.getByText(
        'Automatic skipped Intel UHD Graphics 620 (OpenVINO) after it crashed last time.',
      ),
    ).toBeTruthy();
  });

  it('invokes Try again with the skipped device id', async () => {
    const user = userEvent.setup();
    const onRetry = vi.fn(async () => undefined);
    render(AutoSkippedDeviceNotice, {
      capabilities: skippedCaps(),
      automaticDevice: true,
      onRetry,
    });

    await user.click(screen.getByRole('button', { name: 'Try again' }));
    expect(onRetry).toHaveBeenCalledTimes(1);
    expect(onRetry).toHaveBeenCalledWith('openvino:0');
  });

  it('stays hidden when hardware was chosen manually', () => {
    render(AutoSkippedDeviceNotice, {
      capabilities: skippedCaps(),
      automaticDevice: false,
      onRetry: vi.fn(),
    });
    expect(screen.queryByRole('status')).toBeNull();
  });

  it('formats German (standard ß/du locale) and Chinese strings', () => {
    const caps = skippedCaps();
    setLocalePreference('de');
    expect(autoSkippedCrashedNote(caps, true, translate)).toBe(
      '„Automatisch“ hat Intel UHD Graphics 620 (OpenVINO) übersprungen, weil es beim letzten Mal abgestürzt ist.',
    );
    setLocalePreference('zh-CN');
    expect(autoSkippedCrashedNote(caps, true, translate)).toBe(
      '“自动”已跳过 Intel UHD Graphics 620 (OpenVINO)，因为它上次运行崩溃。',
    );
    setLocalePreference('en');
  });
});
