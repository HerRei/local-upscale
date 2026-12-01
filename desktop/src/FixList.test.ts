// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import FixList from './FixList.svelte';
import { demoSnapshot } from './lib/demo';
import type { UiSettings } from './lib/types';

afterEach(cleanup);

// The Fix list by itself: popovers that must close when their row goes away.
function props(mediaKind: 'image' | 'video', settings: Partial<UiSettings>, features: string[]) {
  const snapshot = demoSnapshot();
  const models = snapshot.catalog.models.map((model) =>
    model.model_id === 'cidnet_lowlight' ? { ...model, installed: true } : model,
  );
  return {
    settings: { ...snapshot.settings, task: 'upscale', ...settings } as UiSettings,
    mediaKind,
    features: ['stage_params_and_masks', ...features],
    plan: [],
    models,
    downloadMap: new Map(),
    settingsLocked: false,
    activeDevice: undefined,
    devices: snapshot.capabilities.devices,
    capabilities: snapshot.capabilities,
    openLibrary: vi.fn(),
    toggleFix: vi.fn(),
    seeFixOnPhoto: vi.fn(),
    previewStepParams: vi.fn(),
    showCropGuide: vi.fn(),
    updateSettings: vi.fn(),
    radioGroupKeydown: vi.fn(),
  };
}

describe('FixList', () => {
  it('a photo row that goes away with its popover open ends the Low light draft', async () => {
    const user = userEvent.setup();
    const stored = {
      step: 'lowlight',
      model_id: 'cidnet_lowlight',
      params: { lowlight_strength: 0.5 },
    };
    const start = props('image', { step_stages: [stored] }, ['image_lowlight']);
    const view = render(FixList, start);
    await user.click(screen.getByRole('button', { name: /^Low light options/ }));
    await fireEvent.input(screen.getByRole('slider', { name: 'Strength' }), {
      target: { value: '70' },
    });
    expect(start.previewStepParams).toHaveBeenLastCalledWith('lowlight', {
      lowlight_strength: 0.7,
    });
    // The task becomes video: the row goes; back on the photo it shows the saved strength.
    await view.rerender({ mediaKind: 'video' });
    expect(start.previewStepParams).toHaveBeenLastCalledWith('lowlight', null);
    await view.rerender({ mediaKind: 'image' });
    expect(screen.queryByRole('group', { name: 'Low light options' })).toBeNull();
    expect(screen.getByRole('button', { name: /^Low light options/ }).textContent?.trim()).toBe(
      '50%',
    );
  });

  it('a video row that goes away with its popover open takes the crop guide with it', async () => {
    const user = userEvent.setup();
    const start = props('video', { task: 'video', step_stages: [{ step: 'stabilise' }] }, [
      'video_stabilise',
    ]);
    const view = render(FixList, start);
    const row = screen.getByRole('checkbox', { name: 'Stabilise' }).closest('.fix-row')!;
    await user.click(row.querySelector<HTMLButtonElement>('.fix-value')!);
    expect(screen.getByRole('group', { name: 'Stabilise options' })).toBeTruthy();
    expect(start.showCropGuide).toHaveBeenLastCalledWith(expect.any(Number));
    await view.rerender({ mediaKind: 'image' });
    expect(start.showCropGuide).toHaveBeenLastCalledWith(null);
  });

  describe('a ticked fix row', () => {
    const noise = { fix: 'noise' as const, model_id: 'denoise_realplksr_1x' };
    const value = () => screen.getByRole('button', { name: /^RealPLKSR Denoise/ });

    it('names its model and nothing after it at Full', () => {
      render(FixList, props('image', { fix_stages: [noise], fixes: ['noise'] }, ['fix_strength']));
      expect(value().textContent?.trim()).toBe('RealPLKSR Denoise');
      expect(value().getAttribute('title')).toBe('RealPLKSR Denoise');
      expect(value().querySelector('.fix-value-strength')).toBeNull();
    });

    it('puts the strength in a part of its own that never shortens', () => {
      render(
        FixList,
        props(
          'image',
          { fix_stages: [{ ...noise, params: { strength: 0.4 } }], fixes: ['noise'] },
          ['fix_strength'],
        ),
      );
      expect(value().textContent?.trim()).toBe('RealPLKSR Denoise · Light');
      expect(value().getAttribute('title')).toBe('RealPLKSR Denoise · Light');
      expect(value().querySelector('.fix-value-name')?.textContent).toBe('RealPLKSR Denoise');
      expect(value().querySelector('.fix-value-strength')?.textContent).toBe(' · Light');
    });

    it('marks a row whose model was chosen for this job, with hidden text and the preset name', () => {
      const snapshot = demoSnapshot();
      const byId = (id: string) => snapshot.catalog.models.find((model) => model.model_id === id)!;
      const picked = { ...noise, model_id: 'scunet_color_real_psnr' };
      const start = props('image', { fix_stages: [picked], fixes: ['noise'] }, ['fix_strength']);
      render(FixList, {
        ...start,
        changedPicks: [
          { key: 'noise', model: byId(picked.model_id), preset: byId('denoise_realplksr_1x') },
        ],
        qualityName: 'Quick',
      });
      const button = screen.getByRole('button', { name: /^SCUNet Color/ });
      expect(button.querySelector('.pick-mark')).not.toBeNull();
      expect(button.querySelector('.visually-hidden')!.textContent).toBe(', chosen by you');
      expect(button.getAttribute('title')).toBe('Chosen by you. Quick uses RealPLKSR Denoise.');
      expect(button.textContent?.trim()).toBe('SCUNet Color, chosen by you');
    });

    it('the Fix tip says a row names its model and what the strength does', async () => {
      const user = userEvent.setup();
      render(FixList, props('image', {}, ['fix_strength']));
      await user.click(screen.getByRole('button', { name: 'About Fix' }));
      const tip = screen.getByRole('tooltip').textContent ?? '';
      expect(tip).toContain(
        'A ticked row names its model. Click the name for another model, or for how strongly the fix is applied: Light and Medium mix the fixed picture with the picture before the fix, so more of its grain and texture stays.',
      );
      expect(tip).not.toContain('remembers');
    });
  });
});
