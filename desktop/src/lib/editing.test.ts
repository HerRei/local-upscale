import { describe, expect, it } from 'vitest';
import rawModels from '../../../src/localsr/core/edit_catalog.json';
import { demoSnapshot } from './demo';
import {
  MAC_DEFAULT_EDIT_SHARE,
  CUSTOM_EDIT_FAMILIES,
  EDIT_FAMILIES,
  EDIT_FIT_LABELS,
  EDIT_GIB,
  customEditFamilySpec,
  customEditPreviewModel,
  editBlockMemoryMessage,
  editDevice,
  editingDevices,
  editDimensions,
  editExpert,
  editExpertChanges,
  editFamilyLabel,
  editFitFor,
  editHardwareLabel,
  editHostMemoryGb,
  editModelFits,
  editModelOverMinimum,
  editNeededMemory,
  editOnCpuRoute,
  editPeakEstimate,
  editRecommendedSize,
  editReserve,
  editRunsOnCpu,
  editRuntimeLabel,
  editSizeAssessment,
  editSizeFor,
  editSpeed,
  editSpeedAddon,
  editStartNote,
  editStepsFor,
  editSystemMemoryNeededForSize,
  editSystemMemoryState,
  editVariantName,
  editVramOptions,
  isEditModelId,
  recommendAnyEditModel,
  FREE_MEMORY_UNKNOWN,
} from './editing';
import type { DeviceInfo, EditModel } from './types';

// The catalog file lists the bundles and the speed add-on; the host splits them.
const entries = (Array.isArray(rawModels) ? rawModels : rawModels.models) as unknown as EditModel[];
const models = entries.filter((model) => !model.kind);
const lightning = entries.find((model) => model.kind === 'speed_addon')!;
const gpu = (id: string, capacity: number): DeviceInfo => ({
  id,
  type: id === 'mps' ? 'mps' : 'cuda',
  name: 'Fixture GPU',
  total_memory: capacity * EDIT_GIB - 32 * 1024 ** 2,
  free_memory: (capacity - 1) * EDIT_GIB,
  supports_fp16: true,
  is_integrated: id === 'mps',
  recommended_tile_sizes: [256],
});

const autoExpert = {
  textEncoder: 'auto' as const,
  vae: 'auto' as const,
  vramLimitMb: 0,
  allowAnySize: false,
  allowOverMinimum: false,
};

describe('Qwen memory recommendations', () => {
  it('recommends 1024 px for FLUX.2 klein Q4_0 on a 12 GiB card', () => {
    const capabilities = demoSnapshot().capabilities;
    const fluxQ4 = models.find((model) => model.model_id === 'flux2_klein_4b_q4_0')!;
    const card12 = { ...gpu('cuda:0', 12), free_memory: Math.floor(10.66 * EDIT_GIB) };
    expect(editRecommendedSize(fluxQ4, capabilities, card12, autoExpert)).toBe(1024);
  });

  it.each([
    ['flux2_klein_4b_q4_0', 8.0, 1024],
    ['flux2_klein_4b_q4_0', 7.0, 768],
    ['flux2_klein_4b_q4_0', 5.5, 512],
    ['flux2_klein_4b_q8_0', 8.0, 768],
    ['flux2_klein_4b_q8_0', 7.0, 512],
    ['qwen_edit_2511_q2_k', 8.0, 512],
  ] as const)(
    'matches the 8 GB worker size fit for %s with %s GiB free',
    (modelId, freeGib, expected) => {
      const capabilities = demoSnapshot().capabilities;
      const selected = models.find((model) => model.model_id === modelId)!;
      const card8 = {
        ...gpu('cuda:0', 8),
        total_memory: 8 * EDIT_GIB,
        free_memory: Math.floor(freeGib * EDIT_GIB),
      };
      expect(editRecommendedSize(selected, capabilities, card8, autoExpert)).toBe(expected);
    },
  );

  it('responds to GPU memory limits and forced GPU placement', () => {
    const capabilities = demoSnapshot().capabilities;
    const card12 = { ...gpu('cuda:0', 12), free_memory: Math.floor(10.66 * EDIT_GIB) };
    const fluxQ4 = models.find((model) => model.model_id === 'flux2_klein_4b_q4_0')!;
    const fluxQ8 = models.find((model) => model.model_id === 'flux2_klein_4b_q8_0')!;
    const qwenQ3 = models.find((model) => model.model_id === 'qwen_edit_2511_q3_k_s')!;

    expect(
      editRecommendedSize(fluxQ4, capabilities, card12, { ...autoExpert, vramLimitMb: 6144 }),
    ).toBe(768);
    expect(editRecommendedSize(qwenQ3, capabilities, card12, autoExpert)).toBe(512);
    expect(
      editRecommendedSize(qwenQ3, capabilities, card12, { ...autoExpert, vramLimitMb: 11264 }),
    ).toBe(768);
    expect(editRecommendedSize(fluxQ8, capabilities, card12, autoExpert)).toBe(1024);
    // #194: a text encoder chosen for the GPU only has to fit its own phase (3.99 GiB + 4 GiB
    // working at 1024 px), so 1024 px stays; the reporter measured a 7.3 GB peak.
    expect(
      editRecommendedSize(fluxQ8, capabilities, card12, { ...autoExpert, textEncoder: 'gpu' }),
    ).toBe(1024);
    expect(
      editRecommendedSize(fluxQ8, capabilities, card12, {
        ...autoExpert,
        textEncoder: 'gpu',
        vae: 'gpu',
      }),
    ).toBe(1024);
  });

  it('keeps the Mac tier recommendations and defaults to 512 with no device', () => {
    const capabilities = demoSnapshot().capabilities;
    for (const [gb, expected] of [
      [24, 512],
      [36, 768],
      [48, 1024],
    ] as const) {
      capabilities.system_ram_total = gb * EDIT_GIB;
      expect(editRecommendedSize(undefined, capabilities, gpu('mps', gb), autoExpert)).toBe(
        expected,
      );
    }
    expect(editRecommendedSize(undefined, capabilities, undefined, autoExpert)).toBe(512);
  });

  it('builds whole-GB GPU memory options and clamps saved expert overrides', () => {
    const card12 = gpu('cuda:0', 12);
    const options = editVramOptions(card12);
    expect(options[0]).toEqual({ value: 0, label: 'Automatic' });
    expect(options.slice(1).map((opt) => opt.label)).toEqual([
      'Up to 4 GB',
      'Up to 5 GB',
      'Up to 6 GB',
      'Up to 7 GB',
      'Up to 8 GB',
      'Up to 9 GB',
      'Up to 10 GB',
      'Up to 11 GB',
      'Up to 12 GB',
    ]);
    expect(options.at(-1)?.value).toBe(12256);
    expect(editVramOptions(gpu('cuda:0', 3))).toEqual([{ value: 0, label: 'Automatic' }]);

    const fluxQ4 = models.find((model) => model.model_id === 'flux2_klein_4b_q4_0')!;
    const mage = models.find((model) => model.model_id === 'mage_flow_edit_turbo_q6_k')!;
    const full = ['image_edit', 'edit_placement', 'edit_expert'];

    expect(editExpert({ edit_vram_limit_mb: 16384 }, fluxQ4, card12, full).vramLimitMb).toBe(12256);
    expect(
      editExpert(
        {
          edit_text_encoder: 'cpu',
          edit_vae: 'gpu',
          edit_vram_limit_mb: 8192,
          edit_allow_any_size: true,
        },
        fluxQ4,
        card12,
        ['image_edit'],
      ),
    ).toEqual(autoExpert);
    expect(
      editExpert(
        {
          edit_text_encoder: 'cpu',
          edit_vae: 'gpu',
          edit_vram_limit_mb: 8192,
          edit_allow_any_size: true,
        },
        fluxQ4,
        card12,
        ['image_edit', 'edit_placement'],
      ),
    ).toEqual({
      textEncoder: 'cpu',
      vae: 'gpu',
      vramLimitMb: 0,
      allowAnySize: false,
      allowOverMinimum: false,
    });
    expect(
      editExpert(
        {
          edit_text_encoder: 'gpu',
          edit_vae: 'gpu',
          edit_vram_limit_mb: 8192,
          edit_allow_any_size: true,
          edit_allow_over_minimum: true,
        },
        fluxQ4,
        gpu('mps', 24),
        full,
      ),
    ).toEqual({
      textEncoder: 'gpu',
      vae: 'gpu',
      vramLimitMb: 0,
      allowAnySize: false,
      allowOverMinimum: false,
    });
    expect(
      editExpert({ edit_text_encoder: 'gpu', edit_vae: 'gpu' }, mage, gpu('mps', 24), full),
    ).toEqual(autoExpert);

    expect(editExpertChanges(autoExpert)).toEqual([]);
    expect(
      editExpertChanges({
        textEncoder: 'cpu',
        vae: 'gpu',
        vramLimitMb: 11264,
        allowAnySize: true,
        allowOverMinimum: true,
      }),
    ).toEqual([
      'Text encoder on the CPU',
      'VAE on the GPU',
      'GPU memory up to 11 GB',
      'Any edit size',
      'Models larger than the GPU',
    ]);
    expect(editSizeFor(1024, 512, { allowAnySize: false })).toBe(512);
    expect(editSizeFor(1024, 512, { allowAnySize: true })).toBe(1024);
  });
});

