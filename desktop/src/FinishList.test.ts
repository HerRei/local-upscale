// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import FinishList from './FinishList.svelte';
import { demoSnapshot } from './lib/demo';
import { FACE_TEST_MODEL_ID, facesModel } from './lib/faceTestModel';
import { formatBytes } from './lib/format';
import { pendingDownloads, resolvePlan } from './lib/plan';
import type { StepStageSelection, UiSettings } from './lib/types';

afterEach(() => {
  cleanup();
  localStorage.clear();
});

const FEATURES = ['image_dehalo', 'image_sharpen'];
const WITH_GRAIN = [...FEATURES, 'film_grain'];

function props(
  mediaKind: 'image' | 'video',
  stages: StepStageSelection[] = [],
  extra: Record<string, unknown> = {},
) {
  const snapshot = demoSnapshot();
  return {
    settings: {
      ...snapshot.settings,
      task: mediaKind === 'video' ? 'video' : 'upscale',
      step_stages: stages,
    } as UiSettings,
    mediaKind,
    features: FEATURES,
    settingsLocked: false,
    preservingHdr: false,
    enlarges: true,
    hdrSource: false,
    seeFixOnPhoto: vi.fn(),
    previewStepParams: vi.fn(),
    patchLink: '' as const,
    updateSettings: vi.fn(),
    radioGroupKeydown: vi.fn(),
    ...extra,
  };
}

