import { describe, expect, it } from 'vitest';
import { demoSnapshot } from './demo';
import {
  CREATIVITY_DEFAULT,
  PHOTO_BUNDLE_FEATURE,
  creativityLabel,
  creativityNote,
  creativityOf,
  enhancesAtSameSize,
  listedPhotoModels,
  photoModelLicences,
  photoModelNeeds,
  photoModelRequirement,
  photoModelUnavailable,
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
      tag: `Needs ${bf16.min_unified_memory_gb} GB memory`,
    });
    expect(photoModelUnavailable(q8, engine, capabilities(8, [device('mps', 5)]), 'mps')?.tag).toBe(
      `Needs ${q8.min_unified_memory_gb} GB memory`,
    );
    const pc = capabilities(32, [device('cuda:0', 4), device('cuda:1', 16), device('cuda:2', 3)]);
    expect(photoModelUnavailable(q8, engine, pc, 'cuda:0')).toBeUndefined();
    expect(photoModelUnavailable(q8, engine, pc, 'cuda:2')?.tag).toBe('Needs 4 GB GPU');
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

describe('Kandinsky ImageSR names', () => {
  it('writes creativity as a stop name, or as its number between the stops, and nothing at the default', () => {
    expect(creativityNote(undefined)).toBe('');
    expect(creativityNote({})).toBe('');
    expect(creativityNote({ creativity: 4 })).toBe('');
    expect(creativityNote({ creativity: 0 })).toBe('Faithful');
    expect(creativityNote({ creativity: 8 })).toBe('Creative');
    expect(creativityNote({ creativity: 6 })).toBe('creativity 6');
    expect(creativityNote({ creativity: 12 })).toBe('');
    expect([0, 4, 8, 5].map(creativityLabel)).toEqual(['Faithful', 'Balanced', 'Creative', '5']);
  });

  it('says what a variant needs on the device', () => {
    expect(photoModelNeeds(q8, 'cuda:0')).toBe('needs 4 GB of GPU memory');
    expect(photoModelNeeds(bf16, 'cuda:0')).toBe('needs 16 GB of GPU memory');
    expect(photoModelNeeds(q8, 'mps')).toBe('needs 16 GB of memory');
    expect(photoModelNeeds(bf16, 'mps')).toBe('needs 24 GB of memory');
    expect(photoModelNeeds(q8, 'cpu')).toBe('not on the CPU');
    expect(photoModelNeeds(q8, 'directml:0')).toBe('not on this device');
    expect(photoModelRequirement(q8, 'cuda:0')).toBe('4 GB GPU memory');
    expect(photoModelRequirement(q8, 'mps')).toBe('16 GB memory');
    expect(photoModelRequirement(q8, 'cpu')).toBe('Not on the CPU');
  });

  it('joins the licences of the parts, each once, and falls back to the model licence', () => {
    expect(photoModelLicences(q8)).toBe('MIT · Apache-2.0');
    expect(photoModelLicences({ license_name: 'MIT', licenses: [] })).toBe('MIT');
    expect(
      photoModelLicences({
        license_name: 'X',
        licenses: [
          { part: 'a', license_name: 'MIT', holder: '', url: '' },
          { part: 'b', license_name: 'MIT', holder: '', url: '' },
        ],
      }),
    ).toBe('MIT');
  });

  it('lists both variants for Upscale and Same size with the feature, and none otherwise', () => {
    const features = [PHOTO_BUNDLE_FEATURE];
    expect(listedPhotoModels(catalog, 'upscale', features).map((model) => model.model_id)).toEqual([
      'kandinsky_imagesr_2_q8',
      'kandinsky_imagesr_2_bf16',
    ]);
    expect(listedPhotoModels(catalog, 'denoise', features)).toHaveLength(2);
    expect(listedPhotoModels(catalog, 'upscale', ['image'])).toEqual([]);
    expect(listedPhotoModels(catalog, 'video', features)).toEqual([]);
    expect(listedPhotoModels(catalog, 'edit', features)).toEqual([]);
    expect(listedPhotoModels(catalog, '', features)).toEqual([]);
  });

  it('calls an upscale step at 1× Enhance only for a photo bundle', () => {
    const settings = { task: 'upscale' as const, selected_model_id: q8.model_id, output_scale: 1 };
    expect(enhancesAtSameSize(catalog, settings)).toBe(true);
    expect(enhancesAtSameSize(catalog, { ...settings, output_scale: 2 })).toBe(false);
    expect(enhancesAtSameSize(catalog, { ...settings, task: 'denoise' })).toBe(false);
    expect(enhancesAtSameSize(catalog, { ...settings, selected_model_id: 'span_photo_x4' })).toBe(
      false,
    );
  });

  it('skips coming-soon photo bundles in listedPhotoModels and enhancesAtSameSize', () => {
    const comingSoonCatalog = {
      photo_models: [
        { ...q8, model_id: 'kandinsky_soon', availability: 'coming_soon' as const },
        bf16,
      ],
    };
    expect(
      listedPhotoModels(comingSoonCatalog, 'upscale', [PHOTO_BUNDLE_FEATURE]).map(
        (model) => model.model_id,
      ),
    ).toEqual([bf16.model_id]);
    expect(
      enhancesAtSameSize(comingSoonCatalog, {
        task: 'upscale',
        selected_model_id: 'kandinsky_soon',
        output_scale: 1,
      }),
    ).toBe(false);
  });
});

describe('VOSR 2.0', () => {
  const vosr = catalog.photo_models!.find((model) => model.model_id === 'vosr_2')!;
  const features = ['image_vosr'];

  it('offers the Labs bundle for photo enlargement with its own engine feature', () => {
    expect(listedPhotoModels(catalog, 'upscale', features)).toEqual([vosr]);
    expect(listedPhotoModels(catalog, 'denoise', features)).toEqual([]);
    expect(listedPhotoModels(catalog, 'video', features)).toEqual([]);
    expect(vosr.parameters ?? []).toEqual([]);
    expect(photoModelLicences(vosr)).toBe('Apache-2.0');
  });

  it('admits an 8 GB GPU and explains the host memory needed to offload on 4 GB', () => {
    const gpus = [device('cuda:0', 8), device('cuda:1', 4)];
    expect(
      photoModelUnavailable(vosr, { features }, capabilities(16, gpus), 'cuda:0'),
    ).toBeUndefined();
    expect(photoModelUnavailable(vosr, { features }, capabilities(7, gpus), 'cuda:1')?.tag).toBe(
      'Needs 8 GB RAM',
    );
  });

  it('admits a 16 GB Apple Silicon Mac and refuses 8 GB Macs', () => {
    const mac16 = capabilities(16, [device('mps', 11)]);
    const mac8 = capabilities(8, [device('mps', 5)]);
    expect(photoModelUnavailable(vosr, { features }, mac16, 'mps')).toBeUndefined();
    expect(photoModelUnavailable(vosr, { features }, mac8, 'mps')).toEqual({
      reason: 'VOSR 2.0 needs 16 GB of memory. This Mac has 8 GB.',
      tag: 'Needs 16 GB memory',
    });
    expect(photoModelNeeds(vosr, 'mps')).toBe('needs 16 GB of memory');
    expect(photoModelRequirement(vosr, 'mps')).toBe('16 GB memory');
  });
});