describe('Edit fit on a Mac', () => {
  const fitOn = (id: string, gib: number, quick = false) => {
    const capabilities = demoSnapshot().capabilities;
    capabilities.system_ram_total = gib * EDIT_GIB;
    return editFitFor(
      models.find((model) => model.model_id === id)!,
      capabilities,
      gpu('mps', gib),
      quick,
    );
  };

  it('counts the Quick add-on: Qwen Q2_K on 16 GiB and Q6_K on 36 GiB need most of the memory', () => {
    // The engine's peaks (catalog): Q2_K 7.46 GiB Best, 9.18 Quick; Q6_K 19.17 and 21.04.
    expect(fitOn('qwen_edit_2511_q2_k', 16)).toBe('runs');
    expect(fitOn('qwen_edit_2511_q2_k', 16, true)).toBe('heavy');
    expect(fitOn('qwen_edit_2511_q6_k', 36)).toBe('runs');
    expect(fitOn('qwen_edit_2511_q6_k', 36, true)).toBe('heavy');
    expect(fitOn('qwen_edit_2511_q3_k_s', 24, true)).toBe('runs');
    expect(fitOn('qwen_edit_2511_q4_k_m', 32, true)).toBe('runs');
    expect(fitOn('qwen_edit_2511_q8_0', 48, true)).toBe('runs');
    expect(fitOn('qwen_edit_2511_q3_k_s', 16)).toBe('too_heavy');
    expect(fitOn('flux2_klein_4b_q8_0', 16)).toBe('runs');
  });

  it('asks a model with no add-on for the same number either way', () => {
    const flux = models.find((model) => model.model_id === 'flux2_klein_4b_q8_0')!;
    expect(flux.peak_unified_quick_bytes).toBeUndefined();
    expect(editPeakEstimate(flux, true)).toBe(editPeakEstimate(flux));
    expect(editPeakEstimate(flux)).toBe(flux.peak_unified_bytes);
  });

  it('says so in the label', () => {
    expect(EDIT_FIT_LABELS.heavy).toBe('Needs most of the memory');
  });

  it('still recommends FLUX.2 klein Q4_0 on 16 GiB', () => {
    const capabilities = demoSnapshot().capabilities;
    capabilities.system_ram_total = 16 * EDIT_GIB;
    expect(recommendAnyEditModel(models, capabilities, gpu('mps', 16))?.model_id).toBe(
      'flux2_klein_4b_q4_0',
    );
  });
});

describe('Edit size with the Quick add-on', () => {
  it('counts the add-on with the transformer on a card, not on a Mac', () => {
    const capabilities = demoSnapshot().capabilities;
    const qwenQ3 = models.find((model) => model.model_id === 'qwen_edit_2511_q3_k_s')!;
    const card12 = { ...gpu('cuda:0', 12), free_memory: Math.floor(10.66 * EDIT_GIB) };
    const limited = { ...autoExpert, vramLimitMb: 11264 };
    expect(editRecommendedSize(qwenQ3, capabilities, card12, limited)).toBe(768);
    expect(editRecommendedSize(qwenQ3, capabilities, card12, limited, lightning)).toBe(512);
    capabilities.system_ram_total = 36 * EDIT_GIB;
    expect(editRecommendedSize(qwenQ3, capabilities, gpu('mps', 36), autoExpert, lightning)).toBe(
      768,
    );
  });
});

