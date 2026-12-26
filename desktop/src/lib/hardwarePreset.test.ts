import { describe, expect, it } from 'vitest';
import { demoSnapshot } from './demo';
import { chooseFixModel } from './fixStages';
import {
  choosePhotoBundleForPreset,
  chooseVideoBundleForPreset,
  classifyHardware,
  planHardwareDetails,
  planHardwareTag,
  rankFixesForHardware,
  rankUpscalersForHardware,
} from './hardwarePreset';
import { choosePresetModel, type PlanStage } from './plan';
import type { CapabilityInfo, CatalogModel, CatalogVideoModel, DeviceInfo } from './types';
import { videoModelUnavailable } from './videoEngines';

const GIB = 1024 ** 3;

const CPU: DeviceInfo = {
  id: 'cpu',
  type: 'cpu',
  name: 'Apple M1 Pro CPU',
  total_memory: 16 * GIB,
  free_memory: 10 * GIB,
  supports_fp16: false,
  is_integrated: true,
  recommended_tile_sizes: [256],
};

const NPU: DeviceInfo = {
  id: 'npu',
  type: 'npu',
  name: 'Intel Core Ultra NPU',
  total_memory: 16 * GIB,
  free_memory: 12 * GIB,
  supports_fp16: true,
  is_integrated: true,
  recommended_tile_sizes: [256],
};

const MAC_8GB: DeviceInfo = {
  id: 'mps',
  type: 'mps',
  name: 'Apple M2',
  total_memory: 8 * GIB,
  free_memory: 5 * GIB,
  supports_fp16: true,
  is_integrated: true,
  neural_engine: true,
  recommended_tile_sizes: [256, 512],
};

const MAC_16GB: DeviceInfo = {
  id: 'mps',
  type: 'mps',
  name: 'Apple M1 Pro',
  total_memory: 17 * GIB,
  free_memory: 12 * GIB,
  supports_fp16: true,
  is_integrated: true,
  neural_engine: true,
  recommended_tile_sizes: [512],
};

const MAC_36GB: DeviceInfo = {
  id: 'mps',
  type: 'mps',
  name: 'Apple M3 Max',
  total_memory: 36 * GIB,
  free_memory: 28 * GIB,
  supports_fp16: true,
  is_integrated: true,
  neural_engine: true,
  recommended_tile_sizes: [512],
};

const DGPU_4GB: DeviceInfo = {
  id: 'cuda:0',
  type: 'cuda',
  name: 'NVIDIA GeForce GTX 1650',
  total_memory: 4 * GIB,
  free_memory: 3.5 * GIB,
  supports_fp16: true,
  is_integrated: false,
  recommended_tile_sizes: [256],
};

const DGPU_16GB: DeviceInfo = {
  id: 'rocm:0',
  type: 'rocm',
  name: 'AMD Radeon RX 9060 XT',
  total_memory: 16 * GIB,
  free_memory: 14 * GIB,
  supports_fp16: true,
  is_integrated: false,
  recommended_tile_sizes: [512],
};

const DGPU_24GB: DeviceInfo = {
  id: 'cuda:0',
  type: 'cuda',
  name: 'NVIDIA GeForce RTX 4090',
  total_memory: 24 * GIB,
  free_memory: 22 * GIB,
  supports_fp16: true,
  is_integrated: false,
  recommended_tile_sizes: [512],
};

