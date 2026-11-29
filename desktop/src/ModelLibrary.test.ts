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

describe('WindowSeat', () => {
  /** A 12 GB graphics card whose engine lists Reflections; `ticked` names the stored size. */
  function card(
    snapshot: AppSnapshot,
    options: { installed?: string[]; ticked?: string; feature?: boolean } = {},
  ) {
    snapshot.capabilities.devices = [
      {
        id: 'cuda:0',
        type: 'cuda',
        name: 'GeForce RTX',
        total_memory: 12 * 1024 ** 3,
        free_memory: 11 * 1024 ** 3,
        supports_fp16: true,
        is_integrated: false,
        recommended_tile_sizes: [256],
      },
    ];
    snapshot.settings.device_id = 'cuda:0';
    snapshot.engine = {
      protocol_version: 1,
      minimum_protocol_version: 1,
      engine_id: 'test',
      engine_version: '0.7.0',
      features: options.feature === false ? ['image_edit'] : ['image_edit', 'image_dereflect'],
      model_formats: [],
      video_engines: [],
    };
    for (const model of snapshot.edit.step_models!) {
      model.installed = (options.installed ?? []).includes(model.model_id);
    }
    if (options.ticked) {
      snapshot.settings.step_stages = [{ step: 'dereflect', model_id: options.ticked }];
    }
  }
  const open = async (user: ReturnType<typeof userEvent.setup>, group: RegExp) =>
    user.click(screen.getByRole('button', { name: group }));
  const text = (node: Element) => node.textContent?.replace(/\s+/g, ' ').trim() ?? '';
  const FIX = /^Fix noise, blur, JPEG, colour/;

  it('ends the fix group with the family head and three rows, Small, Medium, Large, each with Labs', async () => {
    const user = userEvent.setup();
    renderLibrary((snapshot) => card(snapshot));
    await open(user, FIX);
    const entries = [...document.querySelectorAll('.list-head, .row')].map(text);
    const head = entries.findIndex((entry) => entry.startsWith('WindowSeat'));
    expect(entries[head]).toBe('WindowSeatRemoves reflections from photos taken through glass');
    expect(entries.slice(head + 1)).toEqual([
      'SmallQ2 Needs 8 GB of GPU memory · Labs 7.9 GB',
      'MediumQ3 Needs 12 GB of GPU memory · Labs 10.2 GB',
      'LargeQ4 Needs 16 GB of GPU memory · Labs 13.5 GB',
    ]);
  });

  it('counts the three sizes in the group, and lists none without the feature', async () => {
    const count = () => screen.getByRole('button', { name: FIX }).textContent!;
    renderLibrary((snapshot) => card(snapshot, { feature: false }));
    const without = Number(/(\d+)\s*$/.exec(count())![1]);
    cleanup();
    renderLibrary((snapshot) => card(snapshot));
    expect(Number(/(\d+)\s*$/.exec(count())![1])).toBe(without + 3);
    cleanup();
    const user = userEvent.setup();
    renderLibrary((snapshot) => card(snapshot, { feature: false }));
    await open(user, FIX);
    expect(screen.queryByRole('button', { name: /^Small\s*Q2/ })).toBeNull();
    expect(document.body.textContent).not.toContain('WindowSeat');
  });

  it('on a Mac says what Medium needs and that Large is not offered', async () => {
    const user = userEvent.setup();
    renderLibrary((snapshot) => {
      card(snapshot);
      snapshot.capabilities.devices = [
        {
          id: 'mps',
          type: 'mps',
          name: 'Apple M1 Pro',
          total_memory: 16 * 1024 ** 3,
          free_memory: 12 * 1024 ** 3,
          supports_fp16: true,
          is_integrated: true,
          recommended_tile_sizes: [256],
        },
      ];
      snapshot.capabilities.system_ram_total = 16 * 1024 ** 3;
      snapshot.settings.device_id = 'mps';
    });
    await open(user, FIX);
    expect(
      screen.getByRole('button', { name: /^Small\s*Q2\s*Needs 16 GB of memory · Labs/ }),
    ).toBeTruthy();
    expect(
      screen.getByRole('button', {
        name: /^Medium\s*Q3\s*Needs a Mac with 24 GB of memory · Labs/,
      }),
    ).toBeTruthy();
    await user.click(
      screen.getByRole('button', { name: /^Large\s*Q4\s*Not offered on a Mac · Labs/ }),
    );
    const facts = within(screen.getByLabelText('Model details'))
      .getAllByRole('definition')
      .map((node) => node.textContent);
    expect(facts.slice(0, 2)).toEqual(['13.5 GB', 'Not on a Mac']);
  });

  it('lists no size under Edit with a prompt', async () => {
    const user = userEvent.setup();
    renderLibrary((snapshot) => card(snapshot));
    await open(user, /^Edit with a prompt/);
    expect(document.body.textContent).not.toContain('WindowSeat');
    expect(screen.queryByRole('button', { name: /^Large\s*Q4/ })).toBeNull();
  });

  it('a size that does not fit stays listed and says what it needs', async () => {
    const user = userEvent.setup();
    renderLibrary((snapshot) => {
      card(snapshot);
      snapshot.capabilities.devices[0].total_memory = 6 * 1024 ** 3;
    });
    await open(user, FIX);
    expect(
      screen.getByRole('button', { name: /^Large\s*Q4\s*Needs 16 GB of GPU memory/ }),
    ).toBeTruthy();
  });

  it('details have the head, the text and Download, and no Use for this job or Largest edit', async () => {
    const user = userEvent.setup();
    const { openLicense, openSource } = renderLibrary((snapshot) => card(snapshot));
    await open(user, FIX);
    await user.click(screen.getByRole('button', { name: /^Large\s*Q4/ }));
    const detail = screen.getByLabelText('Model details');
    expect(within(detail).getByRole('heading', { name: 'WindowSeat · Q4' })).toBeTruthy();
    expect(within(detail).getByText('Removes reflections · 3 files')).toBeTruthy();
    expect(within(detail).getByText('Labs')).toBeTruthy();
    expect(
      text(within(detail).getByText(/^Removes reflections from photos taken through glass,/)),
    ).toBe(
      'Removes reflections from photos taken through glass, for the Reflections fix. WindowSeat is an add-on by its authors for Qwen Image Edit 2509; LocalSR merged the two and made three sizes of the result. It works without a prompt. Small may remove strong reflections only partly.',
    );
    const facts = within(detail)
      .getAllByRole('definition')
      .map((node) => node.textContent);
    expect(facts.slice(0, 2)).toEqual(['13.5 GB', '16 GB GPU memory']);
    expect(within(detail).queryByText('Largest edit here')).toBeNull();
    expect(within(detail).queryByText('Runtime')).toBeNull();
    expect(within(detail).getByText('GGUF Q4 · 3 files')).toBeTruthy();
    expect(within(detail).getByText('Apache-2.0 ↗')).toBeTruthy();
    expect(within(detail).getByRole('button', { name: 'Download 13.5 GB' })).toBeTruthy();
    expect(within(detail).queryByRole('button', { name: 'Use for this job' })).toBeNull();
    await user.click(within(detail).getByRole('button', { name: 'Apache-2.0 ↗' }));
    expect(openLicense).toHaveBeenCalledWith('windowseat_q4');
    expect(openSource).not.toHaveBeenCalled();
  });

  it('installed: Remove, the Chosen pill and the warning while the ticked row uses it', async () => {
    const user = userEvent.setup();
    renderLibrary((snapshot) =>
      card(snapshot, { installed: ['windowseat_q3'], ticked: 'windowseat_q3' }),
    );
    await open(user, FIX);
    const medium = screen.getByRole('button', { name: /^Medium\s*Q3/ });
    expect(text(medium)).toContain('Chosen');
    expect(text(medium)).toContain('Installed');
    expect(text(screen.getByRole('button', { name: /^Small\s*Q2/ }))).not.toContain('Chosen');
    await user.click(medium);
    const detail = screen.getByLabelText('Model details');
    expect(within(detail).getByText('✓ Installed · integrity checked before use')).toBeTruthy();
    expect(within(detail).getByRole('button', { name: 'Remove from this computer' })).toBeTruthy();
    expect(
      within(detail).getByText(
        'Reflections uses this model. Removing it means downloading 10.2 GB again.',
      ),
    ).toBeTruthy();
  });

  it('installed but not ticked: no pill and no warning', async () => {
    const user = userEvent.setup();
    renderLibrary((snapshot) => card(snapshot, { installed: ['windowseat_q3'] }));
    await open(user, FIX);
    const medium = screen.getByRole('button', { name: /^Medium\s*Q3/ });
    expect(text(medium)).not.toContain('Chosen');
    await user.click(medium);
    expect(screen.queryByText(/^Reflections uses this model/)).toBeNull();
  });

  it('lists an installed size under Installed, also when the engine lacks the feature', async () => {
    const user = userEvent.setup();
    renderLibrary((snapshot) => card(snapshot, { installed: ['windowseat_q2'], feature: false }));
    await open(user, /^Installed/);
    const row = screen.getByRole('button', { name: /^WindowSeat · Q2/ });
    expect(text(row)).toContain('WindowSeat · Q2 Removes reflections · 3 files');
    await user.click(row);
    expect(
      within(screen.getByLabelText('Model details')).getByRole('button', {
        name: 'Remove from this computer',
      }),
    ).toBeTruthy();
  });
});