describe('Edit helpers', () => {
  it('judges the fit by unified memory on a Mac and by card memory elsewhere', () => {
    const capabilities = demoSnapshot().capabilities;
    capabilities.system_ram_total = 16 * EDIT_GIB;
    const q2 = models.find((model) => model.model_id === 'qwen_edit_2511_q2_k')!;
    // Measured on a 16 GB M1 Pro: 7.31 GiB at 40 steps, 9.00 GiB with Lightning.
    expect(editFitFor(q2, capabilities, gpu('mps', 16))).toBe('runs');
    expect(editFitFor(q2, capabilities, gpu('mps', 16), true)).toBe('heavy');
    capabilities.system_ram_total = 8 * EDIT_GIB;
    expect(editFitFor(q2, capabilities, gpu('mps', 8))).toBe('too_heavy');
    capabilities.system_ram_total = 16 * EDIT_GIB;
    expect(editFitFor(q2, capabilities, gpu('cuda:0', 8))).toBe('runs');
    expect(editFitFor(q2, capabilities, undefined)).toBe('unknown');
    expect(editHardwareLabel(capabilities, gpu('mps', 16))).toBe(
      'this Mac has 16 GB of unified memory',
    );
    expect(editHardwareLabel(capabilities, undefined)).toContain('No Apple Silicon');
  });

  it('edits on the chosen hardware only when it can edit, never on the CPU', () => {
    const capabilities = demoSnapshot().capabilities;
    capabilities.devices = [gpu('cpu', 16), gpu('mps', 24)];
    expect(editDevice(capabilities, { device_id: 'cpu' })?.id).toBe('mps');
    expect(editDevice(capabilities, { device_id: 'mps' })?.id).toBe('mps');
    capabilities.devices = [gpu('cpu', 16)];
    expect(editDevice(capabilities, { device_id: 'cpu' })).toBeUndefined();
  });

  it.each([
    [16, 'flux2_klein_4b_q4_0', 'flux2_klein_4b_q4_0'],
    [24, 'flux2_klein_4b_q8_0', 'flux2_klein_4b_q8_0'],
    [32, 'flux2_klein_4b_q8_0', 'flux2_klein_4b_q8_0'],
    [36, 'qwen_edit_2511_q3_k_s', 'flux2_klein_4b_q8_0'],
    [48, 'qwen_edit_2511_q4_k_m', 'qwen_edit_2511_q3_k_s'],
    [64, 'qwen_edit_2511_q6_k', 'qwen_edit_2511_q6_k'],
    [96, 'qwen_edit_2511_q8_0', 'qwen_edit_2511_q8_0'],
  ])(
    'starts a %s GB Mac with %s, or %s while Quick is on, leaving most memory to the system',
    (gb, best, quick) => {
      const capabilities = demoSnapshot().capabilities;
      capabilities.system_ram_total = Number(gb) * EDIT_GIB;
      const device = gpu('mps', Number(gb));
      for (const [id, isQuick] of [
        [best, false],
        [quick, true],
      ] as const) {
        const model = recommendAnyEditModel(models, capabilities, device, (m) => {
          return isQuick && m.family === 'qwen-image-edit-2511';
        });
        expect(model?.model_id).toBe(id);
        if (Number(gb) >= 16) {
          const withQuick = isQuick && model!.family === 'qwen-image-edit-2511';
          expect(editPeakEstimate(model!, withQuick)).toBeLessThanOrEqual(
            Number(gb) * EDIT_GIB * MAC_DEFAULT_EDIT_SHARE,
          );
        }
      }
    },
  );

  it('keeps the largest fitting bundle on a dedicated GPU', () => {
    const capabilities = demoSnapshot().capabilities;
    expect(recommendAnyEditModel(models, capabilities, gpu('cuda:0', 24))?.model_id).toBe(
      'qwen_edit_2511_q8_0',
    );
  });

  it.each([
    ['a 8 GB card', gpu('cuda:0', 8), 8],
    ['a 12 GB card', gpu('cuda:0', 12), 12],
    ['a 16 GB Mac', gpu('mps', 16), 16],
    ['a 24 GB Mac', gpu('mps', 24), 24],
    ['a 32 GB Mac', gpu('mps', 32), 32],
  ])('never starts with Qwen Small, the alternative to Q2_K, on %s', (_name, device, gb) => {
    const capabilities = demoSnapshot().capabilities;
    capabilities.system_ram_total = gb * EDIT_GIB;
    const small = models.find((model) => model.model_id === 'qwen_edit_2511_small')!;
    const q2 = models.find((model) => model.model_id === 'qwen_edit_2511_q2_k')!;
    expect(small.alternative_to).toBe(q2.model_id);
    expect(editModelFits(small, capabilities, device)).toBe(true);
    for (const quick of [false, true]) {
      const chosen = recommendAnyEditModel(models, capabilities, device, () => quick);
      expect(chosen?.model_id).not.toBe(small.model_id);
      expect(chosen?.alternative_to).toBeUndefined();
    }
  });

  it('keeps Q2_K the starting Qwen size when Small is also listed, on the smallest card', () => {
    const capabilities = demoSnapshot().capabilities;
    const qwenOnly = models.filter((model) => model.family === 'qwen-image-edit-2511');
    expect(recommendAnyEditModel(qwenOnly, capabilities, gpu('cuda:0', 8))?.model_id).toBe(
      'qwen_edit_2511_q2_k',
    );
  });

  it('names Small by its catalog name and the other Qwen sizes by their bits', () => {
    const name = (id: string) => editVariantName(models.find((model) => model.model_id === id)!);
    expect(name('qwen_edit_2511_small')).toBe('Small');
    expect(name('qwen_edit_2511_q2_k')).toBe('Compact');
    expect(name('qwen_edit_2511_q8_0')).toBe('Full detail');
  });

  it('needs no more than Q2_K, with a lower peak, and fits where Q2_K fits', () => {
    const small = models.find((model) => model.model_id === 'qwen_edit_2511_small')!;
    const q2 = models.find((model) => model.model_id === 'qwen_edit_2511_q2_k')!;
    expect(small.min_unified_memory_gb).toBeLessThanOrEqual(q2.min_unified_memory_gb);
    expect(small.min_vram_gb).toBeLessThanOrEqual(q2.min_vram_gb);
    expect(editPeakEstimate(small)).toBeLessThan(editPeakEstimate(q2));
    expect(editPeakEstimate(small, true)).toBeLessThan(editPeakEstimate(q2, true));
    expect(editNeededMemory(small, gpu('mps', 16))).toEqual({ gb: 16, where: 'unified' });
    expect(editNeededMemory(small, gpu('cuda:0', 8))).toEqual({ gb: 8, where: 'gpu' });
  });

  it('estimates the measured FLUX.2 klein Q4_0 edit like the worker', () => {
    const q4 = models.find((model) => model.model_id === 'flux2_klein_4b_q4_0')!;
    expect(editPeakEstimate(q4) / EDIT_GIB).toBeCloseTo(4.51, 1);
  });

  it('fits the edit inside the limit on a 32-pixel grid, like the worker', () => {
    expect(editDimensions(4000, 3000, 512)).toEqual([512, 384]);
    expect(editDimensions(300, 200, 512)).toEqual([288, 192]);
    expect(editDimensions(0, 0, 512)).toEqual([32, 32]);
  });

  it('lists custom edit families with their file roles and default sampler settings', () => {
    expect(CUSTOM_EDIT_FAMILIES.map((item) => item.id)).toEqual([
      'qwen-image-edit-2511',
      'qwen-image-2.1',
      'flux2-klein',
      'flux3-klein',
      'mage-flow-edit-turbo',
    ]);
    expect(customEditFamilySpec('qwen-image-2.1')).toMatchObject({
      needsVision: true,
      defaultSteps: 40,
      cfgScale: 6,
    });
    expect(customEditFamilySpec('flux2-klein')).toMatchObject({
      needsVision: false,
      defaultSteps: 4,
      cfgScale: 1,
    });
    expect(customEditFamilySpec('flux3-klein')).toMatchObject({
      needsVision: false,
      defaultSteps: 16,
      cfgScale: 1,
    });
    expect(customEditFamilySpec('mage-flow-edit-turbo')).toMatchObject({
      needsVision: true,
      defaultSteps: 4,
      cfgScale: 1,
    });
    expect(editFamilyLabel('qwen-image-2.1')).toBe('Qwen Image 2.1');
    expect(editFamilyLabel('flux2-klein')).toBe('FLUX.2 klein');
    expect(editFamilyLabel('flux3-klein')).toBe('FLUX.3 Image Klein');
    expect(editFamilyLabel('flux-3-image-klein')).toBe('FLUX.3 Image Klein');
    expect(editFamilyLabel('mage-flow-edit-turbo')).toBe('Mage-Flow-Edit-Turbo');
    expect(editFamilyLabel('kandinsky-5-i2i-lite')).toBe('Kandinsky 5.0 I2I Lite');
  });

  it('Kandinsky 5.0 I2I Lite (Labs) is too heavy on 16 GB Macs, fits 16 GB discrete GPUs, and is not auto-recommended', () => {
    const caps = (ramGb: number) => ({
      ...demoSnapshot().capabilities,
      system_ram_total: ramGb * EDIT_GIB,
    });
    const kandinsky = models.find((model) => model.model_id === 'kandinsky_5_i2i_lite_int8')!;
    expect(kandinsky).toBeDefined();
    expect(kandinsky.support_tier).toBe('labs');
    expect(kandinsky.default_steps).toBe(28);
    expect(kandinsky.fast_steps).toBe(20);
    expect(kandinsky.use_flash_attention).toBe(true);
    expect(editFitFor(kandinsky, caps(16), gpu('mps', 16))).toBe('too_heavy');
    expect(editFitFor(kandinsky, caps(24), gpu('mps', 24))).toBe('runs');
    expect(editFitFor(kandinsky, caps(16), gpu('cuda:0', 16))).toBe('runs');
    expect(editFitFor(kandinsky, caps(32), gpu('cuda:0', 12))).toBe('too_heavy');
    expect(recommendAnyEditModel([kandinsky], caps(32), gpu('cuda:0', 16))).toBeUndefined();
  });

  it('never picks terms-gated FLUX.3 Image Klein as a default edit model', () => {
    const flux3Only = models.filter((model) => model.family === 'flux-3-image-klein');
    expect(flux3Only.map((model) => model.model_id)).toEqual([
      'flux3_image_klein_q4_k_m',
      'flux3_image_klein_q8_0',
    ]);
    const capabilities = demoSnapshot().capabilities;
    capabilities.system_ram_total = 32 * EDIT_GIB;
    expect(recommendAnyEditModel(flux3Only, capabilities, gpu('mps', 32))).toBeUndefined();
    expect(recommendAnyEditModel(models, capabilities, gpu('mps', 16))?.model_id).toBe(
      'flux2_klein_4b_q8_0',
    );
  });

  it('keeps FLUX.2 klein as the Mac default while offering Mage-Flow-Edit-Turbo on 16 GB', () => {
    const capabilities = demoSnapshot().capabilities;
    capabilities.system_ram_total = 16 * EDIT_GIB;
    const mage = models.find((model) => model.model_id === 'mage_flow_edit_turbo_q6_k')!;
    expect(mage).toBeDefined();
    expect(editFitFor(mage, capabilities, gpu('mps', 16))).toBe('runs');
    expect(editFitFor(mage, capabilities, gpu('cuda:0', 8))).toBe('runs');
    expect(recommendAnyEditModel(models, capabilities, gpu('mps', 16))?.model_id).toBe(
      'flux2_klein_4b_q4_0',
    );
  });
});

