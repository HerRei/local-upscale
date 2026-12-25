// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen } from '@testing-library/svelte';
import { createRawSnippet } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import RunSettings from './RunSettings.svelte';
import { demoSnapshot } from './lib/demo';
import type { CapabilityInfo, SpeedModeEffects, UiSettings } from './lib/types';

afterEach(cleanup);

const base = demoSnapshot().capabilities;

function options(label: string): string[] {
  return Array.from(screen.getByLabelText(label).querySelectorAll('option')).map(
    (option) => option.value,
  );
}

describe('memory meter', () => {
  function meter(capabilities: CapabilityInfo) {
    const { container } = render(RunSettings, {
      settings: { ...demoSnapshot().settings, task: 'upscale' },
      selectedModel: undefined,
      capabilities,
      usingTemporalVideo: false,
      updateSettings: vi.fn(),
      refreshCapabilities: vi.fn(async () => true),
    });
    return container.querySelector<HTMLElement>('.hardware-card .meter-clip > i');
  }

  it('shows the share of memory in use', () => {
    const bar = meter({
      ...base,
      system_memory_pressure_level: 'moderate',
      system_memory_pressure_percent: 80,
    });
    expect(bar?.style.width).toBe('80%');
  });

  it('is not drawn without a reading', () => {
    expect(
      meter({
        ...base,
        system_memory_pressure_level: 'unknown',
        system_memory_pressure_percent: 0,
      }),
    ).toBeNull();
  });
});

describe('Refresh in the memory line', () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  async function mount(refresh: () => Promise<boolean>) {
    render(RunSettings, {
      settings: { ...demoSnapshot().settings, task: 'upscale' },
      selectedModel: undefined,
      capabilities: base,
      usingTemporalVideo: false,
      updateSettings: vi.fn(),
      refreshCapabilities: refresh,
    });
    return screen.getByRole('button', { name: /^Refresh/ });
  }
  // The wider word is always laid out, hidden, so the button never changes width.
  const label = (button: HTMLElement) => button.querySelector('.refresh-now')?.textContent;

  it('is disabled while the call is in flight, then reads Refreshed for 1.5 seconds', async () => {
    let finish: (done: boolean) => void = () => undefined;
    const call = vi.fn(() => new Promise<boolean>((resolve) => (finish = resolve)));
    const button = await mount(call);
    await fireEvent.click(button);
    expect(call).toHaveBeenCalledTimes(1);
    expect(button.getAttribute('aria-disabled')).toBe('true');
    expect(label(button)).toBe('Refresh');
    await fireEvent.click(button);
    expect(call).toHaveBeenCalledTimes(1);
    finish(true);
    await vi.advanceTimersByTimeAsync(0);
    expect(button.getAttribute('aria-disabled')).not.toBe('true');
    expect(label(button)).toBe('Refreshed');
    expect(screen.getByRole('status').textContent).toBe('Memory status refreshed');
    await vi.advanceTimersByTimeAsync(1400);
    expect(label(button)).toBe('Refreshed');
    await vi.advanceTimersByTimeAsync(200);
    expect(label(button)).toBe('Refresh');
    expect(screen.getByRole('status').textContent).toBe('');
  });

  it('shows no confirmation when the call fails', async () => {
    const button = await mount(async () => false);
    await fireEvent.click(button);
    await vi.advanceTimersByTimeAsync(0);
    expect(label(button)).toBe('Refresh');
    expect(screen.getByRole('status').textContent).toBe('');
    expect(button.getAttribute('aria-disabled')).not.toBe('true');
  });

  it('works from the keyboard', async () => {
    const call = vi.fn(async () => true);
    const button = await mount(call);
    await fireEvent.keyDown(button, { key: 'Enter' });
    await fireEvent.keyDown(button, { key: ' ' });
    await vi.advanceTimersByTimeAsync(0);
    expect(call).toHaveBeenCalledTimes(2);
  });

  it('stays usable when locked, as while a job runs', async () => {
    const call = vi.fn(async () => true);
    render(RunSettings, {
      settings: { ...demoSnapshot().settings, task: 'upscale' },
      selectedModel: undefined,
      capabilities: base,
      usingTemporalVideo: false,
      updateSettings: vi.fn(),
      refreshCapabilities: call,
      disabled: true,
    });
    const button = screen.getByRole('button', { name: /^Refresh/ });
    expect(button.matches(':disabled')).toBe(false);
    await fireEvent.click(button);
    expect(call).toHaveBeenCalledTimes(1);
    expect((screen.getByLabelText('Hardware') as HTMLSelectElement).disabled).toBe(true);
    expect(
      (screen.getByRole('checkbox', { name: 'Safe memory mode' }) as HTMLInputElement).disabled,
    ).toBe(true);
    expect(screen.getByRole('checkbox', { name: 'Run at low priority' }).matches(':disabled')).toBe(
      false,
    );
  });
});