describe('Generative', () => {
  // The demo catalog is shared by the file: a variant installed here must not be installed in
  // the next block.
  afterEach(() => {
    for (const model of demoSnapshot().catalog.photo_models ?? []) model.installed = false;
  });
  /** A 12 GB graphics card; the engine lists Kandinsky ImageSR unless `feature` is false. */
  function card(
    snapshot: AppSnapshot,
    options: { feature?: boolean; installed?: string[]; chosen?: string } = {},
  ) {
    snapshot.capabilities.devices = [
      {
        id: 'cuda:0',
        type: 'cuda',
        name: 'GeForce RTX',
        total_memory: 12 * 1024 ** 3,
        free_memory: 11 * 1024 ** 3,
        supports_fp16: true,
        is_integrated: false,
        recommended_tile_sizes: [256],
      },
    ];
    snapshot.settings.device_id = 'cuda:0';
    snapshot.engine = {
      protocol_version: 1,
      minimum_protocol_version: 1,
      engine_id: 'test',
      engine_version: '0.7.0',
      features: options.feature === false ? ['image'] : ['image', 'image_kandinsky_sr'],
      model_formats: [],
      video_engines: [],
    };
    for (const model of snapshot.catalog.photo_models ?? []) {
      model.installed = (options.installed ?? []).includes(model.model_id);
    }
    if (options.chosen) {
      snapshot.settings.task = 'upscale';
      snapshot.settings.selected_model_id = options.chosen;
    }
  }
  const text = (node: Element) => node.textContent?.replace(/\s+/g, ' ').trim() ?? '';
  const counts = () =>
    Object.fromEntries(
      screen
        .getAllByRole('button')
        .map((button) => /^(For this job|Upscale photos)\s*(\d+)$/.exec(text(button)))
        .filter((match): match is RegExpExecArray => Boolean(match))
        .map((match) => [match[1], Number(match[2])]),
    );

  it('ends For this job and Upscale photos with the head and two rows, and counts them', async () => {
    const user = userEvent.setup();
    renderLibrary((snapshot) => card(snapshot), { slot: 'primary' });
    const rowsAfterHead = () => {
      const head = screen.getByText('Generative · Labs').closest('.list-head')!;
      const rows: string[] = [];
      for (let node = head.nextElementSibling; node; node = node.nextElementSibling) {
        rows.push(node.querySelector('.name')?.textContent ?? '');
      }
      return rows;
    };
    expect(rowsAfterHead()).toEqual([
      'Kandinsky ImageSR 2.0 Q8 — Labs',
      'Kandinsky ImageSR 2.0 BF16 — Labs',
    ]);
    const withRows = counts();
    cleanup();
    renderLibrary((snapshot) => card(snapshot, { feature: false }), { slot: 'primary' });
    const without = counts();
    expect(withRows['For this job']).toBe(without['For this job'] + 2);
    expect(withRows['Upscale photos']).toBe(without['Upscale photos'] + 2);
    expect(screen.queryByText('Generative · Labs')).toBeNull();
    await user.click(screen.getByRole('button', { name: /^Upscale photos/ }));
    expect(screen.queryByRole('button', { name: /^Kandinsky/ })).toBeNull();
    cleanup();
    renderLibrary((snapshot) => card(snapshot), { slot: 'primary' });
    await user.click(screen.getByRole('button', { name: /^Upscale photos/ }));
    expect(screen.getByText('Generative · Labs')).toBeTruthy();
    expect(screen.getAllByRole('button', { name: /^Kandinsky ImageSR 2\.0/ })).toHaveLength(2);
  });

  it('is not listed for a video, a fix or Edit', () => {
    for (const context of [
      { task: 'video' as const, slot: 'primary' as const },
      { task: 'denoise' as const, slot: 'fix' as const },
      { task: 'edit' as const, slot: 'edit' as const },
    ]) {
      renderLibrary((snapshot) => card(snapshot), context);
      expect(screen.queryByText('Generative · Labs')).toBeNull();
      cleanup();
    }
  });

  it('tags a variant the card cannot hold with what it needs, and disables Use for this job', async () => {
    const user = userEvent.setup();
    const use = vi.fn();
    renderLibrary((snapshot) => card(snapshot), { slot: 'primary' });
    void use;
    const bf16 = screen.getByRole('button', { name: /^Kandinsky ImageSR 2\.0 BF16/ });
    expect(within(bf16).getByText('Needs 16 GB')).toBeTruthy();
    expect(
      within(screen.getByRole('button', { name: /^Kandinsky ImageSR 2\.0 Q8/ })).queryByText(
        /^Needs/,
      ),
    ).toBeNull();
    await user.click(bf16);
    const detail = screen.getByLabelText('Model details');
    expect(text(detail)).toContain('needs 16 GB of GPU memory. This GPU has 12 GB.');
    expect(
      (within(detail).getByRole('button', { name: 'Use for this job' }) as HTMLButtonElement)
        .disabled,
    ).toBe(true);
  });

  it('shows the facts, the licences of both parts and two files, and no video lines', async () => {
    const user = userEvent.setup();
    const { openLicense } = renderLibrary((snapshot) => card(snapshot), { slot: 'primary' });
    await user.click(screen.getByRole('button', { name: /^Kandinsky ImageSR 2\.0 Q8/ }));
    const detail = screen.getByLabelText('Model details');
    expect(
      within(detail).getByRole('heading', { name: 'Kandinsky ImageSR 2.0 Q8 — Labs' }),
    ).toBeTruthy();
    expect(text(detail)).toContain('Kandinsky Lab · 2 files');
    for (const [name, value] of [
      ['Download', '4.4 GB'],
      ['Needs', '10 GB GPU memory'],
      ['Scale', 'Same size, 2×, 4×'],
      ['Creativity', 'Three stops'],
    ]) {
      expect(text(within(detail).getByText(name).closest('div')!)).toBe(`${name} ${value}`);
    }
    expect(within(detail).queryByText('Engine')).toBeNull();
    expect(within(detail).queryByText('Works on')).toBeNull();
    expect(within(detail).queryByText('Memory')).toBeNull();
    expect(within(detail).queryByRole('button', { name: /Use for Quick/ })).toBeNull();
    expect(within(detail).queryByRole('button', { name: /Use for Best/ })).toBeNull();
    expect(within(detail).getByText('Files')).toBeTruthy();
    expect(text(within(detail).getByText('Files').closest('div')!)).toBe('Files 2 files');
    await user.click(within(detail).getByRole('button', { name: 'MIT · Kandinsky Lab ↗' }));
    expect(openLicense).toHaveBeenCalledWith('kandinsky_imagesr_2_q8', 'transformer');
    await user.click(
      within(detail).getByRole('button', {
        name: 'Apache-2.0 · Black Forest Labs (FLUX.1-schnell) ↗',
      }),
    );
    expect(openLicense).toHaveBeenCalledWith('kandinsky_imagesr_2_q8', 'vae');
  });

  it('marks the job`s variant Chosen and selects it on opening', () => {
    renderLibrary((snapshot) => card(snapshot, { chosen: 'kandinsky_imagesr_2_q8' }), {
      slot: 'primary',
    });
    const q8 = screen.getByRole('button', { name: /^Kandinsky ImageSR 2\.0 Q8/ });
    expect(within(q8).getByText('Chosen')).toBeTruthy();
    expect(q8.getAttribute('aria-pressed')).toBe('true');
    expect(screen.getByRole('heading', { name: 'Kandinsky ImageSR 2.0 Q8 — Labs' })).toBeTruthy();
  });

  it('lists an installed variant under Installed only, also without the feature', async () => {
    const user = userEvent.setup();
    renderLibrary(
      (snapshot) => card(snapshot, { feature: false, installed: ['kandinsky_imagesr_2_q8'] }),
      { slot: 'primary' },
    );
    expect(screen.queryByRole('button', { name: /^Kandinsky ImageSR 2\.0 Q8 — Labs/ })).toBeNull();
    await user.click(screen.getByRole('button', { name: /^Installed/ }));
    const row = screen.getByText('Kandinsky ImageSR 2.0 Q8').closest('.installed-row')!;
    expect(within(row as HTMLElement).getByRole('button', { name: /^Remove/ })).toBeTruthy();
    expect(screen.queryByText('Kandinsky ImageSR 2.0 BF16')).toBeNull();
  });
});