describe('Mage-Flow runs on the CPU on every computer', () => {
  const mage = models.find((model) => model.model_id === 'mage_flow_edit_turbo_q6_k')!;
  const qwenQ4 = models.find((model) => model.model_id === 'qwen_edit_2511_q4_k_m')!;
  /** A Windows or Linux computer with this much memory and a dedicated card. */
  const pc = (ramGb: number) => {
    const capabilities = demoSnapshot().capabilities;
    capabilities.system_ram_total = ramGb * EDIT_GIB;
    return capabilities;
  };
  const nvidia = (gb: number): DeviceInfo => ({ ...gpu('cuda:0', gb), name: 'NVIDIA GeForce RTX' });
  const amd = (gb: number): DeviceInfo => ({ ...gpu('cuda:0', gb), name: 'AMD Radeon RX 9060 XT' });

  it('says CPU only wherever the model is cpu_only, on any platform', () => {
    expect(mage.cpu_only).toBe(true);
    expect(models.filter((model) => model.cpu_only)).toEqual([mage]);
    const summary = EDIT_FAMILIES.find((family) => family.id === 'mage-flow-edit-turbo')!.summary;
    expect(summary).toBe('4-step editor (CPU only) · MIT');
    expect(customEditFamilySpec('mage-flow-edit-turbo').summary).toBe('4-step editor (CPU only)');
    expect(editFamilyLabel('mage-flow-edit-turbo')).toBe('Mage-Flow-Edit-Turbo');
    expect(editRunsOnCpu(mage)).toBe(true);
    expect(editRunsOnCpu(qwenQ4)).toBe(false);
    expect(editRunsOnCpu(undefined)).toBe(false);
    expect(editRuntimeLabel(nvidia(12), mage)).toBe('CPU');
    expect(editRuntimeLabel(nvidia(12), qwenQ4)).toBe('CUDA, ROCm or Vulkan');
  });

  it('judges Mage by system memory on a PC, whatever the card', () => {
    // The engine admits the bundle's peak plus 4 GiB (or a tenth) of system memory
    // (edit_memory._plan_on_host); the card's 8 GB minimum no longer decides.
    expect(editPeakEstimate(mage)).toBeGreaterThan(5 * EDIT_GIB);
    for (const card of [nvidia(4), nvidia(24), amd(16)]) {
      expect(editFitFor(mage, pc(8), card)).toBe('too_heavy');
      expect(editModelFits(mage, pc(8), card)).toBe(false);
      expect(editFitFor(mage, pc(12), card)).toBe('heavy');
      expect(editFitFor(mage, pc(16), card)).toBe('runs');
      expect(editFitFor(mage, pc(64), card)).toBe('runs');
    }
    // Other bundles still follow the card.
    expect(editFitFor(qwenQ4, pc(64), nvidia(8))).toBe('too_heavy');
    expect(editFitFor(qwenQ4, pc(8), nvidia(24))).toBe('runs');
  });

  it('keeps the Mac rule on a Mac, where memory is shared', () => {
    expect(editFitFor(mage, pc(16), gpu('mps', 16))).toBe('runs');
    expect(editFitFor(mage, pc(8), gpu('mps', 8))).toBe('too_heavy');
  });

  it('states what it needs in system memory and says which memory this computer has', () => {
    expect(editHostMemoryGb(mage)).toBe(10);
    expect(editNeededMemory(mage, nvidia(12))).toEqual({ gb: 10, where: 'system' });
    expect(editNeededMemory(mage, gpu('mps', 16))).toEqual({ gb: 16, where: 'unified' });
    expect(editNeededMemory(qwenQ4, nvidia(12))).toEqual({ gb: qwenQ4.min_vram_gb, where: 'gpu' });
    expect(editHardwareLabel(pc(16), nvidia(12), mage)).toBe('this computer has 16 GB of memory');
    expect(editHardwareLabel(pc(16), nvidia(12), qwenQ4)).toBe('NVIDIA GeForce RTX has 12 GB');
    expect(editReserve(16 * EDIT_GIB, false)).toBe(4 * EDIT_GIB);
    expect(editReserve(16 * EDIT_GIB)).toBe(2 * EDIT_GIB);
  });

  it('starts a PC with the bundle that fits its card or system memory', () => {
    // A 4 GB card fits FLUX.2 klein Q4_0 and FLUX.3 Q4; 6 GB fits FLUX.2 klein Q8_0.
    const fluxQ4 = models.find((model) => model.model_id === 'flux2_klein_4b_q4_0')!;
    const fluxQ8 = models.find((model) => model.model_id === 'flux2_klein_4b_q8_0')!;
    const flux3Q4 = models.find((model) => model.model_id === 'flux3_image_klein_q4_k_m')!;
    expect(fluxQ4.min_vram_gb).toBe(4);
    expect(flux3Q4.min_vram_gb).toBe(4);
    expect(fluxQ8.min_vram_gb).toBe(6);
    expect(editModelFits(fluxQ4, pc(16), nvidia(4))).toBe(true);
    expect(editModelFits(flux3Q4, pc(16), nvidia(4))).toBe(true);
    expect(editModelFits(fluxQ8, pc(16), nvidia(4))).toBe(false);
    expect(editModelFits(fluxQ8, pc(16), nvidia(6))).toBe(true);
    expect(recommendAnyEditModel(models, pc(16), nvidia(4))?.model_id).toBe(fluxQ4.model_id);
    // When no GPU edit model fits the card there is no default: Mage is Labs, chosen on purpose.
    expect(recommendAnyEditModel(models, pc(16), nvidia(2))).toBeUndefined();
    expect(recommendAnyEditModel(models, pc(8), nvidia(2))).toBeUndefined();
  });

  it('marks discrete GPU models above the card minimum as over-minimum only when allowed', () => {
    const fluxQ4 = models.find((model) => model.model_id === 'flux2_klein_4b_q4_0')!;
    const fluxQ8 = models.find((model) => model.model_id === 'flux2_klein_4b_q8_0')!;
    const allowed = { ...autoExpert, allowOverMinimum: true };
    expect(editModelOverMinimum(qwenQ4, pc(16), nvidia(4), autoExpert)).toBe(false);
    expect(editModelOverMinimum(qwenQ4, pc(16), nvidia(4), allowed)).toBe(true);
    expect(editModelOverMinimum(fluxQ8, pc(16), nvidia(4), allowed)).toBe(true);
    expect(editModelOverMinimum(fluxQ4, pc(16), nvidia(4), allowed)).toBe(false);
    expect(editModelOverMinimum(mage, pc(8), nvidia(4), allowed)).toBe(false);
    expect(editModelOverMinimum(qwenQ4, pc(16), gpu('mps', 16), allowed)).toBe(false);
  });

  it('recommends the edit size from system memory, not the card', () => {
    const size = (ramGb: number, card: DeviceInfo, expert = autoExpert) =>
      editRecommendedSize(mage, pc(ramGb), card, expert);
    expect(size(16, nvidia(24))).toBe(512);
    expect(size(20, nvidia(4))).toBe(768);
    expect(size(32, nvidia(4))).toBe(1024);
    expect(size(32, amd(16), { ...autoExpert, vramLimitMb: 4096 })).toBe(1024);
  });

  it('fixes the placements and ignores a GPU memory limit on any computer', () => {
    const settings = {
      edit_text_encoder: 'gpu' as const,
      edit_vae: 'gpu' as const,
      edit_vram_limit_mb: 8192,
      edit_allow_any_size: true,
    };
    const features = ['edit_placement', 'edit_expert'];
    for (const card of [nvidia(12), amd(16), gpu('mps', 16)]) {
      const expert = editExpert(settings, mage, card, features);
      expect(expert).toMatchObject({ textEncoder: 'auto', vae: 'auto', vramLimitMb: 0 });
      expect(editExpertChanges(expert)).not.toContain('GPU memory up to 8 GB');
    }
    // Any size still applies on a PC, as the engine honours it, and Qwen keeps its choices.
    expect(editExpert(settings, mage, nvidia(12), features).allowAnySize).toBe(true);
    expect(editExpert(settings, qwenQ4, nvidia(12), features)).toMatchObject({
      textEncoder: 'gpu',
      vae: 'gpu',
      vramLimitMb: 8192,
    });
  });
});

