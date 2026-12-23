// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';

import AdvancedSettings from './AdvancedSettings.svelte';
import { demoSnapshot } from './lib/demo';
import type { CapabilityInfo, EditModel, EditSpeed, UiSettings } from './lib/types';

vi.mock('./lib/api', () => ({}));

afterEach(cleanup);

const GIB = 1024 ** 3;
const base = demoSnapshot().capabilities;
const models = demoSnapshot().edit.models;
const editModel: EditModel = models[0];
const qwenQ3: EditModel = models.find((model) => model.model_id === 'qwen_edit_2511_q3_k_s')!;
const mageFlow: EditModel = models.find((model) => model.model_id === 'mage_flow_edit_turbo_q6_k')!;
const EXPERT_FEATURES = ['image_edit', 'edit_placement', 'edit_expert'];

const cudaCaps: CapabilityInfo = {
  ...base,
  system_ram_total: 32 * GIB,
  devices: [
    base.devices[0],
    {
      ...base.devices[0],
      id: 'cuda:0',
      type: 'cuda',
      name: 'NVIDIA GeForce RTX 3060 (CUDA)',
      is_integrated: false,
      total_memory: 12 * GIB,
      free_memory: Math.round(10.66 * GIB),
      supports_fp16: true,
    },
  ],
};

const macCaps: CapabilityInfo = {
  ...base,
  system_ram_total: 16 * GIB,
  devices: [
    {
      ...base.devices[0],
      id: 'mps',
      type: 'mps',
      name: 'Apple GPU',
      is_integrated: true,
      total_memory: 16 * GIB,
      free_memory: 12 * GIB,
      supports_fp16: true,
    },
    base.devices[0],
  ],
};

async function open(
  settings: Partial<UiSettings> = {},
  capabilities: CapabilityInfo = base,
  updateSettings = vi.fn(),
  chooseOutput = vi.fn(async () => undefined),
  options: {
    model?: EditModel;
    features?: string[];
    speed?: EditSpeed | null;
    addon?: EditModel;
  } = {},
) {
  render(AdvancedSettings, {
    settings: { ...demoSnapshot().settings, task: 'edit', ...settings },
    editModel: options.model ?? editModel,
    capabilities,
    features: options.features ?? [],
    speed: options.speed ?? null,
    addon: options.addon,
    updateSettings,
    chooseOutput,
    refreshCapabilities: async () => true,
  });
  await fireEvent.click(screen.getByRole('button', { name: /Advanced/ }));
  return { updateSettings, chooseOutput };
}

const lightning: EditModel = demoSnapshot().edit.addons![0];

describe('AdvancedSettings Steps with Lightning', () => {
  const withRow = (speed: EditSpeed) => ({ model: qwenQ3, addon: lightning, speed });

  it('shows 4, disabled, with its reason, when Lightning is on and writes nothing', async () => {
    const { updateSettings } = await open(
      { edit_steps: 30 },
      base,
      vi.fn(),
      vi.fn(),
      withRow('lightning'),
    );
    const steps = screen.getByLabelText('Steps') as HTMLInputElement;
    expect(steps.disabled).toBe(true);
    expect(steps.value).toBe('4');
    expect(steps.title).toBe('Lightning always runs 4 steps.');
    expect(screen.getByText(/^Lightning runs 4 steps\./).textContent?.replace(/\s+/g, ' ')).toBe(
      'Lightning runs 4 steps. The same seed with the same prompt and image repeats a result.',
    );
    await userEvent.setup().type(steps, '12');
    expect(steps.value).toBe('4');
    expect(updateSettings).not.toHaveBeenCalled();
  });

  it('keeps the saved number when Lightning is off, enabled', async () => {
    await open({ edit_steps: 30 }, base, vi.fn(), vi.fn(), withRow('full'));
    const steps = screen.getByLabelText('Steps') as HTMLInputElement;
    expect(steps.disabled).toBe(false);
    expect(steps.value).toBe('30');
    expect(steps.title).toBe('');
    expect(screen.getByText(/is tuned for 40 steps\./).textContent?.replace(/\s+/g, ' ')).toContain(
      'is tuned for 40 steps. The same seed',
    );
  });

  it('does not move Edit size when Lightning is on on a Mac', async () => {
    await open({}, macCaps, vi.fn(), vi.fn(), withRow('lightning'));
    const quick = (screen.getByLabelText('Edit size') as HTMLSelectElement).value;
    cleanup();
    await open({}, macCaps, vi.fn(), vi.fn(), withRow('full'));
    expect((screen.getByLabelText('Edit size') as HTMLSelectElement).value).toBe(quick);
  });
});