describe('classifyHardware and planHardwareTag', () => {
  it('classifies cpu, npu, small/large iGPU, and dGPU accurately', () => {
    expect(classifyHardware(undefined)).toBeNull();
    expect(classifyHardware(CPU)).toBe('cpu');
    expect(classifyHardware(NPU)).toBe('npu');
    expect(classifyHardware(MAC_8GB)).toBe('igpu_small');
    expect(classifyHardware(MAC_16GB)).toBe('igpu_large');
    expect(classifyHardware(DGPU_16GB)).toBe('dgpu');
  });

  it('a Snapdragon NPU is tier npu', () => {
    const snapshot = demoSnapshot();
    const snapdragonNpu: DeviceInfo = {
      id: 'qnn:0',
      type: 'npu',
      name: 'Snapdragon X Elite NPU (QNN)',
      total_memory: 16 * GIB,
      free_memory: 12 * GIB,
      supports_fp16: true,
      is_integrated: true,
      recommended_tile_sizes: [128, 256],
    };
    expect(classifyHardware(snapdragonNpu)).toBe('npu');

    const span = snapshot.catalog.models.find((entry) => entry.architecture === 'SPAN')!;
    const hat = snapshot.catalog.models.find((entry) => entry.architecture === 'HAT')!;
    const stage = (model: CatalogModel): PlanStage => ({
      kind: 'upscale',
      role: 'primary',
      label: 'Upscale ×4',
      model,
      installed: true,
      canDownload: false,
      needsFile: false,
      sizeBytes: 0,
    });
    const snapCaps: CapabilityInfo = {
      ...snapshot.capabilities,
      devices: [snapdragonNpu, CPU],
      npu_architectures: ['SPAN', 'ESRGAN', 'NAFNet'],
    };
    expect(
      planHardwareDetails([stage(span)], { device_id: 'qnn:0' }, snapCaps, snapdragonNpu).tag,
    ).toBe('NPU');
    expect(
      planHardwareDetails([stage(hat)], { device_id: 'qnn:0' }, snapCaps, snapdragonNpu),
    ).toEqual({
      tag: 'CPU',
      title: 'Runs on the CPU: the NPU does not take this model.',
    });
  });

  it('computes the hardware tag from planned model stages and never includes ·, Apple, or (Metal)', () => {
    const snapshot = demoSnapshot();
    const model = (id: string) => snapshot.catalog.models.find((entry) => entry.model_id === id)!;
    const pulseM = model('localsr_best_x4_v1');
    const nafnet = snapshot.catalog.models.find((entry) => entry.architecture === 'NAFNet')!;
    // The 1x RealPLKSR denoiser shares the photo's statistics across tiles, so it stays on
    // PyTorch; the x4 RealPLKSR upscalers (Best) run on the Neural Engine.
    const plksrDenoise = model('denoise_realplksr_1x');
    const plksrBest = model('realplksr_nomoswebphoto_x4');
    const hat = snapshot.catalog.models.find((entry) => entry.architecture === 'HAT')!;
    const ddcolor = snapshot.catalog.models.find((entry) => entry.architecture === 'DDColor')!;
    const stage = (
      kind: PlanStage['kind'],
      role: PlanStage['role'],
      label: string,
      entry?: CatalogModel,
    ): PlanStage => ({
      kind,
      role,
      label,
      model: entry,
      installed: true,
      canDownload: false,
      needsFile: false,
      sizeBytes: 0,
    });
    const caps = (devices: DeviceInfo[]): CapabilityInfo => ({
      ...snapshot.capabilities,
      devices,
    });
    const macDevice: DeviceInfo = { ...MAC_16GB, name: 'Apple GPU (Metal)' };
    const macCaps = caps([macDevice, CPU]);
    const macOn = { device_id: 'mps', neural_engine: true };
    const macOff = { device_id: 'mps', neural_engine: false };

    const pulseOnly = [stage('upscale', 'primary', 'Upscale ×4', pulseM)];
    const pulsePlusNafnet = [
      stage('restore', 'fix', 'Blur', nafnet),
      stage('upscale', 'primary', 'Upscale ×4', pulseM),
    ];
    expect(planHardwareTag(pulseOnly, macOn, macCaps, macDevice)).toBe('Neural Engine');
    expect(planHardwareTag(pulsePlusNafnet, macOn, macCaps, macDevice)).toBe('Neural Engine + GPU');
    expect(planHardwareDetails(pulsePlusNafnet, macOn, macCaps, macDevice).title).toBe(
      'Neural Engine: LocalSR Photo M\nGPU: Blur',
    );
    expect(planHardwareTag(pulseOnly, macOff, macCaps, macDevice)).toBe('GPU');
    expect(
      planHardwareTag(
        [stage('upscale', 'primary', 'Upscale ×4', plksrDenoise)],
        macOn,
        macCaps,
        macDevice,
      ),
    ).toBe('GPU');
    const bestOnly = [stage('upscale', 'primary', 'Upscale ×4', plksrBest)];
    expect(planHardwareTag(bestOnly, macOn, macCaps, macDevice)).toBe('Neural Engine');
    expect(
      planHardwareTag(
        [stage('restore', 'fix', 'Noise', plksrDenoise), ...bestOnly],
        macOn,
        macCaps,
        macDevice,
      ),
    ).toBe('Neural Engine + GPU');
    expect(planHardwareTag(bestOnly, macOff, macCaps, macDevice)).toBe('GPU');
    expect(
      planHardwareTag(
        [
          {
            kind: 'upscale',
            role: 'primary',
            label: 'Upscale ×4',
            custom: '/tmp/m.pth',
            installed: true,
            canDownload: false,
            needsFile: false,
            sizeBytes: 0,
          },
        ],
        macOn,
        macCaps,
        macDevice,
      ),
    ).toBe('Neural Engine or GPU');
    expect(
      planHardwareTag(
        [
          ...pulseOnly,
          {
            kind: 'sharpen',
            role: 'step',
            label: 'Natural sharpen',
            installed: true,
            canDownload: false,
            needsFile: false,
            sizeBytes: 0,
          },
          {
            kind: 'grain',
            role: 'step',
            label: 'Film grain',
            installed: true,
            canDownload: false,
            needsFile: false,
            sizeBytes: 0,
          },
        ],
        macOn,
        macCaps,
        macDevice,
      ),
    ).toBe('Neural Engine');

    expect(
      planHardwareTag(pulseOnly, { device_id: 'cpu', neural_engine: true }, macCaps, CPU),
    ).toBe('CPU');
    const rtx4070: DeviceInfo = { ...DGPU_24GB, name: 'NVIDIA GeForce RTX 4070' };
    expect(
      planHardwareTag(
        pulseOnly,
        { device_id: rtx4070.id, neural_engine: false },
        caps([rtx4070, CPU]),
        rtx4070,
      ),
    ).toBe('RTX 4070');
    const rx7800: DeviceInfo = { ...DGPU_16GB, name: 'AMD Radeon RX 7800 XT' };
    expect(
      planHardwareTag(
        pulseOnly,
        { device_id: rx7800.id, neural_engine: false },
        caps([rx7800, CPU]),
        rx7800,
      ),
    ).toBe('RX 7800 XT');

    const arc: DeviceInfo = {
      id: 'directml:0',
      type: 'directml',
      name: 'Intel(R) Arc(TM) A770 (DirectML)',
      total_memory: 16 * GIB,
      free_memory: 14 * GIB,
      supports_fp16: true,
      is_integrated: false,
      recommended_tile_sizes: [512],
    };
    const arcCaps = caps([arc, CPU]);
    expect(planHardwareTag(pulseOnly, { device_id: arc.id }, arcCaps, arc)).toBe('Arc A770');
    expect(
      planHardwareTag(
        [stage('restore', 'fix', 'Colour', ddcolor), ...pulseOnly],
        { device_id: arc.id },
        arcCaps,
        arc,
      ),
    ).toBe('Arc A770 + CPU');

    const longDiscrete: DeviceInfo = { ...DGPU_16GB, name: 'Very Long Graphics Card Name' };
    const longIntegrated: DeviceInfo = {
      ...DGPU_16GB,
      is_integrated: true,
      name: 'Very Long Integrated Graphics Card',
    };
    expect(
      planHardwareTag(
        pulseOnly,
        { device_id: longDiscrete.id },
        caps([longDiscrete]),
        longDiscrete,
      ),
    ).toBe('GPU');
    expect(
      planHardwareTag(
        pulseOnly,
        { device_id: longIntegrated.id },
        caps([longIntegrated]),
        longIntegrated,
      ),
    ).toBe('Integrated GPU');

    const span = snapshot.catalog.models.find((entry) => entry.architecture === 'SPAN')!;
    const npuWin: DeviceInfo = { ...NPU, id: 'openvino:npu0' };
    const npuCaps = caps([npuWin, CPU]);
    expect(
      planHardwareTag(
        [stage('upscale', 'primary', 'Upscale ×4', span)],
        { device_id: npuWin.id },
        npuCaps,
        npuWin,
      ),
    ).toBe('NPU');
    expect(
      planHardwareTag(
        [stage('upscale', 'primary', 'Upscale ×4', hat)],
        { device_id: npuWin.id },
        npuCaps,
        npuWin,
      ),
    ).toBe('CPU');
    expect(
      planHardwareTag(
        [
          stage('restore', 'fix', 'Colour', ddcolor),
          stage('upscale', 'primary', 'Upscale ×4', span),
        ],
        { device_id: npuWin.id },
        npuCaps,
        npuWin,
      ),
    ).toBe('NPU + CPU');
    expect(
      planHardwareTag(
        [stage('restore', 'fix', 'Blur', nafnet), stage('upscale', 'primary', 'Upscale ×4', hat)],
        { device_id: npuWin.id },
        npuCaps,
        npuWin,
      ),
    ).toBe('CPU + NPU');

    for (const tag of [
      planHardwareTag(pulseOnly, macOn, macCaps, macDevice),
      planHardwareTag(pulsePlusNafnet, macOn, macCaps, macDevice),
      planHardwareTag(pulseOnly, macOff, macCaps, macDevice),
      planHardwareTag(pulseOnly, { device_id: arc.id }, arcCaps, arc),
    ]) {
      expect(tag).not.toContain('·');
      expect(tag).not.toContain('Apple');
      expect(tag).not.toContain('(Metal)');
    }
  });
});