describe('FLUX.2 klein 4B on the CPU where no GPU can edit', () => {
  const fluxQ4 = models.find((model) => model.model_id === 'flux2_klein_4b_q4_0')!;
  const fluxQ8 = models.find((model) => model.model_id === 'flux2_klein_4b_q8_0')!;
  const mage = models.find((model) => model.model_id === 'mage_flow_edit_turbo_q6_k')!;
  /** As the host lists it on such a computer (`editing.rs::on_this_computer`). */
  const onCpu = (model: EditModel): EditModel => ({ ...model, cpu_only: true });
  const cpu: DeviceInfo = { ...gpu('cpu', 16), type: 'cpu', name: 'CPU', is_integrated: false };
  const pc = (ramGb: number) => {
    const capabilities = demoSnapshot().capabilities;
    capabilities.system_ram_total = ramGb * EDIT_GIB;
    capabilities.devices = [cpu];
    return capabilities;
  };

  it('marks only the klein 4B bundles, which stay GPU bundles until the host moves them', () => {
    expect(models.filter((model) => model.cpu_fallback).map((model) => model.model_id)).toEqual([
      'flux2_klein_4b_q4_0',
      'flux2_klein_4b_q8_0',
    ]);
    expect(editOnCpuRoute(fluxQ4)).toBe(false);
    expect(editOnCpuRoute(onCpu(fluxQ4))).toBe(true);
    expect(editOnCpuRoute(mage)).toBe(false);
    expect(editingDevices(pc(16), onCpu(fluxQ4)).map((device) => device.id)).toEqual(['cpu']);
    expect(editingDevices(pc(16), fluxQ4)).toEqual([]);
  });

  it('judges klein on the CPU by system memory, like the engine', () => {
    // The whole bundle (4.93 GiB, Q8_0 8.30 GiB) at 512 px plus the 4 GiB reserve
    // (edit_memory.cpu_route_memory, _plan_on_host).
    expect(editHostMemoryGb(onCpu(fluxQ4))).toBe(9);
    expect(editHostMemoryGb(onCpu(fluxQ8))).toBe(13);
    expect(editSystemMemoryNeededForSize(onCpu(fluxQ8), pc(32), cpu, 1024).required).toBe(
      9_722_552_892,
    );
    expect(editFitFor(onCpu(fluxQ4), pc(8), cpu)).toBe('too_heavy');
    expect(editFitFor(onCpu(fluxQ4), pc(12), cpu)).toBe('heavy');
    expect(editFitFor(onCpu(fluxQ4), pc(16), cpu)).toBe('runs');
    expect(
      recommendAnyEditModel(
        models.map((m) => (m.cpu_fallback ? onCpu(m) : m)),
        pc(16),
        cpu,
      )?.model_id,
    ).toBe('flux2_klein_4b_q4_0');
  });

  it('starts at 512 px on the CPU route, where an edit takes minutes', () => {
    expect(editRecommendedSize(onCpu(fluxQ4), pc(64), cpu, autoExpert)).toBe(512);
    // Mage-Flow keeps its size from system memory.
    expect(editRecommendedSize(mage, pc(64), cpu, autoExpert)).toBe(1024);
  });
});