describe('Examples', () => {
  const dir = join(process.cwd(), 'src/assets/examples');

  it('has every file, stays under 1,000,000 bytes, and names catalog models', () => {
    const snapshot = demoSnapshot();
    let total = 0;
    for (const example of EXAMPLES) {
      for (const file of [example.before, example.after]) {
        total += statSync(join(dir, file)).size;
      }
      expect(snapshot.catalog.models.some((m) => m.model_id === example.model_id)).toBe(true);
    }
    const files = new Set(EXAMPLES.flatMap((example) => [example.before, example.after]));
    expect(files.size).toBe(14);
    expect(total).toBeLessThanOrEqual(1_000_000);
    for (const fix of ['noise', 'jpeg', 'blur', 'colour'] as const) {
      expect(EXAMPLES.filter((example) => example.fix === fix)).toHaveLength(1);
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

  it("shows the fix's example with the second caption for another fix model", () => {
    renderLibrary(undefined, { select: 'nafnet_sidd_width64' });
    const detail = screen.getByLabelText('Model details');
    expect(
      within(detail).getByText('Example of the Noise fix, made with RealPLKSR Denoise'),
    ).toBeTruthy();
  });

  it('shows no picture for an upscaler without one', () => {
    renderLibrary(undefined, { select: 'swinir_m_real_x4_gan' });
    expect(within(screen.getByLabelText('Model details')).queryByRole('img')).toBeNull();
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
