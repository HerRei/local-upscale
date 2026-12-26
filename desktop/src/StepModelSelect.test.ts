// @vitest-environment jsdom
import { cleanup, render, screen, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import StepModelSelect from './StepModelSelect.svelte';
import { demoSnapshot } from './lib/demo';
import { STEP_MODEL_TIPS } from './lib/stepRows';
import type { CatalogModel, DeviceInfo, UiSettings } from './lib/types';

afterEach(cleanup);

const baseModel = demoSnapshot().catalog.models[0];

function makeStepModel(id: string, patch: Partial<CatalogModel> = {}): CatalogModel {
  return {
    ...structuredClone(baseModel),
    model_id: id,
    name: id,
    display_name: id,
    purposes: ['video_denoise'],
    native_scale: 1,
    installed: false,
    size_bytes: 26_000_000,
    vram_estimate_mb: 512,
    commercial_use_allowed: true,
    preset_eligible: false,
    availability: 'available',
    ...patch,
  };
}

function makeSettings(patch: Partial<UiSettings> = {}): UiSettings {
  return {
    ...demoSnapshot().settings,
    task: 'video',
    step_stages: [{ step: 'temporal_denoise', params: { strength: 60 } }],
    ...patch,
  };
}

describe('StepModelSelect', () => {
  it('lists Standard, available models, then stand-ins disabled', async () => {
    const user = userEvent.setup();
    const updateSettings = vi.fn();
    const device: DeviceInfo = {
      id: 'cuda:0',
      type: 'cuda',
      name: 'GPU',
      total_memory: 8 * 1024 ** 3,
      free_memory: 6 * 1024 ** 3,
      supports_fp16: true,
      is_integrated: false,
      recommended_tile_sizes: [256],
    };
    const models = [
      makeStepModel('soon_z', {
        display_name: 'LocalSR Video Denoise 2',
        availability: 'coming_soon',
        size_bytes: 0,
      }),
      makeStepModel('avail_b', {
        display_name: 'LocalSR Video Denoise',
        installed: false,
        size_bytes: 26_000_000,
      }),
      makeStepModel('avail_a', {
        display_name: 'Fast Temporal',
        installed: true,
        size_bytes: 12_000_000,
      }),
      makeStepModel('heavy_c', {
        display_name: 'Heavy Temporal',
        installed: true,
        vram_estimate_mb: 16_000,
      }),
      makeStepModel('soon_a', {
        display_name: 'Alpha Denoise',
        availability: 'coming_soon',
        size_bytes: 0,
      }),
    ];

    render(StepModelSelect, {
      step: 'temporal_denoise',
      models,
      settings: makeSettings(),
      updateSettings,
      label: 'Method',
      tip: STEP_MODEL_TIPS.temporal_denoise,
      disabled: false,
      device,
    });

    const menu = screen.getByRole('menu', { name: 'Method' });
    const items = within(menu).getAllByRole('menuitemradio') as HTMLButtonElement[];
    expect(items.map((item) => item.querySelector('.picker-name')?.textContent?.trim())).toEqual([
      'Standard',
      'Fast Temporal',
      'Heavy Temporal · needs more memory',
      'LocalSR Video Denoise · 26 MB',
      'Alpha Denoise · soon',
      'LocalSR Video Denoise 2 · soon',
    ]);

    expect(items[0].getAttribute('aria-checked')).toBe('true');
    expect(items[0].disabled).toBe(false);
    expect(items[1].disabled).toBe(false);
    expect(items[2].disabled).toBe(true);
    expect(items[3].disabled).toBe(false);
    expect(items[4].disabled).toBe(true);
    expect(items[4].getAttribute('title')).toBe('Coming in an update.');
    expect(items[5].disabled).toBe(true);
    expect(items[5].getAttribute('title')).toBe('Coming in an update.');

    // Stand-in cannot be chosen by pointer or keyboard.
    await user.click(items[5]);
    expect(updateSettings).not.toHaveBeenCalled();

    items[0].focus();
    await user.keyboard('{ArrowDown}');
    expect(document.activeElement).toBe(items[1]);
    await user.keyboard('{ArrowDown}');
    // Skips disabled Heavy Temporal directly to LocalSR Video Denoise.
    expect(document.activeElement).toBe(items[3]);
    await user.keyboard('{ArrowDown}');
    // Wraps back to Standard, skipping both stand-ins.
    expect(document.activeElement).toBe(items[0]);
    await user.keyboard('{End}');
    expect(document.activeElement).toBe(items[3]);
    await user.keyboard('{Enter}');
    expect(updateSettings).toHaveBeenCalledWith({
      step_stages: [{ step: 'temporal_denoise', params: { strength: 60 }, model_id: 'avail_b' }],
    });
  });

  it('shows the catalog role line under available and stand-in models, not under Standard (M15)', () => {
    const models = [
      makeStepModel('avail_a', { display_name: 'Fast Temporal', role: 'Clean up flicker' }),
      makeStepModel('soon_a', {
        display_name: 'Alpha Denoise',
        availability: 'coming_soon',
        size_bytes: 0,
        role: 'Planned denoiser',
      }),
    ];
    render(StepModelSelect, {
      step: 'temporal_denoise',
      models,
      settings: makeSettings(),
      updateSettings: vi.fn(),
      label: 'Method',
      tip: STEP_MODEL_TIPS.temporal_denoise,
      disabled: false,
    });
    const items = within(screen.getByRole('menu', { name: 'Method' })).getAllByRole(
      'menuitemradio',
    );
    const sub = (i: number) => items[i].querySelector('.picker-sub')?.textContent?.trim() ?? '';
    expect(sub(0)).toBe('');
    expect(sub(1)).toBe('Clean up flicker');
    expect(sub(2)).toBe('Planned denoiser');
  });

  it('is absent when no model serves the step', () => {
    const models = [makeStepModel('other_task', { purposes: ['flicker'] })];
    const { container } = render(StepModelSelect, {
      step: 'temporal_denoise',
      models,
      settings: makeSettings(),
      updateSettings: vi.fn(),
      label: 'Method',
      tip: STEP_MODEL_TIPS.temporal_denoise,
      disabled: false,
    });
    expect(container.textContent?.trim()).toBe('');
    expect(screen.queryByRole('menu')).toBeNull();
  });

  it('a preset-eligible model is the default and Standard is stored by name', async () => {
    const user = userEvent.setup();
    const updateSettings = vi.fn();
    const models = [
      makeStepModel('vid_default', {
        display_name: 'LocalSR Video Denoise',
        installed: true,
        preset_eligible: true,
      }),
      makeStepModel('vid_soon', {
        display_name: 'LocalSR Video Denoise 2',
        availability: 'coming_soon',
      }),
    ];

    const view = render(StepModelSelect, {
      step: 'temporal_denoise',
      models,
      settings: makeSettings(),
      updateSettings,
      label: 'Method',
      tip: STEP_MODEL_TIPS.temporal_denoise,
      disabled: false,
    });

    const menu = screen.getByRole('menu', { name: 'Method' });
    const items = within(menu).getAllByRole('menuitemradio') as HTMLButtonElement[];
    expect(items[0].getAttribute('aria-checked')).toBe('false');
    expect(items[1].getAttribute('aria-checked')).toBe('true');

    // Choosing Standard writes model_id: 'standard' so it overrides the preset-eligible default.
    await user.click(items[0]);
    expect(updateSettings).toHaveBeenLastCalledWith({
      step_stages: [{ step: 'temporal_denoise', params: { strength: 60 }, model_id: 'standard' }],
    });

    // Re-render with 'standard' stored, then choose the model back.
    await view.rerender({
      settings: makeSettings({
        step_stages: [{ step: 'temporal_denoise', params: { strength: 60 }, model_id: 'standard' }],
      }),
    });
    expect(items[0].getAttribute('aria-checked')).toBe('true');
    expect(items[1].getAttribute('aria-checked')).toBe('false');

    await user.click(items[1]);
    expect(updateSettings).toHaveBeenLastCalledWith({
      step_stages: [
        { step: 'temporal_denoise', params: { strength: 60 }, model_id: 'vid_default' },
      ],
    });
  });

  it('shows a stored stand-in or gone model as Standard without modifying settings', () => {
    const updateSettings = vi.fn();
    const models = [
      makeStepModel('vid_soon', {
        display_name: 'LocalSR Video Denoise 2',
        availability: 'coming_soon',
      }),
    ];

    render(StepModelSelect, {
      step: 'temporal_denoise',
      models,
      settings: makeSettings({
        step_stages: [{ step: 'temporal_denoise', params: { strength: 60 }, model_id: 'vid_soon' }],
      }),
      updateSettings,
      label: 'Method',
      tip: STEP_MODEL_TIPS.temporal_denoise,
      disabled: false,
    });

    const items = within(screen.getByRole('menu', { name: 'Method' })).getAllByRole(
      'menuitemradio',
    );
    expect(items[0].getAttribute('aria-checked')).toBe('true');
    expect(items[1].getAttribute('aria-checked')).toBe('false');
    expect(updateSettings).not.toHaveBeenCalled();
  });

  it('removes model_id when choosing Standard with no preset-eligible default, and locks when disabled', async () => {
    const user = userEvent.setup();
    const updateSettings = vi.fn();
    const models = [
      makeStepModel('avail_a', {
        display_name: 'Fast Temporal',
        installed: true,
        preset_eligible: false,
      }),
      makeStepModel('unavail_b', {
        display_name: 'Big Temporal',
        installed: false,
        preset_eligible: false,
      }),
    ];

    const view = render(StepModelSelect, {
      step: 'temporal_denoise',
      models,
      settings: makeSettings({
        step_stages: [{ step: 'temporal_denoise', params: { strength: 60 }, model_id: 'avail_a' }],
      }),
      updateSettings,
      label: 'Method',
      tip: STEP_MODEL_TIPS.temporal_denoise,
      disabled: false,
      unavailableReason: (candidate) => (candidate.model_id === 'unavail_b' ? 'Needs 24 GB' : ''),
    });

    const items = within(screen.getByRole('menu', { name: 'Method' })).getAllByRole(
      'menuitemradio',
    ) as HTMLButtonElement[];
    expect(items.map((item) => item.querySelector('.picker-name')?.textContent?.trim())).toEqual([
      'Standard',
      'Big Temporal · Needs 24 GB',
      'Fast Temporal',
    ]);
    expect(items[1].disabled).toBe(true);
    expect(items[2].getAttribute('aria-checked')).toBe('true');

    await user.click(items[0]);
    expect(updateSettings).toHaveBeenLastCalledWith({
      step_stages: [{ step: 'temporal_denoise', params: { strength: 60 } }],
    });

    // When disabled (job running), all options are disabled and clicks do nothing.
    updateSettings.mockClear();
    await view.rerender({ disabled: true });
    for (const item of items) {
      expect(item.disabled).toBe(true);
    }
    await user.click(items[2]);
    expect(updateSettings).not.toHaveBeenCalled();
  });
});