describe('Quick quality and the Lightning add-on', () => {
  const qwen = models.find((model) => model.model_id === 'qwen_edit_2511_q2_k')!;
  const flux = models.find((model) => model.model_id === 'flux2_klein_4b_q4_0')!;
  const features = ['image_edit', 'edit_lightning'];

  it('lists the add-on in the catalog file but never as an edit model', () => {
    expect(lightning).toMatchObject({
      model_id: 'qwen_edit_2511_lightning_4step',
      speed: 'lightning',
      family: 'qwen-image-edit-2511',
      default_steps: 4,
      cfg_scale: 1,
    });
    expect(demoSnapshot().edit.models.some((model) => model.kind)).toBe(false);
    expect(demoSnapshot().edit.addons?.map((model) => model.model_id)).toEqual([
      'qwen_edit_2511_lightning_4step',
      'flux2_klein_4b_expand',
    ]);
  });

  it.each([8, 16, 24, 48])(
    'never recommends the 850 MB add-on, even as the smallest file, on a %s GB Mac',
    (gb) => {
      const capabilities = demoSnapshot().capabilities;
      capabilities.system_ram_total = gb * EDIT_GIB;
      for (const device of [gpu('mps', gb), gpu('cuda:0', gb), undefined]) {
        expect(recommendAnyEditModel(entries, capabilities, device)?.kind).toBeUndefined();
      }
    },
  );

  it('recommends FLUX.2 klein Q4_0 on an 8 GB Mac and leaves the pick empty when nothing fits', () => {
    const capabilities = demoSnapshot().capabilities;
    capabilities.system_ram_total = 8 * EDIT_GIB;
    expect(recommendAnyEditModel(entries, capabilities, gpu('mps', 8))?.model_id).toBe(
      'flux2_klein_4b_q4_0',
    );
    capabilities.system_ram_total = 4 * EDIT_GIB;
    expect(recommendAnyEditModel(entries, capabilities, gpu('mps', 4))).toBeUndefined();
    expect(recommendAnyEditModel(entries, capabilities, undefined)).toBeUndefined();
  });

  it('offers Quick for a catalog Qwen model on an engine that runs it', () => {
    expect(editSpeedAddon(qwen, [lightning], features)).toBe(lightning);
    expect(editSpeedAddon(qwen, [lightning], ['image_edit'])).toBeUndefined();
    expect(editSpeedAddon(flux, [lightning], features)).toBeUndefined();
    expect(editSpeedAddon({ ...qwen, model_id: '__custom__' }, [lightning], features)).toBe(
      undefined,
    );
    expect(editSpeedAddon(qwen, undefined, features)).toBeUndefined();
    expect(editSpeedAddon(undefined, [lightning], features)).toBeUndefined();
  });

  it('defaults to Quick unless the model is installed and the add-on is not', () => {
    const installed = (model: EditModel, value: boolean) => ({ ...model, installed: value });
    expect(editSpeed({}, qwen, undefined)).toBeNull();
    expect(editSpeed({}, installed(qwen, false), installed(lightning, false))).toBe('lightning');
    expect(editSpeed({}, installed(qwen, true), installed(lightning, false))).toBe('full');
    expect(editSpeed({}, installed(qwen, true), installed(lightning, true))).toBe('lightning');
    expect(
      editSpeed({ edit_speed: 'lightning' }, installed(qwen, true), installed(lightning, false)),
    ).toBe('lightning');
    expect(editSpeed({ edit_speed: 'full' }, qwen, lightning)).toBe('full');
  });

  it('runs the add-on steps in Quick and the saved or own steps in Best', () => {
    expect(editStepsFor({ edit_steps: 25 }, qwen, 'lightning', lightning)).toBe(4);
    expect(editStepsFor({ edit_steps: 25 }, qwen, 'full', lightning)).toBe(25);
    expect(editStepsFor({ edit_steps: 0 }, qwen, 'full', lightning)).toBe(40);
    expect(editStepsFor({ edit_steps: 0 }, flux, null, undefined)).toBe(4);
  });
});

