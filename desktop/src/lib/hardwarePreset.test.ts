import { describe, expect, it } from 'vitest';
import { demoSnapshot } from './demo';
import { chooseFixModel } from './fixStages';
import {
  choosePhotoBundleForPreset,
  chooseVideoBundleForPreset,
  classifyHardware,
  shortHardwareTag,
} from './hardwarePreset';
import { choosePresetModel } from './plan';
import type { CatalogVideoModel, DeviceInfo } from './types';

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

describe('classifyHardware and shortHardwareTag', () => {
  it('classifies cpu, npu, small/large iGPU, and dGPU accurately', () => {
    expect(classifyHardware(undefined)).toBeNull();
    expect(classifyHardware(CPU)).toBe('cpu');
    expect(classifyHardware(NPU)).toBe('npu');
    expect(classifyHardware(MAC_8GB)).toBe('igpu_small');
    expect(classifyHardware(MAC_16GB)).toBe('igpu_large');
    expect(classifyHardware(DGPU_16GB)).toBe('dgpu');
  });

  it('produces compact hardware tags that fit in the narrow inspector row', () => {
    expect(shortHardwareTag(CPU)).toBe('CPU');
    expect(shortHardwareTag(NPU)).toBe('NPU');
    expect(shortHardwareTag(MAC_16GB, { preferNeuralEngine: true })).toBe('Neural Engine');
    expect(shortHardwareTag(MAC_16GB, { preferNeuralEngine: false })).toBe('M1 Pro · GPU');
    expect(shortHardwareTag(DGPU_16GB)).toBe('RX 9060 XT');
    expect(shortHardwareTag(DGPU_24GB)).toBe('RTX 4090');
  });
});

describe('hardware-aware Quick and Best presets', () => {
  it('keeps CPU, NPU, and 8 GB iGPU Best fast on PULSE-M while >=16 GB Apple Silicon steps up to RealPLKSR', () => {
    const snapshot = demoSnapshot();

    expect(choosePresetModel(snapshot, 'upscale', 'quick', 'photo', {}, 'upscale', CPU)?.model_id).toBe(
      'localsr_quick_x4_v1',
    );
    expect(choosePresetModel(snapshot, 'upscale', 'best', 'photo', {}, 'upscale', CPU)?.model_id).toBe(
      'localsr_best_x4_v1',
    );
    expect(choosePresetModel(snapshot, 'upscale', 'best', 'photo', {}, 'upscale', NPU)?.model_id).toBe(
      'localsr_best_x4_v1',
    );
    expect(
      choosePresetModel(snapshot, 'upscale', 'best', 'photo', {}, 'upscale', MAC_8GB)?.model_id,
    ).toBe('localsr_best_x4_v1');

    expect(
      choosePresetModel(snapshot, 'upscale', 'quick', 'photo', {}, 'upscale', MAC_16GB)?.model_id,
    ).toBe('localsr_quick_x4_v1');
    expect(
      choosePresetModel(snapshot, 'upscale', 'best', 'photo', {}, 'upscale', MAC_16GB)?.model_id,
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

  it('keeps CPU Best noise fix responsive instead of picking heavy NAFNet-SIDD', () => {
    const snapshot = demoSnapshot();
    expect(chooseFixModel(snapshot, 'noise', 'quick', {}, CPU)?.model_id).toBe('denoise_realplksr_1x');
    expect(chooseFixModel(snapshot, 'noise', 'best', {}, CPU)?.model_id).toBe(
      'scunet_color_real_psnr',
    );
    expect(chooseFixModel(snapshot, 'noise', 'best', {}, MAC_16GB)?.model_id).toBe(
      'nafnet_sidd_width64',
    );
    expect(chooseFixModel(snapshot, 'noise', 'best', {}, DGPU_16GB)?.model_id).toBe(
      'nafnet_sidd_width64',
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
    expect(choosePhotoBundleForPreset(photoBundles, 'best', MAC_36GB)?.model_id).toBe(
      'kandinsky_imagesr_2_bf16',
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
  });
});