describe('hardware-aware Quick and Best presets', () => {
  it('keeps only CPU Best fast on Photo M; NPU, iGPUs and Macs get the best model that fits', () => {
    const snapshot = demoSnapshot();

    expect(
      choosePresetModel(snapshot, 'upscale', 'quick', 'photo', {}, 'upscale', CPU)?.model_id,
    ).toBe('localsr_quick_x4_v1');
    expect(
      choosePresetModel(snapshot, 'upscale', 'best', 'photo', {}, 'upscale', CPU)?.model_id,
    ).toBe('localsr_best_x4_v1');
    expect(
      choosePresetModel(snapshot, 'upscale', 'best', 'photo', {}, 'upscale', NPU)?.model_id,
    ).toBe('localsr_best_x4_v1');
    expect(
      choosePresetModel(snapshot, 'upscale', 'best', 'photo', {}, 'upscale', MAC_8GB)?.model_id,
    ).toBe('realplksr_nomoswebphoto_x4');

    expect(
      choosePresetModel(snapshot, 'upscale', 'quick', 'photo', {}, 'upscale', MAC_16GB)?.model_id,
    ).toBe('localsr_quick_x4_v1');
    expect(
      choosePresetModel(snapshot, 'upscale', 'best', 'photo', {}, 'upscale', MAC_16GB)?.model_id,
    ).toBe('realplksr_nomoswebphoto_x4');
    // A 16 GB Mac as the engine reports it: Metal's working set, about 10.7 GiB.
    const mac16Reported = { ...MAC_16GB, total_memory: Math.round(10.67 * GIB) };
    expect(
      choosePresetModel(snapshot, 'upscale', 'best', 'photo', {}, 'upscale', mac16Reported)
        ?.model_id,
    ).toBe('realplksr_nomoswebphoto_x4');
  });

  it('upgrades Quick on >=6 GB dGPUs to PULSE-M and keeps 4 GB dGPUs on PULSE-S', () => {
    const snapshot = demoSnapshot();
    expect(
      choosePresetModel(snapshot, 'upscale', 'quick', 'photo', {}, 'upscale', DGPU_4GB)?.model_id,
    ).toBe('localsr_quick_x4_v1');
    expect(
      choosePresetModel(snapshot, 'upscale', 'quick', 'photo', {}, 'upscale', DGPU_16GB)?.model_id,
    ).toBe('localsr_best_x4_v1');
    expect(
      choosePresetModel(snapshot, 'upscale', 'best', 'photo', {}, 'upscale', DGPU_16GB)?.model_id,
    ).toBe('realplksr_nomoswebphoto_x4');
  });

  it('picks SCUNet for Best noise on every device and keeps RealPLKSR for Quick', () => {
    // GD-3 b1 + 13 Dec real-photo check: NAFNet SIDD blows up out of its smartphone-noise
    // domain (-166..+156 on sigma-25; -5195..+4095 on night_01, refused 3/8 real photos)
    // and scores below SCUNet where it completes (+4.1-4.9 dB PSNR-Y on noise, +1.5-3.4 dB
    // on JPEG; SCUNet won 6/7 real pairs). Best noise therefore picks SCUNet on all devices.
    const snapshot = demoSnapshot();
    expect(chooseFixModel(snapshot, 'noise', 'quick', {}, CPU)?.model_id).toBe(
      'denoise_realplksr_1x',
    );
    expect(chooseFixModel(snapshot, 'noise', 'best', {}, CPU)?.model_id).toBe(
      'scunet_color_real_psnr',
    );
    expect(chooseFixModel(snapshot, 'noise', 'best', {}, MAC_16GB)?.model_id).toBe(
      'scunet_color_real_psnr',
    );
    expect(chooseFixModel(snapshot, 'noise', 'best', {}, DGPU_16GB)?.model_id).toBe(
      'scunet_color_real_psnr',
    );
  });

  it('picks Kandinsky Q8 vs BF16 and FlashVSR vs SeedVR2 by preset and memory', () => {
    const photoBundles = [
      { model_id: 'kandinsky_imagesr_2_q8', installed: false } as CatalogVideoModel,
      { model_id: 'kandinsky_imagesr_2_bf16', installed: false } as CatalogVideoModel,
    ];
    expect(choosePhotoBundleForPreset(photoBundles, 'quick', DGPU_24GB)?.model_id).toBe(
      'kandinsky_imagesr_2_q8',
    );
    expect(choosePhotoBundleForPreset(photoBundles, 'best', MAC_16GB)?.model_id).toBe(
      'kandinsky_imagesr_2_q8',
    );
    expect(choosePhotoBundleForPreset(photoBundles, 'best', DGPU_24GB)?.model_id).toBe(
      'kandinsky_imagesr_2_bf16',
    );
    expect(choosePhotoBundleForPreset(photoBundles, 'best', MAC_36GB, 36 * GIB)?.model_id).toBe(
      'kandinsky_imagesr_2_q8',
    );
    const mac48: DeviceInfo = { ...MAC_36GB, total_memory: 36 * GIB };
    expect(choosePhotoBundleForPreset(photoBundles, 'best', mac48, 48 * GIB)?.model_id).toBe(
      'kandinsky_imagesr_2_bf16',
    );
    // Flash (Labs) is chosen by hand only, even where it is the one Q8 left or installed.
    const flash = {
      model_id: 'kandinsky_imagesr_2_flash_q8',
      family: 'kandinsky_imagesr_2_flash',
      installed: true,
    } as CatalogVideoModel;
    expect(choosePhotoBundleForPreset([flash], 'quick', DGPU_24GB)).toBeUndefined();
    expect(choosePhotoBundleForPreset([flash, ...photoBundles], 'quick', DGPU_24GB)?.model_id).toBe(
      'kandinsky_imagesr_2_q8',
    );

    const videoBundles = [
      { model_id: 'flashvsr_v11', engine_kind: 'flashvsr', installed: false } as CatalogVideoModel,
      { model_id: 'seedvr2_3b_q4', engine_kind: 'seedvr2', installed: false } as CatalogVideoModel,
      { model_id: 'seedvr2_3b_fp8', engine_kind: 'seedvr2', installed: false } as CatalogVideoModel,
      { model_id: 'seedvr2_3b', engine_kind: 'seedvr2', installed: false } as CatalogVideoModel,
    ];
    expect(chooseVideoBundleForPreset(videoBundles, 'quick', DGPU_24GB)?.model_id).toBe(
      'flashvsr_v11',
    );
    expect(chooseVideoBundleForPreset(videoBundles, 'best', DGPU_16GB)?.model_id).toBe(
      'seedvr2_3b_fp8',
    );
    expect(chooseVideoBundleForPreset(videoBundles, 'best', DGPU_24GB)?.model_id).toBe(
      'seedvr2_3b',
    );
    expect(chooseVideoBundleForPreset(videoBundles, 'best', MAC_8GB)?.model_id).toBe(
      'seedvr2_3b_q4',
    );
    // Live ×2 (Labs) is a manual choice: no preset picks it, even when it is all there is.
    const live = {
      model_id: 'localsr_live_x2_v1',
      engine_kind: 'live_ane',
      installed: true,
    } as CatalogVideoModel;
    expect(chooseVideoBundleForPreset([live], 'quick', MAC_8GB)).toBeUndefined();
    expect(chooseVideoBundleForPreset([live], 'best', MAC_8GB)).toBeUndefined();
    expect(chooseVideoBundleForPreset([live, ...videoBundles], 'quick', MAC_8GB)?.model_id).toBe(
      'flashvsr_v11',
    );
  });

  it('never picks FP8 on a 32 GB Mac Best preset and returns undefined when all video models are filtered out', () => {
    const snapshot = demoSnapshot();
    const mac32Reported: DeviceInfo = {
      id: 'mps',
      type: 'mps',
      name: 'Apple M2 Max',
      // Metal working set on a 32 GB Mac (~0.74 * 32 GiB = 23.7 GiB -> igpu_large, >= 16 and < 30).
      total_memory: 24 * GIB,
      free_memory: 20 * GIB,
      supports_fp16: true,
      is_integrated: true,
      neural_engine: true,
      recommended_tile_sizes: [512],
    };
    const macEngine = { video_engines: ['spandrel_image', 'seedvr2', 'flashvsr', 'kandinsky_vsr'] };
    const mac32Caps = { devices: [mac32Reported, CPU], system_ram_total: 32 * GIB };
    const mac32Bundles = snapshot.catalog.video_models.filter(
      (model) => !videoModelUnavailable(model, macEngine, mac32Caps, 'mps'),
    );
    const mac32Best = chooseVideoBundleForPreset(mac32Bundles, 'best', mac32Reported);
    expect(mac32Best).toBeDefined();
    expect(mac32Best?.model_id).not.toBe('seedvr2_3b_fp8');
    // Even if passed unfiltered catalog video models directly, Best on a 32 GB Mac must not pick FP8.
    const mac32DirectBest = chooseVideoBundleForPreset(
      snapshot.catalog.video_models,
      'best',
      mac32Reported,
    );
    expect(mac32DirectBest?.model_id).not.toBe('seedvr2_3b_fp8');

    const cuda4Caps = { devices: [DGPU_4GB, CPU], system_ram_total: 16 * GIB };
    const cuda4Bundles = snapshot.catalog.video_models.filter(
      (model) => !videoModelUnavailable(model, macEngine, cuda4Caps, 'cuda:0'),
    );
    expect(cuda4Bundles).toEqual([]);
    expect(chooseVideoBundleForPreset(cuda4Bundles, 'quick', DGPU_4GB)).toBeUndefined();
    expect(chooseVideoBundleForPreset(cuda4Bundles, 'best', DGPU_4GB)).toBeUndefined();
  });

  it('skips coming-soon upscalers, fixes, photo bundles, and video bundles', () => {
    const snapshot = demoSnapshot();
    const standInModel = snapshot.catalog.models.find(
      (model) => model.availability === 'coming_soon',
    )!;
    const standInVideo = snapshot.catalog.video_models.find(
      (model) => model.availability === 'coming_soon',
    )!;
    expect(standInModel).toBeDefined();
    expect(standInVideo).toBeDefined();

    expect(
      rankUpscalersForHardware(snapshot.catalog.models, 'best', DGPU_24GB).every(
        (model) => model.availability !== 'coming_soon',
      ),
    ).toBe(true);
    expect(
      rankFixesForHardware(snapshot.catalog.models, 'best', DGPU_24GB).every(
        (model) => model.availability !== 'coming_soon',
      ),
    ).toBe(true);

    const photoBundles = [
      {
        model_id: 'kandinsky_soon',
        availability: 'coming_soon',
        min_unified_memory_gb: 0,
      } as CatalogVideoModel,
      {
        model_id: 'kandinsky_imagesr_2_q8',
        availability: 'available',
        min_unified_memory_gb: 16,
      } as CatalogVideoModel,
    ];
    expect(choosePhotoBundleForPreset(photoBundles, 'quick', DGPU_24GB)?.model_id).toBe(
      'kandinsky_imagesr_2_q8',
    );
    expect(choosePhotoBundleForPreset([photoBundles[0]], 'best', DGPU_24GB)).toBeUndefined();

    expect(chooseVideoBundleForPreset([standInVideo], 'best', DGPU_24GB)).toBeUndefined();
    expect(
      chooseVideoBundleForPreset(snapshot.catalog.video_models, 'best', DGPU_24GB)?.availability,
    ).not.toBe('coming_soon');
  });

  it('a preset never picks a coming-soon model', () => {
    const snapshot = demoSnapshot();
    const bestPhoto = choosePresetModel(
      snapshot,
      'upscale',
      'best',
      'photo',
      {},
      'upscale',
      DGPU_24GB,
    )!;
    const bestNoise = chooseFixModel(snapshot, 'noise', 'best', {}, DGPU_24GB)!;
    const superUpscaler: CatalogModel = {
      ...structuredClone(bestPhoto),
      model_id: 'soon_top_upscaler',
      name: 'LocalSR Future Ultra',
      display_name: 'LocalSR Future Ultra',
      availability: 'coming_soon',
      preset_eligible: true,
      commercial_use_allowed: true,
      quality_tier: 99,
      speed_tier: 99,
      speed_factor: 99,
      size_bytes: 0,
      installed: false,
    };
    const superFix: CatalogModel = {
      ...structuredClone(bestNoise),
      model_id: 'soon_top_noise',
      name: 'LocalSR Future Denoise',
      display_name: 'LocalSR Future Denoise',
      availability: 'coming_soon',
      preset_eligible: true,
      commercial_use_allowed: true,
      quality_tier: 99,
      speed_tier: 99,
      speed_factor: 99,
      size_bytes: 0,
      installed: false,
    };
    const withStandIns = {
      ...snapshot,
      catalog: {
        ...snapshot.catalog,
        models: [superUpscaler, superFix, ...snapshot.catalog.models],
      },
    };
    for (const quality of ['quick', 'best'] as const) {
      const pickedUpscaler = choosePresetModel(
        withStandIns,
        'upscale',
        quality,
        'photo',
        { [`upscale/photo/${quality}`]: superUpscaler.model_id },
        'upscale',
        DGPU_24GB,
      );
      expect(pickedUpscaler?.model_id).not.toBe(superUpscaler.model_id);
      expect(pickedUpscaler?.availability).not.toBe('coming_soon');

      const pickedFix = chooseFixModel(
        withStandIns,
        'noise',
        quality,
        { [`fix/noise/${quality}`]: superFix.model_id },
        DGPU_24GB,
      );
      expect(pickedFix?.model_id).not.toBe(superFix.model_id);
      expect(pickedFix?.availability).not.toBe('coming_soon');
    }
  });

  it('SPEC §1/§7/§9/§11 & Coordinator Note: NPU native-first, Mac installed RAM tiers, no 7B default, and blocked pin skip', () => {
    const snapshot = demoSnapshot();

    // 1. NPU Best picks native PULSE-M (not CPU-only RealPLKSR) and native NAFNet for Fix noise.
    expect(
      choosePresetModel(snapshot, 'upscale', 'best', 'photo', {}, 'upscale', NPU)?.model_id,
    ).toBe('localsr_best_x4_v1');
    expect(chooseFixModel(snapshot, 'noise', 'best', {}, NPU)?.model_id).toBe(
      'nafnet_sidd_width64',
    );

    // 2. 16 GB Mac reporting Metal working set (~11.84 GiB) classifies as igpu_large on installed RAM.
    const mac16Metal: DeviceInfo = {
      ...MAC_16GB,
      name: 'Apple GPU (Metal)',
      total_memory: Math.round(11.84 * GIB),
    };
    expect(
      (classifyHardware as (d?: DeviceInfo, ram?: number) => unknown)(mac16Metal, 16 * GIB),
    ).toBe('igpu_large');

    // 3. Mac 32/36 GB Best Photo stays on Q8; 48 GB upgrades to BF16 (SPEC §7).
    const photoBundles = snapshot.catalog.photo_models ?? [];
    const mac32Metal: DeviceInfo = { ...MAC_36GB, total_memory: 24 * GIB };
    const mac48Metal: DeviceInfo = { ...MAC_36GB, total_memory: 36 * GIB };
    expect(
      (
        choosePhotoBundleForPreset as (
          b: CatalogVideoModel[],
          q: 'quick' | 'best',
          d?: DeviceInfo,
          ram?: number,
        ) => CatalogVideoModel | undefined
      )(photoBundles, 'best', mac32Metal, 32 * GIB)?.model_id,
    ).toBe('kandinsky_imagesr_2_q8');
    expect(
      (
        choosePhotoBundleForPreset as (
          b: CatalogVideoModel[],
          q: 'quick' | 'best',
          d?: DeviceInfo,
          ram?: number,
        ) => CatalogVideoModel | undefined
      )(photoBundles, 'best', MAC_36GB, 36 * GIB)?.model_id,
    ).toBe('kandinsky_imagesr_2_q8');
    expect(
      (
        choosePhotoBundleForPreset as (
          b: CatalogVideoModel[],
          q: 'quick' | 'best',
          d?: DeviceInfo,
          ram?: number,
        ) => CatalogVideoModel | undefined
      )(photoBundles, 'best', mac48Metal, 48 * GIB)?.model_id,
    ).toBe('kandinsky_imagesr_2_bf16');

    // 4. Video Best NEVER picks 7B on 8-12 GB CUDA or 16-36 GB Mac (Coordinator Note + SPEC defaults table).
    const fullEngine = {
      video_engines: ['spandrel_image', 'seedvr2', 'flashvsr', 'kandinsky_vsr'],
    };
    const cuda8: DeviceInfo = { ...DGPU_4GB, total_memory: 8 * GIB, free_memory: 7.2 * GIB };
    const cuda12: DeviceInfo = { ...DGPU_4GB, total_memory: 12 * GIB, free_memory: 10.8 * GIB };
    const cuda8Bundles = snapshot.catalog.video_models.filter(
      (m) =>
        !videoModelUnavailable(
          m,
          fullEngine,
          { devices: [cuda8, CPU], system_ram_total: 16 * GIB },
          'cuda:0',
        ),
    );
    expect(chooseVideoBundleForPreset(cuda8Bundles, 'best', cuda8)?.model_id).toBe('seedvr2_3b_q4');
    const cuda12Bundles = snapshot.catalog.video_models.filter(
      (m) =>
        !videoModelUnavailable(
          m,
          fullEngine,
          { devices: [cuda12, CPU], system_ram_total: 16 * GIB },
          'cuda:0',
        ),
    );
    expect(chooseVideoBundleForPreset(cuda12Bundles, 'quick', cuda12)?.model_id).toBe(
      'flashvsr_v11',
    );
    expect(chooseVideoBundleForPreset(cuda12Bundles, 'best', cuda12)?.model_id).toBe(
      'seedvr2_3b_q4',
    );
    const mac32Bundles = snapshot.catalog.video_models.filter(
      (m) =>
        !videoModelUnavailable(
          m,
          fullEngine,
          { devices: [mac32Metal, CPU], system_ram_total: 32 * GIB },
          'mps',
        ),
    );
    expect(
      (
        chooseVideoBundleForPreset as (
          b: CatalogVideoModel[],
          q: 'quick' | 'best',
          d?: DeviceInfo,
          ram?: number,
        ) => CatalogVideoModel | undefined
      )(mac32Bundles, 'best', mac32Metal, 32 * GIB)?.model_id,
    ).toBe('seedvr2_3b_q4');

    // 5. Disabled/too-heavy saved pin is skipped for this job while preserved in pins (SPEC §11).
    const gpu2: DeviceInfo = { ...DGPU_4GB, total_memory: 2 * GIB, free_memory: 1.5 * GIB };
    const pins = { 'upscale/photo/best': 'hat_l_x4_imagenet' };
    const pickedWithHeavyPin = choosePresetModel(
      snapshot,
      'upscale',
      'best',
      'photo',
      pins,
      'upscale',
      gpu2,
    );
    expect(pickedWithHeavyPin?.model_id).not.toBe('hat_l_x4_imagenet');
    expect(pins['upscale/photo/best']).toBe('hat_l_x4_imagenet');
  });
});