describe('System memory sizing for CPU edit parts and custom edit models (#219)', () => {
  const rtx3050 = (): DeviceInfo => ({
    id: 'cuda:0',
    type: 'cuda',
    name: 'NVIDIA GeForce RTX 3050 Laptop',
    total_memory: 4 * EDIT_GIB,
    free_memory: Math.round(3.5 * EDIT_GIB),
    supports_fp16: true,
    is_integrated: false,
    recommended_tile_sizes: [256],
  });

  const laptop = (totalGb: number, availableGb = 0) => {
    const capabilities = demoSnapshot().capabilities;
    capabilities.system_ram_total = totalGb * EDIT_GIB;
    capabilities.system_ram_available = Math.round(availableGb * EDIT_GIB);
    return capabilities;
  };

  it('sizes Mage-Flow (catalog and custom) per edit size by total system memory, and warns by free memory', () => {
    // Reporter's Mage-Flow-Edit-Turbo Q6_K files on RTX 3050 4 GB + 16 GB RAM (~8.9 GB free).
    const customMage = customEditPreviewModel('mage-flow-edit-turbo', {
      diffusion: 3387311156,
      text_encoder: 2497281664,
      vision: 453974304,
      vae: 345053056,
    });
    expect(customMage.cpu_only).toBe(true);
    const gpu4 = rtx3050();
    const tight16 = laptop(16, 8.9);

    // 512 px needs ~9.47 GiB (5.47 GiB peak + 4 GiB reserve); 768 needs ~11.54 GiB; 1024 needs ~14.42 GiB.
    const need512 = editSystemMemoryNeededForSize(customMage, tight16, gpu4, 512);
    const need768 = editSystemMemoryNeededForSize(customMage, tight16, gpu4, 768);
    const need1024 = editSystemMemoryNeededForSize(customMage, tight16, gpu4, 1024);
    expect(need512.totalNeeded / EDIT_GIB).toBeCloseTo(9.47, 1);
    expect(need768.totalNeeded / EDIT_GIB).toBeCloseTo(11.54, 1);
    expect(need1024.totalNeeded / EDIT_GIB).toBeCloseTo(14.42, 1);

    // The recommendation follows total RAM (768 px is over two thirds of 16 GB); with 8.9 GB
    // free, every size carries the softer "may not fit right now" warning.
    expect(editRecommendedSize(customMage, tight16, gpu4, autoExpert)).toBe(512);
    expect(editSizeAssessment(customMage, tight16, gpu4, 512, autoExpert).reason).toBe(
      'may_not_fit_now',
    );
    expect(editSizeAssessment(customMage, tight16, gpu4, 768, autoExpert).reason).toBe(
      'may_not_fit_now',
    );
    expect(editSizeAssessment(customMage, tight16, gpu4, 1024, autoExpert).reason).toBe(
      'may_not_fit_now',
    );

    // On a 24 GB machine the recommendation follows total memory, even with only 8.9 GB free
    // (a reading from when the engine started): free memory warns, it does not lock sizes.
    expect(editRecommendedSize(customMage, laptop(24, 8.9), gpu4, autoExpert)).toBe(1024);
    expect(editSizeAssessment(customMage, laptop(24, 8.9), gpu4, 1024, autoExpert).reason).toBe(
      'may_not_fit_now',
    );
    // On a 12 GB machine, 1024 px (~14.4 GiB) cannot fit total RAM even with nothing else open.
    const sys1024On12 = editSizeAssessment(customMage, laptop(12, 0), gpu4, 1024, autoExpert);
    expect(sys1024On12.reason).toBe('cannot_system');
    expect(sys1024On12.system.neededGb).toBe(14);
    expect(sys1024On12.system.totalGb).toBe(12);
    // On a 16 GB machine with 12 GB free, 512 fits cleanly while 768/1024 exceed the 2/3 share.
    const roomy16 = laptop(16, 12);
    expect(editRecommendedSize(customMage, roomy16, gpu4, autoExpert)).toBe(512);
    expect(editSizeAssessment(customMage, roomy16, gpu4, 512, autoExpert).reason).toBe('fits');
    expect(editSizeAssessment(customMage, roomy16, gpu4, 768, autoExpert).reason).toBe(
      'needs_more_system',
    );
  });

  it('flags custom Qwen Image 2.1 Q4_K_S (29B-class) on a 4 GB card / 16 GB RAM even with over-minimum allowed', () => {
    const qwen21 = customEditPreviewModel('qwen-image-2.1', {
      diffusion: 14 * EDIT_GIB,
      text_encoder: 5 * EDIT_GIB,
      vision: 1 * EDIT_GIB,
      vae: 256 * 1024 ** 2,
    });
    const gpu4 = rtx3050();
    const pc16 = laptop(16, 8.9);
    const allowed = { ...autoExpert, allowOverMinimum: true };

    expect(qwen21.min_vram_gb).toBe(20);
    expect(editModelFits(qwen21, pc16, gpu4)).toBe(false);
    expect(editFitFor(qwen21, pc16, gpu4)).toBe('too_heavy');
    expect(editModelOverMinimum(qwen21, pc16, gpu4, allowed)).toBe(true);

    // Offloaded 14 GiB diffusion + VAE + working + 4 GiB reserve exceeds 16 GB system memory.
    const sys = editSystemMemoryState(qwen21, pc16, gpu4, 512, allowed);
    expect(sys.exceedsTotal).toBe(true);
    expect(sys.minimumExceedsTotal).toBe(true);
    expect(sys.neededGb).toBeGreaterThan(16);
    expect(sys.totalGb).toBe(16);

    // With 32 GB RAM and 24 GB free, system memory fits so allowOverMinimum can try it.
    const sys32 = editSystemMemoryState(qwen21, laptop(32, 24), gpu4, 512, allowed);
    expect(sys32.exceedsTotal).toBe(false);
    expect(sys32.exceedsAvailable).toBe(false);
  });

  it('flags a custom FLUX.2 klein fine-tune with an 8B text encoder on a 4 GB card / 16 GB RAM', () => {
    // 4B Q4 diffusion fits 4 GB VRAM, while the 8B Q8_0 text encoder (~8.1 GiB) runs on CPU.
    const klein8b = customEditPreviewModel('flux2-klein', {
      diffusion: Math.round(2.4 * EDIT_GIB),
      text_encoder: Math.round(8.1 * EDIT_GIB),
      vae: Math.round(0.32 * EDIT_GIB),
    });
    const gpu4 = rtx3050();
    const pc16 = laptop(16, 8.9);

    expect(klein8b.min_vram_gb).toBe(4);
    expect(editModelFits(klein8b, pc16, gpu4)).toBe(true);
    // 8.1 * 1.1 + 4 = 12.91 GiB > 2/3 of 16 GB -> Needs most of the memory, and > 8.9 GB available.
    expect(editFitFor(klein8b, pc16, gpu4)).toBe('heavy');
    const sys = editSystemMemoryState(klein8b, pc16, gpu4, 512, autoExpert);
    expect(sys.exceedsTotal).toBe(false);
    expect(sys.exceedsAvailable).toBe(true);
    expect(sys.neededGb).toBe(13);

    // An unquantized 8B text encoder (~15 GiB) cannot fit 16 GB system memory at all.
    const kleinFp16Te = customEditPreviewModel('flux2-klein', {
      diffusion: Math.round(2.4 * EDIT_GIB),
      text_encoder: 15 * EDIT_GIB,
      vae: Math.round(0.32 * EDIT_GIB),
    });
    expect(editModelFits(kleinFp16Te, pc16, gpu4)).toBe(false);
    expect(editFitFor(kleinFp16Te, pc16, gpu4)).toBe('too_heavy');
    expect(editNeededMemory(kleinFp16Te, gpu4, pc16, autoExpert).where).toBe('system');
  });

  it('recommends by GPU and total system memory; free system memory only warns', () => {
    const fluxQ4 = models.find((model) => model.model_id === 'flux2_klein_4b_q4_0')!;
    const gpu8: DeviceInfo = {
      ...rtx3050(),
      total_memory: 8 * EDIT_GIB,
      free_memory: 8 * EDIT_GIB,
    };
    // 8 GB GPU holds diffusion + 1024 working, and 16 GB RAM / 12 GB free fits 1024 CPU working.
    expect(editRecommendedSize(fluxQ4, laptop(16, 12), gpu8, autoExpert)).toBe(1024);
    // With only 7.5 GB system RAM free, 1024 px CPU working + VAE + 4 GiB reserve (~8.7 GiB) may
    // not fit right now: the size stays 1024 px and is flagged instead of being locked.
    expect(editRecommendedSize(fluxQ4, laptop(16, 7.5), gpu8, autoExpert)).toBe(1024);
    expect(editSizeAssessment(fluxQ4, laptop(16, 7.5), gpu8, 1024, autoExpert).reason).toBe(
      'may_not_fit_now',
    );
  });

  it('rounds availableGbText down to whole GB and picks the single Start note in priority order', () => {
    const qwenQ2 = models.find((model) => model.model_id === 'qwen_edit_2511_q2_k')!;
    const mage = models.find((model) => model.model_id === 'mage_flow_edit_turbo_q6_k')!;
    const gpu4 = rtx3050();
    const capsShort = laptop(16, 8.9);
    const sysShort = editSystemMemoryState(mage, capsShort, gpu4, 512, autoExpert);
    expect(sysShort.availableGbText).toBe('8');
    expect(
      editSystemMemoryState(mage, laptop(16, 5.9), gpu4, 512, autoExpert).availableGbText,
    ).toBe('5');

    const capsRoomy = laptop(32, 24);
    const allowed = { ...autoExpert, allowOverMinimum: true };
    const sysOk = editSystemMemoryState(qwenQ2, capsRoomy, gpu4, 512, allowed);

    // 1. Blocked wins over everything else.
    expect(
      editStartNote({
        blockReason: 'Blocked message.',
        canChooseRuntime: true,
        model: qwenQ2,
        capabilities: capsShort,
        device: gpu4,
        expert: allowed,
        overMinimum: true,
        sizeShown: 512,
        sysState: sysShort,
      }),
    ).toEqual({ text: 'Blocked message.', chooseRuntime: true });

    // 2. Free memory short wins over system memory and over-GPU.
    const qwenShort = editSystemMemoryState(qwenQ2, laptop(16, 5.9), gpu4, 512, allowed);
    expect(
      editStartNote({
        blockReason: '',
        model: qwenQ2,
        capabilities: laptop(16, 5.9),
        device: gpu4,
        expert: allowed,
        overMinimum: true,
        sizeShown: 512,
        sysState: qwenShort,
      }),
    ).toEqual({
      text: `512 px needs about ${qwenShort.neededGb} GB of system memory and about 5 GB is free right now. Close other apps, or start anyway.`,
    });

    // 3. Chosen size above system memory (Mage-Flow 1024 px on 16 GB PC with roomy free RAM).
    const anySize = { ...autoExpert, allowAnySize: true };
    const mage1024 = editSystemMemoryState(mage, laptop(16, 15), gpu4, 1024, anySize);
    expect(
      editStartNote({
        blockReason: '',
        model: mage,
        capabilities: laptop(16, 15),
        device: gpu4,
        expert: anySize,
        overMinimum: false,
        sizeShown: 1024,
        sysState: mage1024,
      }),
    ).toEqual({
      text: '1024 px needs about 14 GB of system memory; this computer has 16 GB. The edit may be very slow or run out of memory.',
    });

    // 4. Model larger than the GPU when memory is otherwise fine.
    expect(
      editStartNote({
        blockReason: '',
        model: qwenQ2,
        capabilities: capsRoomy,
        device: gpu4,
        expert: allowed,
        overMinimum: true,
        sizeShown: 512,
        sysState: sysOk,
      }),
    ).toEqual({
      text: 'Larger than this GPU: needs 8 GB of GPU memory, the card has 4 GB. The edit may be very slow or run out of memory.',
    });

    // 5. Chosen size above the recommended one when Allow any edit size lets it through (W-12, L178).
    const fluxQ4 = models.find((model) => model.model_id === 'flux2_klein_4b_q4_0')!;
    const flux1024 = editSystemMemoryState(fluxQ4, capsRoomy, gpu4, 1024, anySize);
    expect(
      editStartNote({
        blockReason: '',
        model: fluxQ4,
        capabilities: capsRoomy,
        device: gpu4,
        expert: anySize,
        overMinimum: false,
        sizeShown: 1024,
        recommendedSize: 512,
        sysState: flux1024,
      }),
    ).toEqual({
      text: '1024 px is above the 512 px LocalSR recommends here. The edit may be very slow or run out of memory.',
    });
    expect(
      editStartNote({
        blockReason: '',
        model: fluxQ4,
        capabilities: capsRoomy,
        device: gpu4,
        expert: autoExpert,
        overMinimum: false,
        sizeShown: 1024,
        recommendedSize: 512,
        sysState: flux1024,
      }),
    ).toBeNull();
  });

  it('recommendAnyEditModel and editSpeedAddon ignore coming-soon stand-ins', () => {
    const soonModels = models.map((model) => ({ ...model, availability: 'coming_soon' as const }));
    const roomyCaps = {
      ...demoSnapshot().capabilities,
      system_memory: 32 * EDIT_GIB,
      memory_available: 24 * EDIT_GIB,
    };
    expect(recommendAnyEditModel(soonModels, roomyCaps, gpu('cuda:0', 48))).toBeUndefined();

    const qwen = models.find((model) => model.family === 'qwen-image-edit-2511')!;
    const soonAddon: EditModel = { ...lightning, availability: 'coming_soon' };
    expect(editSpeedAddon(qwen, [soonAddon], ['edit_lightning'])).toBeUndefined();
  });

  it('during a run the free-memory note is not produced, the total one still is', () => {
    const klein8b = customEditPreviewModel('flux2-klein', {
      diffusion: Math.round(2.4 * EDIT_GIB),
      text_encoder: Math.round(8.1 * EDIT_GIB),
      vae: Math.round(0.32 * EDIT_GIB),
    });
    const gpu4 = rtx3050();
    const pc16 = laptop(16, 8.9);
    // Idle: 12.9 GiB needed, 8.9 free.
    expect(editSystemMemoryState(klein8b, pc16, gpu4, 512, autoExpert).exceedsAvailable).toBe(true);
    // A job runs: the free figure is that job's footprint; only the total counts.
    const during = editSystemMemoryState(
      klein8b,
      pc16,
      gpu4,
      512,
      autoExpert,
      undefined,
      FREE_MEMORY_UNKNOWN,
    );
    expect(during.exceedsAvailable).toBe(false);
    expect(during.exceedsTotal).toBe(false);
    const tiny = laptop(8, 6);
    expect(
      editSystemMemoryState(klein8b, tiny, gpu4, 512, autoExpert, undefined, FREE_MEMORY_UNKNOWN)
        .exceedsTotal,
    ).toBe(true);
  });

  it('editBlockMemoryMessage formats system-total, GPU, unified, and CPU-only block reasons', () => {
    const qwen = models.find((model) => model.family === 'qwen-image-edit-2511')!;
    const mage = models.find((model) => model.family === 'mage-flow-edit-turbo')!;
    const fluxQ4 = models.find((model) => model.model_id === 'flux2_klein_4b_q4_0')!;
    const pc16 = {
      ...demoSnapshot().capabilities,
      system_ram_total: 16 * EDIT_GIB,
      system_ram_available: 12 * EDIT_GIB,
    };
    const gpu4 = gpu('cuda:0', 4);

    // Minimum system memory exceeds total RAM when another listed model fits.
    const qwenSys = editSystemMemoryState(qwen, pc16, gpu4, 512, autoExpert);
    expect(
      editBlockMemoryMessage({
        model: qwen,
        device: gpu4,
        capabilities: pc16,
        editModels: [qwen, fluxQ4],
        expert: autoExpert,
        sysState: { ...qwenSys, minimumExceedsTotal: true, neededGb: 24, totalGb: 16 },
      }),
    ).toBe(
      `${qwen.name} needs about 24 GB of system memory; this computer has 16 GB. Choose a smaller model.`,
    );

    // GPU VRAM too small and no listed candidate fits.
    expect(
      editBlockMemoryMessage({
        model: qwen,
        device: gpu4,
        capabilities: pc16,
        editModels: [qwen],
        expert: autoExpert,
      }),
    ).toBe(
      `${qwen.name} needs a GPU with ${qwen.min_vram_gb} GB and Fixture GPU has 4 GB. No listed model fits this computer yet.`,
    );

    // Apple Silicon unified memory block message.
    const mac16 = { ...pc16, system_ram_total: 16 * EDIT_GIB };
    expect(
      editBlockMemoryMessage({
        model: qwen,
        device: gpu('mps', 16),
        capabilities: mac16,
        editModels: [qwen, fluxQ4],
        expert: autoExpert,
      }),
    ).toBe(
      `${qwen.name} needs ${qwen.min_unified_memory_gb} GB of unified memory and this Mac has 16 GB of unified memory. Choose a smaller model.`,
    );

    // CPU-only bundle reports host memory need and computer RAM.
    const tinyPc = { ...pc16, system_ram_total: 8 * EDIT_GIB };
    expect(
      editBlockMemoryMessage({
        model: mage,
        device: gpu4,
        capabilities: tinyPc,
        editModels: [mage],
        expert: autoExpert,
      }),
    ).toBe(
      `${mage.name} needs 10 GB of memory and this computer has 8 GB of memory. No listed model fits this computer yet.`,
    );
  });

  it('isEditModelId checks edit models, speed addons, and step models', () => {
    const stepModel = { ...models[0], model_id: 'reflections_step_v1' };
    const edit = {
      models: [models[0]],
      addons: [lightning],
      step_models: [stepModel],
    };
    expect(isEditModelId(models[0].model_id, edit)).toBe(true);
    expect(isEditModelId(lightning.model_id, edit)).toBe(true);
    expect(isEditModelId('reflections_step_v1', edit)).toBe(true);
    expect(isEditModelId('realplksr_nomoswebphoto_x4', edit)).toBe(false);
    expect(isEditModelId(lightning.model_id, { models: [models[0]] })).toBe(false);
  });
});