describe('FinishList', () => {
  it('with nothing ticked the list is one row that reads More (2)', async () => {
    const user = userEvent.setup();
    render(FinishList, props('image'));
    expect(screen.getByText('Finish')).toBeTruthy();
    expect(screen.queryByRole('group', { name: 'Finish' })).toBeNull();
    const more = screen.getByRole('button', { name: 'More (2)' });
    expect(more.getAttribute('aria-expanded')).toBe('false');
    await user.click(more);
    const group = screen.getByRole('group', { name: 'Finish' });
    expect(Array.from(group.querySelectorAll('.fix-name')).map((name) => name.textContent)).toEqual(
      ['Dehalo', 'Natural sharpen'],
    );
    expect(screen.getByRole('button', { name: 'Fewer' })).toBeTruthy();
  });

  it('is absent when the engine lists none of the steps', () => {
    render(FinishList, props('image', [], { features: [] }));
    expect(screen.queryByText('Finish')).toBeNull();
  });

  it('ticking Dehalo stores strength 1 and shows Full', async () => {
    const user = userEvent.setup();
    const start = props('image');
    const view = render(FinishList, start);
    await user.click(screen.getByRole('button', { name: 'More (2)' }));
    await user.click(screen.getByRole('checkbox', { name: 'Dehalo' }));
    expect(start.updateSettings).toHaveBeenLastCalledWith({
      step_stages: [{ step: 'dehalo', params: { strength: 1 } }],
    });
    await view.rerender({
      settings: { ...start.settings, step_stages: [{ step: 'dehalo', params: { strength: 1 } }] },
    });
    expect(screen.getByRole('button', { name: /^Dehalo options/ }).textContent?.trim()).toBe(
      'Full',
    );
  });

  it('Natural sharpen starts on Medium', async () => {
    const user = userEvent.setup();
    const start = props('image');
    const view = render(FinishList, start);
    await user.click(screen.getByRole('button', { name: 'More (2)' }));
    await user.click(screen.getByRole('checkbox', { name: 'Natural sharpen' }));
    expect(start.updateSettings).toHaveBeenLastCalledWith({
      step_stages: [{ step: 'sharpen', params: { strength: 0.5 } }],
    });
    await view.rerender({
      settings: {
        ...start.settings,
        step_stages: [{ step: 'sharpen', params: { strength: 0.5 } }],
      },
    });
    const value = screen.getByRole('button', { name: /^Natural sharpen options/ });
    expect(value.textContent?.trim()).toBe('Medium');
    await user.click(value);
    const popover = screen.getByRole('group', { name: 'Natural sharpen options' });
    const medium = within(popover).getByRole('radio', { name: 'Medium' });
    expect(medium.getAttribute('aria-checked')).toBe('true');
    expect(medium.getAttribute('title')).toBe('50 % of the effect');
    await user.click(within(popover).getByRole('radio', { name: 'Full' }));
    expect(start.updateSettings).toHaveBeenLastCalledWith({
      step_stages: [{ step: 'sharpen', params: { strength: 1 } }],
    });
  });

  it('a ticked row stays when the list is closed', async () => {
    const user = userEvent.setup();
    const start = props('image', [{ step: 'sharpen', params: { strength: 0.6 } }]);
    const view = render(FinishList, start);
    // One unticked row is not hidden behind a link.
    expect(screen.queryByRole('button', { name: /More/ })).toBeNull();
    // A stored amount off the stops reads as a percentage.
    expect(
      screen.getByRole('button', { name: /^Natural sharpen options/ }).textContent?.trim(),
    ).toBe('60%');
    // With both rows ticked off the list is one line again, and ticking one keeps that row.
    await view.rerender({ settings: { ...start.settings, step_stages: [] } });
    expect(screen.getByRole('button', { name: 'More (2)' })).toBeTruthy();
    await view.rerender({
      settings: { ...start.settings, step_stages: [{ step: 'dehalo', params: { strength: 1 } }] },
    });
    const group = screen.getByRole('group', { name: 'Finish' });
    expect(Array.from(group.querySelectorAll('.fix-name')).map((n) => n.textContent)).toEqual([
      'Dehalo',
      'Natural sharpen',
    ]);
  });

  it('the rows are disabled with their reason while HDR is preserved', async () => {
    const user = userEvent.setup();
    render(
      FinishList,
      props('video', [{ step: 'dehalo', params: { strength: 1 } }], { preservingHdr: true }),
    );
    await user.click(screen.getByRole('button', { name: /More/ }));
    for (const name of ['Dehalo', 'Natural sharpen']) {
      const box = screen.getByRole('checkbox', { name }) as HTMLInputElement;
      expect(box.disabled).toBe(true);
      // The stored step reads unticked, as De-flicker does.
      expect(box.checked).toBe(false);
      expect(box.closest('.fix-row')?.getAttribute('title')).toBe(
        'Not available while HDR is preserved.',
      );
    }
  });

  it('the same stored rows stay usable on a photo with HDR preserved', () => {
    render(
      FinishList,
      props('image', [{ step: 'dehalo', params: { strength: 1 } }], { preservingHdr: true }),
    );
    const box = screen.getByRole('checkbox', { name: 'Dehalo' }) as HTMLInputElement;
    expect(box.checked).toBe(true);
    expect(box.disabled).toBe(false);
  });

  it('a stored row of an engine without the feature can still be unticked', async () => {
    const user = userEvent.setup();
    const start = props('image', [{ step: 'dehalo', params: { strength: 1 } }], { features: [] });
    render(FinishList, start);
    const box = screen.getByRole('checkbox', { name: 'Dehalo' }) as HTMLInputElement;
    expect(box.checked).toBe(true);
    expect(box.closest('.fix-row')?.getAttribute('title')).toBe(
      'This engine cannot do this. Update LocalSR.',
    );
    await user.click(box);
    expect(start.updateSettings).toHaveBeenLastCalledWith({ step_stages: [] });
  });

  it('arrow keys move between the stops', async () => {
    const user = userEvent.setup();
    const start = props('image', [{ step: 'dehalo', params: { strength: 1 } }]);
    render(FinishList, start);
    await user.click(screen.getByRole('button', { name: /^Dehalo options/ }));
    const popover = screen.getByRole('group', { name: 'Dehalo options' });
    const stops = within(popover).getByRole('radiogroup', { name: 'Strength' });
    const radios = within(stops).getAllByRole('radio');
    expect(radios.map((radio) => radio.textContent)).toEqual(['Light', 'Medium', 'Full']);
    // The group's keydown handler is the panel's shared one.
    radios[2].focus();
    await user.keyboard('{ArrowLeft}');
    expect(start.radioGroupKeydown).toHaveBeenCalled();
  });

  it('the preview link shows only where the preview is offered and asks for the step', async () => {
    const user = userEvent.setup();
    const start = props('image', [{ step: 'sharpen', params: { strength: 0.5 } }], {
      patchLink: 'photo',
    });
    render(FinishList, start);
    await user.click(screen.getByRole('button', { name: /^Natural sharpen options/ }));
    await user.click(screen.getByRole('button', { name: 'See it on this photo' }));
    expect(start.seeFixOnPhoto).toHaveBeenCalledWith('sharpen');
  });

  it('a video reads See it on this frame', async () => {
    const user = userEvent.setup();
    render(
      FinishList,
      props('video', [{ step: 'sharpen', params: { strength: 0.5 } }], { patchLink: 'photo' }),
    );
    await user.click(screen.getByRole('button', { name: /^Natural sharpen options/ }));
    expect(screen.getByRole('button', { name: 'See it on this frame' })).toBeTruthy();
  });

  describe('Film grain', () => {
    const grain = (params: Record<string, unknown> = { strength: 25, size: 1, colour: false }) =>
      [{ step: 'grain', params }] as StepStageSelection[];

    it('is the last row, and a ticked row stays when the list is closed', async () => {
      const user = userEvent.setup();
      const start = props('image', grain(), { features: WITH_GRAIN });
      const view = render(FinishList, start);
      const names = () =>
        Array.from(screen.getByRole('group', { name: 'Finish' }).querySelectorAll('.fix-name')).map(
          (name) => name.textContent,
        );
      expect(names()).toEqual(['Film grain']);
      expect(screen.getByRole('button', { name: 'More (2)' })).toBeTruthy();
      await user.click(screen.getByRole('button', { name: 'More (2)' }));
      expect(names()).toEqual(['Dehalo', 'Natural sharpen', 'Film grain']);
      await view.rerender({ settings: { ...start.settings, step_stages: [] } });
      expect(screen.getByRole('button', { name: 'Fewer' })).toBeTruthy();
    });

    it('ticking stores strength 25, size 1 and no colour', async () => {
      const user = userEvent.setup();
      const start = props('image', [], { features: ['film_grain'] });
      render(FinishList, start);
      await user.click(screen.getByRole('checkbox', { name: 'Film grain' }));
      expect(start.updateSettings).toHaveBeenLastCalledWith({
        step_stages: [{ step: 'grain', params: { strength: 25, size: 1, colour: false } }],
      });
    });

    it('the value follows the drag and is saved on release', async () => {
      const user = userEvent.setup();
      const start = props('image', grain(), { features: WITH_GRAIN });
      render(FinishList, start);
      const value = screen.getByRole('button', { name: /^Film grain options/ });
      expect(value.textContent?.trim()).toBe('25% · 1 px');
      await user.click(value);
      const slider = screen.getByRole('slider', { name: 'Amount' });
      await fireEvent.input(slider, { target: { value: '60' } });
      expect(value.textContent?.trim()).toBe('60% · 1 px');
      expect(
        within(screen.getByRole('group', { name: 'Film grain options' })).getByText('60%'),
      ).toBeTruthy();
      expect(start.updateSettings).not.toHaveBeenCalled();
      await fireEvent.change(slider, { target: { value: '60' } });
      expect(start.updateSettings).toHaveBeenLastCalledWith({
        step_stages: [{ step: 'grain', params: { strength: 60, size: 1, colour: false } }],
      });
    });

    it('Size reads 2.5 px and is saved as a number', async () => {
      const user = userEvent.setup();
      const start = props('image', grain(), { features: WITH_GRAIN });
      render(FinishList, start);
      await user.click(screen.getByRole('button', { name: /^Film grain options/ }));
      expect(screen.getByRole('slider', { name: 'Size' }).getAttribute('aria-valuetext')).toBe(
        '1 px',
      );
      const slider = screen.getByRole('slider', { name: 'Size' });
      await fireEvent.input(slider, { target: { value: '2.5' } });
      expect(screen.getByText('2.5 px')).toBeTruthy();
      await fireEvent.change(slider, { target: { value: '2.5' } });
      expect(start.updateSettings).toHaveBeenLastCalledWith({
        step_stages: [{ step: 'grain', params: { strength: 25, size: 2.5, colour: false } }],
      });
    });

    it('Colour writes colour: true', async () => {
      const user = userEvent.setup();
      const start = props('image', grain(), { features: WITH_GRAIN });
      render(FinishList, start);
      await user.click(screen.getByRole('button', { name: /^Film grain options/ }));
      const colour = screen.getByRole('checkbox', { name: 'Colour' });
      expect(colour.closest('label')?.getAttribute('title')).toBe(
        'Grain in each colour channel instead of grey grain',
      );
      await user.click(colour);
      expect(start.updateSettings).toHaveBeenLastCalledWith({
        step_stages: [{ step: 'grain', params: { strength: 25, size: 1, colour: true } }],
      });
    });

    it('a drag calls previewStepParams and its end clears it', async () => {
      const user = userEvent.setup();
      const start = props('image', grain(), { features: WITH_GRAIN });
      render(FinishList, start);
      await user.click(screen.getByRole('button', { name: /^Film grain options/ }));
      const slider = screen.getByRole('slider', { name: 'Amount' });
      await fireEvent.input(slider, { target: { value: '70' } });
      expect(start.previewStepParams).toHaveBeenLastCalledWith('grain', { strength: 70 });
      await fireEvent.change(slider, { target: { value: '70' } });
      expect(start.previewStepParams).toHaveBeenLastCalledWith('grain', null);
      const size = screen.getByRole('slider', { name: 'Size' });
      await fireEvent.input(size, { target: { value: '3' } });
      expect(start.previewStepParams).toHaveBeenLastCalledWith('grain', { size: 3 });
    });

    it('a draft that is not let go ends when the popover closes and the row shows the saved value', async () => {
      const user = userEvent.setup();
      const start = props('image', grain(), { features: WITH_GRAIN });
      render(FinishList, start);
      await user.click(screen.getByRole('button', { name: /^Film grain options/ }));
      await fireEvent.input(screen.getByRole('slider', { name: 'Amount' }), {
        target: { value: '80' },
      });
      await user.keyboard('{Escape}');
      expect(start.previewStepParams).toHaveBeenLastCalledWith('grain', null);
      expect(screen.getByRole('button', { name: /^Film grain options/ }).textContent?.trim()).toBe(
        '25% · 1 px',
      );
    });

    it('a video says See it on this frame and is blocked while HDR is preserved', async () => {
      const user = userEvent.setup();
      const start = props('video', grain(), { features: WITH_GRAIN, patchLink: 'photo' });
      const view = render(FinishList, start);
      await user.click(screen.getByRole('button', { name: /^Film grain options/ }));
      expect(screen.getByRole('button', { name: 'See it on this frame' })).toBeTruthy();
      await view.rerender({ preservingHdr: true });
      expect(screen.queryByRole('button', { name: /^Film grain options/ })).toBeNull();
    });

    it('Film grain comes back with its last amount and size', async () => {
      const user = userEvent.setup();
      const custom = { strength: 60, size: 2.5, colour: true };
      const start = props('image', grain(custom), { features: WITH_GRAIN });
      const view = render(FinishList, start);

      await user.click(screen.getByRole('checkbox', { name: 'Film grain' }));
      expect(start.updateSettings).toHaveBeenLastCalledWith({ step_stages: [] });
      expect(JSON.parse(localStorage.getItem('localsr.stepParams.v1') ?? '{}')).toMatchObject({
        grain: custom,
      });

      await view.rerender({ settings: { ...start.settings, step_stages: [] } });
      await user.click(screen.getByRole('button', { name: 'More (3)' }));
      await user.click(screen.getByRole('checkbox', { name: 'Film grain' }));
      expect(start.updateSettings).toHaveBeenLastCalledWith({
        step_stages: [{ step: 'grain', params: custom }],
      });
    });
  });

  describe('Text', () => {
    const FEATURE = ['image_text'];
    const text = (extra: Record<string, unknown> = {}) =>
      props('image', [], { features: FEATURE, ...extra });

    it('is a tick without a value and without a Labs tag', async () => {
      const user = userEvent.setup();
      const start = text();
      const view = render(FinishList, start);
      const box = screen.getByRole('checkbox', { name: 'Text' });
      expect(box.closest('.fix-row')?.querySelector('.fix-tag')).toBeNull();
      expect(box.closest('.fix-row')?.getAttribute('title')).toBe(
        'Keeps lettering readable when the photo is enlarged.',
      );
      await user.click(box);
      expect(start.updateSettings).toHaveBeenLastCalledWith({ step_stages: [{ step: 'text' }] });
      await view.rerender({ settings: { ...start.settings, step_stages: [{ step: 'text' }] } });
      const row = screen.getByRole('checkbox', { name: 'Text' }).closest('.fix-row')!;
      expect((screen.getByRole('checkbox', { name: 'Text' }) as HTMLInputElement).checked).toBe(
        true,
      );
      expect(row.querySelector('.fix-value')).toBeNull();
    });

    it('is disabled at Same size with its reason', () => {
      render(FinishList, text({ enlarges: false }));
      const box = screen.getByRole('checkbox', { name: 'Text' }) as HTMLInputElement;
      expect(box.disabled).toBe(true);
      expect(box.closest('.fix-row')?.getAttribute('title')).toBe(
        'Needs an enlargement: at Same size the text is not redrawn.',
      );
    });

    it('stays ticked when disabled and can still be unticked', async () => {
      const user = userEvent.setup();
      const start = props('image', [{ step: 'text' }], { features: FEATURE, enlarges: false });
      render(FinishList, start);
      const box = screen.getByRole('checkbox', { name: 'Text' }) as HTMLInputElement;
      expect(box.checked).toBe(true);
      expect(box.disabled).toBe(false);
      expect(box.closest('.fix-row')?.getAttribute('title')).toBe(
        'Needs an enlargement: at Same size the text is not redrawn.',
      );
      await user.click(box);
      expect(start.updateSettings).toHaveBeenLastCalledWith({ step_stages: [] });
    });

    it('is absent for a video', () => {
      render(FinishList, props('video', [], { features: [...FEATURE, 'image_dehalo'] }));
      expect(screen.queryByRole('checkbox', { name: 'Text' })).toBeNull();
    });

    it('comes first in the list, before Dehalo', async () => {
      const user = userEvent.setup();
      render(FinishList, props('image', [], { features: [...FEATURE, ...FEATURES] }));
      await user.click(screen.getByRole('button', { name: 'More (3)' }));
      const names = Array.from(
        screen.getByRole('group', { name: 'Finish' }).querySelectorAll('.fix-name'),
      ).map((name) => name.textContent);
      expect(names).toEqual(['Text', 'Dehalo', 'Natural sharpen']);
    });

    it('offers Check… / Edited only with text_mask and text_detect, disables when empty or Same size, and opens paintText', async () => {
      const user = userEvent.setup();
      const paintText = vi.fn();
      const baseStages: StepStageSelection[] = [{ step: 'text' }];
      const SECTION_TIP =
        'Last steps on the finished picture, at its final size, after fixes and enlargement. Each row has its own ?.';

      // Without text_mask or text_detect the value is absent.
      for (const features of [
        ['image_text'],
        ['image_text', 'text_mask'],
        ['image_text', 'text_detect'],
      ]) {
        render(FinishList, props('image', baseStages, { features, paintText }));
        expect(document.querySelector('[data-paints="text"]')).toBeNull();
        expect(document.getElementById('help-finish')?.textContent).toBe(SECTION_TIP);
        cleanup();
      }

      const fullFeatures = ['image_text', 'text_mask', 'text_detect'];
      const view = render(
        FinishList,
        props('image', baseStages, {
          features: fullFeatures,
          textFacts: { marks: 0, marked: 0, photos: 1, open: true },
          paintText,
        }),
      );
      // The section `?` stays one sentence: the Text row explains itself.
      expect(document.getElementById('help-finish')?.textContent).toBe(SECTION_TIP);
      const btn = document.querySelector('[data-paints="text"]') as HTMLButtonElement;
      expect(btn.textContent?.trim()).toBe('Check…');
      expect(btn.disabled).toBe(false);
      await user.click(btn);
      expect(paintText).toHaveBeenCalledTimes(1);

      // With strokes it reads Edited.
      await view.rerender({
        textFacts: { marks: 2, marked: 1, photos: 1, open: true },
      });
      expect(btn.textContent?.trim()).toBe('Edited');

      // Disabled with no photo open.
      await view.rerender({
        textFacts: { marks: 0, marked: 0, photos: 0, open: false },
      });
      expect(btn.disabled).toBe(true);
      expect(btn.title).toBe('Open a photo first.');

      // Disabled at Same size with the row's own reason.
      await view.rerender({
        enlarges: false,
        textFacts: { marks: 0, marked: 0, photos: 1, open: true },
      });
      expect(btn.disabled).toBe(true);
      expect(btn.title).toBe('Needs an enlargement: at Same size the text is not redrawn.');
    });
  });

  describe('the area of a step', () => {
    const areaProps = (
      media: 'image' | 'video',
      stages: StepStageSelection[],
      painted: Record<string, number> = {},
      extra: Record<string, unknown> = {},
    ) => ({
      ...props(media, stages, { features: WITH_GRAIN }),
      areas: { offered: true, open: true, painted },
      paintArea: vi.fn(),
      clearArea: vi.fn(),
      ...extra,
    });

    it('Dehalo, Natural sharpen and Film grain have the line, Text has none', async () => {
      const user = userEvent.setup();
      const start = areaProps('image', [
        { step: 'dehalo' },
        { step: 'sharpen' },
        { step: 'grain' },
      ]);
      render(FinishList, start);
      for (const [name, step] of [
        ['Dehalo options', 'dehalo'],
        ['Natural sharpen options', 'sharpen'],
        ['Film grain options', 'grain'],
      ] as const) {
        await user.click(screen.getByRole('button', { name: new RegExp(`^${name}`) }));
        await user.click(screen.getByRole('button', { name: 'Paint…' }));
        expect(start.paintArea).toHaveBeenLastCalledWith(step, name.replace(' options', ''));
      }
      cleanup();
      const text = areaProps('image', [{ step: 'text' }]);
      render(FinishList, { ...text, features: ['image_text'] });
      expect(screen.queryByText('Area')).toBeNull();
    });

    it('is absent without the host feature and for a video', async () => {
      const user = userEvent.setup();
      render(
        FinishList,
        areaProps(
          'image',
          [{ step: 'dehalo' }],
          {},
          { areas: { offered: false, open: true, painted: {} } },
        ),
      );
      await user.click(screen.getByRole('button', { name: /^Dehalo options/ }));
      expect(screen.queryByText('Area')).toBeNull();
      cleanup();
      render(FinishList, areaProps('video', [{ step: 'dehalo' }]));
      await user.click(screen.getByRole('button', { name: /^Dehalo options/ }));
      expect(screen.queryByText('Area')).toBeNull();
    });

    it('a painted area shows its ring in the row and Whole photo takes it off', async () => {
      const user = userEvent.setup();
      const start = areaProps('image', [{ step: 'sharpen' }], { sharpen: 2 });
      render(FinishList, start);
      const trigger = screen.getByRole('button', { name: /^Natural sharpen options/ });
      expect(trigger.getAttribute('aria-label')).toBe(
        'Natural sharpen options, Medium, on a painted area',
      );
      expect(trigger.querySelector('.area-mark')).not.toBeNull();
      await user.click(trigger);
      await user.click(screen.getByRole('button', { name: 'Whole photo' }));
      expect(start.clearArea).toHaveBeenCalledWith('sharpen');
    });

    it('an inverted area reads Everything but the paint', async () => {
      const user = userEvent.setup();
      const start = areaProps(
        'image',
        [{ step: 'sharpen' }],
        { sharpen: 2 },
        {
          areas: {
            offered: true,
            open: true,
            painted: { sharpen: 2 },
            inverted: { sharpen: true },
          },
        },
      );
      render(FinishList, start);
      const trigger = screen.getByRole('button', { name: /^Natural sharpen options/ });
      await user.click(trigger);
      expect(
        screen.getByText('Everything but the paint', { selector: '.area-value' }),
      ).toBeTruthy();
    });
  });

  describe('Faces', () => {
    const FACES_FEATURES = [...FEATURES, 'image_faces'];

    /** The demo catalog with its face model missing, installed or too heavy for the device. */
    function faceProps(
      mediaKind: 'image' | 'video',
      stages: StepStageSelection[] = [],
      model: Partial<import('./lib/types').CatalogModel> = {},
      extra: Record<string, unknown> = {},
    ) {
      const snapshot = demoSnapshot();
      facesModel(snapshot.catalog, { installed: false, ...model });
      return {
        ...props(mediaKind, stages, { features: FACES_FEATURES, moreOpen: true, ...extra }),
        models: snapshot.catalog.models,
        downloadMap: new Map(),
      };
    }

    it('the row needs the feature and a face_recovery model', () => {
      // Neither: no row.
      render(FinishList, props('image', [], { moreOpen: true }));
      expect(screen.queryByRole('checkbox', { name: 'Faces' })).toBeNull();
      cleanup();
      // The feature without a model in the catalog.
      const noModel = faceProps('image');
      noModel.models = noModel.models.filter((model) => model.model_id !== FACE_TEST_MODEL_ID);
      render(FinishList, noModel);
      expect(screen.queryByRole('checkbox', { name: 'Faces' })).toBeNull();
      cleanup();
      // A model without the feature.
      render(FinishList, { ...faceProps('image'), features: FEATURES });
      expect(screen.queryByRole('checkbox', { name: 'Faces' })).toBeNull();
      cleanup();
      // Both: the row, first of the three, tagged Labs.
      render(FinishList, faceProps('image'));
      const group = screen.getByRole('group', { name: 'Finish' });
      expect(Array.from(group.querySelectorAll('.fix-name')).map((n) => n.textContent)).toEqual([
        'Faces',
        'Dehalo',
        'Natural sharpen',
      ]);
      expect(group.querySelector('[data-step="faces"] .fix-tag')?.textContent).toBe('Labs');
    });

    it('ticking stores strength 0.7 and the model', async () => {
      const user = userEvent.setup();
      const start = faceProps('image');
      render(FinishList, start);
      await user.click(screen.getByRole('checkbox', { name: 'Faces' }));
      expect(start.updateSettings).toHaveBeenLastCalledWith({
        step_stages: [{ step: 'faces', model_id: FACE_TEST_MODEL_ID, params: { strength: 0.7 } }],
      });
    });

    it('the value adds the download while the model is missing', async () => {
      const stored: StepStageSelection[] = [
        { step: 'faces', model_id: FACE_TEST_MODEL_ID, params: { strength: 0.7 } },
      ];
      const view = render(FinishList, faceProps('image', stored));
      const value = () =>
        screen.getByRole('button', { name: /^Faces options/ }).textContent?.trim();
      // The model and its detector together match Start's download total (72 MB).
      expect(value()).toBe('70% · 72 MB');
      expect(
        screen
          .getByRole('group', { name: 'Finish' })
          .querySelector('[data-step="faces"]')
          ?.getAttribute('title'),
      ).toBe('Restores small or soft faces · 72 MB download');
      cleanup();
      // Installed: the amount alone.
      view.unmount();
      render(FinishList, faceProps('image', stored, { installed: true }));
      expect(value()).toBe('70%');
    });

    it('it is disabled for an HDR video with Not for HDR video.', async () => {
      const user = userEvent.setup();
      render(FinishList, faceProps('video', [], {}, { hdrSource: true }));
      const box = screen.getByRole('checkbox', { name: 'Faces' }) as HTMLInputElement;
      expect(box.disabled).toBe(true);
      expect(box.closest('.fix-row')?.getAttribute('title')).toBe('Not for HDR video.');
      cleanup();
      // An SDR video, or a photo, can tick it.
      render(FinishList, faceProps('video'));
      expect((screen.getByRole('checkbox', { name: 'Faces' }) as HTMLInputElement).disabled).toBe(
        false,
      );
      expect(user).toBeTruthy();
    });

    it('it is disabled where the model is too heavy, with what it needs', () => {
      const small = {
        id: 'mps',
        type: 'mps',
        name: 'Apple GPU',
        total_memory: 2 * 1024 ** 3,
        free_memory: 1 * 1024 ** 3,
      } as import('./lib/types').DeviceInfo;
      render(FinishList, faceProps('image', [], {}, { activeDevice: small }));
      const box = screen.getByRole('checkbox', { name: 'Faces' }) as HTMLInputElement;
      expect(box.disabled).toBe(true);
      expect(box.closest('.fix-row')?.getAttribute('title')).toBe(
        'Not available on this Mac: Faces needs about 1.6 GB of memory.',
      );
    });

    it('the popover names the model and a slider changes the strength', async () => {
      const user = userEvent.setup();
      const stored: StepStageSelection[] = [
        { step: 'faces', model_id: FACE_TEST_MODEL_ID, params: { strength: 0.7 } },
      ];
      const start = faceProps('image', stored, { installed: true });
      render(FinishList, start);
      await user.click(screen.getByRole('button', { name: /^Faces options/ }));
      const popover = screen.getByRole('group', { name: 'Faces options' });
      expect(within(popover).getByText('Model').nextElementSibling?.textContent).toBe(
        'LocalSR Faces',
      );
      const slider = within(popover).getByRole('slider', { name: 'Strength' });
      expect((slider as HTMLInputElement).min).toBe('10');
      expect((slider as HTMLInputElement).max).toBe('100');
      expect((slider as HTMLInputElement).step).toBe('5');
      await fireEvent.input(slider, { target: { value: '85' } });
      expect(start.previewStepParams).toHaveBeenLastCalledWith('faces', { strength: 0.85 });
      expect(start.updateSettings).not.toHaveBeenCalled();
      await fireEvent.change(slider, { target: { value: '85' } });
      expect(start.updateSettings).toHaveBeenLastCalledWith({
        step_stages: [{ step: 'faces', model_id: FACE_TEST_MODEL_ID, params: { strength: 0.85 } }],
      });
    });

    it('the Faces size and the Start button add up', () => {
      const snapshot = demoSnapshot();
      snapshot.catalog = structuredClone(snapshot.catalog);
      for (const model of snapshot.catalog.models) {
        model.installed = model.model_id !== FACE_TEST_MODEL_ID;
      }
      for (const dl of snapshot.catalog.step_downloads ?? []) {
        dl.installed = false;
      }
      const stages: StepStageSelection[] = [
        { step: 'faces', model_id: FACE_TEST_MODEL_ID, params: { strength: 0.7 } },
      ];
      const plan = resolvePlan(
        snapshot,
        { ...snapshot.settings, task: 'upscale', step_stages: stages },
        { usingTemporalVideo: false, features: ['image_faces'] },
      );
      const startTotal = formatBytes(pendingDownloads(plan).bytes);
      expect(startTotal).toBe('72 MB');

      render(FinishList, {
        ...faceProps('image', stages),
        stepDownloads: snapshot.catalog.step_downloads,
      });
      const value = screen.getByRole('button', { name: /^Faces options/ }).textContent?.trim();
      expect(value).toBe(`70% · ${startTotal}`);
      expect(
        screen
          .getByRole('group', { name: 'Finish' })
          .querySelector('[data-step="faces"]')
          ?.getAttribute('title'),
      ).toBe(`Restores small or soft faces · ${startTotal} download`);
    });
  });

  it('opening a popover scrolls it clear of the panel foot', async () => {
    // Film grain and Faces popovers must scroll clear of the sticky foot (VB, 12-12, U28).
    const user = userEvent.setup();
    const scroller = document.createElement('div');
    scroller.style.overflowY = 'auto';
    document.body.appendChild(scroller);
    render(FinishList, {
      target: scroller,
      props: props('image', [{ step: 'grain', params: { strength: 25, size: 1, colour: false } }], {
        features: WITH_GRAIN,
      }),
    });
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (
      this: HTMLElement,
    ) {
      if (this === scroller) return new DOMRect(0, 0, 300, 400);
      if (this.classList.contains('fix-value')) return new DOMRect(0, 340, 120, 24);
      if (this.classList.contains('pop')) return new DOMRect(0, 370, 230, 120);
      return new DOMRect(0, 0, 0, 0);
    });
    await user.click(screen.getByRole('button', { name: /^Film grain options/ }));
    expect(screen.getByRole('group', { name: 'Film grain options' })).toBeTruthy();
    expect(scroller.scrollTop).toBeGreaterThan(0);
    vi.restoreAllMocks();
    scroller.remove();
  });

  it('expanding More scrolls its scrollable parent to show all rows', async () => {
    const user = userEvent.setup();
    const scroller = document.createElement('div');
    scroller.style.overflowY = 'auto';
    document.body.appendChild(scroller);
    scroller.getBoundingClientRect = () => new DOMRect(0, 0, 300, 400);
    render(FinishList, { target: scroller, props: props('image') });
    const head = scroller.querySelector('.finish-head') as HTMLElement;
    head.getBoundingClientRect = () => new DOMRect(0, 380, 300, 20);
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (
      this: HTMLElement,
    ) {
      if (this === scroller) return new DOMRect(0, 0, 300, 400);
      if (this === head) return new DOMRect(0, 380, 300, 20);
      if (this.classList.contains('fix-list')) return new DOMRect(0, 400, 300, 70);
      return new DOMRect(0, 0, 0, 0);
    });
    await user.click(screen.getByRole('button', { name: 'More (2)' }));
    expect(scroller.scrollTop).toBe(78);
    vi.restoreAllMocks();
    scroller.remove();
  });
});
