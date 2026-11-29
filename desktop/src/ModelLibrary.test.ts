// @vitest-environment jsdom
import { cleanup, render, screen, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { readFileSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';
import ModelLibrary from './ModelLibrary.svelte';
import { demoSnapshot } from './lib/demo';
import { EXAMPLES } from './lib/examples';
import type { AppSnapshot, ContentKind, Quality, TaskKind } from './lib/types';

afterEach(cleanup);

function renderLibrary(
  customize?: (snapshot: AppSnapshot) => void,
  contextOverrides: Partial<{
    task: TaskKind | '';
    videoTask: 'upscale' | 'denoise';
    content: Exclude<ContentKind, 'face'>;
    quality: Quality | '';
    slot: 'primary' | 'fix' | 'face' | 'browse' | 'edit' | 'try';
    select: string;
  }> = {},
) {
  const snapshot = demoSnapshot();
  customize?.(snapshot);
  const openLicense = vi.fn(async () => {});
  const openSource = vi.fn(async () => {});
  render(ModelLibrary, {
    props: {
      snapshot,
      settings: snapshot.settings,
      context: {
        task: 'upscale',
        content: 'photo',
        quality: 'quick',
        slot: 'browse',
        ...contextOverrides,
      },
      device: snapshot.capabilities.devices[0],
      close: vi.fn(),
      useForJob: vi.fn(),
      useVideoForJob: vi.fn(),
      rememberFix: vi.fn(),
      forgetFix: vi.fn(),
      useEditModel: vi.fn(),
      pin: vi.fn(),
      download: vi.fn(async () => {}),
      importFile: vi.fn(async () => {}),
      remove: vi.fn(async () => {}),
      chooseCustom: vi.fn(async () => {}),
      openLicense,
      openSource,
    },
  });
  return { openLicense, openSource, snapshot };
}

describe('ModelLibrary details attribution and licensing across all model kinds', () => {
  it('shows source link, license link, and commercial-use note for image models', async () => {
    const user = userEvent.setup();
    const { openLicense, openSource } = renderLibrary();
    const detail = screen.getByLabelText('Model details');

    await user.click(screen.getByRole('button', { name: /HAT-S ×4/ }));
    expect(within(detail).getByText('License')).toBeTruthy();
    expect(within(detail).getByText('Source')).toBeTruthy();
    expect(within(detail).getByText('Allowed · attribution kept')).toBeTruthy();

    await user.click(within(detail).getByRole('button', { name: 'Apache-2.0 ↗' }));
    await user.click(within(detail).getByRole('button', { name: 'XPixel Group · model source' }));
    expect(openLicense).toHaveBeenCalledWith('hat_s_x4');
    expect(openSource).toHaveBeenCalledWith('hat_s_x4');
  });

  it('shows source link, license link, and commercial-use note for video models', async () => {
    const user = userEvent.setup();
    const { openLicense, openSource } = renderLibrary();

    await user.click(screen.getByRole('button', { name: /^Video \(Labs\)/ }));
    await user.click(screen.getByRole('button', { name: /^SeedVR2-3B FP8 — Labs/ }));

    const detail = screen.getByLabelText('Model details');
    expect(within(detail).getByRole('heading', { name: 'SeedVR2-3B FP8 — Labs' })).toBeTruthy();
    expect(within(detail).getByText('License')).toBeTruthy();
    expect(within(detail).getByText('Source')).toBeTruthy();
    expect(within(detail).getByText('SHA-256 checked before use')).toBeTruthy();
    expect(within(detail).getByText('Allowed · attribution kept')).toBeTruthy();

    const sourceBtn = within(detail).getByRole('button', {
      name: 'ByteDance Seed · numz · model source',
    });
    expect(sourceBtn.getAttribute('title')).toBe(
      'https://github.com/numz/ComfyUI-SeedVR2_VideoUpscaler',
    );
    await user.click(within(detail).getByRole('button', { name: 'Apache-2.0 ↗' }));
    await user.click(sourceBtn);
    expect(openLicense).toHaveBeenCalledWith('seedvr2_3b_fp8');
    expect(openSource).toHaveBeenCalledWith('seedvr2_3b_fp8');
  });

  it('shows source link, license link, and commercial-use note for audio models', async () => {
    const user = userEvent.setup();
    const { openLicense, openSource } = renderLibrary();

    await user.click(screen.getByRole('button', { name: /^Audio/ }));
    await user.click(screen.getByRole('button', { name: /^DPDFNet\b/ }));

    const detail = screen.getByLabelText('Model details');
    expect(within(detail).getByRole('heading', { name: 'DPDFNet' })).toBeTruthy();
    expect(within(detail).getByText('dpdfnet8_48khz_hr.onnx')).toBeTruthy();
    expect(within(detail).getByText('Allowed · attribution kept')).toBeTruthy();

    await user.click(within(detail).getByRole('button', { name: 'Apache-2.0 ↗' }));
    await user.click(within(detail).getByRole('button', { name: 'Ceva · DPDFNet · model source' }));
    expect(openLicense).toHaveBeenCalledWith('dpdfnet8_48khz_hr');
    expect(openSource).toHaveBeenCalledWith('dpdfnet8_48khz_hr');
  });

  it('shows source link, license link, and commercial-use note for interpolation models', async () => {
    const user = userEvent.setup();
    const { openLicense, openSource } = renderLibrary();

    await user.click(screen.getByRole('button', { name: /^Video \(Labs\)/ }));
    await user.click(screen.getByRole('button', { name: /^RIFE 4\.26 — Labs/ }));

    const detail = screen.getByLabelText('Model details');
    expect(within(detail).getByRole('heading', { name: 'RIFE 4.26 — Labs' })).toBeTruthy();
    expect(within(detail).getByText('flownet_v4.26.pkl')).toBeTruthy();
    expect(within(detail).getByText('Allowed')).toBeTruthy();

    await user.click(within(detail).getByRole('button', { name: 'MIT ↗' }));
    await user.click(
      within(detail).getByRole('button', { name: 'hzwer · Practical-RIFE · model source' }),
    );
    expect(openLicense).toHaveBeenCalledWith('rife_4_26');
    expect(openSource).toHaveBeenCalledWith('rife_4_26');
  });

  it('shows source link, license link, and attribution note for Edit-with-a-prompt models', async () => {
    const user = userEvent.setup();
    const { openLicense, openSource } = renderLibrary((snapshot) => {
      snapshot.capabilities.devices = [
        {
          id: 'mps',
          type: 'gpu',
          name: 'Apple M1 Pro',
          total_memory: 16 * 1024 ** 3,
          free_memory: 12 * 1024 ** 3,
          supports_fp16: true,
          is_integrated: true,
          recommended_tile_sizes: [256],
          neural_engine: true,
        },
      ];
      snapshot.capabilities.system_ram_total = 16 * 1024 ** 3;
      snapshot.settings.device_id = 'mps';
    });

    await user.click(screen.getByRole('button', { name: /^Edit with a prompt/ }));
    await user.click(screen.getByRole('button', { name: /^Balanced\s*Q4_0/ }));

    const detail = screen.getByLabelText('Model details');
    expect(within(detail).getByRole('heading', { name: 'FLUX.2 klein 4B · Q4_0' })).toBeTruthy();
    expect(within(detail).getByText('Allowed · attribution kept')).toBeTruthy();

    await user.click(within(detail).getByRole('button', { name: 'Apache-2.0 ↗' }));
    await user.click(
      within(detail).getByRole('button', { name: 'Black Forest Labs · model source' }),
    );
    expect(openLicense).toHaveBeenCalledWith('flux2_klein_4b_q4_0');
    expect(openSource).toHaveBeenCalledWith('flux2_klein_4b_q4_0');
  });

  it('shows filename and "Your own file" without invented license for user custom files', async () => {
    const user = userEvent.setup();
    const { openLicense, openSource } = renderLibrary((snapshot) => {
      snapshot.settings.custom_models = [
        { path: '/checkpoints/custom_portrait_x4.safetensors', name: 'Portrait Mix' },
      ];
    });

    await user.click(screen.getByRole('button', { name: /^Your own file/ }));

    const detail = screen.getByLabelText('Model details');
    expect(within(detail).getByRole('heading', { name: 'Portrait Mix' })).toBeTruthy();
    expect(within(detail).getByText('custom_portrait_x4.safetensors')).toBeTruthy();
    expect(within(detail).getAllByText('Your own file').length).toBeGreaterThanOrEqual(2);
    expect(within(detail).queryByRole('button', { name: /↗/ })).toBeNull();
    expect(openLicense).not.toHaveBeenCalled();
    expect(openSource).not.toHaveBeenCalled();
  });
});

describe('Lightning', () => {
  const LIGHTNING_ID = 'qwen_edit_2511_lightning_4step';
  /** A 16 GB Mac whose engine lists `edit_lightning`; Qwen Compact chosen. */
  function mac(snapshot: AppSnapshot, installed = false, speed?: 'full' | 'lightning') {
    snapshot.capabilities.devices = [
      {
        id: 'mps',
        type: 'gpu',
        name: 'Apple M1 Pro',
        total_memory: 16 * 1024 ** 3,
        free_memory: 12 * 1024 ** 3,
        supports_fp16: true,
        is_integrated: true,
        recommended_tile_sizes: [256],
        neural_engine: true,
      },
    ];
    snapshot.capabilities.system_ram_total = 16 * 1024 ** 3;
    snapshot.settings.device_id = 'mps';
    snapshot.settings.edit_model_id = 'qwen_edit_2511_q2_k';
    snapshot.settings.edit_speed = speed;
    snapshot.engine = {
      protocol_version: 1,
      minimum_protocol_version: 1,
      engine_id: 'test',
      engine_version: '0.7.0',
      features: ['image_edit', 'edit_lightning'],
      model_formats: [],
      video_engines: [],
    };
    snapshot.edit.addons!.forEach((addon) => (addon.installed = installed));
  }
  const open = async (user: ReturnType<typeof userEvent.setup>) =>
    user.click(screen.getByRole('button', { name: /^Edit with a prompt/ }));

  it('lists the row last under Qwen and not under FLUX.2 klein, without a Chosen pill', async () => {
    const user = userEvent.setup();
    renderLibrary((snapshot) => mac(snapshot));
    await open(user);
    const entries = [...document.querySelectorAll('.list-head, .row')].map((node) => ({
      head: node.classList.contains('list-head'),
      text: node.textContent?.replace(/\s+/g, ' ').trim() ?? '',
    }));
    const qwen = entries.findIndex(
      (entry) => entry.head && entry.text.startsWith('Qwen Image Edit'),
    );
    const klein = entries.findIndex((entry) => entry.head && entry.text.startsWith('FLUX.2 klein'));
    const light = entries.findIndex((entry) => entry.text.startsWith('Lightning 4-step'));
    expect(entries.filter((entry) => entry.text.startsWith('Lightning 4-step'))).toHaveLength(1);
    // The last row of the Qwen list, right before the next family's heading.
    expect(qwen).toBeGreaterThanOrEqual(0);
    expect(light).toBeGreaterThan(qwen);
    expect(entries[light - 1].text).toContain('Compact');
    expect(light).toBe(klein === -1 ? entries.length - 1 : klein - 1);
    expect(entries[light].text).toBe('Lightning 4-stepLoRA For Quick quality 850 MB');
    expect(entries[light].text).not.toContain('Chosen');
  });

  it('does not list the row when the engine lacks the feature', async () => {
    const user = userEvent.setup();
    renderLibrary((snapshot) => {
      mac(snapshot);
      snapshot.engine!.features = ['image_edit'];
    });
    await open(user);
    expect(screen.queryByRole('button', { name: /^Lightning 4-step/ })).toBeNull();
  });

  it('shows the Compact row as fitting, with its warning line and fit text', async () => {
    const user = userEvent.setup();
    renderLibrary((snapshot) => mac(snapshot));
    await open(user);
    expect(
      screen.queryByRole('button', { name: /^Show \d+ more that need more memory/ }),
    ).toBeTruthy();
    await user.click(
      screen.getByRole('button', { name: /^Compact\s*Q2_K\s*Needs 16 GB of memory/ }),
    );
    const detail = screen.getByLabelText('Model details');
    expect(detail.textContent).toContain(
      'Needs most of the memory · this Mac has 16 GB of unified memory',
    );
  });

  it('describes the file, offers its download and no Use for this job', async () => {
    const user = userEvent.setup();
    const { openLicense, openSource } = renderLibrary((snapshot) => mac(snapshot));
    await open(user);
    await user.click(screen.getByRole('button', { name: /^Lightning 4-step/ }));
    const detail = screen.getByLabelText('Model details');
    expect(within(detail).getByRole('heading', { name: 'Lightning 4-step' })).toBeTruthy();
    expect(within(detail).getByText('Qwen Image Edit 2511 · add-on')).toBeTruthy();
    expect(
      within(detail)
        .getByText(/^Lets Qwen Image Edit 2511 finish an edit in 4 steps/)
        .textContent?.replace(/\s+/g, ' '),
    ).toBe(
      'Lets Qwen Image Edit 2511 finish an edit in 4 steps in place of 40. Edit uses it when Quality is Quick. One file serves every size of the model.',
    );
    const facts = within(detail)
      .getAllByRole('definition')
      .map((node) => node.textContent);
    expect(facts.slice(0, 2)).toEqual(['850 MB', '4']);
    expect(within(detail).queryByText('Needs')).toBeNull();
    expect(within(detail).queryByText('Largest edit here')).toBeNull();
    expect(within(detail).getByText('LoRA · safetensors · 1 file')).toBeTruthy();
    expect(within(detail).getByText('Allowed · attribution kept')).toBeTruthy();
    expect(within(detail).getByRole('button', { name: 'Download 850 MB' })).toBeTruthy();
    expect(within(detail).queryByRole('button', { name: 'Use for this job' })).toBeNull();
    await user.click(within(detail).getByRole('button', { name: 'Apache-2.0 ↗' }));
    await user.click(within(detail).getByRole('button', { name: 'LightX2V · model source' }));
    expect(openLicense).toHaveBeenCalledWith(LIGHTNING_ID);
    expect(openSource).toHaveBeenCalledWith(LIGHTNING_ID);
  });

  it('installed: offers Remove, with the warning only while Quick applies', async () => {
    const user = userEvent.setup();
    const quick = renderLibrary((snapshot) => mac(snapshot, true, 'lightning'));
    await open(user);
    await user.click(screen.getByRole('button', { name: /^Lightning 4-step/ }));
    let detail = screen.getByLabelText('Model details');
    expect(within(detail).getByText('✓ Installed · integrity checked before use')).toBeTruthy();
    expect(within(detail).getByRole('button', { name: 'Remove from this computer' })).toBeTruthy();
    expect(
      within(detail).getByText('Quick uses this file. Removing it means downloading 850 MB again.'),
    ).toBeTruthy();
    expect(quick.snapshot.edit.addons![0].model_id).toBe(LIGHTNING_ID);
    cleanup();
    renderLibrary((snapshot) => mac(snapshot, true, 'full'));
    await open(user);
    await user.click(screen.getByRole('button', { name: /^Lightning 4-step/ }));
    detail = screen.getByLabelText('Model details');
    expect(within(detail).getByRole('button', { name: 'Remove from this computer' })).toBeTruthy();
    expect(within(detail).queryByText(/^Quick uses this file/)).toBeNull();
  });

  it('lists it under Installed when installed, with its role', async () => {
    const user = userEvent.setup();
    renderLibrary((snapshot) => mac(snapshot, true));
    await user.click(screen.getByRole('button', { name: /^Installed/ }));
    const row = screen.getByRole('button', { name: /^Lightning 4-step/ });
    expect(row.textContent?.replace(/\s+/g, ' ')).toContain(
      'Lightning 4-step Edit with a prompt · add-on for Quick',
    );
    cleanup();
    renderLibrary((snapshot) => mac(snapshot, false));
    await user.click(screen.getByRole('button', { name: /^Installed/ }));
    expect(screen.queryByRole('button', { name: /^Lightning 4-step/ })).toBeNull();
  });

  it('keeps an installed add-on under Installed, and removable, when the engine lacks the feature', async () => {
    const user = userEvent.setup();
    renderLibrary((snapshot) => {
      mac(snapshot, true);
      snapshot.engine!.features = ['image_edit'];
    });
    await user.click(screen.getByRole('button', { name: /^Installed/ }));
    await user.click(screen.getByRole('button', { name: /^Lightning 4-step/ }));
    const detail = screen.getByLabelText('Model details');
    expect(within(detail).getByRole('button', { name: 'Remove from this computer' })).toBeTruthy();
  });
});

describe('Examples', () => {
  const dir = join(process.cwd(), 'src/assets/examples');
  const budget = JSON.parse(
    readFileSync(join(process.cwd(), '../scripts/model_examples/recipes.json'), 'utf8'),
  ).output.budget_bytes as number;

  /** Runs `body` with the model's own example left out of the manifest. */
  function withoutExample(modelId: string, body: () => void) {
    const index = EXAMPLES.findIndex((example) => example.model_id === modelId);
    const [own] = index >= 0 ? EXAMPLES.splice(index, 1) : [];
    try {
      body();
    } finally {
      if (own) EXAMPLES.splice(index, 0, own);
    }
  }

  it('has every file, stays within the budget, and names catalog models', () => {
    const snapshot = demoSnapshot();
    const ids = new Set(
      [
        ...snapshot.catalog.models,
        ...snapshot.catalog.video_models,
        ...snapshot.catalog.interpolation_models,
        ...snapshot.edit.models,
        ...(snapshot.edit.addons ?? []),
      ].map((model) => model.model_id),
    );
    const files = new Set(
      EXAMPLES.flatMap((example) => [
        example.before,
        example.after,
        ...(example.whole ? [example.whole.before, example.whole.after] : []),
      ]),
    );
    let total = 0;
    for (const file of files) total += statSync(join(dir, file)).size;
    for (const example of EXAMPLES) expect(ids.has(example.model_id)).toBe(true);
    expect(total).toBeLessThanOrEqual(budget);
    for (const fix of ['noise', 'jpeg', 'blur', 'colour'] as const) {
      expect(EXAMPLES.some((example) => example.fix === fix)).toBe(true);
    }
  });

  it("shows the model's own example with its caption, and Before swaps the file", async () => {
    const user = userEvent.setup();
    renderLibrary(undefined, { select: 'denoise_realplksr_1x' });
    const detail = screen.getByLabelText('Model details');
    const picture = within(detail).getByRole('img', { name: /noisy photo/ });
    const after = picture.getAttribute('src');
    expect(within(detail).getByText('Example · Noise')).toBeTruthy();
    const group = within(detail).getByRole('radiogroup', { name: 'Example picture' });
    expect(within(group).getByRole('radio', { name: 'After' }).getAttribute('aria-checked')).toBe(
      'true',
    );
    await user.click(within(group).getByRole('radio', { name: 'Before' }));
    expect(
      within(detail)
        .getByRole('img', { name: /noisy photo/ })
        .getAttribute('src'),
    ).not.toBe(after);
  });

  it("shows the fix's example with the second caption for a fix model without its own", () => {
    withoutExample('nafnet_sidd_width64', () => {
      renderLibrary(undefined, { select: 'nafnet_sidd_width64' });
      const detail = screen.getByLabelText('Model details');
      expect(
        within(detail).getByText('Example of the Noise fix, made with RealPLKSR Denoise'),
      ).toBeTruthy();
    });
  });

  it('shows no picture for an upscaler without one', () => {
    withoutExample('swinir_m_real_x4_gan', () => {
      renderLibrary(undefined, { select: 'swinir_m_real_x4_gan' });
      expect(within(screen.getByLabelText('Model details')).queryByRole('img')).toBeNull();
    });
  });

  it("shows an upscaler's own example with its scale", () => {
    renderLibrary(undefined, { select: 'swinir_m_real_x4_gan' });
    const detail = screen.getByLabelText('Model details');
    expect(within(detail).getByText('Example · 4×')).toBeTruthy();
    expect(within(detail).getByRole('img', { name: /enlarged 4 times/ })).toBeTruthy();
  });

  it('lets a fifth fact span both columns', () => {
    const css = readFileSync(join(process.cwd(), 'src/styles.css'), 'utf8');
    expect(css).toMatch(
      /\.facts > div:last-child:nth-child\(odd\)\s*\{\s*grid-column: 1 \/ -1;\s*\}/,
    );
  });
});

describe('Step models', () => {
  const install = (snapshot: AppSnapshot, ids: string[], ticked: string[] = []) => {
    // The demo snapshot shares its catalog between tests: start from nothing installed.
    for (const model of snapshot.catalog.models) {
      model.installed = ids.includes(model.model_id);
      model.installed_path = model.installed ? `/models/${model.filename}` : undefined;
    }
    snapshot.settings.step_stages = ticked.map((step) => ({ step }));
  };
  const rail = (name: RegExp) => screen.getByRole('button', { name }).textContent ?? '';

  it('lists MI-GAN and BiRefNet under Installed, and in no choosing group or count', async () => {
    const user = userEvent.setup();
    const { snapshot } = renderLibrary((value) =>
      install(value, ['migan', 'birefnet_general', 'fbcnn_color']),
    );
    const fixModels = snapshot.catalog.models.filter(
      (model) =>
        model.native_scale === 1 &&
        !model.purposes.includes('face') &&
        !model.purposes.some((purpose) => ['background', 'inpaint', 'lowlight'].includes(purpose)),
    );
    // The fix group counts the fix models only; Installed counts the two step models too.
    expect(rail(/^Fix noise, blur, JPEG, colour/)).toBe(
      `Fix noise, blur, JPEG, colour${fixModels.length}`,
    );
    expect(rail(/^Installed/)).toMatch(/^Installed3 · /);

    for (const group of [/^Fix noise, blur, JPEG, colour/, /^Upscale photos/, /^Illustration/]) {
      await user.click(screen.getByRole('button', { name: group }));
      expect(screen.queryByRole('button', { name: /^MI-GAN/ })).toBeNull();
      expect(screen.queryByRole('button', { name: /^BiRefNet/ })).toBeNull();
    }
    await user.click(screen.getByRole('button', { name: /^Installed/ }));
    expect(screen.getByRole('button', { name: /^MI-GAN\s*Fills wider marks/ })).toBeTruthy();
    expect(screen.getByRole('button', { name: /^BiRefNet\s*Background removal/ })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Remove MI-GAN' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Remove BiRefNet' })).toBeTruthy();
  });

  it('is not listed while it is not installed', async () => {
    const user = userEvent.setup();
    renderLibrary((value) => install(value, ['fbcnn_color']));
    expect(rail(/^Installed/)).toMatch(/^Installed1 · /);
    await user.click(screen.getByRole('button', { name: /^Installed/ }));
    expect(screen.queryByRole('button', { name: /^MI-GAN/ })).toBeNull();
  });

  it('shows details without scale, speed, memory, architecture or Use for this job', async () => {
    const user = userEvent.setup();
    const { openLicense } = renderLibrary((value) => install(value, ['migan']), {
      slot: 'primary',
    });
    await user.click(screen.getByRole('button', { name: /^Installed/ }));
    await user.click(screen.getByRole('button', { name: /^MI-GAN\s*Fills wider marks/ }));
    const detail = screen.getByLabelText('Model details');
    expect(within(detail).getByRole('heading', { name: 'MI-GAN' })).toBeTruthy();
    expect(
      within(detail).getByText(
        'Fills the wider marks you paint in Dust & scratches by continuing what is around them. Thin marks are filled without it.',
      ),
    ).toBeTruthy();
    expect(within(detail).getByText('Download')).toBeTruthy();
    expect(within(detail).getByText('28 MB')).toBeTruthy();
    expect(within(detail).getByText('migan_pipeline_v2.onnx')).toBeTruthy();
    expect(within(detail).getByText('SHA-256 checked before use')).toBeTruthy();
    await user.click(within(detail).getByRole('button', { name: 'MIT ↗' }));
    expect(openLicense).toHaveBeenCalledWith('migan');
    for (const absent of ['Scale', 'Speed', 'Memory while running', 'Architecture', 'Runs on']) {
      expect(within(detail).queryByText(absent)).toBeNull();
    }
    expect(within(detail).queryByRole('button', { name: /Use for/ })).toBeNull();
    expect(within(detail).getByRole('button', { name: 'Remove from this computer' })).toBeTruthy();
  });

  it('lists HVI-CIDNet under Installed with its role and the Labs pill, in no other group', async () => {
    const user = userEvent.setup();
    const { snapshot } = renderLibrary((value) =>
      install(value, ['cidnet_lowlight', 'fbcnn_color']),
    );
    expect(rail(/^Installed/)).toMatch(/^Installed2 · /);
    for (const group of [/^Fix noise, blur, JPEG, colour/, /^Upscale photos/, /^Illustration/]) {
      await user.click(screen.getByRole('button', { name: group }));
      expect(screen.queryByRole('button', { name: /^HVI-CIDNet/ })).toBeNull();
    }
    const fixModels = snapshot.catalog.models.filter(
      (model) =>
        model.native_scale === 1 &&
        !model.purposes.includes('face') &&
        !model.purposes.some((purpose) => ['background', 'inpaint', 'lowlight'].includes(purpose)),
    );
    expect(rail(/^Fix noise, blur, JPEG, colour/)).toBe(
      `Fix noise, blur, JPEG, colour${fixModels.length}`,
    );
    await user.click(screen.getByRole('button', { name: /^Installed/ }));
    await user.click(
      screen.getByRole('button', { name: /^HVI-CIDNet\s*Brightens dark photos in Low light/ }),
    );
    const detail = screen.getByLabelText('Model details');
    expect(within(detail).getByText('Labs')).toBeTruthy();
    expect(within(detail).getByText('8 MB')).toBeTruthy();
    for (const absent of ['Scale', 'Speed', 'Memory while running', 'Architecture']) {
      expect(within(detail).queryByText(absent)).toBeNull();
    }
    expect(within(detail).queryByRole('button', { name: /Use for/ })).toBeNull();
    expect(within(detail).getByRole('button', { name: 'Remove from this computer' })).toBeTruthy();
  });

  it('does not list HVI-CIDNet while it is not installed', async () => {
    const user = userEvent.setup();
    renderLibrary((value) => install(value, ['fbcnn_color']));
    await user.click(screen.getByRole('button', { name: /^Installed/ }));
    expect(screen.queryByRole('button', { name: /^HVI-CIDNet/ })).toBeNull();
  });

  it('warns about the download while Low light is ticked', async () => {
    const user = userEvent.setup();
    const line = 'Low light uses this model. Removing it means downloading 8 MB again.';
    cleanup();
    renderLibrary((value) => install(value, ['cidnet_lowlight'], ['lowlight']));
    await user.click(screen.getByRole('button', { name: /^Installed/ }));
    await user.click(screen.getByRole('button', { name: /^HVI-CIDNet\s*Brightens dark photos/ }));
    expect(within(screen.getByLabelText('Model details')).getByText(line)).toBeTruthy();
  });

  it('warns about the download while the row that uses the model is ticked', async () => {
    const user = userEvent.setup();
    const line = 'Dust & scratches uses this model. Removing it means downloading 28 MB again.';
    cleanup();
    renderLibrary((value) => install(value, ['migan']));
    await user.click(screen.getByRole('button', { name: /^Installed/ }));
    await user.click(screen.getByRole('button', { name: /^MI-GAN\s*Fills wider marks/ }));
    expect(within(screen.getByLabelText('Model details')).queryByText(line)).toBeNull();
    cleanup();
    renderLibrary((value) => install(value, ['migan'], ['repair']));
    await user.click(screen.getByRole('button', { name: /^Installed/ }));
    await user.click(screen.getByRole('button', { name: /^MI-GAN\s*Fills wider marks/ }));
    expect(within(screen.getByLabelText('Model details')).getByText(line)).toBeTruthy();
  });
});
