import { describe, expect, it } from 'vitest';
import { demoSnapshot } from './demo';
import { choosePhotoBundleForPreset } from './hardwarePreset';
import { hardwareBundleEstimate } from './modelTime';
import {
  PHOTO_BUNDLE_FEATURE,
  RECOVER_FEATURE,
  RECOVER_LABS_FEATURE,
  RECOVER_MODEL_ID,
  listedPhotoModels,
  photoModelUnavailable,
  recoverTimeNote,
} from './photoBundles';
import type { CapabilityInfo, DeviceInfo } from './types';

// Recover (Labs): SeedVR2-3B Q4 on single photos. The host lists its feature only while the
// user's switch in Settings › Labs is on, and a marker that the switch can be offered.

const GIB = 1024 ** 3;
const catalog = demoSnapshot().catalog;
const recover = catalog.photo_models!.find((model) => model.model_id === RECOVER_MODEL_ID)!;
const on = { features: [RECOVER_FEATURE, RECOVER_LABS_FEATURE] };
const off = { features: [RECOVER_LABS_FEATURE] };

function device(id: string, type: string, totalGib: number, name = id): DeviceInfo {
  return {
    id,
    type,
    name,
    total_memory: totalGib * GIB,
    free_memory: totalGib * GIB,
    supports_fp16: true,
    is_integrated: type === 'mps',
    recommended_tile_sizes: [256],
  } as DeviceInfo;
}

function capabilities(
  ramGib: number,
  devices: DeviceInfo[],
): Pick<CapabilityInfo, 'devices' | 'system_ram_total'> {
  return { system_ram_total: ramGib * GIB, devices };
}

