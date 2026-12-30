// @vitest-environment jsdom
import { cleanup, render, screen, waitFor, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { readFileSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';
import ModelLibrary from './ModelLibrary.svelte';
import { COMING_SOON_TIP, available, comingSoon } from './lib/comingSoon';
import { demoSnapshot } from './lib/demo';
import { resetErrorContext, setErrorContext } from './lib/errorContext';
import { formatBytes } from './lib/format';
import {
  EXAMPLES,
  exampleChoice,
  subjectOfCatalog,
  subjectOfEdit,
  subjectOfVideo,
} from './lib/examples';
import type { ModelSpeedsAnswer } from './lib/modelTime';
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
  extra: Record<string, unknown> = {},
) {
  const snapshot = demoSnapshot();
  customize?.(snapshot);
  const openLicense = vi.fn(async () => {});
  const openSource = vi.fn(async () => {});
  const openExampleSource = vi.fn(async () => {});
  const { rerender } = render(ModelLibrary, {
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
      ...extra,
    },
  });
  return { openLicense, openSource, openExampleSource, snapshot, rerender };
}

describe('ModelLibrary details attribution and licensing across all model kinds', () => {
  it('shows source link, license link, and commercial-use note for image models', async () => {
    const user = userEvent.setup();
    const { openLicense, openSource } = renderLibrary();
    const detail = screen.getByLabelText('Model details');

    await user.click(screen.getByRole('button', { name: /HAT-S ×4/ }));
    expect(within(detail).getByText('Licence')).toBeTruthy();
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
    await user.click(screen.getByRole('button', { name: /^SeedVR2-3B/ }));

    const detail = screen.getByLabelText('Model details');
    const quantisations = within(detail).getByRole('list', { name: 'Sizes of this model' });
    await user.click(
      within(quantisations).getByRole('button', { name: /^Compact, SeedVR2-3B FP8/ }),
    );
    expect(within(detail).getByRole('heading', { name: 'SeedVR2-3B' })).toBeTruthy();
    expect(within(detail).getByText('Labs')).toBeTruthy();
    expect(within(detail).getByText('Licence')).toBeTruthy();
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

  it('shows the short summary, not the whole description, on an audio row (M44)', async () => {
    const user = userEvent.setup();
    const snapshot = demoSnapshot();
    renderLibrary();
    await user.click(screen.getByRole('button', { name: /^Audio/ }));
    const model = snapshot.catalog.audio_models?.find((m) => m.model_id === 'dpdfnet8_48khz_hr');
    expect(model?.summary).toBeTruthy();
    const row = screen.getByRole('button', { name: /^DPDFNet\b/ });
    expect(row.querySelector('.role')?.textContent).toBe(model?.summary);
    expect(row.querySelector('.role')?.textContent).not.toBe(model?.description);
  });

  it('shows source link, license link, and commercial-use note for interpolation models', async () => {
    const user = userEvent.setup();
    const { openLicense, openSource } = renderLibrary();

    await user.click(screen.getByRole('button', { name: /^Video \(Labs\)/ }));
    await user.click(screen.getByRole('button', { name: /^RIFE 4\.26\b/ }));

    const detail = screen.getByLabelText('Model details');
    expect(within(detail).getByRole('heading', { name: 'RIFE 4.26' })).toBeTruthy();
    expect(within(detail).getByText('Labs')).toBeTruthy();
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
    await user.click(screen.getByRole('button', { name: /^FLUX\.2 klein 4B/ }));

    const detail = screen.getByLabelText('Model details');
    expect(within(detail).getByRole('heading', { name: 'FLUX.2 klein 4B' })).toBeTruthy();
    expect(
      within(detail).getByText(
        /On an 8 GB Mac it edits at 512 px when about 5\.5 GB of memory is free\./,
      ),
    ).toBeTruthy();
    expect(within(detail).getByText('Allowed · attribution kept')).toBeTruthy();

    await user.click(within(detail).getByRole('button', { name: 'Apache-2.0 ↗' }));
    await user.click(
      within(detail).getByRole('button', { name: 'Black Forest Labs · model source' }),
    );
    expect(openLicense).toHaveBeenCalledWith('flux2_klein_4b_q4_0');
    expect(openSource).toHaveBeenCalledWith('flux2_klein_4b_q4_0');
  });

  it('gates FLUX.3 Image Klein behind explicit FLUX Kommunity v1.0 acceptance and shows BFL notice', async () => {
    const user = userEvent.setup();
    const download = vi.fn(async () => {});
    const { openLicense } = renderLibrary(undefined, {}, { download });

    await user.click(screen.getByRole('button', { name: /^Edit with a prompt/ }));
    expect(screen.getByText('FLUX Kommunity v1.0 · <$5M rev')).toBeTruthy();

    await user.click(screen.getByRole('button', { name: /^FLUX\.3 Image Klein/ }));

    const detail = screen.getByLabelText('Model details');
    expect(within(detail).getByRole('heading', { name: 'FLUX.3 Image Klein' })).toBeTruthy();
    expect(
      within(detail).getByText(/IN NO EVENT SHALL BLACK FOREST LABS INC\. BE LIABLE FOR ANY CLAIM/),
    ).toBeTruthy();
    expect(
      within(detail).getByText(
        'Non-commercial distribution · commercial outputs under US$5M rev · review terms',
      ),
    ).toBeTruthy();

    const downloadBtn = within(detail).getByRole('button', {
      name: /^Download /,
    }) as HTMLButtonElement;
    expect(downloadBtn.disabled).toBe(true);

    const checkbox = within(detail).getByRole('checkbox', {
      name: /I reviewed the FLUX Kommunity License v1\.0, including its content-filtering, output-review and AI-disclosure duties \(Section 2\.e\) and its restrictions \(Section 4\), and accept it\./,
    });
    await user.click(checkbox);
    expect(downloadBtn.disabled).toBe(false);

    await user.click(within(detail).getByRole('button', { name: 'FLUX Kommunity License v1.0 ↗' }));
    expect(openLicense).toHaveBeenCalledWith('flux3_image_klein_q4_k_m');

    await user.click(downloadBtn);
    expect(download).toHaveBeenCalledWith(
      expect.objectContaining({ model_id: 'flux3_image_klein_q4_k_m' }),
      true,
    );
  });

  it('lists Mage-Flow-Edit-Turbo in Labs with its disclosure and MIT attribution', async () => {
    const user = userEvent.setup();
    renderLibrary();
    await user.click(screen.getByRole('button', { name: /^Edit with a prompt/ }));
    await user.click(screen.getByRole('button', { name: /^Mage-Flow-Edit-Turbo/ }));
    const detail = screen.getByLabelText('Model details');
    expect(within(detail).getByRole('heading', { name: /^Mage-Flow-Edit-Turbo/ })).toBeTruthy();
    expect(detail.querySelector('.title-line .pill.labs')?.textContent?.trim()).toBe('Labs');
    const description = detail.querySelector('.model-description')?.textContent ?? '';
    expect(description).toContain(
      'Microsoft says its Mage models are “released for research purposes only and are not intended for product or service deployment”.',
    );
    expect(description).toContain(
      'LocalSR runs this model without Microsoft’s own content filter.',
    );
    expect(description).toContain('LocalSR is not endorsed by Microsoft.');
    expect(within(detail).getByRole('button', { name: 'MIT ↗' })).toBeTruthy();
    expect(within(detail).getByText('Not allowed')).toBeTruthy();
  });

  it('lets a too-heavy edit model download once its licence is ticked, as its title says (D2-03)', async () => {
    const user = userEvent.setup();
    const download = vi.fn(async () => {});
    const tooHeavy = {
      model_id: 'flux3_image_klein_q4_k_m',
      device: 'cpu',
      plan: null,
      automatic: false,
      reason: 'too_heavy',
      message: 'Needs more memory than this computer has.',
      required_bytes: 20 * 1024 ** 3,
      available_ram: 4 * 1024 ** 3,
      available_gpu: 0,
      missing_bytes: 16 * 1024 ** 3,
      ceiling: 0,
      smaller_size: null,
      sizes: [],
    };
    renderLibrary(undefined, {}, { download, editPreviews: [tooHeavy] });
    await user.click(screen.getByRole('button', { name: /^Edit with a prompt/ }));
    const more = screen.queryByRole('button', { name: /^Show \d+ more/ });
    if (more) await user.click(more);
    await user.click(screen.getByRole('button', { name: /^FLUX\.3 Image Klein/ }));
    const detail = screen.getByLabelText('Model details');
    const downloadBtn = within(detail).getByRole('button', {
      name: /^Download /,
    }) as HTMLButtonElement;
    expect(downloadBtn.title).toBe(
      'Too heavy for this computer. You can still download it, for example to move it to another one.',
    );
    expect(downloadBtn.disabled).toBe(true);
    // Fix is a plan-line button: the library does not send the user to it (D2-10).
    expect(detail.textContent).not.toContain('Use Fix');
    await user.click(within(detail).getByRole('checkbox', { name: /^I reviewed the FLUX/ }));
    expect(downloadBtn.disabled).toBe(false);
    await user.click(downloadBtn);
    expect(download).toHaveBeenCalledWith(
      expect.objectContaining({ model_id: 'flux3_image_klein_q4_k_m' }),
      true,
    );
  });

  it('keeps focus in the details after Remove, on the Download that replaces it (D2-17)', async () => {
    const user = userEvent.setup();
    let update: (snapshot: AppSnapshot) => void = () => {};
    const remove = vi.fn(async () => {
      const next = structuredClone(view.snapshot);
      for (const model of next.catalog.models) {
        if (model.model_id === 'span_photo_x4') model.installed = false;
      }
      update(next);
    });
    const view = renderLibrary(
      (snapshot) => {
        for (const model of snapshot.catalog.models) {
          if (model.model_id === 'span_photo_x4') model.installed = true;
        }
      },
      {},
      { remove },
    );
    update = (snapshot) => void view.rerender({ snapshot, settings: snapshot.settings });
    await user.click(screen.getByRole('button', { name: /^Installed/ }));
    await user.click(screen.getByRole('button', { name: /^SPAN ×4 NomosUni/ }));
    const detail = screen.getByLabelText('Model details');
    await user.click(within(detail).getByRole('button', { name: 'Remove from this computer' }));
    await user.click(within(detail).getByRole('button', { name: 'Remove' }));
    expect(remove).toHaveBeenCalledTimes(1);
    await waitFor(() =>
      expect((document.activeElement as HTMLElement | null)?.textContent ?? '').toMatch(
        /^\s*Download/,
      ),
    );
    expect(detail.contains(document.activeElement)).toBe(true);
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

  it('shows Lightning 4-step mode checkbox under Qwen and not under FLUX.2 klein, with no separate list row', async () => {
    const user = userEvent.setup();
    renderLibrary((snapshot) => mac(snapshot));
    await open(user);
    const list = within(screen.getByLabelText('Models'));
    // One row per model family — no separate Lightning row in the Edit list.
    expect(list.queryByRole('button', { name: /^Lightning 4-step/ })).toBeNull();
    expect(list.getByRole('button', { name: /^Qwen Image Edit 2511/ })).toBeTruthy();
    expect(list.getByRole('button', { name: /^FLUX\.2 klein 4B/ })).toBeTruthy();

    await user.click(list.getByRole('button', { name: /^Qwen Image Edit 2511/ }));
    let detail = screen.getByLabelText('Model details');
    expect(within(detail).getByText('Lightning 4-step mode')).toBeTruthy();
    expect(within(detail).getByText('Lightning LoRA')).toBeTruthy();
    expect(within(detail).getByRole('checkbox')).toBeTruthy();

    await user.click(list.getByRole('button', { name: /^FLUX\.2 klein 4B/ }));
    detail = screen.getByLabelText('Model details');
    expect(within(detail).queryByText('Lightning 4-step mode')).toBeNull();
  });

  it('does not show the Lightning 4-step mode card when the engine lacks the feature', async () => {
    const user = userEvent.setup();
    renderLibrary((snapshot) => {
      mac(snapshot);
      snapshot.engine!.features = ['image_edit'];
    });
    await open(user);
    await user.click(screen.getByRole('button', { name: /^Qwen Image Edit 2511/ }));
    const detail = screen.getByLabelText('Model details');
    expect(within(detail).queryByText('Lightning 4-step mode')).toBeNull();
  });

  it('shows Qwen Compact as fitting, with its warning line and fit text', async () => {
    const user = userEvent.setup();
    renderLibrary((snapshot) => mac(snapshot));
    await open(user);
    await user.click(screen.getByRole('button', { name: /^Qwen Image Edit 2511/ }));
    const detail = screen.getByLabelText('Model details');
    expect(detail.textContent).toContain(
      'Needs most of the memory · this Mac has 16 GB of unified memory',
    );
  });

  it('says what an Edit time is for in plain words: this Mac, not its memory (GUI check 18 Dec)', async () => {
    const user = userEvent.setup();
    renderLibrary((snapshot) => mac(snapshot));
    await open(user);
    await user.click(screen.getByRole('button', { name: /^Qwen Image Edit 2511/ }));
    const basis = screen.getByLabelText('Model details').querySelector('.time-basis');
    expect(basis?.textContent).toBe('A rough estimate for this Mac.');
  });

  it('lists Small beside Compact in Qwen Quantisations boxes with its own badge and memory need', async () => {
    const user = userEvent.setup();
    renderLibrary((snapshot) => mac(snapshot));
    await open(user);
    await user.click(screen.getByRole('button', { name: /^Qwen Image Edit 2511/ }));
    const detail = screen.getByLabelText('Model details');
    const quantisations = within(detail).getByRole('list', { name: 'Sizes of this model' });
    const smallBox = within(quantisations).getByRole('button', { name: /^Small, Q2_K mix/ });
    expect(smallBox.textContent).toContain('graphics card 8 GB+ · Mac 16 GB+');
    await user.click(smallBox);
    expect(within(detail).getByRole('heading', { name: 'Qwen Image Edit 2511' })).toBeTruthy();
    expect(smallBox.getAttribute('aria-current')).toBe('true');
    expect(detail.textContent).toContain('Apache-2.0');
    expect(within(detail).getByText('16 GB memory')).toBeTruthy();
  });

  it('toggles Lightning 4-step mode via checkbox and offers inline add-on download', async () => {
    const user = userEvent.setup();
    const setEditSpeed = vi.fn();
    renderLibrary((snapshot) => mac(snapshot), {}, { setEditSpeed });
    await open(user);
    await user.click(screen.getByRole('button', { name: /^Qwen Image Edit 2511/ }));
    const detail = screen.getByLabelText('Model details');
    const checkbox = within(detail).getByRole('checkbox') as HTMLInputElement;
    expect(checkbox.checked).toBe(true);
    expect(within(detail).getByText('850 MB')).toBeTruthy();
    expect(within(detail).getByRole('button', { name: 'Download 850 MB' })).toBeTruthy();
    await user.click(checkbox);
    expect(setEditSpeed).toHaveBeenCalledWith('full');
  });

  it('installed: offers inline Remove add-on in Qwen details and warns under Installed while Lightning applies', async () => {
    const user = userEvent.setup();
    const quick = renderLibrary((snapshot) => mac(snapshot, true, 'lightning'));
    await open(user);
    await user.click(screen.getByRole('button', { name: /^Qwen Image Edit 2511/ }));
    let detail = screen.getByLabelText('Model details');
    expect(within(detail).getByText('✓ Installed')).toBeTruthy();
    expect(within(detail).getByRole('button', { name: 'Remove add-on' })).toBeTruthy();
    expect(quick.snapshot.edit.addons![0].model_id).toBe(LIGHTNING_ID);

    // Selecting the add-on directly under Installed still shows its full detail + Lightning warning.
    await user.click(screen.getByRole('button', { name: /^Installed/ }));
    await user.click(screen.getByRole('button', { name: /^Lightning 4-step/ }));
    detail = screen.getByLabelText('Model details');
    expect(within(detail).getByText('✓ Installed · integrity checked before use')).toBeTruthy();
    expect(within(detail).getByRole('button', { name: 'Remove from this computer' })).toBeTruthy();
    expect(
      within(detail).getByText(
        'Lightning uses this file. Removing it means downloading 850 MB again.',
      ),
    ).toBeTruthy();
    cleanup();
    renderLibrary((snapshot) => mac(snapshot, true, 'full'));
    await user.click(screen.getByRole('button', { name: /^Installed/ }));
    await user.click(screen.getByRole('button', { name: /^Lightning 4-step/ }));
    detail = screen.getByLabelText('Model details');
    expect(within(detail).getByRole('button', { name: 'Remove from this computer' })).toBeTruthy();
    expect(within(detail).queryByText(/^Lightning uses this file/)).toBeNull();
  });

  it('lists it under Installed when installed, with its role', async () => {
    const user = userEvent.setup();
    renderLibrary((snapshot) => mac(snapshot, true));
    await user.click(screen.getByRole('button', { name: /^Installed/ }));
    const row = screen.getByRole('button', { name: /^Lightning 4-step/ });
    expect(row.textContent?.replace(/\s+/g, ' ')).toContain(
      'Lightning 4-step Edit with a prompt · Lightning add-on',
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

describe('Mage-Flow-Edit-Turbo on a PC', () => {
  /** A Windows or Linux computer with a dedicated card (8 GB) and this much memory. */
  function pc(snapshot: AppSnapshot, ramGb: number) {
    snapshot.capabilities.devices = [
      {
        id: 'cuda:0',
        type: 'cuda',
        name: 'NVIDIA GeForce RTX',
        total_memory: 8 * 1024 ** 3,
        free_memory: 7 * 1024 ** 3,
        supports_fp16: true,
        is_integrated: false,
        recommended_tile_sizes: [256],
      },
    ];
    snapshot.capabilities.system_ram_total = ramGb * 1024 ** 3;
    snapshot.settings.device_id = 'cuda:0';
    snapshot.settings.edit_model_id = 'mage_flow_edit_turbo_q6_k';
    snapshot.engine = {
      protocol_version: 1,
      minimum_protocol_version: 1,
      engine_id: 'test',
      engine_version: '0.7.0',
      features: ['image_edit', 'edit_placement', 'edit_expert'],
      model_formats: [],
      video_engines: [],
    };
  }
  const text = (node: Element) => node.textContent?.replace(/\s+/g, ' ').trim() ?? '';

  it('says CPU only, needs system memory and is judged by it, not by the card', async () => {
    const user = userEvent.setup();
    renderLibrary((snapshot) => pc(snapshot, 16));
    await user.click(screen.getByRole('button', { name: /^Edit with a prompt/ }));
    const row = screen.getByRole('button', { name: /^Mage-Flow-Edit-Turbo/ });
    expect(text(row)).toContain('4-step editor (CPU only)');
    expect(text(row)).not.toContain('GPU memory');
    await user.click(row);
    const detail = screen.getByLabelText('Model details');
    const facts = within(detail)
      .getAllByRole('definition')
      .map((node) => node.textContent);
    expect(facts).toContain('10 GB memory');
    expect(facts).toContain('stable-diffusion.cpp · CPU');
    expect(text(detail)).toContain('Fits this computer · this computer has 16 GB of memory');
  });

  it('has one size, so its description says nothing about smaller sizes', async () => {
    const user = userEvent.setup();
    renderLibrary((snapshot) => pc(snapshot, 16));
    await user.click(screen.getByRole('button', { name: /^Edit with a prompt/ }));
    await user.click(screen.getByRole('button', { name: /^Mage-Flow-Edit-Turbo/ }));
    const description = text(screen.getByLabelText('Model details'));
    expect(description).toContain('4-step editor (CPU only).');
    expect(description).not.toContain('smaller sizes download faster');
  });

  it('calls it too heavy when the system memory is short, whatever the card holds', async () => {
    const user = userEvent.setup();
    renderLibrary((snapshot) => pc(snapshot, 8));
    await user.click(screen.getByRole('button', { name: /^Edit with a prompt/ }));
    await user.click(
      screen.getByRole('button', { name: /^Show \d+ more models? that needs? more memory/ }),
    );
    const row = screen.getByRole('button', { name: /^Mage-Flow-Edit-Turbo/ });
    await user.click(row);
    expect(text(screen.getByLabelText('Model details'))).toContain(
      'Too heavy for this computer · this computer has 8 GB of memory',
    );
  });

  it('keeps over-minimum edit models selectable in the library when enabled and labels sizes Larger than this GPU or Too heavy', async () => {
    const setupCard = (snapshot: AppSnapshot, allowOverMinimum: boolean, ramGb = 16) => {
      pc(snapshot, ramGb);
      snapshot.capabilities.devices[0].total_memory = 4 * 1024 ** 3;
      snapshot.capabilities.devices[0].free_memory = Math.round(3.5 * 1024 ** 3);
      snapshot.settings.edit_model_id = 'flux2_klein_4b_q4_0';
      snapshot.settings.edit_allow_over_minimum = allowOverMinimum;
    };

    const user = userEvent.setup();
    renderLibrary((snapshot) => setupCard(snapshot, false, 32), { slot: 'edit', task: 'edit' });
    await user.click(screen.getByRole('button', { name: /^Edit with a prompt/ }));
    await user.click(
      screen.getByRole('button', { name: /^Show \d+ more models? that needs? more memory/ }),
    );
    await user.click(screen.getByRole('button', { name: /^Qwen Image Edit 2511/ }));
    expect(
      (screen.getByRole('button', { name: 'Use for this job' }) as HTMLButtonElement).disabled,
    ).toBe(true);

    cleanup();
    renderLibrary((snapshot) => setupCard(snapshot, true, 16), { slot: 'edit', task: 'edit' });
    await user.click(screen.getByRole('button', { name: /^Edit with a prompt/ }));
    await user.click(screen.getByRole('button', { name: /^Qwen Image Edit 2511/ }));
    const detail = screen.getByLabelText('Model details');
    expect(detail.querySelector('.fit')?.textContent?.replace(/\s+/g, ' ').trim()).toBe(
      'Larger than this GPU · needs 8 GB of GPU memory, the card has 4 GB',
    );
    const quantisations = within(detail).getByRole('list', { name: 'Sizes of this model' });
    const q2Btn = within(quantisations).getByRole('button', { name: /Q2_K,/ });
    expect(q2Btn.textContent).toContain('Larger than this GPU');
    expect(q2Btn.classList.contains('heavy')).toBe(false);
    const q4Btn = within(quantisations).getByRole('button', { name: /Q4_K_M,/ });
    expect(q4Btn.textContent).toContain('Too heavy');
    expect(q4Btn.classList.contains('heavy')).toBe(true);
    expect(
      (within(detail).getByRole('button', { name: 'Use for this job' }) as HTMLButtonElement)
        .disabled,
    ).toBe(false);

    await user.click(q4Btn);
    expect(
      (within(detail).getByRole('button', { name: 'Use for this job' }) as HTMLButtonElement)
        .disabled,
    ).toBe(true);

    cleanup();
    renderLibrary(
      (snapshot) => {
        setupCard(snapshot, true, 16);
        snapshot.capabilities.system_ram_available = Math.round(5.9 * 1024 ** 3);
      },
      { slot: 'edit', task: 'edit' },
    );
    await user.click(screen.getByRole('button', { name: /^Edit with a prompt/ }));
    await user.click(screen.getByRole('button', { name: /^Qwen Image Edit 2511/ }));
    expect(
      screen
        .getByLabelText('Model details')
        .querySelector('.fit')
        ?.textContent?.replace(/\s+/g, ' ')
        .trim(),
    ).toBe('Larger than this GPU · about 5 GB of system memory free right now');
  });

  it('says no "free right now" while a job runs, only what the computer has', async () => {
    const user = userEvent.setup();
    renderLibrary(
      (snapshot) => {
        pc(snapshot, 16);
        snapshot.capabilities.system_ram_available = Math.round(8.9 * 1024 ** 3);
      },
      {},
      { busy: true },
    );
    await user.click(screen.getByRole('button', { name: /^Edit with a prompt/ }));
    await user.click(screen.getByRole('button', { name: /^Mage-Flow-Edit-Turbo/ }));
    const detail = screen.getByLabelText('Model details');
    expect(text(detail)).not.toContain('free right now');
    expect(text(detail)).toContain('Fits this computer');
  });

  it('shows Fits this computer with rounded-down free memory when available RAM is short for Mage-Flow', async () => {
    const user = userEvent.setup();
    renderLibrary((snapshot) => {
      pc(snapshot, 16);
      snapshot.capabilities.system_ram_available = Math.round(8.9 * 1024 ** 3);
    });
    await user.click(screen.getByRole('button', { name: /^Edit with a prompt/ }));
    await user.click(screen.getByRole('button', { name: /^Mage-Flow-Edit-Turbo/ }));
    const detail = screen.getByLabelText('Model details');
    const fitEl = detail.querySelector('.fit');
    expect(fitEl?.querySelector('i')?.classList.contains('warn')).toBe(true);
    expect(text(detail)).toContain(
      'Fits this computer · needs about 9 GB of system memory, about 8 GB free right now',
    );
  });

  it('keeps a 29B-class custom model blocked on a 4 GB / 16 GB PC even with over-minimum enabled', async () => {
    const user = userEvent.setup();
    renderLibrary(
      (snapshot) => {
        pc(snapshot, 16);
        snapshot.capabilities.devices[0].total_memory = 4 * 1024 ** 3;
        snapshot.capabilities.devices[0].free_memory = Math.round(3.5 * 1024 ** 3);
        snapshot.settings.edit_allow_over_minimum = true;
        snapshot.settings.edit_model_id = '__custom__';
        snapshot.edit.custom_model = {
          model_id: '__custom__',
          name: 'Your edit model',
          family: 'qwen-image-2.1',
          quantization: 'Custom',
          files: [
            {
              role: 'diffusion',
              filename: 'diffusion',
              size_bytes: 14 * 1024 ** 3,
              sha256: '',
              download_url: '',
            },
            {
              role: 'text_encoder',
              filename: 'text_encoder',
              size_bytes: 5 * 1024 ** 3,
              sha256: '',
              download_url: '',
            },
            {
              role: 'vision',
              filename: 'vision',
              size_bytes: 1024 ** 3,
              sha256: '',
              download_url: '',
            },
            {
              role: 'vae',
              filename: 'vae',
              size_bytes: 256 * 1024 ** 2,
              sha256: '',
              download_url: '',
            },
          ],
          min_unified_memory_gb: 32,
          min_vram_gb: 20,
          default_steps: 40,
          cfg_scale: 6,
          license_name: 'Your own file',
          license_url: '',
          source_url: '',
          terms_acceptance_required: false,
          automated_download_allowed: false,
          installed: true,
          total_size_bytes: 20 * 1024 ** 3 + 256 * 1024 ** 2,
        };
      },
      { slot: 'edit', task: 'edit' },
    );
    await user.click(screen.getByRole('button', { name: /^Edit with a prompt/ }));
    await user.click(screen.getByRole('button', { name: /^Qwen Image 2\.1\s*Custom/ }));
    const detail = screen.getByLabelText('Model details');
    expect(text(detail)).toContain(
      'Too heavy for this computer · this computer has 16 GB of memory (needs about 21 GB of system memory)',
    );
    expect(
      (within(detail).getByRole('button', { name: 'Use for this job' }) as HTMLButtonElement)
        .disabled,
    ).toBe(true);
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

  it('ends the fix group with Reflections · Labs and a unified WindowSeat family row', async () => {
    const user = userEvent.setup();
    renderLibrary((snapshot) => card(snapshot));
    await open(user, FIX);
    const nodes = [...document.querySelectorAll('.list-head, .row')];
    const entries = nodes.map(text);
    const head = entries.findIndex((entry) => entry.startsWith('Reflections · Labs'));
    const nextHead = nodes.findIndex(
      (node, index) => index > head && node.classList.contains('list-head'),
    );
    expect(entries[head]).toBe(
      'Reflections · LabsRemoves reflections from photos taken through glass',
    );
    const rows = entries.slice(head + 1, nextHead === -1 ? undefined : nextHead);
    expect(rows).toHaveLength(1);
    // One row, no chips: the size count, and the download and state of one size.
    expect(rows[0]).toContain('WindowSeat3 sizes');
    expect(rows[0]).not.toContain('–');
    expect(rows[0]).toMatch(/\d GB ?Not downloaded$/);
    expect(rows[0]).not.toContain('Pick quantisation');
  });

  it('counts the unified family in the group, and lists none without the feature', async () => {
    const count = () => screen.getByRole('button', { name: FIX }).textContent!;
    renderLibrary((snapshot) => card(snapshot, { feature: false }));
    const without = Number(/(\d+)\s*$/.exec(count())![1]);
    cleanup();
    renderLibrary((snapshot) => card(snapshot));
    expect(Number(/(\d+)\s*$/.exec(count())![1])).toBe(without + 1);
    cleanup();
    const user = userEvent.setup();
    renderLibrary((snapshot) => card(snapshot, { feature: false }));
    await open(user, FIX);
    expect(screen.queryByRole('button', { name: /^WindowSeat/ })).toBeNull();
    expect(document.body.textContent).not.toContain('WindowSeat');
  });

  it('on a Mac lists Small and Medium memory needs in Quantisations and marks Large too heavy', async () => {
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
    await user.click(screen.getByRole('button', { name: /^WindowSeat/ }));
    const detail = screen.getByLabelText('Model details');
    const quantisations = within(detail).getByRole('list', { name: 'Sizes of this model' });
    expect(within(quantisations).getByRole('button', { name: /^Small, Q2/ }).textContent).toContain(
      'graphics card 8 GB+ · Mac 16 GB+',
    );
    expect(
      within(quantisations).getByRole('button', { name: /^Medium, Q3/ }).textContent,
    ).toContain('graphics card 12 GB+ · Mac 16 GB+');
    const largeBtn = within(quantisations).getByRole('button', { name: /^Large, Q4/ });
    expect(largeBtn.textContent).toContain('Too heavy');
    await user.click(largeBtn);
    const facts = within(detail)
      .getAllByRole('definition')
      .map((node) => node.textContent);
    expect(facts.slice(0, 2)).toEqual(['13.5 GB', 'Not on a Mac']);
  });

  it('lists no size under Edit with a prompt', async () => {
    const user = userEvent.setup();
    renderLibrary((snapshot) => card(snapshot));
    await open(user, /^Edit with a prompt/);
    expect(document.body.textContent).not.toContain('WindowSeat');
  });

  it('a size that does not fit stays listed in Quantisations and says what it needs', async () => {
    const user = userEvent.setup();
    renderLibrary((snapshot) => {
      card(snapshot);
      snapshot.capabilities.devices[0].total_memory = 6 * 1024 ** 3;
    });
    await open(user, FIX);
    await user.click(screen.getByRole('button', { name: /^WindowSeat/ }));
    const detail = screen.getByLabelText('Model details');
    const quantisations = within(detail).getByRole('list', {
      name: 'Sizes of this model',
    });
    const largeBtn = within(quantisations).getByRole('button', { name: /^Large, Q4/ });
    expect(largeBtn.textContent).toContain('graphics card 16 GB+');
    expect(largeBtn.textContent).toContain('Too heavy');
  });

  it('details have the head, the text and Download, and no Use for this job or Largest edit', async () => {
    const user = userEvent.setup();
    const { openLicense, openSource } = renderLibrary((snapshot) => card(snapshot));
    await open(user, FIX);
    await user.click(screen.getByRole('button', { name: /^WindowSeat/ }));
    const detail = screen.getByLabelText('Model details');
    const quantisations = within(detail).getByRole('list', { name: 'Sizes of this model' });
    await user.click(within(quantisations).getByRole('button', { name: /^Large, Q4/ }));
    expect(within(detail).getByRole('heading', { name: 'WindowSeat' })).toBeTruthy();
    expect(within(detail).getByText('Removes reflections · 3 files')).toBeTruthy();
    expect(within(detail).getByText('Labs')).toBeTruthy();
    expect(
      text(within(detail).getByText(/^Removes reflections from photos taken through glass,/)),
    ).toBe(
      'Removes reflections from photos taken through glass, for the Reflections fix. WindowSeat is an add-on by its authors for Qwen Image Edit 2509; LocalSR merged the two and made three sizes of the result. It works without a prompt. Small may remove strong reflections only partly.',
    );
    const factsEl = detail.querySelector('.facts') as HTMLElement;
    expect(within(factsEl).getByText('13.5 GB')).toBeTruthy();
    expect(within(factsEl).getByText('16 GB GPU memory')).toBeTruthy();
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
    const row = screen.getByRole('button', { name: /^WindowSeat/ });
    expect(text(row)).toContain('Chosen');
    expect(text(row)).toContain('Installed');
    await user.click(row);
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
    const row = screen.getByRole('button', { name: /^WindowSeat/ });
    expect(text(row)).not.toContain('Chosen');
    await user.click(row);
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
  /** A 12 GB graphics card; the engine lists Kandinsky ImageSR unless `feature` is false, and
   * Flash (Labs) only with `flash` (its switch on), else the marker that the switch exists. */
  function card(
    snapshot: AppSnapshot,
    options: {
      feature?: boolean;
      flash?: boolean;
      installed?: string[];
      chosen?: string;
      vramGb?: number;
    } = {},
  ) {
    snapshot.capabilities.devices = [
      {
        id: 'cuda:0',
        type: 'cuda',
        name: 'GeForce RTX',
        total_memory: (options.vramGb ?? 12) * 1024 ** 3,
        free_memory: ((options.vramGb ?? 12) - 1) * 1024 ** 3,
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
      features:
        options.feature === false
          ? ['image']
          : [
              'image',
              'image_kandinsky_sr',
              options.flash ? 'image_kandinsky_sr_flash' : 'image_kandinsky_sr_flash_labs',
            ],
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

  it('lists Kandinsky under For this job and Upscale photos (even when opened from Edit), and counts the family', async () => {
    const user = userEvent.setup();
    renderLibrary((snapshot) => card(snapshot), { slot: 'primary' });
    const rowsAfterHead = () => {
      const head = screen.getByText('Generative · Labs').closest('.list-head')!;
      const rows: string[] = [];
      for (
        let node = head.nextElementSibling;
        node && !node.classList.contains('list-head');
        node = node.nextElementSibling
      ) {
        rows.push(node.querySelector('.name')?.textContent ?? '');
      }
      return rows;
    };
    // The AMD-only INT8 is left out on this NVIDIA card: two sizes. Flash (Labs) stays out
    // while its switch in Settings › Labs is off.
    expect(rowsAfterHead()).toEqual(['Kandinsky ImageSR 2.02 sizes']);
    const withRows = counts();
    cleanup();
    renderLibrary((snapshot) => card(snapshot, { flash: true }), { slot: 'primary' });
    // With the switch on, Flash is a row of its own family.
    expect(rowsAfterHead()).toEqual([
      'Kandinsky ImageSR 2.02 sizes',
      'Kandinsky ImageSR 2.0 Flash Q8',
    ]);
    const flashRow = screen.getByRole('button', { name: /^Kandinsky ImageSR 2\.0 Flash/ });
    expect(text(flashRow)).toContain('Labs');
    const withFlash = counts();
    expect(withFlash['For this job']).toBe(withRows['For this job'] + 1);
    expect(withFlash['Upscale photos']).toBe(withRows['Upscale photos'] + 1);
    cleanup();
    renderLibrary((snapshot) => card(snapshot, { feature: false }), { slot: 'primary' });
    const without = counts();
    expect(withRows['For this job']).toBe(without['For this job'] + 1);
    expect(withRows['Upscale photos']).toBe(without['Upscale photos'] + 1);
    expect(screen.queryByText('Generative · Labs')).toBeNull();
    await user.click(screen.getByRole('button', { name: /^Upscale photos/ }));
    expect(screen.queryByRole('button', { name: /^Kandinsky/ })).toBeNull();
    cleanup();
    // Even when opened from Edit, clicking Upscale photos still shows Kandinsky ImageSR 2.0!
    renderLibrary((snapshot) => card(snapshot), { task: 'edit', slot: 'edit' });
    await user.click(screen.getByRole('button', { name: /^Upscale photos/ }));
    expect(screen.getByText('Generative · Labs')).toBeTruthy();
    // Flash stays out while its Labs switch is off.
    expect(screen.getAllByRole('button', { name: /^Kandinsky ImageSR 2\.0/ })).toHaveLength(1);
  });

  it('is not listed in For this job for a video, a fix or Edit', () => {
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

  it('tags a variant the card cannot hold in Quantisations and disables Use for this job', async () => {
    const user = userEvent.setup();
    renderLibrary((snapshot) => card(snapshot), { slot: 'primary' });
    const row = screen.getByRole('button', { name: /^Kandinsky ImageSR 2\.0(?! Flash)/ });
    await user.click(row);
    const detail = screen.getByLabelText('Model details');
    const quantisations = within(detail).getByRole('list', { name: 'Sizes of this model' });
    const bf16 = within(quantisations).getByRole('button', { name: /^Full detail, BF16/ });
    expect(bf16.textContent).toContain('graphics card 16 GB+ · Mac 24 GB+');
    await user.click(bf16);
    expect(text(detail)).toContain('needs 16 GB of GPU memory. This GPU has 12 GB.');
    expect(
      (within(detail).getByRole('button', { name: 'Use for this job' }) as HTMLButtonElement)
        .disabled,
    ).toBe(true);
  });

  it('shows the facts, Creativity example stops, the licences of both parts and two files, and no video lines', async () => {
    const user = userEvent.setup();
    const { openLicense } = renderLibrary((snapshot) => card(snapshot), { slot: 'primary' });
    await user.click(screen.getByRole('button', { name: /^Kandinsky ImageSR 2\.0(?! Flash)/ }));
    const detail = screen.getByLabelText('Model details');
    expect(within(detail).getByRole('heading', { name: 'Kandinsky ImageSR 2.0' })).toBeTruthy();
    expect(within(detail).getByText('Labs')).toBeTruthy();
    expect(text(detail)).toContain('Kandinsky Lab · 2 files');
    // Creativity slider stops (Original | Faithful | Balanced | Creative) are shown on the example.
    const radios = within(
      within(detail).getByRole('radiogroup', { name: 'Example picture' }),
    ).getAllByRole('radio');
    expect(radios.map((radio) => radio.textContent)).toEqual([
      'Original',
      'Faithful',
      'Balanced',
      'Creative',
    ]);
    for (const [name, value] of [
      ['Download', '4.4 GB'],
      ['Needs', '4 GB GPU memory'],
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
    const row = screen.getByRole('button', { name: /^Kandinsky ImageSR 2\.0(?! Flash)/ });
    expect(within(row).getByText('Chosen')).toBeTruthy();
    expect(row.getAttribute('aria-pressed')).toBe('true');
    expect(screen.getByRole('heading', { name: 'Kandinsky ImageSR 2.0' })).toBeTruthy();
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
        ...(snapshot.catalog.audio_models ?? []),
        // Kandinsky ImageSR comes as a photo bundle, Reflections as a step's bundle.
        ...(snapshot.catalog.photo_models ?? []),
        ...snapshot.edit.models,
        ...(snapshot.edit.addons ?? []),
        ...(snapshot.edit.step_models ?? []),
      ].map((model) => model.model_id),
    );
    const files = new Set(
      EXAMPLES.flatMap((example) => [
        example.before,
        example.after,
        ...(example.whole ? [example.whole.before, example.whole.after] : []),
        ...(example.variants?.map((variant) => variant.after) ?? []),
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

  it("shows the model's own example with its caption, and Original swaps the file", async () => {
    const user = userEvent.setup();
    renderLibrary(undefined, { select: 'denoise_realplksr_1x' });
    const detail = screen.getByLabelText('Model details');
    const picture = within(detail).getByRole('img', { name: /noisy photo/ });
    const after = picture.getAttribute('src');
    expect(within(detail).getByText('Example · Noise')).toBeTruthy();
    const group = within(detail).getByRole('radiogroup', { name: 'Example picture' });
    expect(within(group).getByRole('radio', { name: 'Result' }).getAttribute('aria-checked')).toBe(
      'true',
    );
    await user.click(within(group).getByRole('radio', { name: 'Original' }));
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

  it('gives every model of the demo catalog a picture, a borrowed one, or none for a reason', () => {
    const snapshot = demoSnapshot();
    const standIns = [
      ...comingSoon(snapshot.catalog.models),
      ...comingSoon(snapshot.catalog.video_models),
      ...comingSoon(snapshot.catalog.interpolation_models),
      ...comingSoon(snapshot.catalog.audio_models ?? []),
      ...comingSoon(snapshot.catalog.photo_models ?? []),
      ...comingSoon(snapshot.edit.models),
      ...comingSoon(snapshot.edit.addons ?? []),
      ...comingSoon(snapshot.edit.step_models ?? []),
    ];
    expect(standIns.length).toBeGreaterThan(0);
    for (const standIn of standIns) {
      expect(EXAMPLES.some((example) => example.model_id === standIn.model_id)).toBe(false);
    }
    const models = [
      ...available(snapshot.catalog.models).map(
        (model) => [model.model_id, subjectOfCatalog(model)] as const,
      ),
      ...[
        ...available(snapshot.catalog.video_models),
        ...available(snapshot.catalog.interpolation_models),
        ...available(snapshot.catalog.audio_models ?? []),
        ...available(snapshot.catalog.photo_models ?? []),
      ].map((model) => [model.model_id, subjectOfVideo(model)] as const),
      ...[
        ...available(snapshot.edit.models),
        ...available(snapshot.edit.addons ?? []),
        ...available(snapshot.edit.step_models ?? []),
      ].map((model) => [model.model_id, subjectOfEdit(model)] as const),
    ];
    const pool = models.map(([, subject]) => subject);
    const ownless = models.filter(([id]) => !EXAMPLES.some((example) => example.model_id === id));
    // Every heavy model has its own picture now. What is left lacks one for a reason.
    expect(ownless.map(([id]) => id).sort()).toEqual([
      'deepfilternet3', // audio: nothing to show
      'dpdfnet8_48khz_hr', // audio
      'flux2_klein_4b_expand', // Labs add-on: no picture of its own
      'flux3_image_klein_q8_0', // borrows Q4_K_M's picture
      'kandinsky_5_i2i_lite_int8', // new 0.8.0 Labs Kandinsky 5.0 I2I Lite: no own picture yet
      'kandinsky_imagesr_2_bf16', // borrows Q8's picture
      'kandinsky_imagesr_2_flash_q8', // new Flash Labs model: no own picture yet
      'kandinsky_imagesr_2_int8', // borrows Q8's picture
      'kandinsky_vsr_2_q8', // the benchmark clip is local and no example is bundled
      'localsr_anime_x4_v1', // new 0.7.0 domain model: no own picture yet
      'localsr_diagnosis_v2', // photo check: scores nine crops, makes no picture
      'localsr_illustration_x4_v1',
      'nafnet_reds_deblur', // borrows the Blur fix's picture until it has its own
      'qwen_edit_2511_q5_k_m', // borrow the nearest Qwen size's
      'qwen_edit_2511_q6_k',
      'qwen_edit_2511_q8_0',
      'qwen_edit_2511_small', // the same picture as Compact (Q2_K), its nearest size
      'rawdenoise_treenet', // RAW example input
      'rawdenoise_treenet_xtrans', // RAW example input
      'seedvr2_7b_q4', // made on a large GPU; none yet, and none borrowed
      'seedvr2_7b_sharp_q4',
      'seedvr2_recover_3b_q4', // new Labs Recover: the blind-test scans are not ours to ship
      'steppe_2_1_recursive_100m', // Labs Steppe 2.1 Recursive: no bundled example picture yet
      'steppe_2_1_recursive_20m',
      'steppe_2_1_recursive_500m',
      'vosr_2', // the VOSR benchmark pictures live outside the app
    ]);
    const choices = new Map(
      ownless.map(([id, subject]) => [id, exampleChoice(subject, pool)] as const),
    );
    expect(
      [...choices]
        .filter(([, choice]) => !choice)
        .map(([id]) => id)
        .sort(),
    ).toEqual([
      'deepfilternet3',
      'dpdfnet8_48khz_hr',
      'kandinsky_5_i2i_lite_int8',
      'kandinsky_imagesr_2_flash_q8',
      'kandinsky_vsr_2_q8',
      'localsr_anime_x4_v1',
      'localsr_diagnosis_v2',
      'localsr_illustration_x4_v1',
      'rawdenoise_treenet',
      'rawdenoise_treenet_xtrans',
      'seedvr2_7b_q4',
      'seedvr2_7b_sharp_q4',
      'steppe_2_1_recursive_100m',
      'steppe_2_1_recursive_20m',
      'steppe_2_1_recursive_500m',
      'vosr_2',
    ]);
    for (const id of [
      'flux3_image_klein_q8_0',
      'kandinsky_imagesr_2_bf16',
      'qwen_edit_2511_q5_k_m',
      'qwen_edit_2511_q6_k',
      'qwen_edit_2511_q8_0',
      'qwen_edit_2511_small',
    ]) {
      expect(choices.get(id)).toMatchObject({ borrowed: true, via: 'family' });
    }
    expect(choices.get('qwen_edit_2511_small')!.example.model_id).toBe('qwen_edit_2511_q2_k');
    expect(choices.get('kandinsky_imagesr_2_bf16')!.example.model_id).toBe(
      'kandinsky_imagesr_2_q8',
    );
    expect(choices.get('nafnet_reds_deblur')).toMatchObject({ borrowed: true, via: 'fix' });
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
    ).toEqual(['Original', 'Small', 'Large']);
    const small = within(detail).getByRole('img').getAttribute('src');
    await user.click(within(group).getByRole('radio', { name: 'Large' }));
    const large = within(detail).getByRole('img').getAttribute('src');
    expect(large).not.toBe(small);
    expect(large).toContain('hat-l-x4-imagenet-after');
    await user.click(within(group).getByRole('radio', { name: 'Original' }));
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
    await user.click(
      within(screen.getByLabelText('Models')).getByRole('button', { name: /HAT-L ×4/ }),
    );
    // HAT-L shows its own picture (second segment); the third flips to Small.
    expect(
      within(detail)
        .getAllByRole('radio')
        .map((radio) => radio.textContent),
    ).toEqual(['Original', 'Large', 'Small']);
    await user.click(screen.getByRole('button', { name: /^SwinIR/ }));
    const radios = within(detail).getAllByRole('radio');
    expect(radios.map((radio) => radio.textContent)).toEqual(['Original', 'Result']);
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
    await user.click(within(detail).getByRole('radio', { name: 'Original' }));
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
    await userEvent.setup().click(within(detail).getByRole('radio', { name: 'Original' }));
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

  it("names a one-size model's example Result on the switch and the badge, not its full name (D-03)", () => {
    renderLibrary(undefined, { select: 'denoise_realplksr_1x' });
    const detail = screen.getByLabelText('Model details');
    const group = within(detail).getByRole('radiogroup', { name: 'Example picture' });
    expect(
      within(group)
        .getAllByRole('radio')
        .map((radio) => radio.textContent?.trim()),
    ).toEqual(['Original', 'Result']);
    // The split picture's right badge says Result too, not "RealPLKSR Denoise".
    expect(detail.querySelector('.divider-labels')?.textContent).toContain('Result');
    expect(detail.querySelector('.divider-labels')?.textContent).not.toContain('RealPLKSR');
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

  it('shows each bundled video example and the frame interpolation example', () => {
    const picture = (id: string) => {
      cleanup();
      renderLibrary(undefined, { select: id });
      return screen.getByLabelText('Model details');
    };
    for (const [id, alt] of [
      ['flashvsr_v11', /enlarged 4 times by FlashVSR v1\.1/],
      ['seedvr2_3b', /enlarged 4 times by SeedVR2-3B/],
      ['seedvr2_3b_fp8', /enlarged 4 times by SeedVR2-3B/],
      ['seedvr2_3b_q4', /enlarged 4 times by SeedVR2-3B/],
    ] as const) {
      const detail = picture(id);
      expect(within(detail).getByText('Example · one video frame')).toBeTruthy();
      expect(within(detail).getByRole('img', { name: alt })).toBeTruthy();
      expect(within(detail).getByRole('radiogroup', { name: 'Example picture' })).toBeTruthy();
    }
    const detail = picture('rife_4_26');
    expect(within(detail).getByText('Example · Frame interpolation')).toBeTruthy();
    expect(within(detail).getByRole('img')).toBeTruthy();
    for (const id of ['seedvr2_7b_q4', 'seedvr2_7b_sharp_q4', 'kandinsky_vsr_2_q8']) {
      const none = picture(id);
      expect(within(none).queryByRole('img')).toBeNull();
      expect(within(none).queryByRole('radiogroup', { name: 'Example picture' })).toBeNull();
    }
  });

  it('shows no picture for an audio model', () => {
    for (const id of ['deepfilternet3']) {
      cleanup();
      renderLibrary(undefined, { select: id });
      const detail = screen.getByLabelText('Model details');
      expect(within(detail).getByRole('heading', { level: 3 })).toBeTruthy();
      expect(within(detail).queryByRole('img')).toBeNull();
      expect(within(detail).queryByRole('radiogroup', { name: 'Example picture' })).toBeNull();
    }
  });

  it('shows an edit model its picture with the prompt, and a size without one the nearest size', () => {
    renderLibrary(undefined, { select: 'qwen_edit_2511_q4_k_m' });
    let detail = screen.getByLabelText('Model details');
    expect(within(detail).getByText('Example · “Colour” prompt')).toBeTruthy();
    expect(
      within(detail).getByRole('img', {
        name: /Colour edit prompt with Qwen Image Edit 2511 · Q4_K_M/,
      }),
    ).toBeTruthy();
    // Q5_K_M, Q6_K and Q8_0 have no picture of their own: the nearest size's, named in the caption.
    for (const id of ['qwen_edit_2511_q5_k_m', 'qwen_edit_2511_q6_k']) {
      cleanup();
      renderLibrary(undefined, { select: id });
      detail = screen.getByLabelText('Model details');
      expect(within(detail).getByText('Example made with Balanced · Q4_K_M')).toBeTruthy();
      expect(
        within(detail).getByRole('img', { name: /with Qwen Image Edit 2511 · Q4_K_M/ }),
      ).toBeTruthy();
    }
    cleanup();
    renderLibrary(undefined, { select: 'qwen_edit_2511_q3_k_s' });
    detail = screen.getByLabelText('Model details');
    expect(within(detail).queryByText(/^Example made with/)).toBeNull();
    expect(within(detail).getByText('Example · “Colour” prompt')).toBeTruthy();
  });

  it('shows Prompt for an edit picture only, and flips Lightning against its model', async () => {
    const user = userEvent.setup();
    const prompt = EXAMPLES.find(
      (example) => example.model_id === 'qwen_edit_2511_lightning_4step',
    )!.made.prompt!;
    renderLibrary(undefined, { select: 'qwen_edit_2511_lightning_4step' });
    const detail = screen.getByLabelText('Model details');
    const group = within(detail).getByRole('radiogroup', { name: 'Example picture' });
    expect(
      within(group)
        .getAllByRole('radio')
        .map((radio) => radio.textContent),
    ).toEqual(['Original', '4 steps', '40 steps']);
    expect(within(detail).getByRole('img').getAttribute('src')).toContain(
      'qwen-edit-2511-lightning-4step-after',
    );
    await user.click(within(group).getByRole('radio', { name: '40 steps' }));
    expect(within(detail).getByRole('img').getAttribute('src')).toContain(
      'qwen-edit-2511-q4-k-m-after',
    );
    await user.click(within(detail).getByRole('button', { name: 'About this picture' }));
    expect(within(detail).getByText('Prompt')).toBeTruthy();
    expect(within(detail).getByText(prompt)).toBeTruthy();
    // A picture that is not an edit has no Prompt.
    await user.click(screen.getByRole('button', { name: /^Upscale photos/ }));
    await user.click(
      within(screen.getByLabelText('Models')).getByRole('button', { name: /HAT-S ×4/ }),
    );
    await user.click(
      within(screen.getByLabelText('Model details')).getByRole('button', {
        name: 'About this picture',
      }),
    );
    expect(within(screen.getByLabelText('Model details')).queryByText('Prompt')).toBeNull();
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
    const fixModels = available(snapshot.catalog.models).filter(
      (model) =>
        model.native_scale === 1 &&
        !model.purposes.includes('face') &&
        !model.purposes.some((purpose) =>
          [
            'background',
            'inpaint',
            'lowlight',
            'face_recovery',
            'diagnosis',
            'rawdenoise',
          ].includes(purpose),
        ),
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
    expect(screen.getByRole('button', { name: /^BiRefNet\s*Removes the background/ })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Remove MI-GAN' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Remove BiRefNet' })).toBeTruthy();
  });

  it('a model a waiting job uses cannot be removed, and says why', async () => {
    const user = userEvent.setup();
    renderLibrary((value) => {
      install(value, ['migan', 'birefnet_general', 'fbcnn_color']);
      value.runtime.models_in_queue = ['migan'];
    });
    await user.click(screen.getByRole('button', { name: /^Installed/ }));
    const used = screen.getByRole('button', { name: 'Remove MI-GAN' }) as HTMLButtonElement;
    expect(used.disabled).toBe(true);
    expect(used.title).toBe('A job in the queue uses this model.');
    const other = screen.getByRole('button', { name: 'Remove BiRefNet' }) as HTMLButtonElement;
    expect(other.disabled).toBe(false);
    expect(other.title).toBe('');
    await user.click(screen.getByRole('button', { name: /^MI-GAN\s*Fills wider marks/ }));
    const detail = screen.getByLabelText('Model details');
    const remove = within(detail).getByRole('button', {
      name: 'Remove from this computer',
    }) as HTMLButtonElement;
    expect(remove.disabled).toBe(true);
    expect(remove.title).toBe('A job in the queue uses this model.');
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
    const fixModels = available(snapshot.catalog.models).filter(
      (model) =>
        model.native_scale === 1 &&
        !model.purposes.includes('face') &&
        !model.purposes.some((purpose) =>
          [
            'background',
            'inpaint',
            'lowlight',
            'face_recovery',
            'diagnosis',
            'rawdenoise',
          ].includes(purpose),
        ),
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

  it('credits RawForge and RawNIND for both installed TreeNet models', async () => {
    const user = userEvent.setup();
    renderLibrary((value) => install(value, ['rawdenoise_treenet', 'rawdenoise_treenet_xtrans']));
    await user.click(screen.getByRole('button', { name: /^Installed/ }));
    for (const name of [/^TreeNet\s*Cleans/, /^TreeNet X-Trans\s*Cleans/]) {
      await user.click(screen.getByRole('button', { name }));
      const detail = screen.getByLabelText('Model details');
      expect(
        within(detail).getByText(
          /TreeNet by Ryan Mueller \(RawForge\), MIT; trained on RawNIND \(CC BY-SA 4\.0\)/,
        ),
      ).toBeTruthy();
      expect(within(detail).getByText('Labs')).toBeTruthy();
      expect(within(detail).queryByRole('button', { name: /Use for/ })).toBeNull();
    }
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

/** A 16 GB Apple M1 Pro with the three photo models weighed against Real-ESRGAN ×4. */
function timedMac(snapshot: AppSnapshot): void {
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
      neural_engine: false,
    },
  ];
  snapshot.capabilities.system_ram_total = 16 * 1024 ** 3;
  snapshot.settings.device_id = 'mps';
  snapshot.settings.neural_engine = false;
  const weights: Record<string, number> = {
    realplksr_nomoswebphoto_x4: 1.5,
    hat_l_x4_imagenet: 6,
    hat_s_x4: 3,
    swinir_m_real_x4_gan: 0,
  };
  // Copies: the demo snapshot shares its catalog entries between tests.
  snapshot.catalog = {
    ...snapshot.catalog,
    models: snapshot.catalog.models.map((model) => ({
      ...model,
      relative_time: weights[model.model_id] ?? 0,
    })),
  };
}

const measuredNomos: ModelSpeedsAnswer = {
  speeds: [
    {
      model_id: 'realplksr_nomoswebphoto_x4',
      unit: 'megapixel',
      seconds: 1.5,
      backend: 'mps',
      updated: 10,
    },
  ],
  runs: [],
};
const speedsOf = (answer: ModelSpeedsAnswer) => ({ loadSpeeds: vi.fn(async () => answer) });
const rowOf = (name: RegExp) =>
  within(screen.getByLabelText('Models')).getByRole('button', { name });

describe('Library rows', () => {
  it('shows a measured, an estimated and an unknown time under the head for a 1 MP photo', async () => {
    renderLibrary(timedMac, {}, speedsOf(measuredNomos));
    const measured = rowOf(/^RealPLKSR ×4 NomosWebPhoto/);
    await waitFor(() => expect(measured.textContent).toContain('≈ 25 s'));
    expect(measured.textContent).toContain('measured');
    // HAT-L is 4 times Nomos in the catalog's weights: 6 s per megapixel, 96 s for 16 MP.
    const estimated = rowOf(/^HAT-L ×4 ImageNet/);
    expect(estimated.textContent).toContain('≈ 2 min');
    expect(estimated.textContent).toContain('estimate');
    const unknown = rowOf(/^SwinIR ×4 Real/);
    expect(unknown.querySelector('.time')?.textContent?.trim()).toBe('');
    expect(screen.getByLabelText('Models').querySelector('.list-head')?.textContent?.trim()).toBe(
      'Upscale photosTimes for a 1 MP photo',
    );
    // The old meters are gone.
    expect(document.querySelector('.meter, .meters, .dots')).toBeNull();
  });

  it('shows hardware estimates on cold start without Quality or Speed text', async () => {
    renderLibrary(timedMac, {}, speedsOf({ speeds: [], runs: [] }));
    const list = screen.getByLabelText('Models');
    await Promise.resolve();
    expect(list.querySelector('.list-head > span')?.textContent).toBe('Times for a 1 MP photo');
    const hatRow = rowOf(/^HAT-L ×4 ImageNet/);
    expect(hatRow.querySelector('.time')?.textContent).toContain('estimate');
    expect(list.textContent).not.toMatch(/Quality|Speed/);
    const labels = [...document.querySelectorAll('.detail dt')].map((node) => node.textContent);
    expect(labels).toEqual([
      'Time here',
      'Memory',
      'Scale',
      'Download',
      'Licence',
      'Source',
      'Architecture',
      'File',
      'Integrity',
      'Commercial use',
    ]);
  });

  it('shows no time for a model that is too heavy here, whatever was measured', async () => {
    renderLibrary(
      (snapshot) => {
        timedMac(snapshot);
        snapshot.catalog = {
          ...snapshot.catalog,
          models: snapshot.catalog.models.map((model) =>
            model.model_id === 'realplksr_nomoswebphoto_x4'
              ? { ...model, vram_estimate_mb: 20 * 1024 }
              : model,
          ),
        };
      },
      {},
      speedsOf(measuredNomos),
    );
    const row = rowOf(/^RealPLKSR ×4 NomosWebPhoto/);
    await Promise.resolve();
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(row.textContent).toContain('Too heavy');
    expect(row.querySelector('.time')?.textContent?.trim()).toBe('');
  });

  it("has the time in a row's accessible name with its job and basis", async () => {
    renderLibrary(timedMac, {}, speedsOf(measuredNomos));
    await waitFor(() => expect(document.querySelector('.row .time b')).toBeTruthy());
    expect(
      await screen.findByRole('button', { name: /about 25 seconds for a 1 MP photo, measured/ }),
    ).toBeTruthy();
    // The drawn figures are not read a second time.
    expect(screen.getAllByText('≈ 25 s')[0].getAttribute('aria-hidden')).toBe('true');
  });

  it('asks again when the hardware setting changes and when a job finishes, not otherwise', async () => {
    const loadSpeeds = vi.fn(async () => measuredNomos);
    const { snapshot, rerender } = renderLibrary(timedMac, {}, { loadSpeeds });
    await waitFor(() => expect(loadSpeeds).toHaveBeenCalledTimes(1));
    expect(loadSpeeds).toHaveBeenCalledWith('mps');
    // Typing, scrolling or a download changes nothing that matters to a time.
    await rerender({ busy: true });
    await rerender({ settings: { ...snapshot.settings } });
    expect(loadSpeeds).toHaveBeenCalledTimes(1);
    await rerender({ settings: { ...snapshot.settings, precision: 'fp32' } });
    await waitFor(() => expect(loadSpeeds).toHaveBeenCalledTimes(2));
    await rerender({ settings: { ...snapshot.settings, precision: 'fp32', neural_engine: true } });
    await waitFor(() => expect(loadSpeeds).toHaveBeenCalledTimes(3));
    const finished = { ...snapshot.jobs[0], id: 'done', status: 'completed' } as never;
    await rerender({
      snapshot: { ...snapshot, jobs: [finished] },
      settings: { ...snapshot.settings, precision: 'fp32', neural_engine: true },
    });
    await waitFor(() => expect(loadSpeeds).toHaveBeenCalledTimes(4));
  });

  it('keeps the last answer while the next is on its way, and falls back to none when it fails', async () => {
    let calls = 0;
    const loadSpeeds = vi.fn(async () => {
      calls += 1;
      if (calls > 1) throw new Error('engine gone');
      return measuredNomos;
    });
    const { snapshot, rerender } = renderLibrary(timedMac, {}, { loadSpeeds });
    const row = rowOf(/^RealPLKSR ×4 NomosWebPhoto/);
    await waitFor(() => expect(row.textContent).toContain('≈ 25 s'));
    await rerender({ settings: { ...snapshot.settings, precision: 'fp32' } });
    await waitFor(() => expect(loadSpeeds).toHaveBeenCalledTimes(2));
    expect(row.textContent).toContain('≈ 25 s');
    expect(document.body.textContent).not.toContain('engine gone');
  });

  it('shows a measured time per frame in a video row, with no Quality or Speed', async () => {
    const user = userEvent.setup();
    renderLibrary(
      undefined,
      {},
      speedsOf({
        speeds: [],
        runs: [
          {
            model_id: 'flashvsr_v11',
            unit: 'frame',
            seconds: 1.4,
            detail: { width: 480, height: 270, target_resolution: 1080 },
          },
        ],
      }),
    );
    await user.click(screen.getByRole('button', { name: /^Video \(Labs\)/ }));
    const row = within(screen.getByLabelText('Models')).getByRole('button', {
      name: /^FlashVSR v1\.1/,
    });
    await waitFor(() => expect(row.textContent).toContain('≈ 1.4 s'));
    expect(row.textContent).toContain('per frame');
    expect(row.textContent).toContain('about 1.4 seconds per frame');
    expect(row.textContent).not.toMatch(/Quality|Speed/);
    const seed = within(screen.getByLabelText('Models')).getByRole('button', {
      name: /^SeedVR2-3B/,
    });
    expect(seed.querySelector('.time')?.textContent).toContain('per frame · estimate');
  });

  it('gives a video model that cannot run here no time, from the host either (GUI test R2 B2-18)', async () => {
    const user = userEvent.setup();
    const api = await import('./lib/api');
    const estimate = {
      seconds: 0.3,
      low: 0.1,
      high: 0.7,
      source: 'measured',
      measured_at: 1,
      parts: [],
    };
    const times = vi.spyOn(api, 'modelTimes').mockResolvedValue(
      ['seedvr2_3b', 'flashvsr_v11', 'rife_4_26'].map((model_id) => ({
        model_id,
        estimate,
      })) as Awaited<ReturnType<typeof api.modelTimes>>,
    );
    renderLibrary((snapshot) => {
      snapshot.engine = {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: 'test',
        engine_version: '0.8.0',
        features: [],
        model_formats: [],
        video_engines: [],
      };
    });
    await user.click(screen.getByRole('button', { name: /^Video \(Labs\)/ }));
    const list = within(screen.getByLabelText('Models'));
    // RIFE runs here and takes the host's time; the Unavailable rows show none.
    await waitFor(() =>
      expect(list.getByRole('button', { name: /^RIFE/ }).textContent).toContain('per frame'),
    );
    for (const name of [/^SeedVR2-3B/, /^FlashVSR v1\.1/]) {
      const row = list.getByRole('button', { name });
      expect(row.textContent).toContain('Unavailable');
      expect(row.textContent).not.toContain('per frame');
    }
    times.mockRestore();
  });

  it('shows a measured edit and the Lightning add-on one edit each', async () => {
    const user = userEvent.setup();
    renderLibrary(
      (snapshot) => {
        timedMac(snapshot);
        snapshot.settings.edit_model_id = 'qwen_edit_2511_q2_k';
        snapshot.engine = {
          protocol_version: 1,
          minimum_protocol_version: 1,
          engine_id: 'test',
          engine_version: '0.7.0',
          features: ['image_edit', 'edit_lightning'],
          model_formats: [],
          video_engines: [],
        };
      },
      {},
      speedsOf({
        speeds: [],
        runs: [
          {
            model_id: 'qwen_edit_2511_q2_k',
            unit: 'edit',
            seconds: 240,
            detail: { max_dimension: 768, steps: 40, speed: 'full' },
          },
          {
            model_id: 'qwen_edit_2511_q2_k',
            unit: 'edit',
            seconds: 25,
            detail: { max_dimension: 768, steps: 4, speed: 'lightning' },
          },
        ],
      }),
    );
    await user.click(screen.getByRole('button', { name: /^Edit with a prompt/ }));
    const qwen = rowOf(/^Qwen Image Edit 2511/);
    await waitFor(() => expect(qwen.textContent).toContain('≈ 4 min'));
    expect(qwen.textContent).toContain('per edit');
    expect(
      within(screen.getByLabelText('Models')).queryByRole('button', { name: /^Lightning 4-step/ }),
    ).toBeNull();
  });
});

describe('Library details', () => {
  const detail = () => screen.getByLabelText('Model details');
  const factLabels = () => [...detail().querySelectorAll('.facts dt')].map((n) => n.textContent);

  it('opens on Time here with the estimate, its job, and a basis that names the anchor and device', async () => {
    const user = userEvent.setup();
    renderLibrary(timedMac, { select: 'hat_l_x4_imagenet' }, speedsOf(measuredNomos));
    await waitFor(() => expect(detail().textContent).toContain('≈ 2 min'));
    expect(factLabels()).toEqual(['Time here', 'Memory', 'Scale', 'Download']);
    const time = detail().querySelector('.facts dd');
    expect(time?.textContent?.replace(/\s+/g, ' ').trim()).toBe('≈ 2 min1 MP photo to 16 MP');
    expect(detail().querySelector('.time-basis')?.textContent?.trim()).toBe(
      'Estimate, from how fast RealPLKSR ×4 NomosWebPhoto ran on Apple M1 Pro. One job with this model replaces it.',
    );
    // A measured model says so, and names the device only.
    await user.click(rowOf(/^RealPLKSR ×4 NomosWebPhoto/));
    expect(detail().querySelector('.time-basis')?.textContent?.trim()).toBe(
      'Measured in your own jobs on Apple M1 Pro.',
    );
    expect(detail().querySelector('.facts dd small')?.textContent).toBe('1 MP photo to 16 MP');
  });

  it('says No time yet, and how a time appears, for a model nothing was measured for', async () => {
    renderLibrary(timedMac, { select: 'swinir_m_real_x4_gan' }, speedsOf({ speeds: [], runs: [] }));
    await Promise.resolve();
    expect(factLabels()[0]).toBe('Time here');
    expect(detail().querySelector('.facts dd')?.textContent?.trim()).toBe('No time yet');
    expect(detail().querySelector('.facts dd small')).toBeNull();
    expect(detail().querySelector('.time-basis')?.textContent?.trim()).toBe(
      'No time yet. It appears after one job with this model, or after the Benchmark in Settings.',
    );
  });

  it('shows the memory against the device total, and the need alone without one', () => {
    renderLibrary(timedMac, { select: 'hat_s_x4' });
    const memory = () =>
      [...detail().querySelectorAll('.facts > div')]
        .find((node) => node.querySelector('dt')?.textContent === 'Memory')
        ?.querySelector('dd')
        ?.textContent?.trim();
    expect(memory()).toBe('about 2 GB of 16 GB');
    cleanup();
    renderLibrary(
      (snapshot) => {
        timedMac(snapshot);
        snapshot.capabilities.devices[0].total_memory = 0;
      },
      { select: 'hat_s_x4' },
    );
    expect(memory()).toBe('about 2 GB');
  });

  it('shows no time and no basis for a model that is too heavy, and the fit line says why', () => {
    renderLibrary(
      (snapshot) => {
        timedMac(snapshot);
        snapshot.capabilities.devices[0].total_memory = 1024 ** 3;
      },
      { select: 'hat_s_x4' },
    );
    expect(factLabels()).not.toContain('Time here');
    expect(detail().querySelector('.time-basis')).toBeNull();
    expect(detail().textContent).not.toContain('No time yet');
    expect(detail().querySelector('.fit')?.textContent).toContain('Too heavy');
  });

  it('puts DDColor first on the photo-size independent time, per photo', async () => {
    renderLibrary(
      timedMac,
      { select: 'ddcolor_modelscope' },
      speedsOf({
        speeds: [
          {
            model_id: 'ddcolor_modelscope',
            unit: 'run',
            seconds: 7,
            backend: 'cpu',
            updated: 1,
          },
        ],
        runs: [],
      }),
    );
    await waitFor(() => expect(detail().textContent).toContain('≈ 7 s'));
    expect(detail().querySelector('.facts dd small')?.textContent).toBe('per photo');
    expect(detail().querySelector('.time-basis')?.textContent).toContain(
      'The time does not depend on the photo',
    );
  });

  it('keeps the role to one line with the whole text as its title, and no Labs on the Best model', () => {
    renderLibrary(timedMac, { select: 'realplksr_nomoswebphoto_x4' });
    const role = detail().querySelector('.title-block .role');
    expect(role?.getAttribute('title')).toBe('Photo detail, also from compressed JPEGs');
    const line = detail().querySelector('.title-block .title-line');
    expect(line?.querySelector('h3')?.textContent).toBe('RealPLKSR ×4 NomosWebPhoto');
    expect(line?.querySelector('.pill.labs')).toBeNull();
  });

  it('shows Labs on the name line of a Labs model', () => {
    renderLibrary(
      (snapshot) => {
        const model = snapshot.catalog.models.find((m) => m.model_id === 'hat_s_x4');
        if (model) model.support_tier = 'labs';
      },
      { select: 'hat_s_x4' },
    );
    const line = detail().querySelector('.title-block .title-line');
    expect(line?.querySelector('.pill.labs')?.textContent).toBe('Labs');
    expect(line?.querySelector('.pill.legacy')).toBeNull();
  });

  it('gives a step model Time here only when it has one', async () => {
    renderLibrary(
      (snapshot) => {
        timedMac(snapshot);
        snapshot.catalog = {
          ...snapshot.catalog,
          models: snapshot.catalog.models.map((model) =>
            model.model_id === 'birefnet_general' ? { ...model, installed: true } : model,
          ),
        };
      },
      { select: 'birefnet_general' },
      speedsOf({ speeds: [], runs: [] }),
    );
    await Promise.resolve();
    expect(factLabels()).toEqual(['Download']);
    expect(detail().querySelector('.time-basis')).toBeNull();
  });
});

describe('Sizes', () => {
  const detail = () => screen.getByLabelText('Model details');

  it('lists HAT-S and HAT-L with Small current, and a click on Large selects HAT-L', async () => {
    const user = userEvent.setup();
    renderLibrary(timedMac, { select: 'hat_s_x4' }, speedsOf(measuredNomos));
    await waitFor(() =>
      expect(detail().querySelectorAll('.size-end')[1]?.textContent).toBe('≈ 2 min'),
    );
    const sizes = within(detail()).getByRole('list', { name: 'Sizes of this model' });
    const lines = within(sizes).getAllByRole('button');
    expect(lines).toHaveLength(2);
    expect(lines[0].textContent).toContain('Small');
    expect(lines[0].textContent).toContain('HAT-S ×4');
    expect(lines[0].getAttribute('aria-current')).toBe('true');
    expect(lines[1].getAttribute('aria-current')).toBeNull();
    // The read-aloud form carries the tag, the download and the time.
    expect(lines[1].getAttribute('aria-label')).toMatch(
      /^Large, HAT-L ×4 ImageNet, (?:Download )?166 MB, (?:Recommended for this computer, )?about 2 minutes$/,
    );
    await user.click(lines[1]);
    expect(within(detail()).getByRole('heading', { name: 'HAT-L ×4 ImageNet' })).toBeTruthy();
    const after = within(detail()).getAllByRole('button', { name: /^(Small|Large),/ });
    expect(after[1].getAttribute('aria-current')).toBe('true');
    expect(after[1].getAttribute('aria-label')).toMatch(/, shown$/);
  });

  it('puts the fit in place of the time for a size that is heavy or too heavy here', async () => {
    const user = userEvent.setup();
    renderLibrary(
      (snapshot) => {
        timedMac(snapshot);
        snapshot.capabilities.devices[0].total_memory = 8 * 1024 ** 3;
      },
      { select: 'hat_s_x4' },
      speedsOf(measuredNomos),
    );
    const lines = within(detail()).getAllByRole('button', { name: /^(Small|Large),/ });
    // HAT-L needs 6 GB of the 8: heavy.
    expect(lines[1].textContent).toContain('Heavy here');
    expect(lines[1].getAttribute('aria-label')).toMatch(
      /^Large, HAT-L ×4 ImageNet, (?:Download )?166 MB, (?:Recommended for this computer, )?heavy here$/,
    );
  });

  it('lists the quantisations of an edit family; Full detail is too heavy on 16 GB and a click selects it', async () => {
    const user = userEvent.setup();
    renderLibrary(
      (snapshot) => {
        timedMac(snapshot);
        snapshot.settings.edit_model_id = 'qwen_edit_2511_q2_k';
        snapshot.engine = {
          protocol_version: 1,
          minimum_protocol_version: 1,
          engine_id: 'test',
          engine_version: '0.7.0',
          features: ['image_edit', 'edit_lightning'],
          model_formats: [],
          video_engines: [],
        };
      },
      { slot: 'edit', task: 'edit', select: 'qwen_edit_2511_q2_k' },
    );
    const sizes = within(detail()).getByRole('list', { name: 'Sizes of this model' });
    const lines = within(sizes).getAllByRole('button');
    expect(lines.length).toBeGreaterThanOrEqual(2);
    // Sorted by download size: Small (Q2_K mix) is a little smaller than Compact (Q2_K).
    expect(lines[0].textContent).toContain('Small');
    expect(lines[0].textContent).toContain('Q2_K mix');
    expect(lines[0].textContent).toContain('graphics card 8 GB+ · Mac 16 GB+');
    expect(lines[1].textContent).toContain('Compact');
    expect(lines[1].textContent).toContain('Q2_K');
    expect(lines[1].textContent).toContain('graphics card 8 GB+ · Mac 16 GB+');
    const full = lines.find((line) => line.textContent?.includes('Full detail'))!;
    expect(full.textContent).toContain('Too heavy');
    await user.click(full);
    expect(within(detail()).getByRole('heading', { name: 'Qwen Image Edit 2511' })).toBeTruthy();
    expect(full.getAttribute('aria-current')).toBe('true');
    expect(
      within(screen.getByLabelText('Models'))
        .getByRole('button', { name: /^Qwen Image Edit 2511/ })
        .getAttribute('aria-pressed'),
    ).toBe('true');
  });

  it('consolidates SeedVR2-3B into one family row and lists Light, Compact, and Full detail under Quantisations at the top of details', async () => {
    const user = userEvent.setup();
    renderLibrary(timedMac);
    const videoRail = screen.getByRole('button', { name: /^Video \(Labs\)/ });
    expect(videoRail.textContent).toBe('Video (Labs)7');
    await user.click(videoRail);
    const list = within(screen.getByLabelText('Models'));
    expect(list.getAllByRole('button', { name: /^Kandinsky VSR 2\.0/ })).toHaveLength(1);
    expect(list.getAllByRole('button', { name: /^SeedVR2-3B/ })).toHaveLength(1);
    expect(list.getAllByRole('button', { name: /^SeedVR2-7B/ })).toHaveLength(1);

    const seed3bRow = list.getByRole('button', { name: /^SeedVR2-3B/ });
    // The row names its sizes and shows the one the details open with (GUI check 18 Dec, item 7).
    expect(seed3bRow.textContent).toContain('3 sizes');
    expect(seed3bRow.textContent).not.toContain('2.5–7.3 GB');
    expect(seed3bRow.textContent).not.toContain('Pick quantisation');
    await user.click(seed3bRow);

    const quantList = within(detail()).getByRole('list', { name: 'Sizes of this model' });
    const lines = within(quantList).getAllByRole('button');
    expect(lines.map((line) => line.querySelector('.size-variant')?.textContent)).toEqual([
      'Light',
      'Compact',
      'Full detail',
    ]);
    expect(lines.map((line) => line.getAttribute('aria-current'))).toEqual(['true', null, null]);

    // Sizes of this model is rendered above the facts block so it is immediately visible without scrolling.
    const sizesBox = detail().querySelector('.sizes.quant-callout')!;
    const factsBox = detail().querySelector('.facts')!;
    expect(
      Boolean(sizesBox.compareDocumentPosition(factsBox) & Node.DOCUMENT_POSITION_FOLLOWING),
    ).toBe(true);

    expect(seed3bRow.querySelector('.right:not(.time) b')?.textContent).toBe('2.5 GB');
    // A size is chosen in the details; the row then shows that size.
    await user.click(
      within(within(detail()).getByRole('list', { name: 'Sizes of this model' })).getByRole(
        'button',
        { name: /^Compact, SeedVR2-3B FP8/ },
      ),
    );
    expect(within(detail()).getByRole('heading', { name: 'SeedVR2-3B' })).toBeTruthy();
    expect(seed3bRow.querySelector('.right:not(.time) b')?.textContent).not.toBe('2.5 GB');
    expect(
      within(within(detail()).getByRole('list', { name: 'Sizes of this model' }))
        .getAllByRole('button')
        .map((line) => line.getAttribute('aria-current')),
    ).toEqual([null, 'true', null]);
  });

  it('lists SeedVR2-7B Q4 beside its Sharp size, apart from the 3B sizes', async () => {
    const user = userEvent.setup();
    renderLibrary(timedMac);
    await user.click(screen.getByRole('button', { name: /^Video \(Labs\)/ }));
    await user.click(
      within(screen.getByLabelText('Models')).getByRole('button', { name: /^SeedVR2-7B/ }),
    );
    expect(within(detail()).getByRole('heading', { name: 'SeedVR2-7B' })).toBeTruthy();
    const lines = within(
      within(detail()).getByRole('list', { name: 'Sizes of this model' }),
    ).getAllByRole('button');
    expect(lines.map((line) => line.querySelector('.size-variant')?.textContent)).toEqual([
      'Balanced',
      'High detail',
    ]);
    expect(lines.map((line) => line.querySelector('.size-tag')?.textContent)).toEqual([
      'SeedVR2-7B Q4',
      'SeedVR2-7B Sharp Q4',
    ]);
    expect(lines.map((line) => line.getAttribute('aria-current'))).toEqual(['true', null]);
  });

  it('shows no heading for a model without a family', () => {
    renderLibrary(timedMac, { select: 'swinir_m_real_x4_gan' });
    expect(within(detail()).queryByText('Sizes of this model')).toBeNull();
    expect(detail().querySelector('.sizes')).toBeNull();
  });
});

describe('Strict faithful and Legacy sections', () => {
  it('lists HAT-L and HAT-S under Strict faithful and only superseded models under Legacy', async () => {
    const user = userEvent.setup();
    renderLibrary(timedMac);
    const list = screen.getByLabelText('Models');
    const items = [...list.querySelectorAll('.list-head, .row')];
    const strictHeadIdx = items.findIndex(
      (node) =>
        node.classList.contains('list-head') && node.textContent?.startsWith('Strict faithful'),
    );
    const legacyHeadIdx = items.findIndex(
      (node) => node.classList.contains('list-head') && node.textContent?.startsWith('Legacy'),
    );
    expect(strictHeadIdx).toBeGreaterThan(0);
    expect(legacyHeadIdx).toBeGreaterThan(strictHeadIdx);
    const strictNames = items
      .slice(strictHeadIdx + 1, legacyHeadIdx)
      .filter((node) => node.classList.contains('row'))
      .map((node) => node.querySelector('.name')?.textContent ?? '');
    expect(strictNames).toContain('HAT-L ×4 ImageNet');
    expect(strictNames).toContain('HAT-S ×4');

    const legacyNames = items
      .slice(legacyHeadIdx + 1)
      .map((node) => node.querySelector('.name')?.textContent ?? '');
    expect(legacyNames).toContain('Real-ESRGAN ×4');
    expect(legacyNames).not.toContain('HAT-S ×4');
    expect(legacyNames).not.toContain('HAT-L ×4 ImageNet');
    expect(legacyNames).toContain('SPAN ×4 NomosUni');
    // Active presets stay above Strict faithful.
    const activeNames = items
      .slice(0, strictHeadIdx)
      .map((node) => node.querySelector('.name')?.textContent ?? '');
    expect(activeNames).toContain('LocalSR Photo S');
    expect(activeNames).toContain('LocalSR Photo M');
    expect(activeNames).toContain('RealPLKSR ×4 NomosWebPhoto');

    await user.click(within(list).getByRole('button', { name: /^HAT-L ×4 ImageNet/ }));
    const detail = screen.getByLabelText('Model details');
    expect(within(detail).getByText('Strict faithful')).toBeTruthy();
    expect(within(detail).queryByText('Legacy')).toBeNull();

    await user.click(within(list).getByRole('button', { name: /^Real-ESRGAN ×4/ }));
    expect(within(detail).getByText('Legacy')).toBeTruthy();
    expect(within(detail).getByText(/Legacy — superseded by/)).toBeTruthy();
  });

  it('keeps active Illustration presets above Legacy and moves RealPLKSR HFA2k to Legacy', async () => {
    const user = userEvent.setup();
    renderLibrary(timedMac);
    await user.click(screen.getByRole('button', { name: /^Illustration/ }));
    const items = [...screen.getByLabelText('Models').querySelectorAll('.list-head, .row')];
    const legacyIdx = items.findIndex(
      (node) => node.classList.contains('list-head') && node.textContent?.startsWith('Legacy'),
    );
    expect(legacyIdx).toBeGreaterThan(0);
    const above = items
      .slice(0, legacyIdx)
      .map((node) => node.querySelector('.name')?.textContent ?? '');
    const below = items
      .slice(legacyIdx + 1)
      .map((node) => node.querySelector('.name')?.textContent ?? '');
    expect(above).toContain('ESRGAN ×4 HFA2k');
    expect(above).toContain('Real-ESRGAN ×4 Anime');
    expect(below).toContain('RealPLKSR ×4 HFA2k');
  });

  it('flags native 2× upscalers with a 2× native pill in the library list', () => {
    renderLibrary(timedMac);
    const list = screen.getByLabelText('Models');
    const row = within(list).getByRole('button', { name: /^Real-ESRGAN ×2/ });
    expect(within(row).getByText('2× native')).toBeTruthy();
  });
});

describe('Model removal confirmation', () => {
  it('confirms before removing a model, warns when a preset uses it, cancels on Escape without closing, and removes on confirm', async () => {
    const user = userEvent.setup();
    const remove = vi.fn(async (_model: { model_id: string }) => {});
    const close = vi.fn();
    const { snapshot } = renderLibrary(
      (value) => {
        for (const model of value.catalog.models) {
          model.installed = true;
        }
      },
      { slot: 'primary', task: 'upscale', quality: 'quick', content: 'photo' },
      { remove, close },
    );

    const detail = screen.getByLabelText('Model details');
    const trigger = within(detail).getByRole('button', { name: 'Remove from this computer' });
    await user.click(trigger);

    expect(remove).not.toHaveBeenCalled();
    expect(within(detail).getByText(/Best uses this model\./)).toBeTruthy();
    const cancel = within(detail).getByRole('button', { name: 'Cancel' });
    expect(document.activeElement).toBe(cancel);

    await user.keyboard('{Escape}');
    expect(close).not.toHaveBeenCalled();
    expect(within(detail).queryByRole('button', { name: 'Cancel' })).toBeNull();
    expect(within(detail).getByRole('button', { name: 'Remove from this computer' })).toBeTruthy();

    await user.click(within(detail).getByRole('button', { name: 'Remove from this computer' }));
    await user.click(within(detail).getByRole('button', { name: 'Remove' }));
    expect(remove).toHaveBeenCalledTimes(1);
    expect(
      snapshot.catalog.models.some((m) => m.model_id === remove.mock.calls[0][0].model_id),
    ).toBe(true);
  });

  it('deduplicates shared bundle files in installedBytes when multiple sizes of a family are installed', () => {
    renderLibrary((value) => {
      for (const model of value.catalog.models) model.installed = false;
      for (const model of value.catalog.video_models) model.installed = false;
      for (const model of value.catalog.photo_models ?? []) model.installed = false;
      for (const model of value.catalog.interpolation_models ?? []) model.installed = false;
      for (const model of value.catalog.audio_models ?? []) model.installed = false;
      for (const model of value.edit.models) {
        model.installed =
          model.model_id === 'qwen_edit_2511_q4_k_m' || model.model_id === 'qwen_edit_2511_q8_0';
      }
      for (const addon of value.edit.addons ?? []) addon.installed = false;
      for (const step of value.edit.step_models ?? []) step.installed = false;
    });

    // qwen_edit_2511_q4_k_m (19.03 GB) + qwen_edit_2511_q8_0 (27.55 GB) share 5.79 GB of
    // text encoder, vision projector, and VAE files in qwen-image-edit-2511/, leaving 40.8 GB on disk.
    const dialog = screen.getByRole('dialog', { name: 'Model library' });
    expect(within(dialog).getByText('40.8 GB on this computer')).toBeTruthy();
  });

  describe('a file stored once under two families', () => {
    const FLUX_PAIR = ['flux2_klein_4b_q4_0', 'flux3_image_klein_q4_k_m'];
    const installFluxPair = (value: AppSnapshot) => {
      for (const model of value.catalog.models) model.installed = false;
      for (const model of value.catalog.video_models) model.installed = false;
      for (const model of value.catalog.photo_models ?? []) model.installed = false;
      for (const model of value.catalog.interpolation_models ?? []) model.installed = false;
      for (const model of value.catalog.audio_models ?? []) model.installed = false;
      for (const model of value.edit.models) model.installed = FLUX_PAIR.includes(model.model_id);
      for (const addon of value.edit.addons ?? []) addon.installed = false;
      for (const step of value.edit.step_models ?? []) step.installed = false;
    };
    const fluxPairBytes = () => {
      const files = new Map<string, number>();
      for (const model of demoSnapshot().edit.models) {
        if (!FLUX_PAIR.includes(model.model_id)) continue;
        for (const file of model.files)
          files.set(`${model.family}/${file.filename}`, file.size_bytes);
      }
      return [...files.values()].reduce((total, bytes) => total + bytes, 0);
    };
    const vaeBytes = () =>
      demoSnapshot()
        .edit.models.find((model) => model.model_id === FLUX_PAIR[0])!
        .files.find((file) => file.filename === 'flux2-vae.safetensors')!.size_bytes;

    it('counts both copies when the files are separate on disk', () => {
      renderLibrary(installFluxPair);
      const dialog = screen.getByRole('dialog', { name: 'Model library' });
      expect(
        within(dialog).getByText(`${formatBytes(fluxPairBytes())} on this computer`),
      ).toBeTruthy();
    });

    it('counts the file once when the host reports the two names as one file', () => {
      renderLibrary((value) => {
        installFluxPair(value);
        value.shared_model_files = {
          'flux2-klein-4b/flux2-vae.safetensors': 'aa',
          'flux-3-image-klein/flux2-vae.safetensors': 'aa',
        };
      });
      const dialog = screen.getByRole('dialog', { name: 'Model library' });
      expect(
        within(dialog).getByText(`${formatBytes(fluxPairBytes() - vaeBytes())} on this computer`),
      ).toBeTruthy();
    });
  });
});

describe('Coming soon', () => {
  const openGroup = async (user: ReturnType<typeof userEvent.setup>, name: RegExp) => {
    await user.click(screen.getByRole('button', { name }));
  };

  it("LocalSR's own stand-ins show their planned licence, a third-party one none (M30)", async () => {
    const user = userEvent.setup();
    renderLibrary(
      (snapshot) => {
        const own = snapshot.catalog.models.find((m) => m.model_id === 'localsr_scans_m_x4_v1')!;
        // The demo catalog is shared between tests: add the third-party stand-in to a copy.
        snapshot.catalog = {
          ...snapshot.catalog,
          models: [
            ...snapshot.catalog.models,
            {
              ...own,
              model_id: 'other_lab_photo_x4',
              name: 'Other Lab Photo',
              display_name: 'Other Lab Photo',
              author: 'Other Lab',
              license_name: 'Apache-2.0',
            },
          ],
        };
      },
      { slot: 'primary', task: 'upscale', content: 'photo', quality: 'quick' },
    );
    const list = screen.getByLabelText('Models');
    await openGroup(user, /^Upscale photos/);
    const row = within(list).getByRole('button', { name: 'LocalSR Scans M, coming soon' });
    expect(row.querySelector('.pill')?.textContent).toBe('Planned licence: PolyForm Shield 1.0.0');
    await user.click(row);
    const detail = screen.getByLabelText('Model details');
    expect(within(detail).getByText('Status')).toBeTruthy();
    expect(within(detail).getByText('Planned licence')).toBeTruthy();
    expect(within(detail).getByText('PolyForm Shield 1.0.0')).toBeTruthy();
    await user.click(within(detail).getByRole('button', { name: 'About Status' }));
    expect(within(detail).getByText(/The licence shown is the planned one\.$/)).toBeTruthy();

    const other = within(list).getByRole('button', { name: 'Other Lab Photo, coming soon' });
    expect(other.querySelector('.pill')).toBeNull();
    await user.click(other);
    const otherDetail = screen.getByLabelText('Model details');
    expect(within(otherDetail).queryByText('Planned licence')).toBeNull();
    expect(within(otherDetail).queryByText(/Apache-2\.0/)).toBeNull();
  });

  it('stand-ins sit under Coming soon at the end of their group', async () => {
    const user = userEvent.setup();
    renderLibrary(undefined, {
      slot: 'primary',
      task: 'upscale',
      content: 'photo',
      quality: 'quick',
    });
    const list = screen.getByLabelText('Models');

    // Never in For this job, Installed, or Your own file.
    expect(within(list).queryByText('Coming soon')).toBeNull();
    expect(list.querySelectorAll('.row.soon')).toHaveLength(0);

    for (const groupPattern of [
      /^Upscale photos/,
      /^Illustration/,
      /^Fix noise, blur, JPEG, colour/,
      /^Video \(Labs\)/,
      /^Audio/,
      /^Edit with a prompt/,
    ]) {
      await openGroup(user, groupPattern);
      const toggle = within(list).getByRole('button', { name: /^Coming soon/ });
      if (toggle.getAttribute('aria-expanded') === 'false') {
        await user.click(toggle);
      }
      const items = [...list.querySelectorAll('.list-head, .row, .list-more')];
      const soonHeadIdx = items.findIndex(
        (node) => node.classList.contains('list-head') && node.textContent?.includes('Coming soon'),
      );
      expect(soonHeadIdx, `Coming soon head in ${groupPattern}`).toBeGreaterThan(0);

      const beforeHead = items.slice(0, soonHeadIdx);
      const afterHead = items.slice(soonHeadIdx + 1);
      expect(beforeHead.some((node) => node.classList.contains('soon'))).toBe(false);
      expect(afterHead.length).toBeGreaterThan(0);
      expect(afterHead.every((node) => node.classList.contains('soon'))).toBe(true);

      const names = afterHead.map((node) => node.querySelector('.name')?.textContent?.trim() ?? '');
      const sortedNames = [...names].sort((left, right) => left.localeCompare(right));
      expect(names).toEqual(sortedNames);

      for (const row of afterHead) {
        expect(row.querySelector('.time')).toBeNull();
        expect(row.querySelector('.row-fit')).toBeNull();
        expect(row.querySelector('.right b')).toBeNull();
        expect(row.querySelector('.right')?.textContent?.trim()).toBe('Coming soon');
        expect(row.querySelector('.pill.soon')).toBeNull();
        // Every stand-in here is LocalSR's own: it shows the licence it is planned to ship under.
        expect(row.querySelector('.pills .pill')?.textContent).toMatch(/^Planned licence: \S/);
        const name = row.querySelector('.name')?.textContent?.trim() ?? '';
        expect(row.getAttribute('aria-label')).toBe(`${name}, coming soon`);
      }
    }

    // Two stand-in sizes of one family stay two separate rows.
    await openGroup(user, /^Upscale photos/);
    expect(within(list).getByRole('button', { name: 'LocalSR Scans M, coming soon' })).toBeTruthy();
    expect(within(list).getByRole('button', { name: 'LocalSR Scans S, coming soon' })).toBeTruthy();

    await openGroup(user, /^Video \(Labs\)/);
    expect(
      within(list).getByRole('button', { name: 'LocalSR Video SR ×2, coming soon' }),
    ).toBeTruthy();
    expect(
      within(list).getByRole('button', { name: 'LocalSR Video SR ×4, coming soon' }),
    ).toBeTruthy();

    await openGroup(user, /^Installed/);
    expect(within(list).queryByText('Coming soon')).toBeNull();
    expect(list.querySelectorAll('.row.soon')).toHaveLength(0);

    await openGroup(user, /^Your own file/);
    expect(within(list).queryByText('Coming soon')).toBeNull();
    expect(list.querySelectorAll('.row.soon')).toHaveLength(0);

    // An older catalog without coming_soon entries shows no Coming soon head.
    cleanup();
    renderLibrary((snapshot) => {
      snapshot.catalog = {
        ...snapshot.catalog,
        models: available(snapshot.catalog.models),
        video_models: available(snapshot.catalog.video_models),
        audio_models: available(snapshot.catalog.audio_models ?? []),
      };
      snapshot.edit = {
        ...snapshot.edit,
        models: available(snapshot.edit.models),
      };
    });
    await openGroup(user, /^Fix noise, blur, JPEG, colour/);
    expect(screen.getByLabelText('Models').querySelectorAll('.row.soon')).toHaveLength(0);
    expect(within(screen.getByLabelText('Models')).queryByText('Coming soon')).toBeNull();

    // When a group has no available rows, Coming soon is the first thing in the list.
    cleanup();
    renderLibrary((snapshot) => {
      snapshot.catalog = {
        ...snapshot.catalog,
        models: comingSoon(snapshot.catalog.models),
        photo_models: [],
      };
    });
    await openGroup(user, /^Upscale photos/);
    const onlySoonList = screen.getByLabelText('Models');
    const firstChild = onlySoonList.querySelector('.list-head, .row, .library-empty');
    expect(firstChild?.classList.contains('list-head')).toBe(true);
    expect(firstChild?.textContent).toContain('Coming soon');
    expect(onlySoonList.querySelector('.library-empty')).toBeNull();
  });

  it('a stand-in has no download, trial or use button', async () => {
    const user = userEvent.setup();
    renderLibrary(
      (snapshot) => {
        snapshot.catalog = {
          ...snapshot.catalog,
          models: snapshot.catalog.models.map((m) =>
            m.model_id === 'localsr_colour_v2' ? { ...m, expected_size_bytes: 240_000_000 } : m,
          ),
        };
      },
      { slot: 'primary', task: 'upscale', content: 'photo', quality: 'quick' },
      { tryOnPhoto: vi.fn() },
    );

    await user.click(screen.getByRole('button', { name: /^Fix noise, blur, JPEG, colour/ }));
    const fixSoonToggle = within(screen.getByLabelText('Models')).getByRole('button', {
      name: /^Coming soon/,
    });
    if (fixSoonToggle.getAttribute('aria-expanded') === 'false') {
      await user.click(fixSoonToggle);
    }
    const row = screen.getByRole('button', { name: 'LocalSR Colour v2, coming soon' });
    await user.click(row);

    expect(row.getAttribute('aria-pressed')).toBe('true');
    expect(screen.getByLabelText('Models').querySelectorAll('.row.selected')).toHaveLength(1);

    const detail = screen.getByLabelText('Model details');
    expect(within(detail).getByRole('heading', { name: 'LocalSR Colour v2' })).toBeTruthy();
    expect(detail.querySelector('.title-line .pill.soon')?.textContent).toBe('Soon');
    expect(
      within(detail).getByText('Planned colour model for black-and-white photos'),
    ).toBeTruthy();
    expect(within(detail).getByText('Status')).toBeTruthy();
    expect(within(detail).getByText('Coming soon')).toBeTruthy();
    expect(within(detail).getByText('about 240 MB')).toBeTruthy();
    expect(within(detail).queryByText('PolyForm-Shield-1.0.0')).toBeNull();
    expect(within(detail).getByText('PolyForm Shield 1.0.0')).toBeTruthy();
    expect(within(detail).getByText('By')).toBeTruthy();

    await user.click(within(detail).getByRole('button', { name: 'About Status' }));
    expect(within(detail).getByText(COMING_SOON_TIP)).toBeTruthy();

    expect(detail.querySelector('.example-frame')).toBeNull();
    expect(detail.querySelector('.facts')).toBeNull();
    expect(within(detail).queryByText('SHA-256 checked before use')).toBeNull();
    expect(within(detail).queryByRole('button', { name: /^Download/ })).toBeNull();
    expect(within(detail).queryByRole('button', { name: 'Try on this photo' })).toBeNull();
    expect(within(detail).queryByRole('button', { name: 'Use for this job' })).toBeNull();
    expect(within(detail).queryByRole('button', { name: /^Make my / })).toBeNull();
    expect(
      within(detail).queryByRole('button', { name: /Choose externally downloaded checkpoint/ }),
    ).toBeNull();

    // Without expected_size_bytes, Size is omitted.
    await user.click(
      screen.getByRole('button', { name: 'LocalSR Astro Deconvolution, coming soon' }),
    );
    expect(within(detail).queryByText('Size')).toBeNull();
    expect(within(detail).queryByRole('button', { name: /^Download/ })).toBeNull();
  });

  it('the group count leaves stand-ins out', () => {
    const countOf = (label: RegExp) =>
      Number(/(\d+)\s*$/.exec(screen.getByRole('button', { name: label }).textContent ?? '')![1]);

    renderLibrary();
    const withStandIns = {
      photos: countOf(/^Upscale photos/),
      illustration: countOf(/^Illustration/),
      fix: countOf(/^Fix noise, blur, JPEG, colour/),
      video: countOf(/^Video \(Labs\)/),
      audio: countOf(/^Audio/),
      edit: countOf(/^Edit with a prompt/),
    };
    cleanup();

    renderLibrary((snapshot) => {
      snapshot.catalog = {
        ...snapshot.catalog,
        models: available(snapshot.catalog.models),
        video_models: available(snapshot.catalog.video_models),
        audio_models: available(snapshot.catalog.audio_models ?? []),
        photo_models: available(snapshot.catalog.photo_models ?? []),
        interpolation_models: available(snapshot.catalog.interpolation_models),
      };
      snapshot.edit = {
        ...snapshot.edit,
        models: available(snapshot.edit.models),
      };
    });
    expect({
      photos: countOf(/^Upscale photos/),
      illustration: countOf(/^Illustration/),
      fix: countOf(/^Fix noise, blur, JPEG, colour/),
      video: countOf(/^Video \(Labs\)/),
      audio: countOf(/^Audio/),
      edit: countOf(/^Edit with a prompt/),
    }).toEqual(withStandIns);
  });

  it('an entry that becomes available is a normal row', async () => {
    const user = userEvent.setup();
    const { snapshot, rerender } = renderLibrary();

    const fixCount = () =>
      Number(
        /(\d+)\s*$/.exec(
          screen.getByRole('button', { name: /^Fix noise, blur, JPEG, colour/ }).textContent ?? '',
        )![1],
      );
    const beforeCount = fixCount();
    await user.click(screen.getByRole('button', { name: /^Fix noise, blur, JPEG, colour/ }));
    const toggle = within(screen.getByLabelText('Models')).getByRole('button', {
      name: /^Coming soon/,
    });
    if (toggle.getAttribute('aria-expanded') === 'false') {
      await user.click(toggle);
    }
    const soonRow = screen.getByRole('button', { name: 'LocalSR Colour v2, coming soon' });
    expect(soonRow.classList.contains('soon')).toBe(true);

    const updated = structuredClone(snapshot);
    const colour = updated.catalog.models.find((m) => m.model_id === 'localsr_colour_v2')!;
    delete colour.availability;
    colour.filename = 'localsr_colour_v2.safetensors';
    colour.size_bytes = 240_000_000;
    colour.sha256 = 'deadbeef';
    colour.download_url = 'https://example.com/localsr_colour_v2.safetensors';
    colour.automated_download_allowed = true;

    await rerender({ snapshot: updated });

    expect(fixCount()).toBe(beforeCount + 1);
    const list = screen.getByLabelText('Models');
    expect(
      within(list).queryByRole('button', { name: 'LocalSR Colour v2, coming soon' }),
    ).toBeNull();
    const normalRow = within(list).getByRole('button', { name: /^LocalSR Colour v2/ });
    expect(normalRow.classList.contains('soon')).toBe(false);
    expect(normalRow.querySelector('.time')).toBeTruthy();

    const items = [...list.querySelectorAll('.list-head, .row')];
    const soonHeadIdx = items.findIndex(
      (node) => node.classList.contains('list-head') && node.textContent?.includes('Coming soon'),
    );
    const normalIdx = items.indexOf(normalRow);
    expect(normalIdx).toBeGreaterThanOrEqual(0);
    expect(normalIdx).toBeLessThan(soonHeadIdx);

    await user.click(normalRow);
    expect(
      within(screen.getByLabelText('Model details')).getByRole('button', {
        name: 'Download 240 MB',
      }),
    ).toBeTruthy();
  });

  it('collapses coming-soon groups with more than 3 models by default, shows count, and expands on click', async () => {
    const user = userEvent.setup();
    renderLibrary();

    // Fix has > 3 coming-soon models -> collapsed by default with a count
    await user.click(screen.getByRole('button', { name: /^Fix noise, blur, JPEG, colour/ }));
    const list = screen.getByLabelText('Models');
    const fixToggle = within(list).getByRole('button', { name: /^Coming soon/ });
    expect(fixToggle.getAttribute('aria-expanded')).toBe('false');
    expect(list.querySelectorAll('.row.soon')).toHaveLength(0);
    const soonHead = fixToggle.closest('.list-head');
    expect(soonHead?.textContent).toMatch(/\b\d+\b/);

    // Expanding shows the coming-soon rows in one group at the end of the list
    await user.click(fixToggle);
    expect(fixToggle.getAttribute('aria-expanded')).toBe('true');
    const expandedRows = list.querySelectorAll('.row.soon');
    expect(expandedRows.length).toBeGreaterThan(3);

    // Every available row comes strictly before the single Coming soon header
    const items = [...list.querySelectorAll('.list-head, .row')];
    const soonHeads = items.filter(
      (node) => node.classList.contains('list-head') && node.textContent?.includes('Coming soon'),
    );
    expect(soonHeads).toHaveLength(1);
    const soonHeadIdx = items.indexOf(soonHeads[0]);
    for (const row of list.querySelectorAll('.row:not(.soon)')) {
      expect(items.indexOf(row)).toBeLessThan(soonHeadIdx);
    }
    for (const row of expandedRows) {
      expect(items.indexOf(row)).toBeGreaterThan(soonHeadIdx);
    }

    // Upscale photos has <= 3 coming-soon models -> expanded by default with a count
    await user.click(screen.getByRole('button', { name: /^Upscale photos/ }));
    const photoToggle = within(list).getByRole('button', { name: /^Coming soon/ });
    expect(photoToggle.getAttribute('aria-expanded')).toBe('true');
    const photoSoonRows = list.querySelectorAll('.row.soon');
    expect(photoSoonRows.length).toBeGreaterThan(0);
    expect(photoSoonRows.length).toBeLessThanOrEqual(3);

    // Clicking the expanded header collapses it
    await user.click(photoToggle);
    expect(photoToggle.getAttribute('aria-expanded')).toBe('false');
    expect(list.querySelectorAll('.row.soon')).toHaveLength(0);

    // Video (Labs) has 6 coming-soon models (> 3) -> collapsed by default
    await user.click(screen.getByRole('button', { name: /^Video \(Labs\)/ }));
    const videoToggle = within(list).getByRole('button', { name: /^Coming soon/ });
    expect(videoToggle.getAttribute('aria-expanded')).toBe('false');
    expect(list.querySelectorAll('.row.soon')).toHaveLength(0);
  });
});

describe('ModelLibrary download error', () => {
  it('copies the app lines, the model line and the raw text with Copy details', async () => {
    const user = userEvent.setup();
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
    resetErrorContext();
    setErrorContext({ version: '0.8.0-beta', engine: 'CPU' });
    renderLibrary(undefined, {}, { downloadErrors: { hat_s_x4: 'Error: checksum mismatch' } });
    const row = screen
      .getAllByRole('button', { name: /^HAT-S ×4/ })
      .find((button) => button.classList.contains('row'))!;
    await user.click(row);
    const detail = screen.getByLabelText('Model details');
    const alert = within(detail).getByRole('alert');
    expect(alert.textContent).toContain('checksum mismatch');
    expect(alert.textContent).not.toContain('Error:');
    await user.click(within(alert).getByRole('button', { name: 'Copy details' }));
    const lines = String(writeText.mock.calls[0][0]).split('\n');
    expect(lines[0]).toBe('LocalSR 0.8.0-beta');
    expect(lines).toContain('Engine: CPU');
    expect(lines.some((line) => /^Model: HAT-S .*\(hat_s_x4\)$/.test(line))).toBe(true);
    expect(lines.at(-1)).toBe('Error: checksum mismatch');
    resetErrorContext();
  });
});

describe('W-03 Library wording', () => {
  it('a Shield model says what commercial use leaves out', async () => {
    const user = userEvent.setup();
    renderLibrary(
      (snapshot) => {
        snapshot.catalog = {
          ...snapshot.catalog,
          models: snapshot.catalog.models.map((model) =>
            model.model_id === 'localsr_faces_x1' ? { ...model, installed: true } : model,
          ),
        };
      },
      { select: 'localsr_faces_x1' },
    );

    const detail = screen.getByLabelText('Model details');
    expect(
      within(detail).getByText('Allowed, except in a product that competes with LocalSR'),
    ).toBeTruthy();
    await user.click(within(detail).getByRole('button', { name: 'About Commercial use' }));
    expect(
      within(detail).getByText(
        'PolyForm Shield lets you use the model and its results, also for paid work, but not to build a competing upscaler or restorer.',
      ),
    ).toBeTruthy();

    // Also matches a license name starting with "PolyForm Shield" (space).
    cleanup();
    renderLibrary(
      (snapshot) => {
        snapshot.catalog = {
          ...snapshot.catalog,
          models: snapshot.catalog.models.map((model) =>
            model.model_id === 'hat_s_x4'
              ? { ...model, license_name: 'PolyForm Shield 1.0.0' }
              : model,
          ),
        };
      },
      { select: 'hat_s_x4' },
    );
    expect(
      within(screen.getByLabelText('Model details')).getByText(
        'Allowed, except in a product that competes with LocalSR',
      ),
    ).toBeTruthy();

    // A CC BY model keeps "Allowed · attribution kept" and has no Commercial use help tip.
    cleanup();
    renderLibrary(undefined, { select: 'realplksr_nomoswebphoto_x4' });
    const ccDetail = screen.getByLabelText('Model details');
    expect(within(ccDetail).getByText('Allowed · attribution kept')).toBeTruthy();
    expect(within(ccDetail).queryByRole('button', { name: 'About Commercial use' })).toBeNull();
  });

  it("Faces shows the finder's size beside its own", () => {
    renderLibrary(
      (snapshot) => {
        snapshot.catalog = {
          ...snapshot.catalog,
          models: snapshot.catalog.models.map((model) =>
            model.model_id === 'localsr_faces_x1' ? { ...model, installed: true } : model,
          ),
        };
      },
      { select: 'localsr_faces_x1' },
    );
    const detail = screen.getByLabelText('Model details');
    expect(within(detail).getByText('69 MB + 3.8 MB face finder')).toBeTruthy();

    // A step model serving Text shows the text finder's size beside its own.
    cleanup();
    renderLibrary(
      (snapshot) => {
        const base = snapshot.catalog.models.find((m) => m.model_id === 'migan')!;
        snapshot.catalog = {
          ...snapshot.catalog,
          models: [
            ...snapshot.catalog.models,
            {
              ...base,
              model_id: 'test_text_redraw',
              name: 'Test Text Redraw',
              display_name: 'Test Text Redraw',
              purposes: ['text'],
              size_bytes: 12_000_000,
              installed: true,
            },
          ],
        };
      },
      { select: 'test_text_redraw' },
    );
    expect(
      within(screen.getByLabelText('Model details')).getByText('12 MB + 4.7 MB text finder'),
    ).toBeTruthy();
  });

  it('a too-heavy size can be downloaded but not chosen', async () => {
    const user = userEvent.setup();
    const download = vi.fn(async () => {});
    renderLibrary(
      (snapshot) => {
        snapshot.capabilities.devices = [
          {
            id: 'mps',
            type: 'gpu',
            name: 'Apple M1',
            total_memory: 1024 ** 3,
            free_memory: 512 * 1024 ** 2,
            supports_fp16: true,
            is_integrated: true,
            recommended_tile_sizes: [256],
          },
        ];
        snapshot.settings.device_id = 'mps';
        snapshot.catalog = {
          ...snapshot.catalog,
          models: snapshot.catalog.models.map((model) =>
            model.model_id === 'hat_l_x4_imagenet' ? { ...model, installed: false } : model,
          ),
        };
      },
      {
        slot: 'primary',
        task: 'upscale',
        content: 'photo',
        quality: 'quick',
        select: 'hat_l_x4_imagenet',
      },
      { download },
    );

    const detail = screen.getByLabelText('Model details');
    const dlBtn = within(detail).getByRole('button', {
      name: 'Download 166 MB',
    }) as HTMLButtonElement;
    expect(dlBtn.disabled).toBe(false);
    expect(dlBtn.title).toBe(
      'Too heavy for this computer. You can still download it, for example to move it to another one.',
    );

    const useBtn = within(detail).getByRole('button', {
      name: 'Use for this job',
    }) as HTMLButtonElement;
    expect(useBtn.disabled).toBe(true);

    await user.click(dlBtn);
    expect(download).toHaveBeenCalledWith(
      expect.objectContaining({ model_id: 'hat_l_x4_imagenet' }),
      false,
    );
  });
});

describe('SPEC §5 recommended size defaults on opening a multi-size family', () => {
  it('opens SeedVR2-3B on a 16 GB GPU (Best) directly to FP8 and WindowSeat on 12 GB GPU to Medium Q3', async () => {
    const user = userEvent.setup();
    renderLibrary(
      (snapshot) => {
        snapshot.settings.device_id = 'cuda:0';
        snapshot.settings.selected_video_model_id = 'frame_by_frame';
        snapshot.capabilities.devices = [
          {
            id: 'cuda:0',
            type: 'cuda',
            name: 'RTX 4080 16 GB',
            total_memory: 16 * 1024 ** 3,
            free_memory: 14 * 1024 ** 3,
            supports_fp16: true,
            is_integrated: false,
            recommended_tile_sizes: [256, 512],
          },
          {
            id: 'cpu',
            type: 'cpu',
            name: 'CPU',
            total_memory: 32 * 1024 ** 3,
            free_memory: 24 * 1024 ** 3,
            supports_fp16: false,
            is_integrated: false,
            recommended_tile_sizes: [128, 256],
          },
        ];
        snapshot.engine = {
          protocol_version: 1,
          minimum_protocol_version: 1,
          engine_id: 'test',
          engine_version: '0.8.0',
          features: ['image_edit', 'image_dereflect', 'image_kandinsky_sr'],
          model_formats: [],
          video_engines: ['spandrel_image', 'seedvr2', 'flashvsr', 'kandinsky_vsr'],
        };
        for (const v of snapshot.catalog.video_models) v.installed = false;
        for (const s of snapshot.edit.step_models ?? []) s.installed = false;
      },
      { quality: 'best', task: 'video', slot: 'primary' },
    );

    await user.click(screen.getByRole('button', { name: /^Video \(Labs\)/ }));
    await user.click(screen.getByRole('button', { name: /^SeedVR2-3B/ }));
    const detail = screen.getByLabelText('Model details');
    expect(within(detail).getByRole('heading', { name: 'SeedVR2-3B' })).toBeTruthy();
    expect(
      within(within(detail).getByRole('list', { name: 'Sizes of this model' }))
        .getByRole('button', { name: /^Compact, SeedVR2-3B FP8/ })
        .getAttribute('aria-current'),
    ).toBe('true');
    expect(detail.textContent).toContain('Recommended for this computer');
    expect(detail.textContent).not.toContain('Your choice');

    await user.click(screen.getByRole('button', { name: /^Fix noise, blur, JPEG, colour/ }));
    await user.click(screen.getByRole('button', { name: /^WindowSeat/ }));
    expect(within(detail).getByRole('heading', { name: 'WindowSeat' })).toBeTruthy();
    expect(
      within(within(detail).getByRole('list', { name: 'Sizes of this model' }))
        .getByRole('button', { name: /^Medium, Q3/ })
        .getAttribute('aria-current'),
    ).toBe('true');
    expect(detail.textContent).toContain('Recommended for this computer');
    expect(detail.textContent).not.toContain('Your choice');
    expect(within(detail).getByRole('button', { name: 'Download 10.2 GB' })).toBeTruthy();
  });
});

describe('Model library rows, sizes and pictures (GUI check 18 Dec, item 7)', () => {
  const text = (node: Element | null | undefined) =>
    node?.textContent?.replace(/\s+/g, ' ').trim() ?? '';
  const detail = () => screen.getByLabelText('Model details');

  it('a family row has no chips: it names its sizes and shows the size the details open with', async () => {
    const user = userEvent.setup();
    const { snapshot } = renderLibrary();
    await user.click(screen.getByRole('button', { name: /^Video \(Labs\)/ }));
    const row = screen.getByRole('button', { name: /^SeedVR2-3B/ });
    const members = snapshot.catalog.video_models.filter((model) => model.family === 'seedvr2_3b');
    expect(text(row.querySelector('.name small'))).toBe(`${members.length} sizes`);
    expect(document.querySelector('.quant-chip, .quant-strip')).toBeNull();
    expect(text(row)).not.toContain('Pick quantisation');
    await user.click(row);
    const activeSize = within(within(detail()).getByRole('list', { name: 'Sizes of this model' }))
      .getAllByRole('button')
      .find((button) => button.getAttribute('aria-current') === 'true');
    const activeTag = text(activeSize?.querySelector('.size-tag'));
    const shown = members.find((model) => model.name.replace(/\s+—\s+Labs$/, '') === activeTag)!;
    expect(shown).toBeTruthy();
    // One size: its download, not a range, and its own state.
    expect(text(row.querySelector('.right:not(.time) b'))).toBe(
      formatBytes(shown.total_size_bytes),
    );
    expect(text(row.querySelector('.right:not(.time)'))).not.toContain('–');
    expect(text(row.querySelector('.right:not(.time) span'))).toBe(
      shown.installed ? 'Installed' : 'Not downloaded',
    );
    // A one-size family is a plain row.
    expect(
      text(screen.getByRole('button', { name: /^FlashVSR v1\.1/ }).querySelector('.name')),
    ).not.toMatch(/sizes?$/);
  });

  it('an Edit family row names its sizes; a one-size family carries no tag', async () => {
    const user = userEvent.setup();
    const { snapshot } = renderLibrary(undefined, { task: 'edit', slot: 'edit' });
    await user.click(screen.getByRole('button', { name: /^Edit/ }));
    const qwen = snapshot.edit.models.filter((model) => model.family === 'qwen-image-edit-2511');
    const qwenRow = screen.getByRole('button', { name: /^Qwen Image Edit 2511/ });
    expect(text(qwenRow.querySelector('.name small'))).toBe(`${qwen.length} sizes`);
    expect(text(qwenRow)).not.toContain('Pick quantisation');
    expect(text(qwenRow.querySelector('.right:not(.time)'))).not.toContain('–');
    const single = Array.from(document.querySelectorAll('.row')).filter((node) =>
      text(node.querySelector('.name')).startsWith('MAGE'),
    );
    for (const node of single) expect(node.querySelector('.name small')).toBeNull();
    expect(document.querySelector('.quant-chip, .quant-strip')).toBeNull();
  });

  it('a video job does not list Strict faithful unless one of them is chosen', () => {
    renderLibrary(undefined, { task: 'video', slot: 'primary' });
    expect(screen.queryByRole('button', { name: /^HAT-S ×4/ })).toBeNull();
    expect(screen.queryByRole('button', { name: /^HAT-L ×4/ })).toBeNull();
    cleanup();
    renderLibrary((snapshot) => (snapshot.settings.selected_model_id = 'hat_s_x4'), {
      task: 'video',
      slot: 'primary',
    });
    expect(screen.getByRole('button', { name: /^HAT-S ×4/ })).toBeTruthy();
    expect(screen.queryByRole('button', { name: /^HAT-L ×4/ })).toBeNull();
    cleanup();
    // A photo job keeps the block.
    renderLibrary(undefined, { task: 'upscale', slot: 'primary' });
    expect(screen.getByRole('button', { name: /^HAT-S ×4/ })).toBeTruthy();
  });

  it("the header names the video's content, never Photo for a video", () => {
    const header = (content: Exclude<ContentKind, 'face'>) => {
      renderLibrary(undefined, { task: 'video', slot: 'primary', quality: 'best', content });
      const found = screen.getByText(/^Choosing for /).textContent?.trim();
      cleanup();
      return found;
    };
    expect(header('photo')).toBe('Choosing for Video · Best');
    expect(header('illustration')).toBe('Choosing for Video · Best · Animation');
    expect(header('film')).toBe('Choosing for Video · Best · Film');
    expect(header('old_video')).toBe('Choosing for Video · Best · Old video');
    renderLibrary(undefined, {
      task: 'upscale',
      slot: 'primary',
      quality: 'best',
      content: 'photo',
    });
    expect(screen.getByText(/^Choosing for /).textContent?.trim()).toBe(
      'Choosing for Upscale · Best · Photo',
    );
  });

  it('a video job never says Photo: header, pin button and time card (GUI round 2, #17)', async () => {
    const user = userEvent.setup();
    const clip = (snapshot: AppSnapshot) => {
      timedMac(snapshot);
      snapshot.media = [
        {
          id: 'clip-1',
          name: 'tape.mp4',
          path: '/video/tape.mp4',
          kind: 'video',
          width: 768,
          height: 576,
          fps: 25,
          frame_count: 250,
          duration_seconds: 10,
          probe_status: 'ready',
          preview_data_url: '',
          error: '',
          selected: true,
          beside_folder: '/video',
        },
      ];
    };
    const open = async (content: Exclude<ContentKind, 'face'>) => {
      renderLibrary(
        clip,
        { task: 'video', slot: 'primary', quality: 'quick', content },
        speedsOf(measuredNomos),
      );
      await user.click(rowOf(/^RealPLKSR ×4 NomosWebPhoto/));
      return screen.getByLabelText('Model details');
    };
    let detail = await open('photo');
    expect(screen.getByText(/^Choosing for /).textContent?.trim()).toBe(
      'Choosing for Video · Quick',
    );
    expect(within(detail).getByRole('button', { name: 'Make my Quick · Video' })).toBeTruthy();
    // The time is per frame, for this clip's own frame size, never a photo's.
    const timeHere = () =>
      [...detail.querySelectorAll('.facts > div')]
        .find((fact) => fact.querySelector('dt')?.textContent === 'Time here')
        ?.querySelector('dd small')?.textContent ?? '';
    await waitFor(() => expect(timeHere()).toBe('this frame, 768 × 576'));
    expect(detail.textContent).not.toMatch(/this photo|· Photo/);
    cleanup();
    detail = await open('illustration');
    expect(within(detail).getByRole('button', { name: 'Make my Quick · Animation' })).toBeTruthy();
  });

  it('a model without a picture says so, in the picture’s place', async () => {
    const user = userEvent.setup();
    renderLibrary();
    await user.click(screen.getByRole('button', { name: /^Video \(Labs\)/ }));
    await user.click(screen.getByRole('button', { name: /^SeedVR2-7B/ }));
    expect(within(detail()).getByText('No example picture yet.')).toBeTruthy();
    await user.click(screen.getByRole('button', { name: /^SeedVR2-3B/ }));
    expect(within(detail()).queryByText('No example picture yet.')).toBeNull();
  });

  it('Download is a plain button with the reason as its title when no size fits', async () => {
    const user = userEvent.setup();
    // SeedVR2-7B needs a 24 GB Mac; this one has 16 GB.
    renderLibrary((snapshot) => {
      snapshot.capabilities.devices = [
        {
          id: 'mps',
          type: 'mps',
          name: 'Apple M1 Pro',
          total_memory: 16 * 1024 ** 3,
          free_memory: 12 * 1024 ** 3,
          supports_fp16: true,
          is_integrated: true,
          recommended_tile_sizes: [256, 512],
        },
      ];
      snapshot.capabilities.system_ram_total = 16 * 1024 ** 3;
      snapshot.settings.device_id = 'mps';
      snapshot.engine = {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: 'test',
        engine_version: '0.8.0',
        features: [],
        model_formats: [],
        video_engines: ['seedvr2'],
      };
    });
    await user.click(screen.getByRole('button', { name: /^Video \(Labs\)/ }));
    await user.click(screen.getByRole('button', { name: /^SeedVR2-7B/ }));
    const sizes = within(detail()).getByRole('list', { name: 'Sizes of this model' });
    expect(text(sizes.parentElement)).toContain('No size fits right now.');
    const download = within(detail()).getByRole('button', { name: /^Download/ });
    expect(download.classList.contains('primary')).toBe(false);
    expect(download.getAttribute('title')).toBe(
      'Too heavy for this computer. You can still download it, for example to move it to another one.',
    );
  });

  it('shows preparing rows as Preparing for this Mac with no Cancel button', async () => {
    const user = userEvent.setup();
    const cancelDownload = vi.fn(async () => {});
    const { snapshot } = renderLibrary(
      undefined,
      {},
      {
        downloads: [
          {
            model_id: 'hat_s_x4',
            status: 'downloading',
            progress: 40,
            downloaded_bytes: 0,
            total_bytes: 0,
            phase: 'preparing',
            received_bytes: 0,
          },
        ],
        cancelDownload,
      },
    );
    const list = screen.getByRole('region', { name: 'Model downloads' });
    expect(list.textContent).toContain('Preparing for this Mac');
    expect(list.textContent).not.toContain('Downloads · 1 active');
    expect(list.textContent).toContain('40%');
    expect(within(list).queryByRole('button', { name: /cancel/i })).toBeNull();

    // Mixed: a real download still offers Cancel, while the preparing row does not.
    cleanup();
    const other = snapshot.catalog.models.find((m) => m.model_id !== 'hat_s_x4')!;
    renderLibrary(
      undefined,
      {},
      {
        downloads: [
          {
            model_id: 'hat_s_x4',
            status: 'downloading',
            progress: 40,
            downloaded_bytes: 0,
            total_bytes: 0,
            phase: 'preparing',
            received_bytes: 0,
          },
          {
            model_id: other.model_id,
            status: 'downloading',
            progress: 25,
            downloaded_bytes: 5_000_000,
            total_bytes: 20_000_000,
          },
        ],
        cancelDownload,
      },
    );
    const mixed = screen.getByRole('region', { name: 'Model downloads' });
    expect(mixed.textContent).toContain('Downloads · 1 active');
    const cancelButtons = within(mixed).getAllByRole('button', { name: /cancel/i });
    expect(cancelButtons).toHaveLength(1);
    await user.click(cancelButtons[0]);
    expect(cancelDownload).toHaveBeenCalledWith(other.model_id);
  });

  it('enables Download {{size}}, then try for uninstalled models, honours resumable bytes, terms, and offline state', async () => {
    const user = userEvent.setup();
    const tryOnPhoto = vi.fn();
    renderLibrary(
      (snapshot) => {
        const target = snapshot.catalog.models.find((m) => m.model_id === 'hat_s_x4')!;
        target.installed = false;
        target.size_bytes = 120_000_000;
        target.automated_download_allowed = true;
        target.terms_acceptance_required = false;
      },
      { slot: 'primary', task: 'upscale', content: 'photo', quality: 'quick' },
      { tryOnPhoto, keptDownloadBytes: { hat_s_x4: 20_000_000 } },
    );

    await user.click(screen.getByRole('button', { name: /^HAT-S ×4/ }));
    const detail = screen.getByLabelText('Model details');
    const tryBtn = within(detail).getByRole('button', {
      name: 'Download 100 MB, then try',
    }) as HTMLButtonElement;
    expect(tryBtn.disabled).toBe(false);
    await user.click(tryBtn);
    expect(tryOnPhoto).toHaveBeenCalledTimes(1);

    // Offline disables download-dependent try action with explanation.
    cleanup();
    renderLibrary(
      (snapshot) => {
        const target = snapshot.catalog.models.find((m) => m.model_id === 'hat_s_x4')!;
        target.installed = false;
        target.size_bytes = 120_000_000;
      },
      { slot: 'primary', task: 'upscale', content: 'photo', quality: 'quick' },
      { tryOnPhoto: vi.fn(), offline: true },
    );
    await user.click(screen.getByRole('button', { name: /^HAT-S ×4/ }));
    const offlineBtn = within(screen.getByLabelText('Model details')).getByRole('button', {
      name: 'Download 120 MB, then try',
    }) as HTMLButtonElement;
    expect(offlineBtn.disabled).toBe(true);
    expect(offlineBtn.title).toBe('Connect to the internet to download the required models.');
  });
});

describe('ModelLibrary local quant and optimisation notes', () => {
  const GIB = 1024 ** 3;

  function configureMac(
    snapshot: AppSnapshot,
    options: {
      ramGb?: number;
      availableGb?: number;
      mlx?: boolean;
      precision?: string;
      arch?: 'arm64' | 'x64';
      deviceId?: string;
    } = {},
  ) {
    const ramGb = options.ramGb ?? 16;
    const availableGb = options.availableGb ?? Math.round(ramGb * 0.7);
    const deviceId = options.deviceId ?? 'mps';
    snapshot.capabilities.system_ram_total = ramGb * GIB;
    snapshot.capabilities.system_ram_available = availableGb * GIB;
    snapshot.capabilities.devices = [
      {
        id: 'mps',
        type: 'mps',
        name: 'Apple M1 Pro GPU',
        total_memory: ramGb * GIB,
        free_memory: availableGb * GIB,
        supports_fp16: true,
        is_integrated: true,
        recommended_tile_sizes: [128, 256, 512],
      },
      {
        id: 'cpu',
        type: 'cpu',
        name: 'Apple M1 Pro CPU',
        total_memory: ramGb * GIB,
        free_memory: availableGb * GIB,
        supports_fp16: false,
        is_integrated: true,
        recommended_tile_sizes: [128, 256],
      },
    ];
    snapshot.settings.device_id = deviceId;
    snapshot.settings.precision = options.precision ?? 'auto';
    if (options.arch) {
      snapshot.build = { arch: options.arch, labs: false, emulated: false };
    }
    snapshot.engine = {
      protocol_version: 1,
      minimum_protocol_version: 1,
      engine_id: 'test',
      engine_version: '0.8.0',
      features: ['image', 'image_kandinsky_sr', 'image_edit', 'video_seedvr2'],
      model_formats: [],
      video_engines: options.mlx === false ? ['seedvr2'] : ['seedvr2', 'flashvsr'],
    };
  }

  function configureCuda(
    snapshot: AppSnapshot,
    options: { vramGb?: number; ramGb?: number; videoEngines?: string[] } = {},
  ) {
    const vramGb = options.vramGb ?? 16;
    const ramGb = options.ramGb ?? 32;
    snapshot.capabilities.system_ram_total = ramGb * GIB;
    snapshot.capabilities.system_ram_available = Math.round(ramGb * 0.7) * GIB;
    snapshot.capabilities.devices = [
      {
        id: 'cuda:0',
        type: 'cuda',
        name: 'NVIDIA GeForce RTX 4080',
        total_memory: vramGb * GIB,
        free_memory: Math.round(vramGb * 0.85) * GIB,
        supports_fp16: true,
        is_integrated: false,
        recommended_tile_sizes: [256, 512],
      },
      {
        id: 'cpu',
        type: 'cpu',
        name: 'Desktop CPU',
        total_memory: ramGb * GIB,
        free_memory: Math.round(ramGb * 0.7) * GIB,
        supports_fp16: false,
        is_integrated: false,
        recommended_tile_sizes: [128, 256],
      },
    ];
    snapshot.settings.device_id = 'cuda:0';
    snapshot.engine = {
      protocol_version: 1,
      minimum_protocol_version: 1,
      engine_id: 'test',
      engine_version: '0.8.0',
      features: ['image', 'image_kandinsky_sr', 'image_edit', 'video_seedvr2'],
      model_formats: [],
      video_engines: options.videoEngines ?? ['seedvr2', 'flashvsr'],
    };
  }

  it('shows the Kandinsky ImageSR Q8 MLX note only when Apple Silicon and MLX conditions hold', async () => {
    const user = userEvent.setup();
    renderLibrary((snapshot) => configureMac(snapshot), { slot: 'primary' });
    await user.click(screen.getByRole('button', { name: /^Kandinsky ImageSR 2\.0/ }));
    const activeQ8 = screen
      .getByRole('list', { name: 'Sizes of this model' })
      .querySelector<HTMLButtonElement>('button.size-box[aria-current="true"]')!;
    expect(activeQ8.querySelector('.size-box-local-note')?.textContent).toBe(
      "On this Mac it runs as LocalSR's own 8-bit version, built on first use: about a third faster, less memory.",
    );

    // BF16 does not use the ConvRot Q8 MLX path.
    await user.click(
      within(screen.getByRole('list', { name: 'Sizes of this model' })).getByRole('button', {
        name: /BF16/,
      }),
    );
    expect(document.body.querySelector('.size-box-local-note')).toBeNull();

    // Hidden on Apple Silicon when MLX is not usable.
    cleanup();
    renderLibrary((snapshot) => configureMac(snapshot, { mlx: false }), { slot: 'primary' });
    await user.click(screen.getByRole('button', { name: /^Kandinsky ImageSR 2\.0/ }));
    expect(document.body.querySelector('.size-box-local-note')).toBeNull();

    // Hidden when precision forces fp16 (engine only uses MLX for bf16).
    cleanup();
    renderLibrary((snapshot) => configureMac(snapshot, { precision: 'fp16' }), { slot: 'primary' });
    await user.click(screen.getByRole('button', { name: /^Kandinsky ImageSR 2\.0/ }));
    expect(document.body.querySelector('.size-box-local-note')).toBeNull();

    // Hidden when available RAM is below MLX_MIN_BYTES (8 GiB).
    cleanup();
    renderLibrary((snapshot) => configureMac(snapshot, { availableGb: 7 }), { slot: 'primary' });
    await user.click(screen.getByRole('button', { name: /^Kandinsky ImageSR 2\.0/ }));
    expect(document.body.querySelector('.size-box-local-note')).toBeNull();

    // Hidden when authoritative photoPlans says MPS (e.g. LOCALSR_KANDINSKY_MLX=0).
    cleanup();
    renderLibrary(
      (snapshot) => configureMac(snapshot),
      { slot: 'primary' },
      {
        photoPlans: {
          kandinsky_imagesr_2_q8: {
            model_id: 'kandinsky_imagesr_2_q8',
            admitted: true,
            execution_unit: 'mps',
            plan: 'stream_whole_vae',
            runs_in_parts: true,
            uses_host_ram: false,
            may_change_seams: false,
            reason_code: 'ok',
            pool: 'unified',
            required_bytes: 7 * GIB,
            available_bytes: 11 * GIB,
            host_required_bytes: 0,
            host_available_bytes: 11 * GIB,
          },
        },
      },
    );
    await user.click(screen.getByRole('button', { name: /^Kandinsky ImageSR 2\.0/ }));
    expect(document.body.querySelector('.size-box-local-note')).toBeNull();

    // Shown when authoritative photoPlans confirms execution_unit === 'mlx'.
    cleanup();
    renderLibrary(
      (snapshot) => configureMac(snapshot),
      { slot: 'primary' },
      {
        photoPlans: {
          kandinsky_imagesr_2_q8: {
            model_id: 'kandinsky_imagesr_2_q8',
            admitted: true,
            execution_unit: 'mlx',
            plan: 'mlx',
            runs_in_parts: false,
            uses_host_ram: false,
            may_change_seams: false,
            reason_code: 'ok',
            pool: 'unified',
            required_bytes: 7 * GIB,
            available_bytes: 11 * GIB,
            host_required_bytes: 0,
            host_available_bytes: 11 * GIB,
          },
        },
      },
    );
    await user.click(screen.getByRole('button', { name: /^Kandinsky ImageSR 2\.0/ }));
    expect(document.body.querySelector('.size-box-local-note')?.textContent).toBe(
      "On this Mac it runs as LocalSR's own 8-bit version, built on first use: about a third faster, less memory.",
    );

    // Hidden on x64 architecture even if a fixture lists mps.
    cleanup();
    renderLibrary((snapshot) => configureMac(snapshot, { arch: 'x64' }), { slot: 'primary' });
    await user.click(screen.getByRole('button', { name: /^Kandinsky ImageSR 2\.0/ }));
    expect(document.body.querySelector('.size-box-local-note')).toBeNull();

    // Hidden on CUDA/ROCm even when flashvsr is in video_engines.
    cleanup();
    renderLibrary((snapshot) => configureCuda(snapshot), { slot: 'primary' });
    await user.click(screen.getByRole('button', { name: /^Kandinsky ImageSR 2\.0/ }));
    expect(document.body.querySelector('.size-box-local-note')).toBeNull();

    // Hidden on CPU on a Mac.
    cleanup();
    renderLibrary((snapshot) => configureMac(snapshot, { deviceId: 'cpu' }), { slot: 'primary' });
    await user.click(screen.getByRole('button', { name: /^Kandinsky ImageSR 2\.0/ }));
    expect(document.body.querySelector('.size-box-local-note')).toBeNull();
  });

  it('shows the SeedVR2-3B Q4 MLX repack note only on Apple Silicon with MLX', async () => {
    const user = userEvent.setup();
    renderLibrary((snapshot) => configureMac(snapshot), { slot: 'browse' });
    await user.click(screen.getByRole('button', { name: /^Video/ }));
    await user.click(screen.getByRole('button', { name: /^SeedVR2-3B/ }));
    const list = screen.getByRole('list', { name: 'Sizes of this model' });
    await user.click(within(list).getByRole('button', { name: /SeedVR2-3B Q4/ }));
    const activeQ4 = list.querySelector<HTMLButtonElement>('button.size-box[aria-current="true"]')!;
    expect(activeQ4.querySelector('.size-box-local-note')?.textContent).toBe(
      'On this Mac LocalSR repacks it for MLX: about 3.8× faster than the standard path.',
    );

    // Other SeedVR2-3B sizes do not use MLX Q4 repacking.
    await user.click(within(list).getByRole('button', { name: /Full detail/ }));
    expect(document.body.querySelector('.size-box-local-note')).toBeNull();

    // Hidden on Apple Silicon when MLX is not usable.
    cleanup();
    renderLibrary((snapshot) => configureMac(snapshot, { mlx: false }), { slot: 'browse' });
    await user.click(screen.getByRole('button', { name: /^Video/ }));
    await user.click(screen.getByRole('button', { name: /^SeedVR2-3B/ }));
    await user.click(
      within(screen.getByRole('list', { name: 'Sizes of this model' })).getByRole('button', {
        name: /SeedVR2-3B Q4/,
      }),
    );
    expect(document.body.querySelector('.size-box-local-note')).toBeNull();

    // Hidden on Windows/Linux CUDA/ROCm.
    cleanup();
    renderLibrary((snapshot) => configureCuda(snapshot), { slot: 'browse' });
    await user.click(screen.getByRole('button', { name: /^Video/ }));
    await user.click(screen.getByRole('button', { name: /^SeedVR2-3B/ }));
    await user.click(
      within(screen.getByRole('list', { name: 'Sizes of this model' })).getByRole('button', {
        name: /SeedVR2-3B Q4/,
      }),
    );
    expect(document.body.querySelector('.size-box-local-note')).toBeNull();
  });

  it('shows the FLUX.2 klein Q4_0 8 GB Mac note only on 8 GB Apple Silicon Macs', async () => {
    const user = userEvent.setup();
    renderLibrary((snapshot) => configureMac(snapshot, { ramGb: 8, availableGb: 6 }), {
      slot: 'edit',
    });
    await user.click(screen.getByRole('button', { name: /^FLUX\.2 klein 4B/ }));
    const list = screen.getByRole('list', { name: 'Sizes of this model' });
    await user.click(within(list).getByRole('button', { name: /Q4_0/ }));
    const activeQ4 = list.querySelector<HTMLButtonElement>('button.size-box[aria-current="true"]')!;
    expect(activeQ4.querySelector('.size-box-local-note')?.textContent).toBe(
      'On this 8 GB Mac LocalSR uses its staged low-memory setup for 512 px edits.',
    );

    // Hidden on Q8_0 even on an 8 GB Mac.
    await user.click(within(list).getByRole('button', { name: /Q8_0/ }));
    expect(document.body.querySelector('.size-box-local-note')).toBeNull();

    // Hidden on a 16 GB Mac (where the 8 GB tier does not apply).
    cleanup();
    renderLibrary((snapshot) => configureMac(snapshot, { ramGb: 16 }), { slot: 'edit' });
    await user.click(screen.getByRole('button', { name: /^FLUX\.2 klein 4B/ }));
    await user.click(
      within(screen.getByRole('list', { name: 'Sizes of this model' })).getByRole('button', {
        name: /Q4_0/,
      }),
    );
    expect(document.body.querySelector('.size-box-local-note')).toBeNull();

    // Hidden on CUDA.
    cleanup();
    renderLibrary((snapshot) => configureCuda(snapshot, { vramGb: 8, ramGb: 16 }), {
      slot: 'edit',
    });
    await user.click(screen.getByRole('button', { name: /^FLUX\.2 klein 4B/ }));
    await user.click(
      within(screen.getByRole('list', { name: 'Sizes of this model' })).getByRole('button', {
        name: /Q4_0/,
      }),
    );
    expect(document.body.querySelector('.size-box-local-note')).toBeNull();
  });

  it('shows the Kandinsky 5.0 I2I Lite INT8 note only where it fits (24 GB+ Mac or 16 GB+ GPU)', async () => {
    const user = userEvent.setup();
    renderLibrary((snapshot) => configureMac(snapshot, { ramGb: 24, availableGb: 18 }), {
      slot: 'edit',
    });
    await user.click(screen.getByRole('button', { name: /^Kandinsky 5\.0 I2I Lite/ }));
    expect(document.body.querySelector('.model-local-note')?.textContent).toBe(
      'On this Mac LocalSR loads the transformer in its own 8-bit format and streams the text encoder from disk.',
    );

    // Shown with graphics-card copy on 16 GB CUDA/ROCm.
    cleanup();
    renderLibrary((snapshot) => configureCuda(snapshot, { vramGb: 16 }), { slot: 'edit' });
    await user.click(screen.getByRole('button', { name: /^Kandinsky 5\.0 I2I Lite/ }));
    expect(document.body.querySelector('.model-local-note')?.textContent).toBe(
      'On this graphics card LocalSR loads the transformer in its own 8-bit format and streams the text encoder from disk.',
    );

    // Hidden on 16 GB Mac where it cannot run (listed under "Show 1 more model that needs more memory").
    cleanup();
    renderLibrary((snapshot) => configureMac(snapshot, { ramGb: 16 }), { slot: 'edit' });
    await user.click(screen.getByRole('button', { name: /^Show \d+ more model/ }));
    await user.click(screen.getByRole('button', { name: /^Kandinsky 5\.0 I2I Lite/ }));
    expect(document.body.querySelector('.model-local-note')).toBeNull();

    // Hidden on 12 GB discrete GPU where it cannot run.
    cleanup();
    renderLibrary((snapshot) => configureCuda(snapshot, { vramGb: 12 }), { slot: 'edit' });
    await user.click(screen.getByRole('button', { name: /^Show \d+ more model/ }));
    await user.click(screen.getByRole('button', { name: /^Kandinsky 5\.0 I2I Lite/ }));
    expect(document.body.querySelector('.model-local-note')).toBeNull();
  });

  it('shows the Qwen Image Edit 2511 Small own-quant note only on Small where it fits', async () => {
    const user = userEvent.setup();
    renderLibrary((snapshot) => configureMac(snapshot, { ramGb: 16 }), { slot: 'edit' });
    await user.click(screen.getByRole('button', { name: /^Qwen Image Edit 2511/ }));
    const list = screen.getByRole('list', { name: 'Sizes of this model' });
    await user.click(within(list).getByRole('button', { name: /Q2_K mix/ }));
    const activeSmall = list.querySelector<HTMLButtonElement>(
      'button.size-box[aria-current="true"]',
    )!;
    expect(activeSmall.querySelector('.size-box-local-note')?.textContent).toBe(
      "LocalSR's own mixed quantisation: smaller download and slightly less memory than standard Q2_K.",
    );

    // Hidden on standard Q2_K.
    await user.click(within(list).getByRole('button', { name: /Compact, Q2_K/ }));
    expect(document.body.querySelector('.size-box-local-note')).toBeNull();

    // Hidden on an 8 GB Mac where Qwen Small cannot run.
    cleanup();
    renderLibrary((snapshot) => configureMac(snapshot, { ramGb: 8, availableGb: 6 }), {
      slot: 'edit',
    });
    await user.click(screen.getByRole('button', { name: /^Show \d+ more model/ }));
    await user.click(screen.getByRole('button', { name: /^Qwen Image Edit 2511/ }));
    await user.click(
      within(screen.getByRole('list', { name: 'Sizes of this model' })).getByRole('button', {
        name: /Q2_K mix/,
      }),
    );
    expect(document.body.querySelector('.size-box-local-note')).toBeNull();
  });

  it('renders German local quant notes with standard ß when locale is de', async () => {
    const user = userEvent.setup();
    const { resetLocaleForTests, setLocalePreference } = await import('./lib/i18n');
    setLocalePreference('de');
    try {
      renderLibrary((snapshot) => configureMac(snapshot), { slot: 'primary' });
      await user.click(screen.getByRole('button', { name: /^Kandinsky ImageSR 2\.0/ }));
      expect(document.body.querySelector('.size-box-local-note')?.textContent).toBe(
        'Auf diesem Mac läuft es als LocalSRs eigene 8-Bit-Version, beim ersten Start erstellt: etwa ein Drittel schneller, weniger Speicher.',
      );

      cleanup();
      renderLibrary((snapshot) => configureMac(snapshot), { slot: 'browse' });
      await user.click(screen.getByRole('button', { name: /^Video/ }));
      await user.click(screen.getByRole('button', { name: /^SeedVR2-3B/ }));
      await user.click(
        within(screen.getByRole('list', { name: 'Größen dieses Modells' })).getByRole('button', {
          name: /SeedVR2-3B Q4/,
        }),
      );
      expect(document.body.querySelector('.size-box-local-note')?.textContent).toBe(
        'Auf diesem Mac packt LocalSR es für MLX um: etwa 3,8× schneller als der Standardpfad.',
      );
    } finally {
      resetLocaleForTests();
    }
  });

  it('does not offer the MLX runtime download for FlashVSR+ on a Mac without MLX', async () => {
    const user = userEvent.setup();
    renderLibrary(
      (snapshot) => {
        configureMac(snapshot, { mlx: false });
        snapshot.engines = {
          ...(snapshot.engines ?? {
            supported: true,
            managed_by_store: false,
            configured: true,
            active_backend: 'mps',
            active_engine_id: 'mps',
            bundled_backend: 'mps',
            installed: [],
            recommendation: {
              backend: 'mps',
            },
            catalog: [],
            download: {
              stage: 'idle',
              backend: '',
              engine_id: '',
              downloaded: 0,
              total: 0,
            },
          }),
          mlx_component: {
            available: true,
            installed: false,
            stage: 'idle',
            downloaded: 0,
            total: 0,
            size: 120_000_000,
            error: null,
          },
        };
      },
      { slot: 'browse' },
    );
    await user.click(screen.getByRole('button', { name: /^Video/ }));
    await user.click(screen.getByRole('button', { name: /^FlashVSR\+ Turbo/ }));
    expect(screen.queryByRole('button', { name: /MLX/i })).toBeNull();
    expect(screen.getByText(/NVIDIA or AMD graphics card/)).toBeTruthy();

    await user.click(screen.getByRole('button', { name: /^FlashVSR v1\.1/ }));
    expect(screen.getByRole('button', { name: /MLX/i })).toBeTruthy();
  });
});

describe('GUI campaign (lane 452)', () => {
  it('explains Your own file in the details pane when no file is chosen (D-09)', async () => {
    const user = userEvent.setup();
    renderLibrary((snapshot) => {
      snapshot.settings.custom_models = [];
    });
    await user.click(screen.getByRole('button', { name: /^Your own file/ }));
    const detail = screen.getByLabelText('Model details');
    expect(detail.textContent).toContain("You are responsible for the model's licence.");
  });

  it('shows another model from the top of the details pane (A-04)', async () => {
    const user = userEvent.setup();
    renderLibrary();
    const detail = screen.getByLabelText('Model details');
    await user.click(screen.getByRole('button', { name: /HAT-S ×4/ }));
    // jsdom has no layout: scrollTop is a plain stored number here.
    detail.scrollTop = 210;
    expect(detail.scrollTop).toBe(210);
    const other = screen
      .getAllByRole('button', { pressed: false })
      .find((button) => button.closest('.detail') === null && button.getAttribute('aria-pressed'));
    expect(other).toBeTruthy();
    await user.click(other!);
    expect(detail.scrollTop).toBe(0);
  });
});

describe('ModelLibrary in the Intel Mac edition', () => {
  function intelMac(snapshot: AppSnapshot) {
    snapshot.build = { arch: 'x64', labs: true, emulated: false, edition: 'macos-intel' };
    snapshot.engine = {
      protocol_version: 1,
      minimum_protocol_version: 1,
      engine_id: 'macos-x86_64-cpu',
      engine_version: '0.8.0',
      features: ['image'],
      model_formats: ['pth', 'safetensors'],
      video_engines: ['spandrel_image'],
    };
  }

  it('lists no Edit group: the edition ships no editing runtime', () => {
    renderLibrary(intelMac);
    expect(screen.queryByRole('button', { name: /^Edit with a prompt/ })).toBeNull();
    expect(screen.getByRole('button', { name: /^Video \(Labs\)/ })).toBeTruthy();
  });

  it('opens on another group when asked for the edit slot', () => {
    renderLibrary(intelMac, { slot: 'edit' });
    expect(screen.queryByRole('button', { name: /^Edit with a prompt/ })).toBeNull();
    expect(screen.queryByText('Choose runtime…')).toBeNull();
  });

  it('gives temporal video models the edition reason', async () => {
    const user = userEvent.setup();
    renderLibrary(intelMac);
    await user.click(screen.getByRole('button', { name: /^Video \(Labs\)/ }));
    await user.click(screen.getByRole('button', { name: /^SeedVR2-3B/ }));
    expect(screen.getAllByText(/Not in the Intel Mac edition/).length).toBeGreaterThan(0);
  });

  it('keeps the Edit group on Apple silicon', () => {
    renderLibrary();
    expect(screen.getByRole('button', { name: /^Edit with a prompt/ })).toBeTruthy();
  });
});

describe('ModelLibrary WinkyUpscaler V2 Fast and Detailed integration', () => {
  it('renders both WinkyUpscaler V2 sizes across groups with family switcher, examples, credits, actions, and clean time estimates', async () => {
    const user = userEvent.setup();
    const useForJob = vi.fn();
    const download = vi.fn(async () => {});
    const { openLicense, openSource } = renderLibrary(
      (snapshot) => {
        snapshot.capabilities.devices = [
          {
            id: 'mps',
            type: 'mps',
            name: 'Apple GPU (Metal)',
            chip: 'Apple M1 Pro',
            total_memory: 16 * 1024 ** 3,
            free_memory: 12 * 1024 ** 3,
            supports_fp16: true,
            is_integrated: true,
            recommended_tile_sizes: [256, 512],
            neural_engine: true,
          },
        ];
        snapshot.capabilities.system_ram_total = 16 * 1024 ** 3;
        snapshot.settings.device_id = 'mps';
      },
      { task: 'upscale', content: 'photo', quality: 'best', slot: 'primary' },
      { useForJob, download },
    );

    const list = screen.getByRole('region', { name: 'Models' });
    for (const groupName of [/^For this job/, /^Upscale photos/]) {
      await user.click(screen.getByRole('button', { name: groupName }));
      const fastItem = within(list).getByRole('button', { name: /^WinkyUpscaler V2 Fast/ });
      const detailedItem = within(list).getByRole('button', { name: /^WinkyUpscaler V2 Detailed/ });
      expect(fastItem.textContent).not.toMatch(/NaN|undefined/);
      expect(detailedItem.textContent).not.toMatch(/NaN|undefined/);
    }

    await user.click(screen.getByRole('button', { name: /^Upscale photos/ }));
    const fastRow = within(list).getByRole('button', { name: /WinkyUpscaler V2 Fast/ });
    await user.click(fastRow);

    const detail = screen.getByLabelText('Model details');
    expect(within(detail).getByRole('heading', { name: 'WinkyUpscaler V2 Fast' })).toBeTruthy();
    expect(within(detail).getByText('WinkyUpscaler2-Fast_x4.safetensors')).toBeTruthy();
    expect(detail.textContent).toContain('WinkyNet');
    expect(within(detail).getByText('Allowed · attribution kept')).toBeTruthy();
    expect(detail.textContent).not.toMatch(/NaN|undefined/);

    // Sizes of this model lists Small (Fast) and Large (Detailed), and switches cleanly.
    const sizes = within(detail).getByRole('list', { name: 'Sizes of this model' });
    expect(
      within(sizes).getByRole('button', { name: /Small, WinkyUpscaler V2 Fast/ }),
    ).toBeTruthy();
    const largeBtn = within(sizes).getByRole('button', {
      name: /Large, WinkyUpscaler V2 Detailed/,
    });
    expect(largeBtn).toBeTruthy();

    // Example picture switcher offers Before, Small, and Large on the shared source crop.
    const exampleGroup = within(detail).getByRole('radiogroup', { name: 'Example picture' });
    expect(
      within(exampleGroup)
        .getAllByRole('radio')
        .map((radio) => radio.textContent?.trim()),
    ).toEqual(['Original', 'Small', 'Large']);

    await user.click(within(detail).getByRole('button', { name: 'Apache-2.0 ↗' }));
    await user.click(
      within(detail).getByRole('button', {
        name: 'WinkyUpscaler 2 by Luca Castelli / getwinky.me · model source',
      }),
    );
    expect(openLicense).toHaveBeenCalledWith('winky_v2_fast_x4');
    expect(openSource).toHaveBeenCalledWith('winky_v2_fast_x4');

    await user.click(largeBtn);
    expect(within(detail).getByRole('heading', { name: 'WinkyUpscaler V2 Detailed' })).toBeTruthy();
    expect(within(detail).getByText('WinkyUpscaler2-Detailed_x4.safetensors')).toBeTruthy();
    expect(detail.textContent).not.toMatch(/NaN|undefined/);

    const downloadBtn = within(detail).getByRole('button', { name: /^Download / });
    expect(downloadBtn.classList.contains('primary')).toBe(true);
    await user.click(downloadBtn);
    expect(download).toHaveBeenCalledWith(
      expect.objectContaining({ model_id: 'winky_v2_detailed_x4' }),
      false,
    );

    const useBtn = within(detail).getByRole('button', { name: /Use for this job/i });
    expect(useBtn.classList.contains('primary')).toBe(false);
    await user.click(useBtn);
    expect(useForJob).toHaveBeenCalledWith(
      expect.objectContaining({ model_id: 'winky_v2_detailed_x4' }),
    );
  });

  it('lists installed WinkyUpscaler V2 models in Installed and supports Try on this photo', async () => {
    const user = userEvent.setup();
    const tryOnPhoto = vi.fn();
    renderLibrary(
      (snapshot) => {
        snapshot.engine = {
          protocol_version: 1,
          minimum_protocol_version: 1,
          engine_id: 'mps',
          engine_version: '0.8.2-beta',
          features: ['image', 'image_multi_fix', 'image_winkynet', 'image_steppe'],
          model_formats: ['.safetensors', '.pth'],
          video_engines: ['spandrel_image'],
        };
        snapshot.capabilities.devices = [
          {
            id: 'mps',
            type: 'mps',
            name: 'Apple GPU (Metal)',
            chip: 'Apple M1 Pro',
            total_memory: 16 * 1024 ** 3,
            free_memory: 12 * 1024 ** 3,
            supports_fp16: true,
            is_integrated: true,
            recommended_tile_sizes: [256, 512],
            neural_engine: true,
          },
        ];
        snapshot.capabilities.system_ram_total = 16 * 1024 ** 3;
        snapshot.settings.device_id = 'mps';
        for (const id of ['winky_v2_fast_x4', 'winky_v2_detailed_x4']) {
          const entry = snapshot.catalog.models.find((m) => m.model_id === id)!;
          entry.installed = true;
        }
        const steppe = snapshot.catalog.photo_models?.find(
          (m) => m.model_id === 'steppe_2_1_recursive_100m',
        );
        if (steppe) steppe.installed = true;
      },
      { task: 'upscale', content: 'photo', quality: 'quick', slot: 'primary' },
      { tryOnPhoto, tryOnFix: 'upscale', tryOnPhotoOpen: true },
    );

    await user.click(screen.getByRole('button', { name: /^Installed/ }));
    const list = screen.getByRole('region', { name: 'Models' });
    const fastRow = within(list).getByRole('button', { name: /^WinkyUpscaler V2 Fast/ });
    expect(within(list).getByRole('button', { name: /^WinkyUpscaler V2 Detailed/ })).toBeTruthy();

    await user.click(fastRow);
    const detail = screen.getByLabelText('Model details');
    const installedUseBtn = within(detail).getByRole('button', { name: /Use for this job/i });
    const tryBtn = within(detail).getByRole('button', { name: /Try on this photo/i });
    expect(installedUseBtn.classList.contains('primary')).toBe(true);
    expect(tryBtn.classList.contains('primary')).toBe(false);
    await user.click(tryBtn);
    expect(tryOnPhoto).toHaveBeenCalledWith(
      expect.objectContaining({ model_id: 'winky_v2_fast_x4' }),
      'upscale',
      false,
    );

    const steppeRow = within(list).getByRole('button', { name: /^Steppe 2\.1 Recursive/ });
    await user.click(steppeRow);
    const steppeUseBtn = within(detail).getByRole('button', { name: /Use for this job/i });
    const steppeTryBtn = within(detail).getByRole('button', { name: /Try on this photo/i });
    expect(steppeUseBtn.classList.contains('primary')).toBe(true);
    expect(steppeTryBtn.classList.contains('primary')).toBe(false);
  });

  it('hides WinkyUpscaler V2 from selectable job lists on an older 0.8.0 engine lacking image_winkynet while keeping installed files removable', async () => {
    const user = userEvent.setup();
    renderLibrary(
      (snapshot) => {
        snapshot.engine = {
          protocol_version: 1,
          minimum_protocol_version: 1,
          engine_id: 'cuda',
          engine_version: '0.8.0-beta',
          features: ['image', 'image_multi_fix', 'benchmark_v4'],
          model_formats: ['.safetensors', '.pth'],
          video_engines: ['spandrel_image'],
        };
        const fast = snapshot.catalog.models.find((m) => m.model_id === 'winky_v2_fast_x4')!;
        fast.installed = true;
      },
      { task: 'upscale', content: 'photo', quality: 'best', slot: 'primary' },
    );

    const list = screen.getByRole('region', { name: 'Models' });
    for (const groupName of [/^For this job/, /^Upscale photos/]) {
      await user.click(screen.getByRole('button', { name: groupName }));
      expect(within(list).queryByRole('button', { name: /WinkyUpscaler V2/ })).toBeNull();
    }

    await user.click(screen.getByRole('button', { name: /^Installed/ }));
    const fastRow = within(list).getByRole('button', { name: /^WinkyUpscaler V2 Fast/ });
    await user.click(fastRow);
    const detail = screen.getByLabelText('Model details');
    expect(within(detail).queryByRole('button', { name: /Use for this job/i })).toBeNull();
    expect(within(detail).getByRole('button', { name: /Remove from this computer/i })).toBeTruthy();
  });
});
