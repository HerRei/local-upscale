import { describe, expect, it } from 'vitest';
import { demoSnapshot } from './demo';
import {
  CREATIVITY_DEFAULT,
  PHOTO_BUNDLE_FEATURE,
  creativityOf,
  photoModelUnavailable,
  photoModelsForJob,
} from './photoBundles';
import type { CapabilityInfo, DeviceInfo } from './types';

const GIB = 1024 ** 3;
const catalog = demoSnapshot().catalog;
const q8 = catalog.photo_models!.find((model) => model.model_id === 'kandinsky_imagesr_2_q8')!;
const bf16 = catalog.photo_models!.find((model) => model.model_id === 'kandinsky_imagesr_2_bf16')!;
const engine = { features: [PHOTO_BUNDLE_FEATURE] };

function device(id: string, totalGib: number): DeviceInfo {
  return {
    id,
    type: id.split(':')[0],
    name: id,
    total_memory: totalGib * GIB,
    free_memory: totalGib * GIB,
    supports_fp16: true,
    is_integrated: id === 'mps',
    recommended_tile_sizes: [256],
  } as DeviceInfo;
}

function capabilities(
  ramGib: number,
  devices: DeviceInfo[],
): Pick<CapabilityInfo, 'devices' | 'system_ram_total'> {
  return { system_ram_total: ramGib * GIB, devices };
}

describe('photo bundles', () => {
  it('are upscale models of photos only', () => {
    expect(photoModelsForJob(catalog, 'upscale').map((model) => model.model_id)).toEqual([
      'kandinsky_imagesr_2_q8',
      'kandinsky_imagesr_2_bf16',
    ]);
    for (const task of ['denoise', 'video', 'edit', ''] as const) {
      expect(photoModelsForJob(catalog, task)).toEqual([]);
    }
  });

  it('read the saved creativity or the release default', () => {
    expect(creativityOf(undefined)).toBe(CREATIVITY_DEFAULT);
    expect(creativityOf({ creativity: 0 })).toBe(0);
    expect(creativityOf({ creativity: 8 })).toBe(8);
    expect(creativityOf({ creativity: 9 })).toBe(CREATIVITY_DEFAULT);
    expect(creativityOf({ creativity: 2.5 })).toBe(CREATIVITY_DEFAULT);
  });

  it('need the engine feature', () => {
    const mac = capabilities(16, [device('mps', 11)]);
    expect(photoModelUnavailable(q8, { features: [] }, mac, 'mps')?.reason).toContain(
      'cannot run Kandinsky ImageSR 2.0 Q8',
    );
    expect(photoModelUnavailable(q8, null, mac, 'mps')?.reason).toContain('engine has started');
  });

  it('follow the memory the engine admits from on each device', () => {
    const mac16 = capabilities(16, [device('mps', 11)]);
    expect(photoModelUnavailable(q8, engine, mac16, 'mps')).toBeUndefined();
    expect(photoModelUnavailable(bf16, engine, mac16, 'mps')).toEqual({
      reason: `Kandinsky ImageSR 2.0 BF16 needs ${bf16.min_unified_memory_gb} GB of memory. This Mac has 16 GB.`,
      tag: `Needs ${bf16.min_unified_memory_gb} GB`,
    });
    expect(photoModelUnavailable(q8, engine, capabilities(8, [device('mps', 5)]), 'mps')?.tag).toBe(
      `Needs ${q8.min_unified_memory_gb} GB`,
    );
    const pc = capabilities(32, [device('cuda:0', 8), device('cuda:1', 16)]);
    expect(photoModelUnavailable(q8, engine, pc, 'cuda:0')?.tag).toBe(`Needs ${q8.min_vram_gb} GB`);
    expect(photoModelUnavailable(q8, engine, pc, 'cuda:1')).toBeUndefined();
    expect(photoModelUnavailable(bf16, engine, pc, 'cuda:1')).toBeUndefined();
    // Both variants are too slow on the CPU (measured): the window hides them there.
    expect(photoModelUnavailable(q8, engine, pc, 'cpu')?.tag).toBe('Not on the CPU');
    expect(photoModelUnavailable(bf16, engine, pc, 'cpu')?.tag).toBe('Not on the CPU');
    // A bundle that runs on the CPU needs its peak plus 2 GB there.
    const cpuBundle = { ...bf16, gpu_only: false };
    expect(photoModelUnavailable(cpuBundle, engine, pc, 'cpu')).toBeUndefined();
    expect(photoModelUnavailable(cpuBundle, engine, capabilities(8, []), 'cpu')?.reason).toContain(
      'on the CPU',
    );
  });

  it('do not run on DirectML, Intel or OpenVINO devices', () => {
    for (const id of ['directml:0', 'xpu:0', 'openvino:GPU']) {
      expect(photoModelUnavailable(q8, engine, capabilities(32, []), id)?.tag).toBe(
        'Not on this device',
      );
    }
  });
});