describe('Recover (Labs)', () => {
  it('is in the catalog as a Labs photo bundle on the SeedVR2-3B Q4 files', () => {
    expect(recover).toBeTruthy();
    expect(recover.engine_kind).toBe('seedvr2_photo');
    expect(recover.name).toMatch(/^Recover .* — Labs$/);
    const video = catalog.video_models.find((model) => model.model_id === 'seedvr2_3b_q4')!;
    expect(recover.family).toBe(video.family);
    expect(recover.files?.map((file) => file.sha256)).toEqual(
      video.files?.map((file) => file.sha256),
    );
    expect(recover.scales).toEqual([1, 2, 4]);
    expect(catalog.models.some((model) => model.model_id === 'localsr_recover_klein_x4')).toBe(
      false,
    );
  });

  it('is listed for photos only while the switch is on', () => {
    expect(listedPhotoModels(catalog, 'upscale', on.features)).toContain(recover);
    expect(listedPhotoModels(catalog, 'denoise', on.features)).toContain(recover);
    expect(listedPhotoModels(catalog, 'video', on.features)).toEqual([]);
    expect(listedPhotoModels(catalog, 'upscale', off.features)).not.toContain(recover);
    expect(listedPhotoModels(catalog, 'upscale', [])).not.toContain(recover);
  });

  it('says where to turn it on when a recipe picks it with the switch off', () => {
    const caps = capabilities(32, [device('cuda:0', 'cuda', 16)]);
    expect(photoModelUnavailable(recover, off, caps, 'cuda:0')?.reason).toBe(
      'Recover is a Labs experiment. Turn it on in Settings › Labs, or choose another model.',
    );
    expect(photoModelUnavailable(recover, { features: [] }, caps, 'cuda:0')?.reason).toContain(
      'cannot run Recover',
    );
  });

  it('runs on 6 GB graphics cards and 16 GB Macs, not on the CPU or other devices', () => {
    const gpus = capabilities(32, [
      device('cuda:0', 'cuda', 15, 'Tesla T4'),
      device('cuda:1', 'cuda', 4),
      device('directml:0', 'directml', 8),
    ]);
    expect(photoModelUnavailable(recover, on, gpus, 'cuda:0')).toBeUndefined();
    expect(photoModelUnavailable(recover, on, gpus, 'cuda:1')?.reason).toBe(
      'Recover (SeedVR2-3B Q4) needs 6 GB of GPU memory. This GPU has 4 GB.',
    );
    expect(photoModelUnavailable(recover, on, gpus, 'cpu')?.tag).toBe('Not on the CPU');
    expect(photoModelUnavailable(recover, on, gpus, 'directml:0')?.reason).toContain(
      'runs on Apple, NVIDIA and AMD graphics',
    );
    // Kandinsky is GPU only too: the CPU is refused, so the reason does not suggest it.
    const kandinsky = catalog.photo_models!.find(
      (model) => model.model_id === 'kandinsky_imagesr_2_q8',
    )!;
    expect(kandinsky.gpu_only).toBe(true);
    const kandinskyReason = photoModelUnavailable(
      kandinsky,
      { features: [PHOTO_BUNDLE_FEATURE] },
      gpus,
      'directml:0',
    )?.reason;
    expect(kandinskyReason).toContain('runs on Apple, NVIDIA and AMD graphics');
    expect(kandinskyReason).not.toContain('CPU');
    const mac8 = capabilities(8, [device('mps', 'mps', 8)]);
    expect(photoModelUnavailable(recover, on, mac8, 'mps')?.reason).toBe(
      'Recover (SeedVR2-3B Q4) needs 16 GB of memory. This Mac has 8 GB.',
    );
    expect(
      photoModelUnavailable(recover, on, capabilities(16, [device('mps', 'mps', 16)]), 'mps'),
    ).toBeUndefined();
  });

  it('is never what a preset picks', () => {
    const t4 = device('cuda:0', 'cuda', 15, 'Tesla T4');
    expect(choosePhotoBundleForPreset([recover], 'best', t4, 32 * GIB)).toBeUndefined();
    const q8 = catalog.photo_models!.find((m) => m.model_id === 'kandinsky_imagesr_2_q8')!;
    expect(choosePhotoBundleForPreset([recover, q8], 'quick', t4, 32 * GIB)).toBe(q8);
  });

  it('times the library reference from the measured rates plus the model load', () => {
    // 1 MP to 16 MP: 25 s load + 16 MP at 10.5 s per MP on a T4-class card.
    const t4 = hardwareBundleEstimate('photo_bundle', RECOVER_MODEL_ID, 'cuda:0', 'GPU', {
      device: device('cuda:0', 'cuda', 15, 'Tesla T4'),
    });
    expect(t4?.cell.text).toBe('≈ 3 min');
    // ROCm: the Radeon VII's 22 s per MP whatever the card (the RX 9060 XT is not measured).
    const amd = hardwareBundleEstimate('photo_bundle', RECOVER_MODEL_ID, 'cuda:0', 'GPU', {
      device: device('cuda:0', 'rocm', 16, 'AMD Radeon RX 9060 XT'),
    });
    expect(amd?.cell.text).toBe('≈ 6 min');
    // An M1 Pro: 50 s per MP, measured on photos (lane 441: 12 MP in 601 s, 1 MP in ~64 s).
    const mac = hardwareBundleEstimate('photo_bundle', RECOVER_MODEL_ID, 'mps', 'Mac', {
      device: { ...device('mps', 'mps', 16), chip: 'Apple M1 Pro' } as DeviceInfo,
    });
    expect(mac?.cell.text).toBe('≈ 14 min');
  });

  it('says when the time is not measured on this kind of hardware', () => {
    // Timed on an M1 Pro (lane 441): no note on a Mac.
    expect(recoverTimeNote(RECOVER_MODEL_ID, device('mps', 'mps', 16))).toBe('');
    expect(
      recoverTimeNote(RECOVER_MODEL_ID, device('cuda:0', 'rocm', 16, 'AMD Radeon RX 9060 XT')),
    ).toBe('Time measured on a Radeon VII only');
    expect(recoverTimeNote(RECOVER_MODEL_ID, device('cuda:0', 'rocm', 16, 'AMD Radeon VII'))).toBe(
      '',
    );
    expect(recoverTimeNote(RECOVER_MODEL_ID, device('cuda:0', 'cuda', 15, 'Tesla T4'))).toBe('');
    expect(recoverTimeNote('kandinsky_imagesr_2_q8', device('mps', 'mps', 16))).toBe('');
  });
});