describe('Edit on the selected CPU', () => {
  it('only lists the CPU for Mage-Flow and picks no default on a PC without a GPU', () => {
    const capabilities = demoSnapshot().capabilities;
    const cpu = { ...gpu('cpu', 0), type: 'cpu', name: 'CPU' };
    const mage = models.find((model) => model.cpu_only)!;
    const qwen = models.find((model) => model.model_id === 'qwen_edit_2511_q6_k')!;
    capabilities.devices = [cpu];
    capabilities.system_ram_total = 16 * EDIT_GIB;
    expect(editingDevices(capabilities, mage)).toEqual([cpu]);
    expect(editingDevices(capabilities, qwen)).toEqual([]);
    // Mage fits 16 GB, but it is a Labs model: it runs when chosen and is never the default.
    expect(editModelFits(mage, capabilities, cpu)).toBe(true);
    expect(recommendAnyEditModel(models, capabilities, cpu)).toBeUndefined();
    capabilities.system_ram_total = 8 * EDIT_GIB;
    expect(recommendAnyEditModel(models, capabilities, cpu)).toBeUndefined();
  });

  it('keeps Mage-Flow-Edit-Turbo in Labs with its MIT attribution and disclosure', () => {
    const mage = models.find((model) => model.model_id === 'mage_flow_edit_turbo_q6_k')!;
    expect(mage.support_tier).toBe('labs');
    expect(mage.license_name).toBe('MIT');
    expect(mage.attribution_required).toBe(true);
    expect(mage.description).toContain(
      '“released for research purposes only and are not intended for product or service deployment”',
    );
    // A bundle that runs on the CPU and is not Labs would still be the default there.
    const capabilities = demoSnapshot().capabilities;
    const cpu = { ...gpu('cpu', 0), type: 'cpu', name: 'CPU' };
    capabilities.devices = [cpu];
    capabilities.system_ram_total = 16 * EDIT_GIB;
    const supported = { ...mage, support_tier: 'supported' as const };
    expect(recommendAnyEditModel([supported], capabilities, cpu)?.model_id).toBe(mage.model_id);
  });
});