describe('AdvancedSettings for Edit', () => {
  it('shows the Size, steps, seed summary and omits photo/video output controls', async () => {
    await open();
    expect(screen.getByText('Size, steps, seed')).toBeTruthy();
    expect(screen.queryByText('Format, tiles')).toBeNull();
    expect(screen.queryByLabelText('Format')).toBeNull();
    expect(screen.queryByLabelText('Container')).toBeNull();
    expect(screen.queryByLabelText('Frame rate')).toBeNull();
    expect(screen.queryByLabelText('Tile')).toBeNull();
  });

  it('clamps Edit size to the device memory limit and updates edit_max_dimension', async () => {
    const { updateSettings } = await open({ edit_max_dimension: 1024 });
    const size = screen.getByLabelText('Edit size') as HTMLSelectElement;
    expect(size.value).toBe('512');
    expect(size.querySelector<HTMLOptionElement>('option[value="1024"]')?.disabled).toBe(true);
    await fireEvent.change(size, { target: { value: '512' } });
    expect(updateSettings).toHaveBeenCalledWith({ edit_max_dimension: 512 });
  });

  it('clamps Steps and Seed inputs and saves updates', async () => {
    const { updateSettings } = await open({ edit_steps: 40, edit_seed: 42 });
    const steps = screen.getByLabelText('Steps') as HTMLInputElement;
    const seed = screen.getByLabelText('Seed') as HTMLInputElement;
    await fireEvent.change(steps, { target: { value: '80' } });
    expect(updateSettings).toHaveBeenLastCalledWith({ edit_steps: 60 });
    await fireEvent.change(seed, { target: { value: '-5' } });
    expect(updateSettings).toHaveBeenLastCalledWith({ edit_seed: 0 });
  });

  it('renders Save to and Name inside the destination card and places Expert before the memory line', async () => {
    const { chooseOutput } = await open(
      { output_directory: '/Users/demo/Desktop', device_id: 'cuda:0' },
      cudaCaps,
      vi.fn(),
      vi.fn(),
      {
        features: EXPERT_FEATURES,
      },
    );
    const saveTo = screen.getByRole('button', { name: 'Save to /Users/demo/Desktop' });
    const card = saveTo.closest('.destination');
    expect(card).toBeTruthy();
    expect(card?.contains(screen.getByRole('button', { name: /Name: .*Change/ }))).toBe(true);
    await fireEvent.click(saveTo);
    expect(chooseOutput).toHaveBeenCalledTimes(1);
    expect(screen.getByLabelText('Hardware')).toBeTruthy();
    expect(screen.getByRole('checkbox', { name: 'Run at low priority' })).toBeTruthy();
    const expertCard = document.querySelector('.run-settings .expert-card');
    const memoryCard = document.querySelector('.run-settings .hardware-card');
    expect(expertCard).toBeTruthy();
    expect(expertCard?.nextElementSibling).toBe(memoryCard);
  });

  it('keeps Expert closed by default and updates its summary when a setting is saved', async () => {
    await open({ device_id: 'cuda:0' }, cudaCaps, vi.fn(), vi.fn(), {
      features: EXPERT_FEATURES,
    });
    const expert = screen.getByRole('button', { name: /^Expert/ });
    expect(expert.getAttribute('aria-expanded')).toBe('false');
    expect(expert.getAttribute('aria-label')).toBe('Expert: Automatic. Change');
    expect(document.querySelector('.expert-summary')?.textContent).toBe('Automatic');
    expect(document.querySelector('.expert-summary')?.classList.contains('changed')).toBe(false);
    expect(screen.queryByRole('radiogroup', { name: 'Text encoder' })).toBeNull();

    cleanup();
    await open({ device_id: 'cuda:0', edit_vae: 'cpu' }, cudaCaps, vi.fn(), vi.fn(), {
      features: EXPERT_FEATURES,
    });
    const changed = screen.getByRole('button', { name: /^Expert/ });
    expect(changed.getAttribute('aria-label')).toBe('Expert: VAE on the CPU. Change');
    expect(document.querySelector('.expert-summary')?.textContent).toBe('VAE on the CPU');
    expect(document.querySelector('.expert-summary')?.classList.contains('changed')).toBe(true);

    cleanup();
    await open(
      {
        device_id: 'cuda:0',
        edit_text_encoder: 'cpu',
        edit_vae: 'gpu',
        edit_vram_limit_mb: 11264,
        edit_allow_any_size: true,
        edit_allow_over_minimum: true,
      },
      cudaCaps,
      vi.fn(),
      vi.fn(),
      { features: EXPERT_FEATURES },
    );
    expect(document.querySelector('.expert-summary')?.textContent).toBe(
      'Text encoder on the CPU · VAE on the GPU · GPU memory up to 11 GB · Any edit size · Models larger than the GPU',
    );
  });

  it('tells a Mac which parts Automatic puts on the GPU, by model family, and offers no size unlock there', async () => {
    const klein = models.find((model) => model.family === 'flux2-klein-4b')!;
    await open({ device_id: 'mps' }, macCaps, vi.fn(), vi.fn(), {
      features: EXPERT_FEATURES,
      model: klein,
    });
    await fireEvent.click(screen.getByRole('button', { name: /^Expert/ }));
    const text = document.body.textContent ?? '';
    expect(text).toContain('Reads your prompt. Automatic uses the GPU when it fits in free memory');
    expect(text).toContain('Encodes the photo and decodes the result. Automatic uses the GPU');
    expect(text).not.toContain('Automatic keeps it on the CPU');
    expect(text).not.toContain('Expert unlocks larger sizes');

    cleanup();
    await open({ device_id: 'mps' }, macCaps, vi.fn(), vi.fn(), {
      features: EXPERT_FEATURES,
      model: qwenQ3,
    });
    await fireEvent.click(screen.getByRole('button', { name: /^Expert/ }));
    expect(document.body.textContent).toContain('Automatic keeps it on the CPU to save memory');

    cleanup();
    await open({ device_id: 'cuda:0' }, cudaCaps, vi.fn(), vi.fn(), { features: EXPERT_FEATURES });
    expect(document.body.textContent).toContain('Expert unlocks larger sizes');
  });

  it('shows all five Expert controls on CUDA and omits GPU memory and ticks on a Mac', async () => {
    await open({ device_id: 'cuda:0' }, cudaCaps, vi.fn(), vi.fn(), {
      features: EXPERT_FEATURES,
    });
    await fireEvent.click(screen.getByRole('button', { name: /^Expert/ }));
    const teGroup = screen.getByRole('radiogroup', { name: 'Text encoder' });
    const vaeGroup = screen.getByRole('radiogroup', { name: 'VAE' });
    expect(
      within(teGroup)
        .getAllByRole('radio')
        .map((node) => [
          node.textContent,
          node.getAttribute('aria-checked'),
          node.getAttribute('tabindex'),
        ]),
    ).toEqual([
      ['Automatic', 'true', '0'],
      ['GPU', 'false', '-1'],
      ['CPU', 'false', '-1'],
    ]);
    expect(
      within(vaeGroup)
        .getAllByRole('radio')
        .map((node) => [
          node.textContent,
          node.getAttribute('aria-checked'),
          node.getAttribute('tabindex'),
        ]),
    ).toEqual([
      ['Automatic', 'true', '0'],
      ['GPU', 'false', '-1'],
      ['CPU', 'false', '-1'],
    ]);
    expect(screen.getByLabelText('GPU memory')).toBeTruthy();
    expect(screen.getByRole('checkbox', { name: 'Allow any edit size' })).toBeTruthy();
    expect(screen.getByRole('checkbox', { name: 'Allow models larger than the GPU' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Done' })).toBeTruthy();
    expect(
      (screen.getByRole('button', { name: 'Reset to automatic' }) as HTMLButtonElement).disabled,
    ).toBe(true);

    cleanup();
    await open({ device_id: 'mps' }, macCaps, vi.fn(), vi.fn(), {
      features: EXPERT_FEATURES,
    });
    await fireEvent.click(screen.getByRole('button', { name: /^Expert/ }));
    expect(screen.getByRole('radiogroup', { name: 'Text encoder' })).toBeTruthy();
    expect(screen.getByRole('radiogroup', { name: 'VAE' })).toBeTruthy();
    expect(screen.queryByLabelText('GPU memory')).toBeNull();
    expect(screen.queryByRole('checkbox', { name: 'Allow any edit size' })).toBeNull();
    expect(screen.queryByRole('checkbox', { name: 'Allow models larger than the GPU' })).toBeNull();
    expect(
      (screen.getByRole('button', { name: 'Reset to automatic' }) as HTMLButtonElement).disabled,
    ).toBe(true);
  });

  it('saves placement by clicking or arrow keys, GPU memory limit, ticks, and reset updates', async () => {
    const { updateSettings } = await open({ device_id: 'cuda:0' }, cudaCaps, vi.fn(), vi.fn(), {
      features: EXPERT_FEATURES,
    });
    await fireEvent.click(screen.getByRole('button', { name: /^Expert/ }));
    const teGroup = screen.getByRole('radiogroup', { name: 'Text encoder' });
    await fireEvent.click(within(teGroup).getByRole('radio', { name: 'CPU' }));
    expect(updateSettings).toHaveBeenLastCalledWith({ edit_text_encoder: 'cpu' });
    await fireEvent.click(
      within(screen.getByRole('radiogroup', { name: 'VAE' })).getByRole('radio', { name: 'GPU' }),
    );
    expect(updateSettings).toHaveBeenLastCalledWith({ edit_vae: 'gpu' });

    const autoTe = within(teGroup).getByRole('radio', { name: 'Automatic' });
    autoTe.focus();
    await fireEvent.keyDown(autoTe, { key: 'ArrowRight' });
    expect(updateSettings).toHaveBeenLastCalledWith({ edit_text_encoder: 'gpu' });
    expect(document.activeElement).toBe(within(teGroup).getByRole('radio', { name: 'GPU' }));
    await fireEvent.keyDown(document.activeElement!, { key: 'ArrowLeft' });
    expect(updateSettings).toHaveBeenLastCalledWith({ edit_text_encoder: 'auto' });
    expect(document.activeElement).toBe(autoTe);

    await fireEvent.change(screen.getByLabelText('GPU memory'), { target: { value: '8192' } });
    expect(updateSettings).toHaveBeenLastCalledWith({ edit_vram_limit_mb: 8192 });

    cleanup();
    const { updateSettings: tickUpdate } = await open(
      { device_id: 'cuda:0', edit_max_dimension: 1024 },
      cudaCaps,
      vi.fn(),
      vi.fn(),
      { model: qwenQ3, features: EXPERT_FEATURES },
    );
    await fireEvent.click(screen.getByRole('button', { name: /^Expert/ }));
    await fireEvent.click(screen.getByRole('checkbox', { name: 'Allow any edit size' }));
    expect(tickUpdate).toHaveBeenCalledTimes(1);
    expect(tickUpdate).toHaveBeenCalledWith({
      edit_allow_any_size: true,
      edit_max_dimension: 512,
    });

    cleanup();
    await open(
      { device_id: 'cuda:0', edit_max_dimension: 1024, edit_allow_any_size: true },
      cudaCaps,
      vi.fn(),
      vi.fn(),
      { model: qwenQ3, features: EXPERT_FEATURES },
    );
    const size = screen.getByLabelText('Edit size') as HTMLSelectElement;
    expect(size.value).toBe('1024');
    expect([...size.options].some((option) => option.disabled)).toBe(false);
    expect(size.querySelector('option[value="1024"]')?.textContent).toBe('1024 px · may not fit');

    cleanup();
    const { updateSettings: resetUpdate } = await open(
      { device_id: 'cuda:0', edit_text_encoder: 'cpu', edit_vram_limit_mb: 8192 },
      cudaCaps,
      vi.fn(),
      vi.fn(),
      { features: EXPERT_FEATURES },
    );
    await fireEvent.click(screen.getByRole('button', { name: /^Expert/ }));
    const reset = screen.getByRole('button', { name: 'Reset to automatic' }) as HTMLButtonElement;
    expect(reset.disabled).toBe(false);
    await fireEvent.click(reset);
    expect(resetUpdate).toHaveBeenCalledTimes(1);
    expect(resetUpdate).toHaveBeenCalledWith({
      edit_text_encoder: 'auto',
      edit_vae: 'auto',
      edit_vram_limit_mb: 0,
      edit_allow_any_size: false,
      edit_allow_over_minimum: false,
    });
    expect(screen.getByRole('button', { name: 'Done' })).toBeTruthy();

    cleanup();
    const { updateSettings: overMinUpdate } = await open(
      { device_id: 'cuda:0' },
      cudaCaps,
      vi.fn(),
      vi.fn(),
      { features: EXPERT_FEATURES },
    );
    await fireEvent.click(screen.getByRole('button', { name: /^Expert/ }));
    await fireEvent.click(
      screen.getByRole('checkbox', { name: 'Allow models larger than the GPU' }),
    );
    expect(overMinUpdate).toHaveBeenCalledWith({ edit_allow_over_minimum: true });
  });

  it('moves focus to the chosen Text encoder cell or Done, and Done or Escape returns focus to the card', async () => {
    await open({ device_id: 'cuda:0', edit_text_encoder: 'cpu' }, cudaCaps, vi.fn(), vi.fn(), {
      features: EXPERT_FEATURES,
    });
    await fireEvent.click(screen.getByRole('button', { name: /^Expert/ }));
    expect(document.activeElement).toBe(
      within(screen.getByRole('radiogroup', { name: 'Text encoder' })).getByRole('radio', {
        name: 'CPU',
      }),
    );

    await fireEvent.click(screen.getByRole('button', { name: 'Done' }));
    expect(screen.queryByRole('button', { name: 'Done' })).toBeNull();
    expect(document.activeElement).toBe(screen.getByRole('button', { name: /^Expert/ }));

    await fireEvent.click(screen.getByRole('button', { name: /^Expert/ }));
    const teTip = screen.getByRole('button', { name: 'About Text encoder' });
    await fireEvent.click(teTip);
    expect(screen.getByRole('tooltip')).toBeTruthy();
    await fireEvent.keyDown(teTip, { key: 'Escape' });
    expect(screen.queryByRole('tooltip')).toBeNull();
    expect(screen.getByRole('button', { name: 'Done' })).toBeTruthy();

    await fireEvent.keyDown(screen.getByRole('button', { name: 'Done' }), { key: 'Escape' });
    expect(screen.queryByRole('button', { name: 'Done' })).toBeNull();
    expect(document.activeElement).toBe(screen.getByRole('button', { name: /^Expert/ }));
  });

  it('hides Expert without edit_placement and disables Mac Mage-Flow placements with CPU chosen', async () => {
    await open({ device_id: 'cuda:0' }, cudaCaps, vi.fn(), vi.fn(), {
      features: ['image_edit'],
    });
    expect(screen.queryByRole('button', { name: /^Expert/ })).toBeNull();

    cleanup();
    await open({ device_id: 'mps', edit_vae: 'gpu' }, macCaps, vi.fn(), vi.fn(), {
      model: mageFlow,
      features: EXPERT_FEATURES,
    });
    const closed = screen.getByRole('button', { name: /^Expert/ });
    expect(closed.getAttribute('aria-label')).toBe('Expert: Runs on the CPU. Change');
    expect(document.querySelector('.expert-summary')?.textContent).toBe('Runs on the CPU');
    await fireEvent.click(closed);
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Done' }));

    for (const label of ['Text encoder', 'VAE']) {
      const group = screen.getByRole('radiogroup', { name: label });
      expect(group.getAttribute('title')).toBe('Mage-Flow runs on the CPU on every computer.');
      const buttons = within(group).getAllByRole('radio') as HTMLButtonElement[];
      expect(buttons.every((button) => button.disabled)).toBe(true);
      expect(
        buttons.map((button) => [button.textContent, button.getAttribute('aria-checked')]),
      ).toEqual([
        ['Automatic', 'false'],
        ['GPU', 'false'],
        ['CPU', 'true'],
      ]);
      expect(buttons[2].classList.contains('active')).toBe(true);
    }
    expect(
      (screen.getByRole('button', { name: 'Reset to automatic' }) as HTMLButtonElement).disabled,
    ).toBe(true);
  });

  it('disables Mage-Flow placements on a PC with a card too, shows Runs on the CPU, and hides GPU memory', async () => {
    const updateSettings = vi.fn();
    await open(
      {
        device_id: 'cuda:0',
        edit_vae: 'gpu',
        edit_text_encoder: 'gpu',
        edit_vram_limit_mb: 8192,
        edit_allow_any_size: true,
      },
      cudaCaps,
      updateSettings,
      vi.fn(),
      { model: mageFlow, features: EXPERT_FEATURES },
    );
    expect(document.querySelector('.expert-summary')?.textContent).toBe(
      'Runs on the CPU · Any edit size',
    );
    await fireEvent.click(screen.getByRole('button', { name: /^Expert/ }));
    for (const label of ['Text encoder', 'VAE']) {
      const group = screen.getByRole('radiogroup', { name: label });
      expect(group.getAttribute('title')).toBe('Mage-Flow runs on the CPU on every computer.');
      const buttons = within(group).getAllByRole('radio') as HTMLButtonElement[];
      expect(buttons.every((button) => button.disabled)).toBe(true);
      expect(within(group).getByRole('radio', { name: 'CPU' }).getAttribute('aria-checked')).toBe(
        'true',
      );
    }
    // The card's memory plays no part; Any size still does.
    expect(screen.queryByLabelText('GPU memory')).toBeNull();
    expect(screen.getByLabelText('Allow any edit size')).toBeTruthy();
  });

  it('leaves the placements and the GPU memory limit to a model that uses the card', async () => {
    await open({ device_id: 'cuda:0' }, cudaCaps, vi.fn(), vi.fn(), {
      model: qwenQ3,
      features: EXPERT_FEATURES,
    });
    await fireEvent.click(screen.getByRole('button', { name: /^Expert/ }));
    for (const label of ['Text encoder', 'VAE']) {
      const buttons = within(screen.getByRole('radiogroup', { name: label })).getAllByRole(
        'radio',
      ) as HTMLButtonElement[];
      expect(buttons.every((button) => !button.disabled)).toBe(true);
    }
    expect(screen.getByLabelText('GPU memory')).toBeTruthy();
  });

  it('keeps Expert open and redraws rows when switching to Mage-Flow while open', async () => {
    const { rerender } = render(AdvancedSettings, {
      settings: { ...demoSnapshot().settings, task: 'edit', device_id: 'cuda:0' },
      editModel: qwenQ3,
      capabilities: cudaCaps,
      features: EXPERT_FEATURES,
      speed: null,
      updateSettings: vi.fn(),
      chooseOutput: async () => undefined,
      refreshCapabilities: async () => true,
    });
    await fireEvent.click(screen.getByRole('button', { name: /Advanced/ }));
    await fireEvent.click(screen.getByRole('button', { name: /^Expert/ }));
    expect(screen.getByLabelText('GPU memory')).toBeTruthy();

    await rerender({
      settings: { ...demoSnapshot().settings, task: 'edit', device_id: 'cuda:0' },
      editModel: mageFlow,
      capabilities: cudaCaps,
      features: EXPERT_FEATURES,
      speed: null,
      updateSettings: vi.fn(),
      chooseOutput: async () => undefined,
      refreshCapabilities: async () => true,
    });
    expect(screen.getByRole('button', { name: 'Done' })).toBeTruthy();
    expect(screen.queryByLabelText('GPU memory')).toBeNull();
    expect(
      within(screen.getByRole('radiogroup', { name: 'Text encoder' }))
        .getByRole('radio', { name: 'CPU' })
        .getAttribute('aria-checked'),
    ).toBe('true');
  });

  it('gives each Edit size one lasting ending, ignores free memory, and shows no notes under Edit size', async () => {
    const rtx3050Caps: CapabilityInfo = {
      ...cudaCaps,
      system_ram_total: 16 * GIB,
      system_ram_available: Math.round(8.9 * GIB),
      devices: [
        cudaCaps.devices[0],
        {
          ...cudaCaps.devices[1],
          name: 'NVIDIA GeForce RTX 3050 Laptop',
          total_memory: 4 * GIB,
          free_memory: Math.round(3.5 * GIB),
        },
      ],
    };
    await open({ device_id: 'cuda:0', edit_max_dimension: 1024 }, rtx3050Caps, vi.fn(), vi.fn(), {
      model: mageFlow,
      features: EXPERT_FEATURES,
    });
    const size = screen.getByLabelText('Edit size') as HTMLSelectElement;
    expect(size.value).toBe('512');
    expect(size.querySelector<HTMLOptionElement>('option[value="768"]')?.disabled).toBe(true);
    expect(size.querySelector<HTMLOptionElement>('option[value="1024"]')?.disabled).toBe(true);
    expect(size.querySelector('option[value="512"]')?.textContent).toBe('512 px · longest edge');
    expect(size.querySelector('option[value="768"]')?.textContent).toBe(
      '768 px · needs more system memory',
    );
    expect(size.querySelector('option[value="1024"]')?.textContent).toBe(
      '1024 px · needs more system memory',
    );
    expect(document.querySelector('.advanced-controls .inline-warning')).toBeNull();
    expect(size.closest('.field-row')?.nextElementSibling?.classList.contains('field-grid')).toBe(
      true,
    );

    // Free memory short or roomy keeps the exact same size list; GPU limit uses GPU wording; Mac uses memory.
    cleanup();
    const roomy16: CapabilityInfo = { ...rtx3050Caps, system_ram_available: 15 * GIB };
    await open(
      { device_id: 'cuda:0', edit_max_dimension: 1024, edit_allow_any_size: true },
      roomy16,
      vi.fn(),
      vi.fn(),
      { model: mageFlow, features: EXPERT_FEATURES },
    );
    const unlocked = screen.getByLabelText('Edit size') as HTMLSelectElement;
    expect(unlocked.value).toBe('1024');
    expect(unlocked.querySelector('option[value="768"]')?.textContent).toBe('768 px · may not fit');
    expect(unlocked.querySelector('option[value="1024"]')?.textContent).toBe(
      '1024 px · may not fit',
    );
    expect(document.querySelector('.advanced-controls .inline-warning')).toBeNull();

    cleanup();
    await open({ device_id: 'cuda:0', edit_max_dimension: 512 }, cudaCaps, vi.fn(), vi.fn(), {
      model: qwenQ3,
      features: EXPERT_FEATURES,
    });
    const gpuLimited = screen.getByLabelText('Edit size') as HTMLSelectElement;
    expect(gpuLimited.querySelector('option[value="512"]')?.textContent).toBe(
      '512 px · longest edge',
    );
    expect(gpuLimited.querySelector('option[value="768"]')?.textContent).toBe(
      '768 px · needs more GPU memory',
    );
    expect(gpuLimited.querySelector('option[value="1024"]')?.textContent).toBe(
      '1024 px · needs more GPU memory',
    );

    cleanup();
    await open({ device_id: 'mps', edit_max_dimension: 512 }, macCaps, vi.fn(), vi.fn(), {
      model: qwenQ3,
      features: EXPERT_FEATURES,
    });
    const macLimited = screen.getByLabelText('Edit size') as HTMLSelectElement;
    expect(macLimited.querySelector('option[value="512"]')?.textContent).toBe(
      '512 px · longest edge',
    );
    expect(macLimited.querySelector('option[value="768"]')?.textContent).toBe(
      '768 px · needs more memory',
    );
    expect(macLimited.querySelector('option[value="1024"]')?.textContent).toBe(
      '1024 px · needs more memory',
    );
  });
});