describe('Hardware and low priority for this session', () => {
  it('changes hardware and low priority through updateSettings and offers the default back', async () => {
    const updateSettings = vi.fn();
    const onUseDefaults = vi.fn();
    const settings = { ...demoSnapshot().settings, task: 'upscale' as const, device_id: 'cpu' };
    const capabilities: CapabilityInfo = {
      ...base,
      devices: [
        ...base.devices,
        {
          id: 'openvino:80d1',
          type: 'npu',
          name: 'Intel(R) AI Boost (NPU)',
          total_memory: 8 * 1024 ** 3,
          free_memory: 6 * 1024 ** 3,
          supports_fp16: true,
          is_integrated: true,
          recommended_tile_sizes: [64, 128],
        },
      ],
    };
    render(RunSettings, {
      settings,
      defaults: { ...settings, device_id: 'openvino:80d1', low_priority: false },
      selectedModel: { ...demoSnapshot().catalog.models[0], architecture: 'SPAN' },
      capabilities,
      usingTemporalVideo: false,
      updateSettings,
      onUseDefaults,
      refreshCapabilities: async () => true,
    });
    const select = screen.getByLabelText('Hardware') as HTMLSelectElement;
    expect(select.value).toBe('cpu');
    await fireEvent.change(select, { target: { value: 'openvino:80d1' } });
    expect(updateSettings).toHaveBeenCalledWith({ device_id: 'openvino:80d1' });

    await fireEvent.click(screen.getByRole('checkbox', { name: 'Run at low priority' }));
    expect(updateSettings).toHaveBeenCalledWith({ low_priority: true });

    const note = document.getElementById('advanced-session-choice') as HTMLElement;
    expect(note.textContent).toContain('For this session only. Default in Settings:');
    expect(note.textContent).toContain('NPU');
    await fireEvent.click(screen.getByRole('button', { name: 'Use default' }));
    expect(onUseDefaults).toHaveBeenCalledTimes(1);
  });

  it('shows no session note while the choices match the defaults', async () => {
    const settings = { ...demoSnapshot().settings, task: 'upscale' as const };
    render(RunSettings, {
      settings,
      defaults: settings,
      selectedModel: demoSnapshot().catalog.models[0],
      capabilities: base,
      usingTemporalVideo: false,
      updateSettings: vi.fn(),
      refreshCapabilities: async () => true,
    });
    expect(document.getElementById('advanced-session-choice')).toBeNull();
  });
});

