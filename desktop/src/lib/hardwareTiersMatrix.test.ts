// @vitest-environment jsdom
import { afterEach, describe, expect, it } from 'vitest';
import { cleanup, render, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import ModelSizes from '../ModelSizes.svelte';
import { demoSnapshot } from './demo';
import {
  computeMissingBundleBytes,
  familyOf,
  recommendedSizeForFamily,
  type FamilyContext,
} from './families';
import { chooseFixModel, skippedFixPinNotice } from './fixStages';
import {
  choosePhotoBundleForPreset,
  chooseVideoBundleForPreset,
  classifyHardware,
  mixedJobRoutingSummary,
  modelExecutionTag,
  npuFallbackNotice,
  planHardwareDetails,
} from './hardwarePreset';
import {
  formatPlanEstimateLine,
  hardwareBundleEstimate,
  hardwareDurationMultiplier,
} from './modelTime';
import { photoModelUnavailable } from './photoBundles';
import { choosePresetModel, displayName, fitFor, skippedPinNotice, type PlanStage } from './plan';
import type { CapabilityInfo, CatalogModel, DeviceInfo, EngineInfo } from './types';
import { videoModelUnavailable } from './videoEngines';

afterEach(cleanup);

const GIB = 1024 ** 3;

interface MachineProfile {
  id: string;
  backend: 'cuda' | 'rocm' | 'mps' | 'directml' | 'xpu' | 'openvino' | 'npu' | 'cpu';
  vramGb: number;
  ramGb: number;
  unified: boolean;
  integrated?: boolean;
}

/**
 * The exact 84 hardware profiles from lane 135 (matrix.csv / MATRIX.md), evaluated here through
 * the real desktop TypeScript pickers and gates (SPEC 'Delivery checks' row D).
 */
function build84Profiles(): MachineProfile[] {
  const profiles: MachineProfile[] = [];
  // 4 CPU profiles
  for (const ramGb of [8, 16, 32, 64]) {
    profiles.push({ id: `cpu-ram${ramGb}g`, backend: 'cpu', vramGb: ramGb, ramGb, unified: false });
  }
  // 36 CUDA profiles (12 VRAM tiers x 3 RAM tiers)
  for (const vramGb of [2, 3, 4, 6, 8, 10, 11, 12, 16, 20, 22, 24]) {
    for (const ramGb of [8, 16, 32]) {
      profiles.push({
        id: `cuda-${vramGb}g-ram${ramGb}g`,
        backend: 'cuda',
        vramGb,
        ramGb,
        unified: false,
      });
    }
  }
  // 18 ROCm profiles
  const rocmSpecs: [number, number][] = [
    [2, 16],
    [3, 16],
    [4, 8],
    [4, 16],
    [4, 32],
    [6, 16],
    [8, 8],
    [8, 16],
    [8, 32],
    [10, 16],
    [11, 16],
    [12, 16],
    [16, 8],
    [16, 16],
    [16, 32],
    [20, 16],
    [22, 16],
    [24, 16],
  ];
  for (const [vramGb, ramGb] of rocmSpecs) {
    profiles.push({
      id: `rocm-${vramGb}g-ram${ramGb}g`,
      backend: 'rocm',
      vramGb,
      ramGb,
      unified: false,
    });
  }
  // 8 Apple Silicon (MPS) profiles with realistic Metal working set (~0.75 * RAM, 5.33 / 11.84 on 8 / 16 GB)
  const macSpecs: [number, number][] = [
    [8, 5.33],
    [16, 11.84],
    [18, 13.5],
    [24, 18.0],
    [32, 24.0],
    [36, 27.0],
    [48, 36.0],
    [64, 48.0],
  ];
  for (const [ramGb, workingSetGb] of macSpecs) {
    profiles.push({
      id: `mps-${ramGb}g`,
      backend: 'mps',
      vramGb: workingSetGb,
      ramGb,
      unified: true,
      integrated: true,
    });
  }
  // 9 DirectML profiles
  const directmlSpecs: [string, number, number, boolean][] = [
    ['directml-2g-ram8g', 2, 8, false],
    ['directml-4g-ram8g', 4, 8, false],
    ['directml-4g-ram16g', 4, 16, false],
    ['directml-6g-ram16g', 6, 16, false],
    ['directml-8g-ram16g', 8, 16, false],
    ['directml-12g-ram16g', 12, 16, false],
    ['directml-16g-ram32g', 16, 32, false],
    ['directml-igpu-ram8g', 8, 8, true],
    ['directml-igpu-ram16g', 16, 16, true],
  ];
  for (const [id, vramGb, ramGb, integrated] of directmlSpecs) {
    profiles.push({ id, backend: 'directml', vramGb, ramGb, unified: false, integrated });
  }
  // 5 Intel XPU profiles
  const xpuSpecs: [string, number, number, boolean][] = [
    ['xpu-4g-ram16g', 4, 16, false],
    ['xpu-8g-ram16g', 8, 16, false],
    ['xpu-12g-ram16g', 12, 16, false],
    ['xpu-16g-ram32g', 16, 32, false],
    ['xpu-igpu-ram16g', 16, 16, true],
  ];
  for (const [id, vramGb, ramGb, integrated] of xpuSpecs) {
    profiles.push({ id, backend: 'xpu', vramGb, ramGb, unified: false, integrated });
  }
  // 3 OpenVINO profiles
  const ovSpecs: [string, number, number, boolean][] = [
    ['openvino-8g-ram16g', 8, 16, false],
    ['openvino-igpu-ram8g', 2.8, 8, true],
    ['openvino-igpu-ram16g', 5.6, 16, true],
  ];
  for (const [id, vramGb, ramGb, integrated] of ovSpecs) {
    profiles.push({ id, backend: 'openvino', vramGb, ramGb, unified: false, integrated });
  }
  // 1 Snapdragon QNN NPU profile
  profiles.push({
    id: 'npu-ram16g',
    backend: 'npu',
    vramGb: 11.2,
    ramGb: 16,
    unified: false,
    integrated: true,
  });
  return profiles;
}

function deviceForProfile(profile: MachineProfile): {
  device: DeviceInfo;
  capabilities: CapabilityInfo;
  engine: Pick<EngineInfo, 'features' | 'video_engines'>;
} {
  const ramTotal = Math.round(profile.ramGb * GIB);
  const ramFree = Math.round(ramTotal * 0.7);
  const vramTotal = Math.round(profile.vramGb * GIB);
  const vramFree = profile.unified
    ? Math.round(vramTotal * 0.75)
    : Math.round(Math.min(profile.vramGb - 0.5, profile.vramGb * 0.9) * GIB);

  const id =
    profile.backend === 'cuda' || profile.backend === 'rocm'
      ? 'cuda:0'
      : profile.backend === 'mps'
        ? 'mps'
        : profile.backend === 'directml'
          ? 'directml:0'
          : profile.backend === 'xpu'
            ? 'xpu:0'
            : profile.backend === 'openvino'
              ? 'openvino:GPU.0'
              : profile.backend === 'npu'
                ? 'qnn:0'
                : 'cpu';

  const device: DeviceInfo = {
    id,
    type: profile.backend,
    name:
      profile.backend === 'mps'
        ? 'Apple GPU (Metal)'
        : profile.backend === 'npu'
          ? 'Snapdragon X Elite NPU (QNN)'
          : profile.backend === 'cpu'
            ? 'CPU'
            : `${profile.backend.toUpperCase()} ${profile.vramGb} GB`,
    ...(profile.backend === 'mps' ? { chip: 'Apple M1 Pro', neural_engine: true } : {}),
    total_memory: vramTotal,
    free_memory: Math.max(0, vramFree),
    supports_fp16: profile.backend !== 'cpu' && profile.backend !== 'npu',
    is_integrated: Boolean(profile.integrated),
    recommended_tile_sizes: [256, 512],
  };
  const cpu: DeviceInfo = {
    id: 'cpu',
    type: 'cpu',
    name: 'CPU',
    total_memory: ramTotal,
    free_memory: ramFree,
    supports_fp16: false,
    is_integrated: false,
    recommended_tile_sizes: [128, 256],
  };
  const devices = device.id === 'cpu' ? [cpu] : [device, cpu];
  const capabilities: CapabilityInfo = {
    ...demoSnapshot().capabilities,
    system_ram_total: ramTotal,
    system_ram_available: ramFree,
    devices,
    npu_architectures:
      profile.backend === 'npu'
        ? ['SPAN', 'PULSE', 'ESRGAN', 'FBCNN', 'NAFNet', 'WinkyNet']
        : undefined,
  };
  const engine: Pick<EngineInfo, 'features' | 'video_engines'> = {
    features: ['image_kandinsky_sr', 'image_vosr'],
    video_engines: ['spandrel_image', 'seedvr2', 'flashvsr', 'kandinsky_vsr'],
  };
  return { device, capabilities, engine };
}

describe('SPEC Delivery checks row D: 84 profiles and presentation invariants', () => {
  const profiles = build84Profiles();

  it('runs the real TS pickers across all 84 hardware profiles matching the SPEC defaults table', () => {
    expect(profiles).toHaveLength(84);
    const baseSnapshot = demoSnapshot();

    for (const profile of profiles) {
      const { device, capabilities, engine } = deviceForProfile(profile);
      const snapshot = { ...baseSnapshot, capabilities };

      // Classic Photo & Video Per-frame Quick / Best
      const quickPhoto = choosePresetModel(
        snapshot,
        'upscale',
        'quick',
        'photo',
        {},
        'upscale',
        device,
      );
      const bestPhoto = choosePresetModel(
        snapshot,
        'upscale',
        'best',
        'photo',
        {},
        'upscale',
        device,
      );
      expect(quickPhoto, `${profile.id} quick photo`).toBeDefined();
      expect(bestPhoto, `${profile.id} best photo`).toBeDefined();

      if (profile.backend === 'cpu' || profile.backend === 'npu') {
        expect(quickPhoto?.model_id, profile.id).toBe('localsr_quick_x4_v1');
        expect(bestPhoto?.model_id, profile.id).toBe('localsr_best_x4_v1');
      } else if (profile.backend === 'mps' || profile.integrated) {
        expect(quickPhoto?.model_id, profile.id).toBe('localsr_quick_x4_v1');
        expect(bestPhoto?.model_id, profile.id).toBe('realplksr_nomoswebphoto_x4');
      } else if (profile.vramGb >= 6) {
        expect(quickPhoto?.model_id, profile.id).toBe('localsr_best_x4_v1');
        expect(bestPhoto?.model_id, profile.id).toBe('realplksr_nomoswebphoto_x4');
      } else {
        expect(quickPhoto?.model_id, profile.id).toBe('localsr_quick_x4_v1');
        expect(bestPhoto?.model_id, profile.id).toBe('realplksr_nomoswebphoto_x4');
      }

      // Fix noise Quick / Best
      const bestNoise = chooseFixModel(snapshot, 'noise', 'best', {}, device);
      if (profile.backend === 'npu') {
        expect(bestNoise?.model_id, profile.id).toBe('nafnet_sidd_width64');
      } else {
        expect(bestNoise?.model_id, profile.id).toBe('scunet_color_real_psnr');
      }

      // Mac installed RAM tier classification (16 GB+ Macs are always igpu_large)
      if (profile.backend === 'mps') {
        expect(classifyHardware(device, capabilities.system_ram_total), profile.id).toBe(
          profile.ramGb < 15 ? 'igpu_small' : 'igpu_large',
        );
      }

      // Photo Redraw Quick / Best
      const eligiblePhoto = (snapshot.catalog.photo_models ?? []).filter(
        (m) => !photoModelUnavailable(m, engine, capabilities, device.id),
      );
      const quickPhotoBundle = choosePhotoBundleForPreset(
        eligiblePhoto,
        'quick',
        device,
        capabilities.system_ram_total,
      );
      const bestPhotoBundle = choosePhotoBundleForPreset(
        eligiblePhoto,
        'best',
        device,
        capabilities.system_ram_total,
      );

      if (profile.backend === 'cuda' || profile.backend === 'rocm') {
        if (profile.ramGb === 8 && profile.vramGb >= 4 && profile.vramGb <= 8) {
          // At the matrix's free-memory levels, Q8 has to stream on these cards.
          // 8 GB installed RAM leaves too little for streaming. Only the 6/8 GB CUDA
          // and 8 GB ROCm profiles have room for resident VOSR instead.
          const q8 = snapshot.catalog.photo_models?.find(
            (model) => model.model_id === 'kandinsky_imagesr_2_q8',
          );
          expect(q8, profile.id).toBeDefined();
          expect(photoModelUnavailable(q8!, engine, capabilities, device.id)?.tag, profile.id).toBe(
            'Needs more RAM',
          );
          const expected = profile.vramGb === 4 ? undefined : 'vosr_2';
          expect(quickPhotoBundle?.model_id, profile.id).toBe(expected);
          expect(bestPhotoBundle?.model_id, profile.id).toBe(expected);
        } else if (profile.vramGb < 4) {
          expect(quickPhotoBundle, profile.id).toBeUndefined();
          expect(bestPhotoBundle, profile.id).toBeUndefined();
        } else {
          expect(quickPhotoBundle?.model_id, profile.id).toBe('kandinsky_imagesr_2_q8');
          expect(bestPhotoBundle?.model_id, profile.id).toBe(
            profile.vramGb >= 22 ? 'kandinsky_imagesr_2_bf16' : 'kandinsky_imagesr_2_q8',
          );
        }
      } else if (profile.backend === 'mps') {
        if (profile.ramGb < 16) {
          expect(quickPhotoBundle, profile.id).toBeUndefined();
          expect(bestPhotoBundle, profile.id).toBeUndefined();
        } else {
          expect(quickPhotoBundle?.model_id, profile.id).toBe('kandinsky_imagesr_2_q8');
          expect(bestPhotoBundle?.model_id, profile.id).toBe(
            profile.ramGb >= 48 ? 'kandinsky_imagesr_2_bf16' : 'kandinsky_imagesr_2_q8',
          );
        }
      } else {
        // CPU, DirectML, XPU, OpenVINO, QNN: no Photo Redraw
        expect(quickPhotoBundle, profile.id).toBeUndefined();
        expect(bestPhotoBundle, profile.id).toBeUndefined();
      }

      // Video Redraw Quick / Best (SPEC defaults table + Coordinator Note: NEVER 7B, NEVER FP8 on Mac)
      const eligibleVideo = snapshot.catalog.video_models.filter(
        (m) => !videoModelUnavailable(m, engine, capabilities, device.id),
      );
      const quickVideo = chooseVideoBundleForPreset(
        eligibleVideo,
        'quick',
        device,
        capabilities.system_ram_total,
      );
      const bestVideo = chooseVideoBundleForPreset(
        eligibleVideo,
        'best',
        device,
        capabilities.system_ram_total,
      );

      // Global invariants across all 84 profiles
      expect(quickVideo?.model_id ?? '', profile.id).not.toMatch(/7b/i);
      expect(bestVideo?.model_id ?? '', profile.id).not.toMatch(/7b/i);

      if (profile.backend === 'cuda' || profile.backend === 'rocm') {
        if (
          profile.vramGb < 8 ||
          (profile.backend === 'rocm' && profile.vramGb < 12 && profile.ramGb === 8)
        ) {
          expect(quickVideo, profile.id).toBeUndefined();
          expect(bestVideo, profile.id).toBeUndefined();
        } else if (profile.vramGb < 12) {
          const expected = profile.ramGb === 8 ? 'kandinsky_vsr_2_q8' : 'seedvr2_3b_q4';
          expect(quickVideo?.model_id, profile.id).toBe(expected);
          expect(bestVideo?.model_id, profile.id).toBe(expected);
        } else if (profile.vramGb < 14) {
          expect(quickVideo?.model_id, profile.id).toBe('flashvsr_v11');
          expect(bestVideo?.model_id, profile.id).toBe(
            profile.ramGb === 8 ? 'flashvsr_v11' : 'seedvr2_3b_q4',
          );
        } else if (profile.vramGb < 22) {
          expect(quickVideo?.model_id, profile.id).toBe('flashvsr_v11');
          expect(bestVideo?.model_id, profile.id).toBe(
            profile.ramGb === 8 ? 'flashvsr_v11' : 'seedvr2_3b_fp8',
          );
        } else {
          expect(quickVideo?.model_id, profile.id).toBe('flashvsr_v11');
          expect(bestVideo?.model_id, profile.id).toBe(
            profile.ramGb === 8 ? 'flashvsr_v11' : 'seedvr2_3b',
          );
        }
        const kvsr = snapshot.catalog.video_models.find(
          (model) => model.model_id === 'kandinsky_vsr_2_q8',
        )!;
        const kvsrIssue = videoModelUnavailable(kvsr, engine, capabilities, device.id);
        if (profile.backend === 'rocm' && profile.vramGb < 16) {
          expect(kvsrIssue?.tag, profile.id).toBe('Needs 16 GB GPU');
        } else if (profile.backend === 'cuda' && profile.vramGb >= 8) {
          expect(kvsrIssue, profile.id).toBeUndefined();
        }
      } else if (profile.backend === 'mps') {
        expect(bestVideo?.model_id ?? '', profile.id).not.toBe('seedvr2_3b_fp8');
        if (profile.ramGb < 8) {
          expect(quickVideo, profile.id).toBeUndefined();
          expect(bestVideo, profile.id).toBeUndefined();
        } else if (profile.ramGb < 16) {
          expect(quickVideo?.model_id, profile.id).toBe('flashvsr_v11');
          expect(bestVideo?.model_id, profile.id).toBe('flashvsr_v11');
        } else if (profile.ramGb < 48) {
          expect(quickVideo?.model_id, profile.id).toBe('flashvsr_v11');
          expect(bestVideo?.model_id, profile.id).toBe('seedvr2_3b_q4');
        } else {
          expect(quickVideo?.model_id, profile.id).toBe('flashvsr_v11');
          expect(bestVideo?.model_id, profile.id).toBe('seedvr2_3b');
        }
      } else {
        // CPU, DirectML, XPU, OpenVINO, QNN: no Video Redraw
        expect(quickVideo, profile.id).toBeUndefined();
        expect(bestVideo, profile.id).toBeUndefined();
      }
    }
  });

  it('handles NPU architecture removal, failed hardware check, DirectML CPU-only tooltip, and SPEC §9 copy', () => {
    const baseSnapshot = demoSnapshot();
    const npuProfile = profiles.find((p) => p.id === 'npu-ram16g')!;
    const { device: npu, capabilities } = deviceForProfile(npuProfile);

    // Removing PULSE from npu_architectures falls back to the remaining native architectures
    // (RealESRGAN via ESRGAN alias, or SPAN when only SPAN is listed), never slow CPU-only models.
    const noPulseSnap = {
      ...baseSnapshot,
      capabilities: { ...capabilities, npu_architectures: ['SPAN', 'ESRGAN', 'NAFNet'] },
    };
    const pickedNoPulse = choosePresetModel(
      noPulseSnap,
      'upscale',
      'best',
      'photo',
      {},
      'upscale',
      npu,
    );
    expect(pickedNoPulse?.architecture).toBe('RealESRGAN');

    const spanOnlySnap = {
      ...baseSnapshot,
      capabilities: { ...capabilities, npu_architectures: ['SPAN', 'NAFNet'] },
    };
    const pickedSpanOnly = choosePresetModel(
      spanOnlySnap,
      'upscale',
      'best',
      'photo',
      {},
      'upscale',
      npu,
    );
    expect(pickedSpanOnly?.architecture).toBe('SPAN');

    // Removing every upscaler architecture falls back to the CPU responsive pool (never HAT-L).
    const noUpscalerArchSnap = {
      ...baseSnapshot,
      capabilities: { ...capabilities, npu_architectures: ['NAFNet'] },
    };
    const fallbackBest = choosePresetModel(
      noUpscalerArchSnap,
      'upscale',
      'best',
      'photo',
      {},
      'upscale',
      npu,
    );
    expect(fallbackBest?.speed_factor).toBeGreaterThanOrEqual(0.8);
    expect(fallbackBest?.model_id).toBe('localsr_best_x4_v1');

    // SPEC §9 exact labels and fallback notices
    expect(modelExecutionTag('LocalSR Photo M', 'NPU')).toBe('LocalSR Photo M · NPU');
    expect(modelExecutionTag('RealPLKSR ×4 NomosWebPhoto', 'CPU', true)).toBe(
      'RealPLKSR ×4 NomosWebPhoto · CPU · slower',
    );
    expect(
      mixedJobRoutingSummary([
        { step: 'Upscale', unit: 'NPU' },
        { step: 'Colour', unit: 'CPU' },
      ]),
    ).toBe('Upscale runs on the NPU. Colour runs on the CPU.');
    expect(npuFallbackNotice('Upscale')).toBe(
      'Using the CPU for Upscale. The NPU couldn’t run this model.',
    );

    // DirectML single-unit CPU-only stage (Colour / DDColor): tooltip names CPU, not the DirectML GPU.
    const directmlProfile = profiles.find((p) => p.id === 'directml-8g-ram16g')!;
    const { device: dml, capabilities: dmlCaps } = deviceForProfile(directmlProfile);
    const ddcolor = baseSnapshot.catalog.models.find((m) => m.architecture === 'DDColor')!;
    const colourOnlyStage: PlanStage = {
      kind: 'restore',
      role: 'fix',
      label: 'Colour',
      model: ddcolor,
      installed: true,
      canDownload: false,
      needsFile: false,
      sizeBytes: 0,
    };
    expect(planHardwareDetails([colourOnlyStage], { device_id: dml.id }, dmlCaps, dml)).toEqual({
      tag: 'CPU',
      title: 'Colour runs on the CPU.',
    });
  });

  it('skips a disabled/too-heavy saved pin while preserving it, and updates on device swap', () => {
    const snapshot = demoSnapshot();
    const gpu2 = deviceForProfile(profiles.find((p) => p.id === 'cuda-2g-ram16g')!).device;
    const gpu24 = deviceForProfile(profiles.find((p) => p.id === 'cuda-24g-ram32g')!).device;
    const pins = { 'upscale/photo/best': 'hat_l_x4_imagenet' };

    const pickedOn2Gb = choosePresetModel(
      snapshot,
      'upscale',
      'best',
      'photo',
      pins,
      'upscale',
      gpu2,
    );
    expect(pickedOn2Gb?.model_id).not.toBe('hat_l_x4_imagenet');
    expect(fitFor(pickedOn2Gb!, gpu2)).not.toBe('too_heavy');
    expect(pins['upscale/photo/best']).toBe('hat_l_x4_imagenet');
    expect(skippedPinNotice(snapshot, 'upscale', 'best', 'photo', pins, 'upscale', gpu2)).toBe(
      `${displayName(snapshot.catalog.models.find((m) => m.model_id === 'hat_l_x4_imagenet')!)} won’t fit in memory here. Using ${displayName(pickedOn2Gb!)} for this job.`,
    );

    // Device swap back to 24 GB GPU restores the preserved pin cleanly.
    const pickedOn24Gb = choosePresetModel(
      snapshot,
      'upscale',
      'best',
      'photo',
      pins,
      'upscale',
      gpu24,
    );
    expect(pickedOn24Gb?.model_id).toBe('hat_l_x4_imagenet');
    expect(
      skippedPinNotice(snapshot, 'upscale', 'best', 'photo', pins, 'upscale', gpu24),
    ).toBeUndefined();

    // Fix pin that is too heavy on 2 GB GPU is skipped without mutating pins.
    const fixPins = { 'fix/noise/best': 'scunet_color_real_psnr' };
    const heavyNoiseSnap = structuredClone(snapshot);
    const scunet = heavyNoiseSnap.catalog.models.find(
      (m) => m.model_id === 'scunet_color_real_psnr',
    )!;
    scunet.vram_estimate_mb = 4096;
    const pickedFix = chooseFixModel(heavyNoiseSnap, 'noise', 'best', fixPins, gpu2);
    expect(pickedFix?.model_id).not.toBe('scunet_color_real_psnr');
    expect(fixPins['fix/noise/best']).toBe('scunet_color_real_psnr');
    expect(skippedFixPinNotice(heavyNoiseSnap, 'noise', 'best', fixPins, gpu2)).toContain(
      'won’t fit here. Using ',
    );
  });

  it('computes one recommendation, exact shared-file missing bytes, installed override, and keyboard-only size change', async () => {
    const user = userEvent.setup();
    const snapshot = structuredClone(demoSnapshot());
    // Mark seedvr2_3b_q4 installed so its shared VAE file is already present for seedvr2_3b_fp8.
    const q4 = snapshot.catalog.video_models.find((m) => m.model_id === 'seedvr2_3b_q4')!;
    const fp8 = snapshot.catalog.video_models.find((m) => m.model_id === 'seedvr2_3b_fp8')!;
    q4.installed = true;
    fp8.installed = false;
    const sharedVae = q4.files.find((f) => /vae/i.test(f.filename))!;
    expect(sharedVae).toBeDefined();
    expect(computeMissingBundleBytes(fp8.files, new Set([sharedVae.filename]))).toBe(
      fp8.total_size_bytes - sharedVae.size_bytes,
    );

    const gpu16Profile = profiles.find((p) => p.id === 'cuda-16g-ram16g')!;
    const { device: gpu16, capabilities } = deviceForProfile(gpu16Profile);
    const snap16 = { ...snapshot, capabilities };

    const context: FamilyContext = {
      onMac: false,
      imageFit: () => 'runs',
      editFit: () => 'runs',
      reflectionFit: () => 'runs',
      reflections: [],
      videoUnavailable: {},
      photoUnavailable: {},
    };
    const lines = familyOf('seedvr2_3b_q4', snap16, context);
    const recommendedId = recommendedSizeForFamily(lines, snap16, {
      quality: 'best',
      device: gpu16,
    });
    expect(recommendedId).toBe('seedvr2_3b_fp8');
    // Missing bytes for FP8 exclude the shared VAE already installed via Q4.
    const fp8Line = lines.find((l) => l.model_id === 'seedvr2_3b_fp8')!;
    expect(fp8Line.missingBytes).toBe(fp8.total_size_bytes - sharedVae.size_bytes);

    // User currently has installed Q4 selected (different from recommended FP8) -> "Your choice" + "Use recommended".
    let current = 'seedvr2_3b_q4';
    const { rerender } = render(ModelSizes, {
      props: {
        lines,
        current,
        recommendedId,
        select: (id: string) => {
          current = id;
          void rerender({ lines, current, recommendedId });
        },
      },
    });
    // Every size is listed at once (GUI check 18 Dec, item 7b: no More sizes toggle).
    const list = within(document.body).getByRole('list', { name: 'Sizes of this model' });
    const sizeButtons = within(list).getAllByRole('button');
    expect(sizeButtons).toHaveLength(lines.length);
    expect(sizeButtons.length).toBeGreaterThan(1);
    expect(list.textContent).toContain('Your choice');
    expect(list.textContent).toContain('Installed');
    expect(within(document.body).getByRole('button', { name: 'Use recommended' })).toBeTruthy();
    expect(within(document.body).queryByRole('button', { name: 'More sizes' })).toBeNull();

    // Keyboard-only flow: select FP8 with Enter.
    const fp8Button = sizeButtons.find((btn) =>
      btn.getAttribute('aria-label')?.includes('Recommended for this computer'),
    )!;
    expect(fp8Button).toBeTruthy();
    fp8Button.focus();
    await user.keyboard('{Enter}');
    expect(current).toBe('seedvr2_3b_fp8');
    // Focus is restored to the active size button after switching.
    expect(document.activeElement?.getAttribute('aria-current')).toBe('true');
    expect(within(list).getAllByRole('button')).toHaveLength(lines.length);
  });

  it('matches Apple M1 Pro and calibrated VOSR estimate, and formats SPEC §12 estimate lines', () => {
    const m1Pro = deviceForProfile(profiles.find((p) => p.id === 'mps-16g')!).device;
    expect(hardwareDurationMultiplier('mps', { device: m1Pro })).toBe(1.0);

    const rx9060 = deviceForProfile(profiles.find((p) => p.id === 'rocm-16g-ram16g')!).device;
    expect(
      hardwareBundleEstimate('photo_bundle', 'vosr_2', rx9060.id, rx9060.name, { device: rx9060 })
        ?.cell.text,
    ).toBe('≈ 35 s');

    expect(formatPlanEstimateLine('photo', 35)).toBe('About 35 s for this photo');
    expect(formatPlanEstimateLine('frame', 2.4)).toBe('About 2.4 s per frame');
    expect(formatPlanEstimateLine('video', 180)).toBe('About 3 min for this video');
    expect(formatPlanEstimateLine('photo', undefined, { runsInParts: true })).toBe(
      'Time depends on the photo · Runs in parts · slower',
    );
    expect(formatPlanEstimateLine('video', undefined)).toBe('Time depends on the video');
  });
});
