// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import FixList from './FixList.svelte';
import { demoSnapshot } from './lib/demo';
import { formatBytes } from './lib/format';
import type { UiSettings } from './lib/types';

afterEach(() => {
  cleanup();
  localStorage.clear();
});

// The Fix list by itself: popovers that must close when their row goes away.
function props(mediaKind: 'image' | 'video', settings: Partial<UiSettings>, features: string[]) {
  const snapshot = demoSnapshot();
  // Installed, so a row names no download size unless a test asks for one (A-07).
  const installed = ['cidnet_lowlight', 'denoise_realplksr_1x'];
  const models = snapshot.catalog.models.map((model) =>
    installed.includes(model.model_id) ? { ...model, installed: true } : model,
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
    const value = () => screen.getByRole('button', { name: /^Noise options, RealPLKSR Denoise/ });

    it('names its model and nothing after it at Full', () => {
      render(FixList, props('image', { fix_stages: [noise], fixes: ['noise'] }, ['fix_strength']));
      expect(value().textContent?.trim()).toBe('RealPLKSR Denoise');
      expect(value().getAttribute('title')).toBe('RealPLKSR Denoise');
      expect(value().getAttribute('aria-label')).toBe('Noise options, RealPLKSR Denoise');
      expect(value().querySelector('.fix-value-strength')).toBeNull();
    });

    it('names the download size of a model still to download, as Low light does (A-07)', () => {
      const start = props('image', { fix_stages: [noise], fixes: ['noise'] }, ['fix_strength']);
      const models = start.models.map((model) =>
        model.model_id === noise.model_id ? { ...model, installed: false } : model,
      );
      const size = models.find((model) => model.model_id === noise.model_id)!.size_bytes;
      render(FixList, { ...start, models });
      expect(value().textContent?.trim()).toBe(`RealPLKSR Denoise · ${formatBytes(size)}`);
      expect(value().getAttribute('aria-label')).toBe(
        `Noise options, RealPLKSR Denoise · ${formatBytes(size)}`,
      );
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
      // GUI round 2, #12: the space before the dot is inside the strength part, because a
      // flex row drops a bare space between its items ("RealPLKSR Denoise· Light").
      expect(value().querySelector('.fix-value-strength')?.textContent).toBe(' · Light');
      const split = value().querySelector('.fix-value-split')!;
      const bareSpaces = [...split.childNodes].filter(
        (node) => node.nodeType === Node.TEXT_NODE && node.textContent?.trim() === '',
      );
      expect(bareSpaces).toHaveLength(0);
      // The spoken name starts with the row, as the other fix values' do.
      expect(value().getAttribute('aria-label')).toBe('Noise options, RealPLKSR Denoise · Light');
    });

    it('a hand-picked fix model shows no dot and keeps its spoken text and the preset name', () => {
      const snapshot = demoSnapshot();
      const byId = (id: string) => snapshot.catalog.models.find((model) => model.model_id === id)!;
      const picked = { ...noise, model_id: 'scunet_color_real_psnr' };
      const start = props('image', { fix_stages: [picked], fixes: ['noise'] }, ['fix_strength']);
      render(FixList, {
        ...start,
        models: start.models.map((model) =>
          model.model_id === picked.model_id ? { ...model, installed: true } : model,
        ),
        changedPicks: [
          { key: 'noise', model: byId(picked.model_id), preset: byId('denoise_realplksr_1x') },
        ],
        qualityName: 'Quick',
      });
      const button = screen.getByRole('button', { name: /^Noise options, SCUNet Color/ });
      expect(button.querySelector('.pick-mark')).toBeNull();
      expect(button.getAttribute('aria-label')).toBe('Noise options, SCUNet Color, chosen by you');
      expect(button.getAttribute('title')).toBe('Chosen by you. Quick uses RealPLKSR Denoise.');
      expect(button.textContent?.trim()).toBe('SCUNet Color');
    });

    it('the Fix tip says a click on a ticked row adjusts it', async () => {
      const user = userEvent.setup();
      render(FixList, props('image', {}, ['fix_strength']));
      await user.click(screen.getByRole('button', { name: 'About Fix' }));
      const tip = screen.getByRole('tooltip').textContent ?? '';
      expect(tip).toContain('click a ticked row to adjust it.');
      expect(tip).not.toContain('remembers');
    });
  });

  describe('the list under a row', () => {
    const noise = { fix: 'noise' as const, model_id: 'denoise_realplksr_1x' };
    const presets = (fix: string, quality: 'quick' | 'best') =>
      fix === 'noise'
        ? quality === 'quick'
          ? 'denoise_realplksr_1x'
          : 'nafnet_sidd_width64'
        : undefined;

    async function openNoise(extra: Record<string, unknown> = {}, model = noise) {
      const user = userEvent.setup();
      const start = props('image', { fix_stages: [model], fixes: ['noise'] }, ['fix_strength']);
      const view = { ...start, presetFixModel: presets, pickFixModel: vi.fn(), ...extra };
      render(FixList, view);
      await user.click(
        screen.getByRole('button', {
          name:
            model.model_id === noise.model_id
              ? /^Noise options, RealPLKSR Denoise/
              : /^Noise options, NAFNet SIDD/,
        }),
      );
      return { user, view };
    }

    it('Noise lists three models and choosing one calls pickFixModel', async () => {
      const { user, view } = await openNoise();
      const menu = screen.getByRole('menu', { name: 'Model for Noise' });
      const items = within(menu).getAllByRole('menuitemradio');
      expect(items.map((item) => item.querySelector('.picker-name')?.textContent)).toEqual([
        'RealPLKSR Denoise',
        'NAFNet SIDD Width64',
        'SCUNet Color',
        'LocalSR Astro Denoise · soon',
      ]);
      expect((items[3] as HTMLButtonElement).disabled).toBe(true);
      expect(items[0].getAttribute('aria-checked')).toBe('true');
      expect(items[0].querySelector('.pill.quick')).not.toBeNull();
      expect(items[1].querySelector('.pill.best')).not.toBeNull();
      expect(items[2].textContent).toContain('download');
      await user.click(items[2]);
      expect(view.pickFixModel).toHaveBeenCalledTimes(1);
      expect(view.pickFixModel).toHaveBeenCalledWith(
        expect.objectContaining({ model_id: 'scunet_color_real_psnr' }),
        'noise',
      );
      // The popover stays open, so another model can be chosen.
      expect(screen.getByRole('menu', { name: 'Model for Noise' })).toBeTruthy();
      expect(screen.getByRole('button', { name: 'All 3 models…' })).toBeTruthy();
      expect(screen.queryByRole('button', { name: 'Change the noise fix model' })).toBeNull();
    });

    it('arrow keys move focus and choose nothing', async () => {
      const { user, view } = await openNoise();
      const items = within(screen.getByRole('menu', { name: 'Model for Noise' })).getAllByRole(
        'menuitemradio',
      );
      items[0].focus();
      await user.keyboard('{ArrowDown}');
      expect(document.activeElement).toBe(items[1]);
      await user.keyboard('{ArrowDown}{ArrowDown}');
      expect(document.activeElement).toBe(items[0]);
      await user.keyboard('{End}');
      expect(document.activeElement).toBe(items[2]);
      await user.keyboard('{Home}{ArrowUp}');
      expect(document.activeElement).toBe(items[2]);
      expect(view.pickFixModel).not.toHaveBeenCalled();
      // Enter chooses the one with the focus.
      await user.keyboard('{Enter}');
      expect(view.pickFixModel).toHaveBeenCalledTimes(1);
      // Tab goes on to the footer, past the other options.
      expect(items.filter((item) => item.tabIndex === 0)).toHaveLength(1);
    });

    it('opened by keyboard, the focus starts on the chosen strength above the list', async () => {
      const user = userEvent.setup();
      const start = props('image', { fix_stages: [noise], fixes: ['noise'] }, ['fix_strength']);
      render(FixList, { ...start, presetFixModel: presets, pickFixModel: vi.fn() });
      screen.getByRole('button', { name: /^Noise options, RealPLKSR Denoise/ }).focus();
      await user.keyboard('{Enter}');
      await waitFor(() => {
        const focused = document.activeElement as HTMLElement | null;
        expect(focused?.getAttribute('role')).toBe('radio');
        expect(focused?.getAttribute('aria-checked')).toBe('true');
        expect(focused?.closest('.strength-switch')).not.toBeNull();
      });
    });

    it('Colour has no list and reads Open in the library…', async () => {
      const user = userEvent.setup();
      const start = props(
        'image',
        {
          fix_stages: [{ fix: 'colour' as const, model_id: 'ddcolor_modelscope' }],
          fixes: ['colour'],
        },
        [],
      );
      render(FixList, { ...start, presetFixModel: presets });
      await user.click(screen.getByRole('button', { name: /^Colour options, DDColor/ }));
      expect(screen.queryByRole('menu')).toBeNull();
      expect(screen.getByRole('button', { name: 'Open in the library…' })).toBeTruthy();
      expect(screen.queryByText(/^All \d+ models/)).toBeNull();
    });

    it('the artifact note stays for NAFNet', async () => {
      await openNoise({}, { fix: 'noise' as const, model_id: 'nafnet_sidd_width64' });
      expect(screen.getByText(/Can add artifacts to sharp pictures/)).toBeTruthy();
    });
  });

  describe('Temporal denoise', () => {
    const stored = { step: 'temporal_denoise', params: { strength: 75 } };
    const FEATURE = 'video_temporal_denoise';
    const rowOf = () => screen.getByRole('checkbox', { name: 'Temporal denoise' });

    it('ticking stores strength 75', async () => {
      const user = userEvent.setup();
      const start = props('video', { task: 'video' }, [FEATURE]);
      render(FixList, start);
      // Unticked, the row waits behind More fixes with Colour.
      expect(screen.queryByRole('checkbox', { name: 'Temporal denoise' })).toBeNull();
      await user.click(screen.getByRole('button', { name: 'More fixes (2)' }));
      await user.click(rowOf());
      expect(start.updateSettings).toHaveBeenLastCalledWith({
        step_stages: [{ step: 'temporal_denoise', params: { strength: 75 } }],
      });
    });

    it('is not a row for a photo', () => {
      render(FixList, props('image', {}, [FEATURE]));
      expect(screen.queryByRole('checkbox', { name: 'Temporal denoise' })).toBeNull();
    });

    it('reads its amount, follows the drag and saves on release without asking the preview', async () => {
      const user = userEvent.setup();
      const start = props('video', { task: 'video', step_stages: [stored] }, [FEATURE]);
      render(FixList, start);
      const value = screen.getByRole('button', { name: /^Temporal denoise options/ });
      expect(value.textContent?.trim()).toBe('75%');
      await user.click(value);
      const slider = screen.getByRole('slider', { name: 'Strength' });
      expect(slider.getAttribute('min')).toBe('5');
      expect(slider.getAttribute('max')).toBe('100');
      expect(slider.getAttribute('step')).toBe('5');
      await fireEvent.input(slider, { target: { value: '25' } });
      expect(value.textContent?.trim()).toBe('25%');
      expect(start.updateSettings).not.toHaveBeenCalled();
      await fireEvent.change(slider, { target: { value: '25' } });
      expect(start.updateSettings).toHaveBeenLastCalledWith({
        step_stages: [{ step: 'temporal_denoise', params: { strength: 25 } }],
      });
      // The preview leaves the step out, so a drag never asks it for anything.
      expect(start.previewStepParams).not.toHaveBeenCalled();
    });

    it('stays available on an SDR video while Keep HDR is the saved choice', async () => {
      // Keep HDR, picked for an HDR video, stays saved; an SDR video has no HDR to keep.
      const start = props(
        'video',
        { task: 'video', step_stages: [stored], video_hdr_mode: 'preserve' },
        [FEATURE],
      );
      render(FixList, { ...start, preservingHdr: false });
      const box = rowOf() as HTMLInputElement;
      expect(box.disabled).toBe(false);
      expect(box.checked).toBe(true);
    });

    it('is disabled and reads unticked while HDR is preserved', async () => {
      const user = userEvent.setup();
      const start = props(
        'video',
        { task: 'video', step_stages: [stored], video_hdr_mode: 'preserve' },
        [FEATURE],
      );
      render(FixList, { ...start, preservingHdr: true });
      await user.click(screen.getByRole('button', { name: /^More fixes/ }));
      const box = rowOf() as HTMLInputElement;
      expect(box.disabled).toBe(true);
      expect(box.checked).toBe(false);
      expect(box.closest('.fix-row')?.getAttribute('title')).toBe(
        'Not available while HDR is preserved.',
      );
      expect(screen.queryByRole('button', { name: /^Temporal denoise options/ })).toBeNull();
    });

    it('a stored row of an engine without the feature says to update and can be unticked', async () => {
      const user = userEvent.setup();
      const start = props('video', { task: 'video', step_stages: [stored] }, []);
      render(FixList, start);
      const box = rowOf() as HTMLInputElement;
      expect(box.closest('.fix-row')?.getAttribute('title')).toBe(
        'This engine cannot do this. Update LocalSR.',
      );
      await user.click(box);
      expect(start.updateSettings).toHaveBeenLastCalledWith({ step_stages: [] });
    });

    it('the row tip explains Temporal denoise when the feature is present', async () => {
      const user = userEvent.setup();
      const view = render(FixList, props('video', { task: 'video' }, [FEATURE]));
      await user.click(screen.getByRole('button', { name: /^More fixes/ }));
      await user.click(screen.getByRole('button', { name: 'About Temporal denoise' }));
      expect(screen.getByRole('tooltip').textContent).toContain(
        'Compares each frame with neighbouring frames to remove shifting video noise',
      );
      view.unmount();
      render(FixList, props('video', { task: 'video' }, []));
      expect(screen.queryByRole('button', { name: 'About Temporal denoise' })).toBeNull();
    });
  });

  describe('with 10-bit output', () => {
    const lock = 'Not available with 10-bit output.';

    it('De-flicker, Colour and Temporal denoise are disabled with their reason, and the others are not', async () => {
      const user = userEvent.setup();
      render(FixList, {
        ...props('video', { task: 'video' }, ['video_temporal_denoise']),
        highDepth: true,
      });
      await user.click(screen.getByRole('button', { name: /More fixes/i }));
      for (const name of ['De-flicker', 'Colour', 'Temporal denoise']) {
        const box = screen.getByRole('checkbox', { name }) as HTMLInputElement;
        expect(box.disabled, name).toBe(true);
        expect(box.closest('.fix-row')?.getAttribute('title'), name).toBe(lock);
      }
      for (const name of ['Blur', 'Noise']) {
        expect((screen.getByRole('checkbox', { name }) as HTMLInputElement).disabled, name).toBe(
          false,
        );
      }
    });

    it('a ticked one can still be unticked', async () => {
      const user = userEvent.setup();
      const start = {
        ...props('video', { task: 'video', deflicker: true }, []),
        highDepth: true,
      };
      render(FixList, start);
      const box = screen.getByRole('checkbox', { name: 'De-flicker' }) as HTMLInputElement;
      expect(box.checked).toBe(true);
      expect(box.disabled).toBe(false);
      await user.click(box);
      expect(start.updateSettings).toHaveBeenLastCalledWith({ deflicker: false });
    });

    it('is no lock without 10-bit', () => {
      render(FixList, props('video', { task: 'video' }, []));
      expect(
        (screen.getByRole('checkbox', { name: 'De-flicker' }) as HTMLInputElement).disabled,
      ).toBe(false);
    });

    it('uses the provided high-depth reason for 16-bit image sequences', () => {
      const sequenceReason = 'Not available with 16-bit image sequence.';
      render(FixList, {
        ...props('video', { task: 'video' }, []),
        highDepth: true,
        highDepthReason: sequenceReason,
      });
      for (const name of ['De-flicker', 'Colour']) {
        const box = screen.getByRole('checkbox', { name }) as HTMLInputElement;
        expect(box.disabled, name).toBe(true);
        expect(box.closest('.fix-row')?.getAttribute('title'), name).toBe(sequenceReason);
      }
    });
  });

  describe('Remove objects', () => {
    const facts = (marks: number) => ({ marks, marked: marks > 0 ? 1 : 0, photos: 1, open: true });

    it('ticking a photo without paint opens painting for objects, not for Dust & scratches', async () => {
      const user = userEvent.setup();
      const start = {
        ...props('image', {}, ['image_remove_objects', 'image_repair']),
        removeFacts: facts(0),
        mediaFacts: facts(0),
        paintRemove: vi.fn(),
        paintRepair: vi.fn(),
      };
      render(FixList, start);
      await user.click(screen.getByRole('button', { name: /^More fixes/ }));
      await user.click(screen.getByRole('checkbox', { name: 'Remove objects' }));
      expect(start.updateSettings).toHaveBeenLastCalledWith({
        step_stages: [{ step: 'remove', params: { remove_method: 'auto' } }],
      });
      expect(start.paintRemove).toHaveBeenCalledTimes(1);
      expect(start.paintRepair).not.toHaveBeenCalled();
    });

    it('a photo with areas is not opened for painting by the tick, and its value presses to paint', async () => {
      const user = userEvent.setup();
      const start = {
        ...props('image', { step_stages: [{ step: 'remove' }] }, ['image_remove_objects']),
        removeFacts: facts(2),
        paintRemove: vi.fn(),
      };
      render(FixList, start);
      const value = document.querySelector<HTMLButtonElement>('.fix-value[data-paints="remove"]')!;
      expect(value.textContent?.trim()).toBe('2 areas');
      await user.click(value);
      expect(start.paintRemove).toHaveBeenCalledTimes(1);
    });

    it('with nothing painted both Remove objects and Dust & scratches read Paint… (GUI round 2, #11)', () => {
      render(FixList, {
        ...props('image', { step_stages: [{ step: 'remove' }, { step: 'repair' }] }, [
          'image_remove_objects',
          'image_repair',
        ]),
        removeFacts: facts(0),
        mediaFacts: facts(0),
        paintRemove: vi.fn(),
        paintRepair: vi.fn(),
      });
      const value = (step: string) =>
        document.querySelector<HTMLButtonElement>(`.fix-value[data-paints="${step}"]`)!;
      expect(value('remove').textContent?.trim()).toBe('Paint…');
      expect(value('repair').textContent?.trim()).toBe('Paint…');
      expect(value('repair').title).toBe('Paint over the marks on this photo');
    });

    it('the Remove objects and Dust & scratches buttons are closed on the processed photo', () => {
      const closed = {
        ...props('image', { step_stages: [{ step: 'remove' }, { step: 'repair' }] }, [
          'image_remove_objects',
          'image_repair',
        ]),
        removeFacts: facts(2),
        mediaFacts: facts(1),
        paintRemove: vi.fn(),
        paintRepair: vi.fn(),
        paintClosed: true,
      };
      render(FixList, closed);
      for (const step of ['remove', 'repair']) {
        const value = document.querySelector<HTMLButtonElement>(
          `.fix-value[data-paints="${step}"]`,
        )!;
        expect(value.disabled).toBe(true);
        expect(value.title).toBe('This photo is being processed. Paint on it when it is done.');
      }
    });

    it('a stored row of an engine without the feature says to update', () => {
      render(FixList, props('image', { step_stages: [{ step: 'remove' }] }, []));
      expect(
        screen
          .getByRole('checkbox', { name: 'Remove objects' })
          .closest('.fix-row')
          ?.getAttribute('title'),
      ).toBe('This engine cannot remove objects. Update LocalSR.');
    });

    it('the value is disabled while a job runs, and without a photo', () => {
      const locked = props('image', { step_stages: [{ step: 'remove' }] }, [
        'image_remove_objects',
      ]);
      render(FixList, { ...locked, settingsLocked: true, removeFacts: facts(1) });
      const value = document.querySelector<HTMLButtonElement>('.fix-value[data-paints="remove"]')!;
      expect(value.disabled).toBe(true);
      expect(value.title).toBe('Available when the job finishes.');
      cleanup();
      render(FixList, {
        ...locked,
        removeFacts: { marks: 0, marked: 0, photos: 0, open: false },
      });
      const none = document.querySelector<HTMLButtonElement>('.fix-value[data-paints="remove"]')!;
      expect(none.disabled).toBe(true);
      expect(none.title).toBe('Open a photo first.');
    });
  });

  describe('the area of a step', () => {
    const noise = { fix: 'noise' as const, model_id: 'denoise_realplksr_1x' };
    const areas = (painted: Record<string, number> = {}, open = true) => ({
      offered: true,
      open,
      painted,
    });
    const noiseProps = (extra: Record<string, unknown> = {}) => ({
      ...props('image', { fix_stages: [noise], fixes: ['noise'] }, ['fix_strength']),
      areas: areas(),
      paintArea: vi.fn(),
      clearArea: vi.fn(),
      ...extra,
    });
    const open = async (user: ReturnType<typeof userEvent.setup>) =>
      user.click(screen.getByRole('button', { name: /^Noise options, RealPLKSR Denoise/ }));

    it('is absent without the host feature, for a video and for a step that takes no area', async () => {
      const user = userEvent.setup();
      render(FixList, noiseProps({ areas: { offered: false, open: true, painted: {} } }));
      await open(user);
      expect(screen.queryByText('Area')).toBeNull();
      cleanup();
      // A video stage refuses a mask.
      render(FixList, {
        ...props('video', { task: 'video', fix_stages: [noise], fixes: ['noise'] }, []),
        areas: areas(),
      });
      await user.click(screen.getByRole('button', { name: /^Noise options, RealPLKSR Denoise/ }));
      expect(screen.queryByText('Area')).toBeNull();
      cleanup();
      // Colour takes a mask in the engine but has no area in 0.7.0.
      const colour = { fix: 'colour' as const, model_id: 'ddcolor_paper_tiny' };
      render(FixList, {
        ...props('image', { fix_stages: [colour], fixes: ['colour'] }, ['fix_strength']),
        areas: areas(),
      });
      await user.click(
        document.querySelector<HTMLButtonElement>('.fix-row[data-step="colour"] .fix-value')!,
      );
      expect(screen.queryByText('Area')).toBeNull();
    });

    it('reads Whole photo with Paint… and paints with the row’s name, closing the popover', async () => {
      const user = userEvent.setup();
      const start = noiseProps();
      render(FixList, start);
      await open(user);
      expect(screen.getByText('Area')).toBeTruthy();
      expect(screen.getByText('Whole photo', { selector: '.area-value' })).toBeTruthy();
      await user.click(screen.getByRole('button', { name: 'Paint…' }));
      expect(start.paintArea).toHaveBeenCalledWith('noise', 'Noise');
      expect(screen.queryByRole('group', { name: 'Noise options' })).toBeNull();
    });

    it('reads Painted for a photo with paint, and Whole photo takes it off', async () => {
      const user = userEvent.setup();
      const start = noiseProps({ areas: areas({ noise: 2 }) });
      render(FixList, start);
      await open(user);
      expect(screen.getByText('Painted', { selector: '.area-value' })).toBeTruthy();
      await user.click(screen.getByRole('button', { name: 'Change' }));
      expect(start.paintArea).toHaveBeenCalledWith('noise', 'Noise');
      await open(user);
      await user.click(screen.getByRole('button', { name: 'Whole photo' }));
      expect(start.clearArea).toHaveBeenCalledWith('noise');
    });

    it('Paint… is disabled without an open photo', async () => {
      const user = userEvent.setup();
      render(FixList, noiseProps({ areas: areas({}, false) }));
      await open(user);
      const paint = screen.getByRole('button', { name: 'Paint…' }) as HTMLButtonElement;
      expect(paint.disabled).toBe(true);
      expect(paint.title).toBe('Open a photo first.');
    });

    it("Paint… is closed, with the composer's title, on the photo a running job is processing", async () => {
      const user = userEvent.setup();
      render(FixList, noiseProps({ paintClosed: true }));
      await open(user);
      const paint = screen.getByRole('button', { name: 'Paint…' }) as HTMLButtonElement;
      expect(paint.disabled).toBe(true);
      expect(paint.title).toBe('This photo is being processed. Paint on it when it is done.');
    });

    it('the row carries a ring and its hidden text only for a painted area', () => {
      render(FixList, noiseProps({ areas: areas({ noise: 1 }) }));
      const value = screen.getByRole('button', { name: /^Noise options, RealPLKSR Denoise/ });
      expect(value.querySelector('.area-mark')).not.toBeNull();
      expect(value.getAttribute('aria-label')).toBe(
        'Noise options, RealPLKSR Denoise, on a painted area',
      );
      cleanup();
      render(FixList, noiseProps());
      const plain = screen.getByRole('button', { name: /^Noise options, RealPLKSR Denoise/ });
      expect(plain.querySelector('.area-mark')).toBeNull();
      expect(plain.getAttribute('aria-label')).toBe('Noise options, RealPLKSR Denoise');
    });

    it('Low light has the line too, with the ring in its label', async () => {
      const user = userEvent.setup();
      const stored = {
        step: 'lowlight',
        model_id: 'cidnet_lowlight',
        params: { lowlight_strength: 0.5 },
      };
      const start = {
        ...props('image', { step_stages: [stored] }, ['image_lowlight']),
        areas: areas({ lowlight: 3 }),
        paintArea: vi.fn(),
        clearArea: vi.fn(),
      };
      render(FixList, start);
      const trigger = screen.getByRole('button', { name: /^Low light options/ });
      expect(trigger.getAttribute('aria-label')).toBe('Low light options, 50%, on a painted area');
      await user.click(trigger);
      await user.click(screen.getByRole('button', { name: 'Change' }));
      expect(start.paintArea).toHaveBeenCalledWith('lowlight', 'Low light');
    });
  });

  describe('Audio noise row', () => {
    const audioModels = demoSnapshot().catalog.audio_models ?? [];

    it('is the last row for videos, ticks video_clean_audio, and is absent for images', async () => {
      const user = userEvent.setup();
      const videoProps = props('video', { task: 'video', video_clean_audio: false }, []);
      render(FixList, { ...videoProps, showAll: true, inlineExpand: true, audioModels });
      const rows = [...document.querySelectorAll('.fix-row')];
      expect(rows.at(-1)?.getAttribute('data-step')).toBe('audio_denoise');
      const checkbox = within(rows.at(-1) as HTMLElement).getByRole('checkbox', {
        name: 'Audio noise',
      }) as HTMLInputElement;
      expect(checkbox.checked).toBe(false);
      await user.click(checkbox);
      expect(videoProps.updateSettings).toHaveBeenCalledWith({ video_clean_audio: true });

      cleanup();
      render(FixList, props('image', {}, []));
      expect(screen.queryByRole('checkbox', { name: 'Audio noise' })).toBeNull();
    });

    it('shows disabled states for no audio track and slow motion without clearing the setting', () => {
      const start = props('video', { task: 'video', video_clean_audio: true }, []);
      render(FixList, {
        ...start,
        showAll: true,
        inlineExpand: true,
        audioDisabled: true,
        audioModels,
      });
      const row = document.querySelector('[data-step="audio_denoise"]') as HTMLElement;
      const checkbox = within(row).getByRole('checkbox', {
        name: 'Audio noise',
      }) as HTMLInputElement;
      expect(checkbox.disabled).toBe(true);
      expect(checkbox.checked).toBe(false);
      expect(within(row).getByText('No audio track')).toBeTruthy();

      cleanup();
      const slowStart = props('video', { task: 'video', video_clean_audio: true }, []);
      render(FixList, {
        ...slowStart,
        showAll: true,
        inlineExpand: true,
        slowMotion: true,
        audioModels,
      });
      const slowRow = document.querySelector('[data-step="audio_denoise"]') as HTMLElement;
      const slowCheckbox = within(slowRow).getByRole('checkbox', {
        name: 'Audio noise',
      }) as HTMLInputElement;
      expect(slowCheckbox.disabled).toBe(true);
      expect(slowCheckbox.checked).toBe(false);
      expect(within(slowRow).getByText('No sound in slow motion')).toBeTruthy();
      expect(slowStart.updateSettings).not.toHaveBeenCalled();
    });

    it('replaces the ? mark with one warning mark when audioWarning is set', async () => {
      const user = userEvent.setup();
      render(FixList, {
        ...props('video', { task: 'video', video_clean_audio: false }, []),
        showAll: true,
        inlineExpand: true,
        audioModels,
        audioWarning: 'Standard audio will be kept. The extra track will be omitted.',
      });
      const row = document.querySelector('[data-step="audio_denoise"]') as HTMLElement;
      const tips = row.querySelectorAll('.help-tip');
      expect(tips).toHaveLength(1);
      expect(tips[0].classList.contains('warning')).toBe(true);
      expect(tips[0].textContent).toBe('!');
      await user.click(within(row).getByRole('button', { name: 'Warning: Audio noise' }));
      const tooltip = screen.getByRole('tooltip');
      expect(tooltip.textContent).toContain(
        'Standard audio will be kept. The extra track will be omitted.',
      );
      expect(tooltip.textContent).toContain(
        'Removes background hum, wind, and hiss from speech. Music can sound worse.',
      );

      cleanup();
      render(FixList, {
        ...props('video', { task: 'video', video_clean_audio: false }, []),
        showAll: true,
        inlineExpand: true,
        audioModels,
      });
      const plainRow = document.querySelector('[data-step="audio_denoise"]') as HTMLElement;
      const plainTips = plainRow.querySelectorAll('.help-tip');
      expect(plainTips).toHaveLength(1);
      expect(plainTips[0].classList.contains('warning')).toBe(false);
      expect(plainTips[0].textContent).toBe('?');
    });

    it('shows short name without chevron for one model, and inline radio tray for several', async () => {
      const user = userEvent.setup();
      const single = props('video', { task: 'video', video_clean_audio: true }, []);
      render(FixList, {
        ...single,
        showAll: true,
        inlineExpand: true,
        audioModels: [audioModels[0]],
        selectedAudioModel: audioModels[0],
      });
      const singleRow = document.querySelector('[data-step="audio_denoise"]') as HTMLElement;
      expect(within(singleRow).getByText('DeepFilterNet3')).toBeTruthy();
      expect(singleRow.querySelector('.pop-chevron')).toBeNull();

      cleanup();
      const multi = props('video', { task: 'video', video_clean_audio: true }, []);
      render(FixList, {
        ...multi,
        showAll: true,
        inlineExpand: true,
        audioModels,
        selectedAudioModel: audioModels[0],
      });
      const multiRow = document.querySelector('[data-step="audio_denoise"]') as HTMLElement;
      const trigger = within(multiRow).getByRole('button', { name: /^Audio noise options/ });
      expect(trigger.querySelector('.pop-chevron')).not.toBeNull();
      await user.click(trigger);
      const group = screen.getByRole('radiogroup', { name: 'Audio model' });
      const radios = within(group).getAllByRole('radio');
      expect(radios).toHaveLength(audioModels.length);
      expect(radios[0].textContent).toContain('DeepFilterNet3');
      expect(radios[0].textContent).toContain('Speech noise removal');
      await user.click(radios[1]);
      expect(multi.updateSettings).toHaveBeenCalledWith({
        video_audio_model: audioModels[1].model_id,
      });
    });
  });

  it('clips select option overflow and anchors visually-hidden badges inside inspector rows', async () => {
    const { readFileSync } = await import('node:fs');
    const css = readFileSync('src/styles.css', 'utf8');
    expect(css).toMatch(/\nselect \{[^}]*overflow:\s*hidden;/);
    expect(css).toMatch(/\.tray-select \{[^}]*padding:\s*0 24px 0 7px;/);
    expect(css).toMatch(/\.fix-value-text \{[^}]*position:\s*relative;/);
  });

  it('De-flicker gets a value only when a flicker model exists', async () => {
    const user = userEvent.setup();
    const withoutModel = props('video', { task: 'video', deflicker: true }, []);
    render(FixList, {
      ...withoutModel,
      models: withoutModel.models.filter((model) => !model.purposes.includes('flicker')),
    });
    const plainRow = screen.getByRole('checkbox', { name: 'De-flicker' }).closest('.fix-row')!;
    expect(plainRow.querySelector('.fix-value')).toBeNull();

    cleanup();

    const base = demoSnapshot().catalog.models[0];
    const flickerAvailable = {
      ...structuredClone(base),
      model_id: 'flicker_avail',
      name: 'LocalSR Flicker',
      display_name: 'LocalSR Flicker',
      purposes: ['flicker'],
      native_scale: 1,
      installed: false,
      size_bytes: 26_000_000,
      preset_eligible: false,
      availability: 'available' as const,
    };
    const flickerSoon = {
      ...structuredClone(base),
      model_id: 'flicker_soon',
      name: 'LocalSR Flicker 2',
      display_name: 'LocalSR Flicker 2',
      purposes: ['flicker'],
      native_scale: 1,
      installed: false,
      size_bytes: 0,
      preset_eligible: false,
      availability: 'coming_soon' as const,
    };
    const withModel = props('video', { task: 'video', deflicker: true }, []);
    const view = render(FixList, {
      ...withModel,
      models: [...withModel.models, flickerAvailable, flickerSoon],
    });
    const row = screen.getByRole('checkbox', { name: 'De-flicker' }).closest('.fix-row')!;
    const trigger = row.querySelector<HTMLButtonElement>('.fix-value')!;
    expect(trigger).not.toBeNull();
    expect(trigger.textContent?.trim()).toBe('Standard');

    await user.click(trigger);
    const popover = screen.getByRole('group', { name: 'De-flicker options' });
    const items = within(popover).getAllByRole('menuitemradio') as HTMLButtonElement[];
    expect(items.map((item) => item.querySelector('.picker-name')?.textContent?.trim())).toEqual([
      'Standard',
      'LocalSR Flicker · 26 MB',
      'LocalSR Flicker 2 · soon',
    ]);
    expect(items[2].disabled).toBe(true);
    await user.click(items[1]);
    expect(withModel.updateSettings).toHaveBeenLastCalledWith({
      step_stages: [{ step: 'deflicker', model_id: 'flicker_avail' }],
    });

    await view.rerender({
      settings: {
        ...withModel.settings,
        step_stages: [{ step: 'deflicker', model_id: 'flicker_avail' }],
      },
    });
    expect(trigger.textContent?.trim()).toBe('LocalSR Flicker');
  });

  it('Temporal denoise shows Method after Amount only when a video_denoise model exists and preserves model_id on drag', async () => {
    const user = userEvent.setup();
    const base = demoSnapshot().catalog.models[0];
    const vdAvail = {
      ...structuredClone(base),
      model_id: 'vd_avail',
      name: 'LocalSR Video Denoise',
      display_name: 'LocalSR Video Denoise',
      purposes: ['video_denoise'],
      native_scale: 1,
      installed: false,
      size_bytes: 26_000_000,
      preset_eligible: false,
      availability: 'available' as const,
    };
    const vdSoon = {
      ...structuredClone(base),
      model_id: 'vd_soon',
      name: 'LocalSR Video Denoise 2',
      display_name: 'LocalSR Video Denoise 2',
      purposes: ['video_denoise'],
      native_scale: 1,
      installed: false,
      size_bytes: 0,
      preset_eligible: false,
      availability: 'coming_soon' as const,
    };
    const start = props(
      'video',
      {
        task: 'video',
        step_stages: [{ step: 'temporal_denoise', params: { strength: 60 }, model_id: 'vd_avail' }],
      },
      ['video_temporal_denoise'],
    );
    render(FixList, { ...start, models: [...start.models, vdAvail, vdSoon] });
    await user.click(screen.getByRole('button', { name: /^Temporal denoise options/ }));
    const popover = screen.getByRole('group', { name: 'Temporal denoise options' });
    const menu = within(popover).getByRole('menu', { name: 'Method' });
    const items = within(menu).getAllByRole('menuitemradio') as HTMLButtonElement[];
    expect(items.map((item) => item.querySelector('.picker-name')?.textContent?.trim())).toEqual([
      'Standard',
      'LocalSR Video Denoise · 26 MB',
      'LocalSR Video Denoise 2 · soon',
    ]);
    expect(items[1].getAttribute('aria-checked')).toBe('true');
    expect(items[2].disabled).toBe(true);

    const slider = within(popover).getByRole('slider', { name: 'Strength' });
    await fireEvent.change(slider, { target: { value: '45' } });
    expect(start.updateSettings).toHaveBeenLastCalledWith({
      step_stages: [{ step: 'temporal_denoise', params: { strength: 45 }, model_id: 'vd_avail' }],
    });
  });

  it('Blur shows Amount only for a model that takes it', async () => {
    const user = userEvent.setup();
    const base = demoSnapshot().catalog.models[0];
    const astroDeconv = {
      ...structuredClone(base),
      model_id: 'localsr_astro_deconv_x1',
      name: 'AstroDeconv',
      display_name: 'AstroDeconv',
      native_scale: 1,
      purposes: ['deblur'],
      fixes: ['blur' as const],
      content: ['astro' as const],
      parameters: ['amount'],
      installed: true,
      availability: 'available' as const,
    };

    // Parameterised blur model: value button reads "{model} · 50%", popover has Amount slider (0-100).
    const withAmount = props(
      'image',
      {
        content: 'astro',
        fix_stages: [{ fix: 'blur', model_id: 'localsr_astro_deconv_x1' }],
        fixes: ['blur'],
      },
      ['fix_strength'],
    );
    render(FixList, {
      ...withAmount,
      models: [
        ...withAmount.models.filter((m) => m.model_id !== astroDeconv.model_id),
        astroDeconv,
      ],
    });
    const trigger = screen.getByRole('button', { name: /^Blur options, AstroDeconv · 50%$/ });
    expect(trigger.textContent?.trim()).toBe('AstroDeconv · 50%');
    await user.click(trigger);
    const pop = screen.getByRole('group', { name: 'Blur options' });
    const slider = within(pop).getByRole('slider', { name: 'Amount' }) as HTMLInputElement;
    expect(slider.min).toBe('0');
    expect(slider.max).toBe('100');
    expect(slider.value).toBe('50');
    await fireEvent.change(slider, { target: { value: '75' } });
    expect(withAmount.updateSettings).toHaveBeenLastCalledWith({
      fix_stages: [{ fix: 'blur', model_id: 'localsr_astro_deconv_x1', params: { amount: 0.75 } }],
    });
    cleanup();

    // Non-parameterised blur model: no Amount slider, keeps today's popover.
    const normalBlur = props(
      'image',
      {
        content: 'photo',
        fix_stages: [{ fix: 'blur', model_id: 'nafnet_gopro_deblur' }],
        fixes: ['blur'],
      },
      ['fix_strength'],
    );
    render(FixList, normalBlur);
    await user.click(screen.getByRole('button', { name: /^Blur options, NAFNet GoPro/ }));
    const normalPop = screen.getByRole('group', { name: 'Blur options' });
    expect(within(normalPop).queryByRole('slider', { name: 'Amount' })).toBeNull();
  });
});

describe('GUI campaign (lane 452)', () => {
  it('says a fix model`s download size in its options, as the list and Start do (A-07)', async () => {
    const user = userEvent.setup();
    // JPEG artifacts has one model (FBCNN Color), so its options show the model, not a list.
    const jpeg = { fix: 'jpeg' as const, model_id: 'fbcnn_color' };
    const start = props('image', { fix_stages: [jpeg], fixes: ['jpeg'] }, []);
    start.models = start.models.map((model) =>
      model.model_id === jpeg.model_id ? { ...model, installed: false } : model,
    );
    render(FixList, start);
    await user.click(screen.getByRole('button', { name: /^JPEG artifacts options, FBCNN Color/ }));
    const notes = [...document.querySelectorAll('.fix-pop-note')].map((note) => note.textContent);
    expect(notes.join(' ')).toContain('288 MB download');
  });
});
