import { describe, expect, it } from 'vitest';
import { demoSnapshot } from './demo';
import {
  CREATIVITY_DEFAULT,
  FLASH_FEATURE,
  FLASH_LABS_FEATURE,
  PHOTO_BUNDLE_FEATURE,
  creativityLabel,
  creativityNote,
  creativityOf,
  enhancesAtSameSize,
  listedPhotoModels,
  photoModelLicences,
  photoModelNeeds,
  photoModelPlanNote,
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

  it('say that Flash is off in Labs while its switch is off', () => {
    const flash = catalog.photo_models!.find(
      (model) => model.model_id === 'kandinsky_imagesr_2_flash_q8',
    )!;
    const mac = capabilities(32, [device('mps', 24)]);
    expect(
      photoModelUnavailable(
        flash,
        { features: [PHOTO_BUNDLE_FEATURE, FLASH_LABS_FEATURE] },
        mac,
        'mps',
      ),
    ).toEqual({
      reason:
        'Kandinsky ImageSR 2.0 Flash is a Labs experiment. Turn it on in Settings › Labs, or choose another model.',
      tag: 'Off in Labs',
    });
    // An engine that cannot run Flash says so; with the switch on, the memory rules apply.
    expect(photoModelUnavailable(flash, engine, mac, 'mps')?.reason).toContain('cannot run');
    expect(
      photoModelUnavailable(
        flash,
        { features: [PHOTO_BUNDLE_FEATURE, FLASH_FEATURE, FLASH_LABS_FEATURE] },
        mac,
        'mps',
      ),
    ).toBeUndefined();
    const mac16 = capabilities(16, [device('mps', 11)]);
    expect(
      photoModelUnavailable(
        flash,
        { features: [PHOTO_BUNDLE_FEATURE, FLASH_FEATURE] },
        mac16,
        'mps',
      )?.tag,
    ).toBe(`Needs ${flash.min_unified_memory_gb} GB memory`);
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

  it('offer the INT8 variant on AMD graphics cards only', () => {
    const int8 = catalog.photo_models!.find(
      (model) => model.model_id === 'kandinsky_imagesr_2_int8',
    )!;
    const amd = (gib: number) => ({ ...device('cuda:0', gib), type: 'rocm' });
    const refusal = {
      reason:
        'Kandinsky ImageSR 2.0 INT8 runs on supported AMD graphics cards with ROCm only. Use Kandinsky ImageSR 2.0 Q8 on this device.',
      tag: 'Not on this device',
      hidden: true,
    };
    expect(
      photoModelUnavailable(int8, engine, capabilities(32, [amd(16)]), 'cuda:0'),
    ).toBeUndefined();
    expect(photoModelUnavailable(int8, engine, capabilities(32, [amd(8)]), 'cuda:0')?.tag).toBe(
      'Needs 16 GB GPU',
    );
    expect(
      photoModelUnavailable(int8, engine, capabilities(32, [device('cuda:0', 24)]), 'cuda:0'),
    ).toEqual(refusal);
    expect(
      photoModelUnavailable(int8, engine, capabilities(64, [device('mps', 48)]), 'mps'),
    ).toEqual(refusal);
    // The CPU cannot run it either: hidden there too, unless it is installed.
    const cpuPc = capabilities(32, [device('cpu', 32), amd(16)]);
    expect(photoModelUnavailable(int8, engine, cpuPc, 'cpu')).toEqual(refusal);
    expect(photoModelUnavailable({ ...int8, installed: true }, engine, cpuPc, 'cpu')).toEqual({
      ...refusal,
      hidden: false,
    });
    // The worker's preview says the same when it refuses the backend.
    const plan = {
      model_id: int8.model_id,
      admitted: false,
      execution_unit: '',
      plan: '',
      runs_in_parts: false,
      uses_host_ram: false,
      may_change_seams: false,
      reason_code: 'unsupported_backend' as const,
      pool: '' as const,
      required_bytes: 0,
      available_bytes: 0,
      host_required_bytes: 0,
      host_available_bytes: 0,
    };
    expect(
      photoModelUnavailable(int8, engine, capabilities(32, [amd(16)]), 'cuda:0', { plan }),
    ).toEqual({ ...refusal, hidden: undefined });
    // The other variants keep running on NVIDIA and Apple graphics.
    expect(
      photoModelUnavailable(q8, engine, capabilities(32, [device('cuda:0', 24)]), 'cuda:0'),
    ).toBeUndefined();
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

  it('lists every variant for Upscale and Same size with the feature, and none otherwise', () => {
    const features = [PHOTO_BUNDLE_FEATURE];
    // Lane 400 added the AMD-only INT8 variant; the window greys it out on other devices.
    expect(listedPhotoModels(catalog, 'upscale', features).map((model) => model.model_id)).toEqual([
      'kandinsky_imagesr_2_q8',
      'kandinsky_imagesr_2_bf16',
      'kandinsky_imagesr_2_int8',
    ]);
    expect(listedPhotoModels(catalog, 'denoise', features)).toHaveLength(3);
    // Flash (Labs) is listed only while its switch is on; the marker alone lists nothing.
    const offInLabs = [PHOTO_BUNDLE_FEATURE, FLASH_LABS_FEATURE];
    expect(listedPhotoModels(catalog, 'upscale', offInLabs)).toHaveLength(3);
    const flashOn = [PHOTO_BUNDLE_FEATURE, FLASH_FEATURE, FLASH_LABS_FEATURE];
    expect(listedPhotoModels(catalog, 'upscale', flashOn).map((model) => model.model_id)).toEqual([
      'kandinsky_imagesr_2_q8',
      'kandinsky_imagesr_2_bf16',
      'kandinsky_imagesr_2_int8',
      'kandinsky_imagesr_2_flash_q8',
    ]);
    expect(listedPhotoModels(catalog, 'denoise', flashOn)).toHaveLength(4);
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

  it('refuses VOSR offload on 4 GB or offloaded 6 GB GPUs with 8 GB installed or <8 GiB available RAM', () => {
    const gpu4 = { ...device('cuda:0', 4), free_memory: Math.floor(3.5 * GIB) };
    const gpu6Cuda = { ...device('cuda:1', 6), free_memory: Math.floor(5.4 * GIB) };
    const gpu6CudaBusy = { ...device('cuda:2', 6), free_memory: Math.floor(4.5 * GIB) };
    const gpu6Rocm = {
      ...device('cuda:3', 6),
      type: 'rocm',
      free_memory: Math.floor(5.4 * GIB),
    };
    const pc8 = {
      system_ram_total: 8 * GIB,
      system_ram_available: Math.floor(5.6 * GIB),
      devices: [gpu4, gpu6Cuda, gpu6CudaBusy, gpu6Rocm],
    };
    const pc16 = {
      system_ram_total: 16 * GIB,
      system_ram_available: Math.floor(11.2 * GIB),
      devices: [gpu4, gpu6Cuda, gpu6CudaBusy, gpu6Rocm],
    };
    const pc16Busy = {
      system_ram_total: 16 * GIB,
      system_ram_available: Math.floor(6.5 * GIB),
      devices: [gpu4, gpu6Cuda, gpu6CudaBusy, gpu6Rocm],
    };

    // 4 GB + 8 GB RAM blocks (VERIFIED #4 remainder: engine needs 8 GiB available, never fits on 8 GB PC).
    const refused48 = photoModelUnavailable(vosr, { features }, pc8, 'cuda:0');
    expect(refused48?.tag).toBe('Needs 8 GB RAM');
    expect(refused48?.reason).toContain('8 GB of free RAM');
    expect(refused48?.reason).toContain('Faithful');

    // Installed-only 8 GB RAM (no available reading) also blocks offload on 4 GB card.
    expect(photoModelUnavailable(vosr, { features }, capabilities(8, [gpu4]), 'cuda:0')?.tag).toBe(
      'Needs 8 GB RAM',
    );

    // 6 GB CUDA with 5.4 GiB free fits the 5.15 GiB resident budget (no host offload needed),
    // while 4.5 GiB free CUDA and 5.4 GiB free ROCm (< 6.00 GiB) need offload and block 8 GB RAM.
    expect(photoModelUnavailable(vosr, { features }, pc8, 'cuda:1')).toBeUndefined();
    expect(photoModelUnavailable(vosr, { features }, pc8, 'cuda:2')?.tag).toBe('Needs 8 GB RAM');
    expect(photoModelUnavailable(vosr, { features }, pc8, 'cuda:3')?.tag).toBe('Needs 8 GB RAM');
    expect(photoModelUnavailable(vosr, { features }, pc16, 'cuda:3')).toBeUndefined();

    // 3 GB + 8 GB RAM reports installed GPU minimum first (consistent with worker preview).
    const gpu3 = { ...device('cuda:4', 3), free_memory: Math.floor(2.5 * GIB) };
    expect(
      photoModelUnavailable(vosr, { features }, { ...pc8, devices: [gpu3] }, 'cuda:4')?.tag,
    ).toBe('Needs 4 GB GPU');

    // 4 GB + 16 GB RAM (11.2 GiB free) admits offload.
    expect(photoModelUnavailable(vosr, { features }, pc16, 'cuda:0')).toBeUndefined();

    // Busy 16 GB RAM (6.5 GiB free) shows temporary shortage.
    const busy16 = photoModelUnavailable(vosr, { features }, pc16Busy, 'cuda:0');
    expect(busy16?.tag).toBe('Needs 8 GB free RAM');
    expect(busy16?.reason).toContain('6.5 GB is free now');
  });

  it('uses the worker photo plan preview as the single decision for Kandinsky and VOSR', () => {
    const gpu4 = { ...device('cuda:0', 4), free_memory: Math.floor(3.5 * GIB) };
    const gpu10 = { ...device('cuda:1', 10), free_memory: Math.floor(9.0 * GIB) };
    const pc8 = {
      system_ram_total: 8 * GIB,
      system_ram_available: Math.floor(5.6 * GIB),
      devices: [gpu4, gpu10],
    };
    // Without a worker preview, 4 GB + 8 GB RAM blocks streamed Kandinsky Q8, while 10 GB resident passes.
    expect(photoModelUnavailable(q8, engine, pc8, 'cuda:0')?.reason).toContain('free RAM');
    expect(photoModelUnavailable(q8, engine, pc8, 'cuda:1')).toBeUndefined();

    // On ROCm, MIOpen's 4.50 GiB im2col workspace raises the Kandinsky 4B resident floor to
    // 13.5 GiB (Q8) and 16.93 GiB (BF16). A 16 GB ROCm card with 14.4 GiB free runs Q8 resident
    // on 8 GB RAM, while BF16 on the same card (and Q8 on a 12 GB ROCm card) must stream and
    // is blocked on 8 GB RAM.
    const rocm12 = {
      ...device('cuda:0', 12),
      type: 'rocm',
      free_memory: Math.floor(10.8 * GIB),
    };
    const rocm16 = {
      ...device('cuda:1', 16),
      type: 'rocm',
      free_memory: Math.floor(14.4 * GIB),
    };
    const cuda16 = {
      ...device('cuda:2', 16),
      free_memory: Math.floor(14.4 * GIB),
    };
    const rocmPc8 = {
      system_ram_total: 8 * GIB,
      system_ram_available: Math.floor(5.6 * GIB),
      devices: [rocm12, rocm16, cuda16],
    };
    const rocmPc16 = {
      system_ram_total: 16 * GIB,
      system_ram_available: Math.floor(11.2 * GIB),
      devices: [rocm12, rocm16, cuda16],
    };
    expect(photoModelUnavailable(q8, engine, rocmPc8, 'cuda:0')?.tag).toBe('Needs more RAM');
    expect(photoModelUnavailable(q8, engine, rocmPc8, 'cuda:1')).toBeUndefined();
    expect(photoModelUnavailable(bf16, engine, rocmPc8, 'cuda:1')?.tag).toBe('Needs more RAM');
    expect(photoModelUnavailable(bf16, engine, rocmPc16, 'cuda:1')).toBeUndefined();
    expect(photoModelUnavailable(bf16, engine, rocmPc8, 'cuda:2')).toBeUndefined();

    // With an authoritative worker preview, UI formats the worker's exact verdict and numbers.
    const busyMac = photoModelUnavailable(
      q8,
      engine,
      capabilities(16, [device('mps', 11)]),
      'mps',
      {
        plan: {
          model_id: q8.model_id,
          admitted: false,
          execution_unit: 'mps',
          plan: '',
          runs_in_parts: false,
          uses_host_ram: false,
          may_change_seams: false,
          reason_code: 'busy_mac',
          pool: 'unified',
          required_bytes: Math.floor(4.5 * GIB),
          available_bytes: Math.floor(4.0 * GIB),
          host_required_bytes: 0,
          host_available_bytes: Math.floor(4.0 * GIB),
        },
        alternative: 'Faithful with LocalSR Photo S',
      },
    );
    expect(busyMac).toEqual({
      reason:
        'Kandinsky ImageSR 2.0 Q8 needs 4.5 GB of free memory on this Mac. 4.0 GB is free now. Use Faithful with LocalSR Photo S.',
      tag: 'Needs 4.5 GB free on this Mac',
    });

    const unknownTelemetry = photoModelUnavailable(
      q8,
      engine,
      capabilities(16, [device('mps', 11)]),
      'mps',
      {
        plan: {
          model_id: q8.model_id,
          admitted: false,
          execution_unit: 'mps',
          plan: '',
          runs_in_parts: false,
          uses_host_ram: false,
          may_change_seams: false,
          reason_code: 'telemetry_unavailable',
          pool: 'unified',
          required_bytes: 0,
          available_bytes: 0,
          host_required_bytes: 0,
          host_available_bytes: 0,
        },
        alternative: 'Faithful with LocalSR Photo S',
      },
    );
    expect(unknownTelemetry?.reason).toBe('Can’t check memory. Use Faithful with LocalSR Photo S.');

    // Active job owning device: admitted for queue with plan note instead of refusing.
    const busyJob = photoModelUnavailable(
      q8,
      engine,
      capabilities(16, [device('mps', 11)]),
      'mps',
      {
        plan: {
          model_id: q8.model_id,
          admitted: true,
          execution_unit: 'mps',
          plan: '',
          runs_in_parts: false,
          uses_host_ram: false,
          may_change_seams: false,
          reason_code: 'device_busy_job',
          pool: '',
          required_bytes: 0,
          available_bytes: 0,
          host_required_bytes: 0,
          host_available_bytes: 0,
        },
      },
    );
    expect(busyJob).toBeUndefined();
    expect(
      photoModelPlanNote({
        model_id: q8.model_id,
        admitted: true,
        execution_unit: 'mps',
        plan: 'stream,attn:1024,direct,map',
        runs_in_parts: true,
        uses_host_ram: false,
        may_change_seams: false,
        reason_code: '',
        pool: '',
        required_bytes: 6 * GIB,
        available_bytes: 6 * GIB,
        host_required_bytes: 0,
        host_available_bytes: 6 * GIB,
      }),
    ).toBe('Runs in parts · slower');
    expect(
      photoModelPlanNote({
        model_id: q8.model_id,
        admitted: true,
        execution_unit: 'cuda',
        plan: 'stream,attn:1024,vae:128,direct',
        runs_in_parts: true,
        uses_host_ram: true,
        may_change_seams: true,
        reason_code: '',
        pool: '',
        required_bytes: 3 * GIB,
        available_bytes: 3.5 * GIB,
        host_required_bytes: 7.5 * GIB,
        host_available_bytes: 11.2 * GIB,
      }),
    ).toBe(
      'Uses RAM as well as GPU memory · slower · Fine details may change where sections meet.',
    );
    expect(
      photoModelPlanNote({
        model_id: q8.model_id,
        admitted: true,
        execution_unit: 'mps',
        plan: '',
        runs_in_parts: false,
        uses_host_ram: false,
        may_change_seams: false,
        reason_code: 'device_busy_job',
        pool: '',
        required_bytes: 0,
        available_bytes: 0,
        host_required_bytes: 0,
        host_available_bytes: 0,
      }),
    ).toBe('Checks memory when this job starts');

    // VOSR per-backend worker preview verdicts: lossless streamed omits seam note, compact keeps it,
    // and busy_gpu surfaces backend-specific floors (1.3 GB CUDA vs 2 GB ROCm).
    expect(
      photoModelPlanNote({
        model_id: vosr.model_id,
        admitted: true,
        execution_unit: 'cuda',
        plan: 'streamed',
        runs_in_parts: true,
        uses_host_ram: true,
        may_change_seams: false,
        reason_code: '',
        pool: '',
        required_bytes: Math.floor(1.6 * GIB),
        available_bytes: 2 * GIB,
        host_required_bytes: 8 * GIB,
        host_available_bytes: Math.floor(11.2 * GIB),
      }),
    ).toBe('Uses RAM as well as GPU memory · slower');
    expect(
      photoModelPlanNote({
        model_id: vosr.model_id,
        admitted: true,
        execution_unit: 'cuda',
        plan: 'compact',
        runs_in_parts: true,
        uses_host_ram: true,
        may_change_seams: true,
        reason_code: '',
        pool: '',
        required_bytes: Math.floor(1.3 * GIB),
        available_bytes: Math.floor(1.5 * GIB),
        host_required_bytes: 8 * GIB,
        host_available_bytes: Math.floor(11.2 * GIB),
      }),
    ).toBe(
      'Uses RAM as well as GPU memory · slower · Fine details may change where sections meet.',
    );
    expect(
      photoModelUnavailable(vosr, { features }, pc8, 'cuda:0', {
        plan: {
          model_id: vosr.model_id,
          admitted: false,
          execution_unit: 'cuda',
          plan: '',
          runs_in_parts: false,
          uses_host_ram: false,
          may_change_seams: false,
          reason_code: 'busy_gpu',
          pool: 'gpu',
          required_bytes: Math.floor(1.3 * GIB),
          available_bytes: 1 * GIB,
          host_required_bytes: 0,
          host_available_bytes: Math.floor(11.2 * GIB),
        },
      }),
    ).toEqual({
      reason: 'VOSR 2.0 needs 1.3 GB of free GPU memory. 1.0 GB is free now. Use Faithful.',
      tag: 'Needs 1.3 GB free GPU memory',
    });
    expect(
      photoModelUnavailable(vosr, { features }, pc8, 'cuda:0', {
        plan: {
          model_id: vosr.model_id,
          admitted: false,
          execution_unit: 'cuda',
          plan: '',
          runs_in_parts: false,
          uses_host_ram: false,
          may_change_seams: false,
          reason_code: 'busy_gpu',
          pool: 'gpu',
          required_bytes: 2 * GIB,
          available_bytes: Math.floor(1.5 * GIB),
          host_required_bytes: 0,
          host_available_bytes: Math.floor(11.2 * GIB),
        },
      }),
    ).toEqual({
      reason: 'VOSR 2.0 needs 2 GB of free GPU memory. 1.5 GB is free now. Use Faithful.',
      tag: 'Needs 2 GB free GPU memory',
    });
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

  it('uses "Not in the Intel Mac edition" when a recipe names a missing photo bundle on Intel Mac', () => {
    const cpuOnly = capabilities(16, [device('cpu', 16)]);
    expect(
      photoModelUnavailable(vosr, { features: [] }, cpuOnly, 'cpu', { intelMac: true }),
    ).toEqual({
      reason: 'Not in the Intel Mac edition',
      tag: 'Unavailable',
    });
  });

  it('rejects Kandinsky Flash synchronously on ROCm below 9.75 GiB and at 4096x4096 reference below 9.88 GiB, while admitting small photos via worker plan on 8 GB CUDA', () => {
    const flash = catalog.photo_models!.find(
      (model) => model.model_id === 'kandinsky_imagesr_2_flash_q8',
    )!;
    const flashEngine = {
      features: [PHOTO_BUNDLE_FEATURE, FLASH_LABS_FEATURE, FLASH_FEATURE],
    };
    const rocm8: DeviceInfo = {
      ...device('cuda:0', 8),
      type: 'rocm',
      name: 'AMD Radeon RX 7600 (ROCm)',
      total_memory: 8 * GIB,
      free_memory: 7.4 * GIB,
    };
    const rocm10Busy: DeviceInfo = {
      ...device('cuda:0', 10),
      type: 'rocm',
      name: 'AMD Radeon RX 6700 (ROCm)',
      total_memory: 10 * GIB,
      free_memory: 9.1 * GIB,
    };
    const rocm16: DeviceInfo = {
      ...device('cuda:0', 16),
      type: 'rocm',
      name: 'AMD Radeon RX 9060 XT (ROCm)',
      total_memory: 16 * GIB,
      free_memory: 15.1 * GIB,
    };
    const cuda8: DeviceInfo = {
      ...device('cuda:0', 8),
      type: 'cuda',
      name: 'NVIDIA GeForce RTX 3070',
      total_memory: 8 * GIB,
      free_memory: 7.2 * GIB,
    };

    expect(
      photoModelUnavailable(flash, flashEngine, capabilities(16, [rocm8]), 'cuda:0')?.tag,
    ).toBe('Needs 9.8 GB GPU');
    expect(
      photoModelUnavailable(flash, flashEngine, capabilities(16, [rocm10Busy]), 'cuda:0'),
    ).toBeDefined();
    expect(
      photoModelUnavailable(flash, flashEngine, capabilities(16, [rocm16]), 'cuda:0'),
    ).toBeUndefined();
    expect(
      photoModelUnavailable(flash, flashEngine, capabilities(16, [cuda8]), 'cuda:0'),
    ).toBeDefined();
    expect(
      photoModelUnavailable(flash, flashEngine, capabilities(16, [cuda8]), 'cuda:0', {
        plan: {
          model_id: flash.model_id,
          admitted: true,
          execution_unit: 'whole_image',
          plan: 'resident',
          runs_in_parts: false,
          uses_host_ram: false,
          may_change_seams: false,
          reason_code: '',
          pool: 'gpu',
          required_bytes: Math.floor(6.6 * GIB),
          available_bytes: Math.floor(7.2 * GIB),
          host_required_bytes: 0,
          host_available_bytes: 12 * GIB,
        },
      }),
    ).toBeUndefined();
  });
});
