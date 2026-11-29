// @vitest-environment jsdom
import { cleanup, render, screen, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { readFileSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';
import ModelLibrary from './ModelLibrary.svelte';
import { demoSnapshot } from './lib/demo';
import { EXAMPLES, type ModelExampleEntry } from './lib/examples';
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
  const openExampleSource = vi.fn(async () => {});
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
      openExampleSource,
    },
  });
  return { openLicense, openSource, openExampleSource, snapshot };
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

  /** Runs `body` with extra entries in the manifest (a heavy model's example is not made yet). */
  function withExamples(extra: ModelExampleEntry[], body: () => void) {
    EXAMPLES.push(...extra);
    try {
      body();
    } finally {
      EXAMPLES.splice(EXAMPLES.length - extra.length, extra.length);
    }
  }
  const editExample = (modelId: string, patch: Partial<ModelExampleEntry> = {}) => {
    const base = EXAMPLES.find((example) => example.model_id === 'ddcolor_modelscope')!;
    return {
      ...base,
      id: modelId,
      model_id: modelId,
      kind: 'edit',
      fix: undefined,
      view: 'whole',
      whole: undefined,
      before: 'colour-whole-before.webp',
      after: 'ddcolor-modelscope-whole-after.webp',
      alt: `Example: an edit by ${modelId}`,
      made: {
        ...base.made,
        notes: [],
        prompt_title: 'Colour',
        prompt: 'Colourise this photo.',
      },
      ...patch,
    } as ModelExampleEntry;
  };

  it('gives every model of the demo catalog a picture, a borrowed one, or none for a reason', () => {
    const snapshot = demoSnapshot();
    const without = [
      ...snapshot.catalog.models,
      ...snapshot.catalog.video_models,
      ...snapshot.catalog.interpolation_models,
    ]
      .filter((model) => !EXAMPLES.some((example) => example.model_id === model.model_id))
      .map((model) => model.model_id);
    // Made on a large GPU (recipe status heavy); `make_model_examples.py --list` names them.
    expect(without.sort()).toEqual(['seedvr2_3b', 'seedvr2_3b_fp8']);
  });

  it('flips HAT-S between its own picture and HAT-Large with a third segment', async () => {
    const user = userEvent.setup();
    renderLibrary(undefined, { select: 'hat_s_x4' });
    const detail = screen.getByLabelText('Model details');
    const group = within(detail).getByRole('radiogroup', { name: 'Example picture' });
    expect(
      within(group)
        .getAllByRole('radio')
        .map((radio) => radio.textContent),
    ).toEqual(['Before', 'Small', 'Large']);
    const small = within(detail).getByRole('img').getAttribute('src');
    await user.click(within(group).getByRole('radio', { name: 'Large' }));
    const large = within(detail).getByRole('img').getAttribute('src');
    expect(large).not.toBe(small);
    expect(large).toContain('hat-l-x4-imagenet-after');
    await user.click(within(group).getByRole('radio', { name: 'Before' }));
    expect(within(detail).getByRole('img').getAttribute('src')).toContain(
      'photo-upscale-x4-before',
    );
  });

  it('moves through three segments with the arrow keys and stops at the ends', async () => {
    const user = userEvent.setup();
    renderLibrary(undefined, { select: 'hat_s_x4' });
    const group = within(screen.getByLabelText('Model details')).getByRole('radiogroup', {
      name: 'Example picture',
    });
    const radios = within(group).getAllByRole('radio');
    radios[1].focus();
    await user.keyboard('{ArrowRight}');
    expect(radios[2].getAttribute('aria-checked')).toBe('true');
    expect(document.activeElement).toBe(radios[2]);
    await user.keyboard('{ArrowRight}');
    expect(radios[2].getAttribute('aria-checked')).toBe('true');
    await user.keyboard('{ArrowLeft}{ArrowLeft}{ArrowLeft}');
    expect(radios[0].getAttribute('aria-checked')).toBe('true');
    expect(radios[0].tabIndex).toBe(0);
    expect(radios[1].tabIndex).toBe(-1);
  });

  it('keeps the chosen segment on a neighbouring row and falls back when it has no partner', async () => {
    const user = userEvent.setup();
    renderLibrary(undefined, { select: 'hat_s_x4' });
    const detail = screen.getByLabelText('Model details');
    await user.click(within(detail).getByRole('radio', { name: 'Large' }));
    await user.click(screen.getByRole('button', { name: /HAT-L ×4/ }));
    // HAT-L shows its own picture (second segment); the third flips to Small.
    expect(
      within(detail)
        .getAllByRole('radio')
        .map((radio) => radio.textContent),
    ).toEqual(['Before', 'Large', 'Small']);
    await user.click(screen.getByRole('button', { name: /^SwinIR/ }));
    const radios = within(detail).getAllByRole('radio');
    expect(radios.map((radio) => radio.textContent)).toEqual(['Before', 'After']);
    expect(radios[1].getAttribute('aria-checked')).toBe('true');
  });

  it('opens a model with a whole view on it, and Detail swaps both pictures', async () => {
    const user = userEvent.setup();
    renderLibrary(undefined, { select: 'ddcolor_modelscope' });
    const detail = screen.getByLabelText('Model details');
    const views = within(detail).getByRole('radiogroup', { name: 'View' });
    expect(within(views).getByRole('radio', { name: 'Whole' }).getAttribute('aria-checked')).toBe(
      'true',
    );
    const whole = within(detail).getByRole('img').getAttribute('src');
    expect(whole).toContain('ddcolor-modelscope-whole-after');
    expect(within(detail).getByRole('img').classList.contains('whole')).toBe(true);
    await user.click(within(views).getByRole('radio', { name: 'Detail' }));
    expect(within(detail).getByRole('img').getAttribute('src')).toContain(
      'ddcolor-modelscope-after',
    );
    expect(within(detail).getByRole('img').classList.contains('whole')).toBe(false);
    await user.click(within(detail).getByRole('radio', { name: 'Before' }));
    expect(within(detail).getByRole('img').getAttribute('src')).toContain('colour-before');
    await user.click(within(views).getByRole('radio', { name: 'Whole' }));
    expect(within(detail).getByRole('img').getAttribute('src')).toContain('colour-whole-before');
    // A model with no whole view has no view switch.
    await user.click(screen.getByRole('button', { name: /HAT-S ×4/ }));
    expect(within(detail).queryByRole('radiogroup', { name: 'View' })).toBeNull();
  });

  it('puts a cut-out on the checkered background', async () => {
    renderLibrary(undefined, { select: 'birefnet_general' });
    const detail = screen.getByLabelText('Model details');
    const frame = within(detail).getByRole('img').parentElement!;
    expect(frame.classList.contains('checker')).toBe(true);
    await userEvent.setup().click(within(detail).getByRole('radio', { name: 'Before' }));
    expect(frame.classList.contains('checker')).toBe(false);
  });

  it('tells where a picture comes from behind About this picture', async () => {
    const user = userEvent.setup();
    const { openExampleSource } = renderLibrary(undefined, { select: 'hat_s_x4' });
    const detail = screen.getByLabelText('Model details');
    const button = within(detail).getByRole('button', { name: 'About this picture' });
    expect(button.getAttribute('aria-expanded')).toBe('false');
    expect(within(detail).queryByText('Made with')).toBeNull();
    await user.click(button);
    expect(button.getAttribute('aria-expanded')).toBe('true');
    expect(within(detail).getByText('Clothes line in use, Nowa Huta')).toBeTruthy();
    expect(within(detail).getByText(/Mateusz Konieczny · CC0-1.0/)).toBeTruthy();
    expect(within(detail).getByText('LocalSR 0.7.0 · 4× · HAT-S ×4')).toBeTruthy();
    expect(
      within(detail).getByText(/reduced to 1000 × 750 px by us; before enlarged/),
    ).toBeTruthy();
    // jsdom reports one device pixel per CSS pixel: the 1× wording.
    expect(within(detail).getByText('the middle of a detail at full size')).toBeTruthy();
    expect(within(detail).getByText(/other models use this picture/)).toBeTruthy();
    expect(
      within(detail).getByText(
        'Nothing was retouched, and no result was picked from several tries.',
      ),
    ).toBeTruthy();
    expect(within(detail).queryByText('Prompt')).toBeNull();
    await user.click(within(detail).getByRole('button', { name: 'Source ↗' }));
    expect(openExampleSource).toHaveBeenCalledWith('clothes-line');
  });

  it('words a detail by the display and a whole picture as reduced', async () => {
    const user = userEvent.setup();
    vi.stubGlobal('devicePixelRatio', 2);
    try {
      renderLibrary(undefined, { select: 'ddcolor_modelscope' });
      const detail = screen.getByLabelText('Model details');
      await user.click(within(detail).getByRole('button', { name: 'About this picture' }));
      expect(within(detail).getByText('the whole picture, reduced')).toBeTruthy();
      await user.click(within(detail).getByRole('radio', { name: 'Detail' }));
      expect(within(detail).getByText('a detail, one picture pixel per screen pixel')).toBeTruthy();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('says so when the source page cannot be opened', async () => {
    const user = userEvent.setup();
    const { openExampleSource } = renderLibrary(undefined, { select: 'hat_s_x4' });
    openExampleSource.mockRejectedValueOnce(new Error('no browser'));
    const detail = screen.getByLabelText('Model details');
    await user.click(within(detail).getByRole('button', { name: 'About this picture' }));
    await user.click(within(detail).getByRole('button', { name: 'Source ↗' }));
    expect((await within(detail).findByRole('status')).textContent).toBe(
      'The page could not be opened: no browser',
    );
  });

  it('shows the example of a video model and of frame interpolation, and none for SeedVR2', () => {
    const picture = (id: string) => {
      cleanup();
      renderLibrary(undefined, { select: id });
      return screen.getByLabelText('Model details');
    };
    let detail = picture('flashvsr_v11');
    expect(within(detail).getByText('Example · one video frame')).toBeTruthy();
    expect(within(detail).getByRole('img')).toBeTruthy();
    detail = picture('rife_4_26');
    expect(within(detail).getByText('Example · Frame interpolation')).toBeTruthy();
    expect(within(detail).getByRole('img')).toBeTruthy();
    for (const id of ['seedvr2_3b', 'seedvr2_3b_fp8']) {
      detail = picture(id);
      expect(within(detail).queryByRole('img')).toBeNull();
      expect(within(detail).queryByRole('radiogroup', { name: 'Example picture' })).toBeNull();
    }
  });

  it('shows no picture for an audio model and none for an edit model without one', () => {
    for (const id of ['qwen_edit_2511_q4_k_m', 'deepfilternet3']) {
      cleanup();
      renderLibrary(undefined, { select: id });
      const detail = screen.getByLabelText('Model details');
      expect(within(detail).getByRole('heading', { level: 3 })).toBeTruthy();
      expect(within(detail).queryByRole('img')).toBeNull();
    }
  });

  it('shows an edit model its picture with the prompt, and a size without one the nearest size', () => {
    withExamples([editExample('qwen_edit_2511_q4_k_m')], () => {
      renderLibrary(undefined, { select: 'qwen_edit_2511_q4_k_m' });
      const detail = screen.getByLabelText('Model details');
      expect(within(detail).getByText('Example · “Colour” prompt')).toBeTruthy();
      expect(
        within(detail).getByRole('img', { name: /an edit by qwen_edit_2511_q4_k_m/ }),
      ).toBeTruthy();
      cleanup();
      renderLibrary(undefined, { select: 'qwen_edit_2511_q5_k_m' });
      expect(
        within(screen.getByLabelText('Model details')).getByText(
          'Example made with Balanced · Q4_K_M',
        ),
      ).toBeTruthy();
    });
  });

  it('shows Prompt for an edit picture only, and flips Lightning against its model', async () => {
    const user = userEvent.setup();
    const full = editExample('qwen_edit_2511_q4_k_m');
    const lightning = editExample('qwen_edit_2511_lightning_4step', {
      made: { ...full.made, base_model_id: 'qwen_edit_2511_q4_k_m' },
    });
    EXAMPLES.push(full, lightning);
    try {
      renderLibrary(undefined, { select: 'qwen_edit_2511_lightning_4step' });
      const detail = screen.getByLabelText('Model details');
      const group = within(detail).getByRole('radiogroup', { name: 'Example picture' });
      expect(
        within(group)
          .getAllByRole('radio')
          .map((radio) => radio.textContent),
      ).toEqual(['Before', '4 steps', '40 steps']);
      await user.click(within(detail).getByRole('button', { name: 'About this picture' }));
      expect(within(detail).getByText('Colourise this photo.')).toBeTruthy();
      expect(within(detail).getByText('Prompt')).toBeTruthy();
    } finally {
      EXAMPLES.splice(EXAMPLES.length - 2, 2);
    }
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