describe('Precision selection', () => {
  it('defaults to Auto as the first option and updates precision through updateSettings', async () => {
    expect(demoSnapshot().settings.precision).toBe('auto');
    const update = vi.fn();
    render(RunSettings, {
      settings: { ...demoSnapshot().settings, task: 'upscale' },
      selectedModel: undefined,
      capabilities: base,
      usingTemporalVideo: false,
      updateSettings: update,
      refreshCapabilities: async () => true,
    });
    expect(options('Precision')).toEqual(['auto', 'fp32', 'fp16']);
    const select = screen.getByLabelText('Precision') as HTMLSelectElement;
    expect(select.value).toBe('auto');
    await fireEvent.change(select, { target: { value: 'fp32' } });
    expect(update).toHaveBeenLastCalledWith({ precision: 'fp32' });
    await fireEvent.change(select, { target: { value: 'auto' } });
    expect(update).toHaveBeenLastCalledWith({ precision: 'auto' });
    expect(screen.getByRole('button', { name: 'About Precision' })).toBeTruthy();
  });

  it('an NPU shows FP16', () => {
    const qnnCapabilities: CapabilityInfo = {
      ...base,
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
      npu_architectures: ['SPAN', 'ESRGAN', 'NAFNet'],
    };
    render(RunSettings, {
      settings: {
        ...demoSnapshot().settings,
        task: 'upscale',
        device_id: 'qnn:0',
        precision: 'auto',
      },
      selectedModel: { ...demoSnapshot().catalog.models[0], architecture: 'SPAN' },
      capabilities: qnnCapabilities,
      usingTemporalVideo: false,
      updateSettings: vi.fn(),
      refreshCapabilities: async () => true,
    });
    const hardware = screen.getByLabelText('Hardware') as HTMLSelectElement;
    expect([...hardware.options].map((option) => option.textContent)).toEqual([
      'Snapdragon X Elite NPU',
      'CPU',
    ]);
    expect((screen.getByLabelText('Precision') as HTMLSelectElement).value).toBe('fp16');
    expect(document.getElementById('help-precision')?.textContent).toContain(
      'keep FP32 on CPU, DirectML and OpenVINO.',
    );
    expect(document.getElementById('help-hardware')?.textContent).toContain(
      ' On a Snapdragon PC the NPU runs supported models like Quick.',
    );
  });

  it('puts the CPU-was-faster note in the Hardware select title until manually picked', async () => {
    const slowGpuCaps: CapabilityInfo = {
      ...base,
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
    render(RunSettings, {
      settings: { ...demoSnapshot().settings, task: 'upscale', device_id: 'cpu' },
      selectedModel: demoSnapshot().catalog.models[0],
      capabilities: slowGpuCaps,
      usingTemporalVideo: false,
      updateSettings: vi.fn(),
      refreshCapabilities: async () => true,
    });
    const select = screen.getByLabelText('Hardware') as HTMLSelectElement;
    expect(select.title).toBe(
      'LocalSR uses the CPU: it was faster than the GT 1030 in the speed check.',
    );
    await fireEvent.change(select, { target: { value: 'directml:0' } });
    expect(select.title).not.toContain('faster than the GT 1030');
  });

  it('describes Safe memory mode accurately without claiming it is only a bit slower', () => {
    render(RunSettings, {
      settings: { ...demoSnapshot().settings, task: 'upscale' },
      selectedModel: undefined,
      capabilities: base,
      usingTemporalVideo: false,
      updateSettings: vi.fn(),
      refreshCapabilities: async () => true,
    });
    const tip = document.getElementById('help-safe-memory-mode')?.textContent ?? '';
    expect(tip).not.toContain('a bit slower');
    expect(tip).toMatch(/can be noticeably slower/i);
  });
});

describe('help tips in RunSettings', () => {
  it.each([
    [
      'upscale',
      false,
      [
        'Hardware',
        'Run at low priority',
        'Speed',
        'Tile',
        'Tile overlap',
        'Precision',
        'Safe memory mode',
        'Memory pressure',
      ],
    ],
    ['video', true, ['Hardware', 'Run at low priority', 'Speed', 'Memory pressure']],
  ] as const)(
    'every control in %s (temporal=%s) has a short plain tip',
    (task, temporal, expected) => {
      render(RunSettings, {
        settings: { ...demoSnapshot().settings, task },
        selectedModel: undefined,
        capabilities: base,
        usingTemporalVideo: temporal,
        updateSettings: vi.fn(),
        refreshCapabilities: async () => true,
      });
      for (const label of expected) {
        expect(screen.getByRole('button', { name: `About ${label}` })).toBeTruthy();
      }
      for (const tip of document.querySelectorAll('[role=tooltip]')) {
        if (tip.id !== 'help-hardware') {
          const words = (tip.textContent ?? '').trim().split(/\s+/).length;
          expect(words, tip.textContent ?? '').toBeLessThanOrEqual(46);
        }
      }
    },
  );
});

describe('slot before the memory line', () => {
  it('draws slot content before .hardware-card and draws nothing without it', () => {
    const { container, unmount } = render(RunSettings, {
      settings: { ...demoSnapshot().settings, task: 'edit' },
      selectedModel: undefined,
      capabilities: base,
      usingTemporalVideo: false,
      updateSettings: vi.fn(),
      refreshCapabilities: async () => true,
    });
    const memory = container.querySelector('.hardware-card')!;
    const prev = memory.previousElementSibling!;
    expect(prev.classList.contains('check-line')).toBe(true);
    unmount();

    const child = createRawSnippet(() => ({
      render: () => '<div data-testid="expert-slot">Slot content</div>',
    }));
    const withSlot = render(RunSettings, {
      settings: { ...demoSnapshot().settings, task: 'edit' },
      selectedModel: undefined,
      capabilities: base,
      usingTemporalVideo: false,
      updateSettings: vi.fn(),
      refreshCapabilities: async () => true,
      children: child,
      $$slots: { default: true },
    } as Record<string, unknown>);
    const slot = withSlot.getByTestId('expert-slot');
    const card = withSlot.container.querySelector('.hardware-card')!;
    expect(slot.nextElementSibling).toBe(card);
  });
});

describe('Speed', () => {
  function mount(patch: Partial<UiSettings>, update = vi.fn()) {
    render(RunSettings, {
      settings: { ...demoSnapshot().settings, task: 'upscale', device_id: 'mps', ...patch },
      selectedModel: undefined,
      capabilities: base,
      usingTemporalVideo: false,
      updateSettings: update,
      refreshCapabilities: async () => true,
    });
    return screen.getByLabelText('Speed') as HTMLSelectElement;
  }

  it('offers Faster, Balanced and Finest, shows Balanced without a choice and saves a pick', async () => {
    const update = vi.fn();
    const select = mount({}, update);
    expect(options('Speed')).toEqual(['faster', 'balanced', 'finest']);
    expect([...select.options].map((option) => option.textContent?.trim())).toEqual([
      'Faster',
      'Balanced',
      'Finest',
    ]);
    expect(select.value).toBe('balanced');
    expect(select.disabled).toBe(false);
    await fireEvent.change(select, { target: { value: 'finest' } });
    expect(update).toHaveBeenLastCalledWith({ speed_mode: 'finest' });
    expect(screen.getByRole('button', { name: 'About Speed' })).toBeTruthy();
    expect(document.getElementById('help-speed')?.textContent).toContain(
      'Balanced suits most runs.',
    );
  });

  it('shows the saved choice', () => {
    expect(mount({ speed_mode: 'faster' }).value).toBe('faster');
  });

  it('is fixed at Balanced on the CPU, which always runs one way', () => {
    const select = mount({ device_id: 'cpu', speed_mode: 'finest' });
    expect(select.disabled).toBe(true);
    expect(select.value).toBe('balanced');
    expect(select.title).toContain('every speed gives the same result');
  });

  it('is fixed on an ONNX Runtime GPU route', () => {
    expect(mount({ device_id: 'directml:0', speed_mode: 'faster' }).disabled).toBe(true);
  });

  function withDevice(id: string, type: string, speed_modes?: SpeedModeEffects) {
    const device = {
      ...base.devices[0],
      id,
      type,
      name: `${type} test GPU`,
      ...(speed_modes ? { speed_modes } : {}),
    };
    return { ...base, devices: [device, ...base.devices] };
  }

  function mountOn(capabilities: CapabilityInfo, patch: Partial<UiSettings>) {
    render(RunSettings, {
      settings: { ...demoSnapshot().settings, task: 'upscale', ...patch },
      selectedModel: undefined,
      capabilities,
      usingTemporalVideo: false,
      updateSettings: vi.fn(),
      refreshCapabilities: async () => true,
    });
    return screen.getByLabelText('Speed') as HTMLSelectElement;
  }

  it('is fixed on an Intel GPU, where the engine says no speed changes anything', () => {
    const select = mountOn(withDevice('xpu:0', 'xpu', { faster: false, finest: false }), {
      device_id: 'xpu:0',
      speed_mode: 'finest',
    });
    expect(select.disabled).toBe(true);
    expect(select.value).toBe('balanced');
    expect(select.title).toContain('every speed gives the same result');
  });

  it('offers only Finest on NVIDIA past Turing with the TensorRT pack', () => {
    const select = mountOn(withDevice('cuda:0', 'cuda', { faster: false, finest: true }), {
      device_id: 'cuda:0',
      speed_mode: 'faster',
    });
    expect(select.disabled).toBe(false);
    // The saved Faster changes nothing here, so the row shows what runs: Balanced.
    expect(select.value).toBe('balanced');
    const disabled = [...select.options].filter((option) => option.disabled);
    expect(disabled.map((option) => option.value)).toEqual(['faster']);
  });

  it('is fixed on NVIDIA past Turing without the pack', () => {
    const select = mountOn(withDevice('cuda:0', 'cuda', { faster: false, finest: false }), {
      device_id: 'cuda:0',
    });
    expect(select.disabled).toBe(true);
  });

  it('stays live on a GPU an older engine says nothing about', () => {
    const select = mountOn(withDevice('cuda:0', 'cuda'), {
      device_id: 'cuda:0',
      speed_mode: 'faster',
    });
    expect(select.disabled).toBe(false);
    expect(select.value).toBe('faster');
    expect([...select.options].some((option) => option.disabled)).toBe(false);
  });

  it('also shows for a video model with its own engine, whose steps it still affects', () => {
    render(RunSettings, {
      settings: { ...demoSnapshot().settings, task: 'video', device_id: 'mps' },
      selectedModel: undefined,
      capabilities: base,
      usingTemporalVideo: true,
      updateSettings: vi.fn(),
      refreshCapabilities: async () => true,
    });
    expect(screen.getByLabelText('Speed')).toBeTruthy();
    expect(screen.queryByLabelText('Precision')).toBeNull();
  });

  it('is not offered for an edit', () => {
    render(RunSettings, {
      settings: { ...demoSnapshot().settings, task: 'edit', device_id: 'mps' },
      selectedModel: undefined,
      capabilities: base,
      usingTemporalVideo: false,
      updateSettings: vi.fn(),
      refreshCapabilities: async () => true,
    });
    expect(screen.queryByLabelText('Speed')).toBeNull();
  });
});

describe('Low priority tip', () => {
  function tipOn(userAgent: string): string | undefined {
    const original = Object.getOwnPropertyDescriptor(navigator, 'userAgent');
    Object.defineProperty(navigator, 'userAgent', { value: userAgent, configurable: true });
    try {
      const { container } = render(RunSettings, {
        settings: { ...demoSnapshot().settings, task: 'upscale' },
        selectedModel: undefined,
        capabilities: base,
        usingTemporalVideo: false,
        updateSettings: vi.fn(),
        refreshCapabilities: vi.fn(async () => true),
      });
      return container.querySelector('#help-run-at-low-priority')?.textContent?.trim();
    } finally {
      if (original) Object.defineProperty(navigator, 'userAgent', original);
      else delete (navigator as unknown as Record<string, unknown>).userAgent;
    }
  }

  it('says on Linux that switching it off takes full effect at the next engine start', () => {
    // Linux cannot raise an engine's priority again without the right to (nice 10 stays).
    expect(tipOn('Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/605.1.15')).toBe(
      'Keeps other apps responsive and makes jobs take longer. You can switch it on during a job; switching it off takes full effect the next time the engine starts.',
    );
  });

  it('says elsewhere that it switches during a job', () => {
    for (const userAgent of [
      'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15',
      'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
    ]) {
      expect(tipOn(userAgent)).toBe(
        'Keeps other apps responsive and makes jobs take longer, about twice as long on a Mac. You can switch it during a job.',
      );
      cleanup();
    }
  });
});
