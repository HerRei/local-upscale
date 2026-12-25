import { describe, expect, it } from 'vitest';
import { available } from './comingSoon';
import { demoSnapshot } from './demo';
import { dereflectMissing, dereflectModels, dereflectNeeds } from './dereflect';
import { editBlockMemoryMessage, editDevice, editHardwareLabel, editRuntimeLabel } from './editing';
import { engineDisplayName, engineShortName, recommendedEngineOffer } from './engines';
import { INSTALL_COMMANDS, exportNeedsExternalFFmpeg, externalCodecsAvailable } from './ffmpeg';
import { planHardwareDetails } from './hardwarePreset';
import { cpuHint, deviceLabel, groupedHardware } from './hardwareRoutes';
import { translate } from './i18n';
import {
  NEURAL_ENGINE_ID,
  acceleratorFor,
  colourHardwareLabel,
  engineLabel,
  fitLine,
  hardwareChoices,
  interpolationHardwareLabel,
  neuralEngineAvailable,
  runsOnAccelerator,
  selectedHardware,
} from './neuralEngine';
import {
  SEQUENCE_OUTPUT_FEATURE,
  containerChoices,
  imageFormatChoices,
  resultActionLabels,
} from './outputFormats';
import { fileManagerName, type FfmpegPlatform } from './platform';
import { plainError } from './plainError';
import { photoModelNeeds, photoModelRequirement, photoModelUnavailable } from './photoBundles';
import { resolvePlan } from './plan';
import { hardwareHint } from './startReasons';
import { idleHardwareTag } from './statusText';
import type {
  AppSnapshot,
  CapabilityInfo,
  DeviceInfo,
  EngineManagerSnapshot,
  UiSettings,
} from './types';
import { videoModelUnavailable } from './videoEngines';

const GIB = 1024 ** 3;

interface PlatformProfile {
  id: string;
  platform: FfmpegPlatform;
  capabilities: CapabilityInfo;
  selectedDeviceId: string;
  videoEngines: string[];
  expectedFileManager: string;
  expectedInstallCommand: string;
  expectsNeuralEngine: boolean;
  expectsNpu: boolean;
  expectsSystemMov: boolean;
  expectsHeic: boolean;
  /** Patterns that must NEVER appear in strings describing THIS machine's hardware or OS. */
  forbiddenMachineClaims: RegExp[];
}

function baseCapabilities(overrides: Partial<CapabilityInfo>): CapabilityInfo {
  return {
    system_ram_total: 16 * GIB,
    system_ram_available: 12 * GIB,
    system_memory_pressure_percent: 25,
    system_memory_pressure_level: 'normal',
    system_compressed_memory: 0,
    system_swap_total: 0,
    system_swap_used: 0,
    devices: [],
    ...overrides,
  };
}

const PLATFORM_PROFILES: PlatformProfile[] = [
  {
    id: 'macos-apple-silicon-16g',
    platform: 'macos',
    capabilities: baseCapabilities({
      system_ram_total: 16 * GIB,
      system_ram_available: 11 * GIB,
      devices: [
        {
          id: 'mps',
          type: 'mps',
          name: 'Apple M1 Pro GPU',
          total_memory: 16 * GIB,
          free_memory: 11 * GIB,
          supports_fp16: true,
          is_integrated: true,
          recommended_tile_sizes: [128, 256, 512],
          neural_engine: true,
        },
        {
          id: 'cpu',
          type: 'cpu',
          name: 'Apple M1 Pro (CPU)',
          total_memory: 16 * GIB,
          free_memory: 11 * GIB,
          supports_fp16: false,
          is_integrated: false,
          recommended_tile_sizes: [64, 128, 256],
        },
      ],
      media: {
        image_output: ['heic', 'dng'],
        system_codecs: {
          label: 'macOS',
          containers: ['mp4', 'mov'],
          encode: ['h264', 'hevc', 'prores'],
          decode: ['h264', 'hevc', 'prores'],
        },
      },
    }),
    selectedDeviceId: 'mps',
    videoEngines: ['seedvr2', 'flashvsr', 'kandinsky_vsr'],
    expectedFileManager: 'Finder',
    expectedInstallCommand: 'brew install ffmpeg',
    expectsNeuralEngine: true,
    expectsNpu: false,
    expectsSystemMov: true,
    expectsHeic: true,
    forbiddenMachineClaims: [
      /\bExplorer\b/,
      /\bwinget\b/i,
      /\bapt install\b/i,
      /\bDirectML\b/,
      /\bOpenVINO\b/,
      /\bQNN\b/,
      /\bROCm\b/,
      /\bCUDA\b/,
      /\bintel-opencl-icd\b/,
      /\bintel-driver-compiler-npu\b/,
      /\bIntel NPU\b/,
      /\bFedora\b/,
    ],
  },
  {
    id: 'windows-cuda-12g',
    platform: 'windows',
    capabilities: baseCapabilities({
      system_ram_total: 32 * GIB,
      system_ram_available: 24 * GIB,
      devices: [
        {
          id: 'cuda:0',
          type: 'cuda',
          name: 'NVIDIA GeForce RTX 4070',
          total_memory: 12 * GIB,
          free_memory: 10 * GIB,
          supports_fp16: true,
          is_integrated: false,
          recommended_tile_sizes: [128, 256, 512],
        },
        {
          id: 'cpu',
          type: 'cpu',
          name: 'AMD Ryzen 7 7800X3D',
          total_memory: 32 * GIB,
          free_memory: 24 * GIB,
          supports_fp16: false,
          is_integrated: false,
          recommended_tile_sizes: [64, 128, 256],
        },
      ],
      media: {
        image_output: ['dng'],
        external_ffmpeg: { detected: [], candidates: [] },
      },
    }),
    selectedDeviceId: 'cuda:0',
    videoEngines: ['seedvr2', 'flashvsr', 'kandinsky_vsr'],
    expectedFileManager: 'File Explorer',
    expectedInstallCommand: 'winget install Gyan.FFmpeg',
    expectsNeuralEngine: false,
    expectsNpu: false,
    expectsSystemMov: false,
    expectsHeic: false,
    forbiddenMachineClaims: [
      /Neural Engine/i,
      /Core ML/i,
      /Apple GPU/i,
      /\bthis Mac\b/i,
      /\bFinder\b/,
      /\bbrew install\b/i,
      /\bapt install\b/i,
      /\bintel-driver-compiler-npu\b/,
      /\bFedora\b/,
    ],
  },
  {
    id: 'windows-directml-paired',
    platform: 'windows',
    capabilities: baseCapabilities({
      system_ram_total: 16 * GIB,
      system_ram_available: 10 * GIB,
      devices: [
        {
          id: 'directml:0',
          type: 'directml',
          name: 'Intel(R) Arc(TM) Graphics (DirectML)',
          total_memory: 8 * GIB,
          free_memory: 6 * GIB,
          supports_fp16: true,
          is_integrated: true,
          recommended_tile_sizes: [128, 256],
        },
        {
          id: 'openvino:GPU.0',
          type: 'openvino',
          name: 'Intel(R) Arc(TM) Graphics (iGPU) (OpenVINO)',
          total_memory: 8 * GIB,
          free_memory: 6 * GIB,
          supports_fp16: true,
          is_integrated: true,
          recommended_tile_sizes: [128, 256],
        },
        {
          id: 'cpu',
          type: 'cpu',
          name: 'Intel Core Ultra 7 155H',
          total_memory: 16 * GIB,
          free_memory: 10 * GIB,
          supports_fp16: false,
          is_integrated: false,
          recommended_tile_sizes: [64, 128, 256],
        },
      ],
      media: {
        image_output: [],
        external_ffmpeg: { detected: [], candidates: [] },
      },
    }),
    selectedDeviceId: 'directml:0',
    videoEngines: [],
    expectedFileManager: 'File Explorer',
    expectedInstallCommand: 'winget install Gyan.FFmpeg',
    expectsNeuralEngine: false,
    expectsNpu: false,
    expectsSystemMov: false,
    expectsHeic: false,
    forbiddenMachineClaims: [
      /Neural Engine/i,
      /Core ML/i,
      /Apple GPU/i,
      /\bthis Mac\b/i,
      /\bFinder\b/,
      /\bbrew install\b/i,
      /\bapt install\b/i,
      /\bROCm\b/,
    ],
  },
  {
    id: 'windows-qnn-npu',
    platform: 'windows',
    capabilities: baseCapabilities({
      system_ram_total: 16 * GIB,
      system_ram_available: 11 * GIB,
      devices: [
        {
          id: 'qnn:0',
          type: 'npu',
          name: 'Qualcomm Hexagon NPU',
          total_memory: 16 * GIB,
          free_memory: 11 * GIB,
          supports_fp16: true,
          is_integrated: true,
          recommended_tile_sizes: [128, 256],
        },
        {
          id: 'cpu',
          type: 'cpu',
          name: 'Snapdragon X Elite',
          total_memory: 16 * GIB,
          free_memory: 11 * GIB,
          supports_fp16: false,
          is_integrated: false,
          recommended_tile_sizes: [64, 128],
        },
      ],
      media: {
        image_output: [],
        external_ffmpeg: { detected: [], candidates: [] },
      },
    }),
    selectedDeviceId: 'qnn:0',
    videoEngines: [],
    expectedFileManager: 'File Explorer',
    expectedInstallCommand: 'winget install Gyan.FFmpeg',
    expectsNeuralEngine: false,
    expectsNpu: true,
    expectsSystemMov: false,
    expectsHeic: false,
    forbiddenMachineClaims: [
      /Neural Engine/i,
      /Core ML/i,
      /Apple GPU/i,
      /\bthis Mac\b/i,
      /\bFinder\b/,
      /\bbrew install\b/i,
      /\bapt install\b/i,
      /\bintel-driver-compiler-npu\b/,
    ],
  },
  {
    id: 'windows-cpu-with-npu-hint',
    platform: 'windows',
    capabilities: baseCapabilities({
      system_ram_total: 16 * GIB,
      system_ram_available: 10 * GIB,
      devices: [
        {
          id: 'cpu',
          type: 'cpu',
          name: 'Intel Core Ultra 5 125H',
          total_memory: 16 * GIB,
          free_memory: 10 * GIB,
          supports_fp16: false,
          is_integrated: false,
          recommended_tile_sizes: [64, 128],
        },
      ],
      npu_hint: { name: 'Intel(R) AI Boost', missing: 'compiler' },
      media: { image_output: [], external_ffmpeg: { detected: [], candidates: [] } },
    }),
    selectedDeviceId: 'cpu',
    videoEngines: [],
    expectedFileManager: 'File Explorer',
    expectedInstallCommand: 'winget install Gyan.FFmpeg',
    expectsNeuralEngine: false,
    expectsNpu: false,
    expectsSystemMov: false,
    expectsHeic: false,
    forbiddenMachineClaims: [
      /Neural Engine/i,
      /Core ML/i,
      /Apple GPU/i,
      /\bthis Mac\b/i,
      /\bFinder\b/,
      /\bbrew install\b/i,
      /\bapt install\b/i,
      /\bintel-driver-compiler-npu\b/,
      /\blibnpu_driver_compiler\.so\b/,
      /\bFedora\b/,
    ],
  },
  {
    id: 'linux-rocm-24g',
    platform: 'linux',
    capabilities: baseCapabilities({
      system_ram_total: 64 * GIB,
      system_ram_available: 48 * GIB,
      devices: [
        {
          id: 'cuda:0',
          type: 'rocm',
          name: 'AMD Radeon RX 7900 XTX',
          total_memory: 24 * GIB,
          free_memory: 20 * GIB,
          supports_fp16: true,
          is_integrated: false,
          recommended_tile_sizes: [256, 512],
        },
        {
          id: 'cpu',
          type: 'cpu',
          name: 'AMD Ryzen 9 7950X',
          total_memory: 64 * GIB,
          free_memory: 48 * GIB,
          supports_fp16: false,
          is_integrated: false,
          recommended_tile_sizes: [64, 128, 256],
        },
      ],
      media: {
        image_output: ['dng'],
        external_ffmpeg: { detected: [], candidates: [] },
      },
    }),
    selectedDeviceId: 'cuda:0',
    videoEngines: ['seedvr2', 'flashvsr', 'kandinsky_vsr'],
    expectedFileManager: 'the file manager',
    expectedInstallCommand: 'sudo apt install ffmpeg',
    expectsNeuralEngine: false,
    expectsNpu: false,
    expectsSystemMov: false,
    expectsHeic: false,
    forbiddenMachineClaims: [
      /Neural Engine/i,
      /Core ML/i,
      /Apple GPU/i,
      /\bthis Mac\b/i,
      /\bFinder\b/,
      /\bExplorer\b/,
      /\bbrew install\b/i,
      /\bwinget\b/i,
      /\bDirectML\b/,
    ],
  },
  {
    id: 'linux-openvino-npu',
    platform: 'linux',
    capabilities: baseCapabilities({
      system_ram_total: 32 * GIB,
      system_ram_available: 22 * GIB,
      devices: [
        {
          id: 'openvino:NPU',
          type: 'npu',
          name: 'Intel(R) AI Boost NPU',
          total_memory: 16 * GIB,
          free_memory: 12 * GIB,
          supports_fp16: true,
          is_integrated: true,
          recommended_tile_sizes: [128, 256],
        },
        {
          id: 'openvino:GPU.0',
          type: 'openvino',
          name: 'Intel(R) Graphics (iGPU) (OpenVINO)',
          total_memory: 16 * GIB,
          free_memory: 12 * GIB,
          supports_fp16: true,
          is_integrated: true,
          recommended_tile_sizes: [128, 256],
        },
        {
          id: 'cpu',
          type: 'cpu',
          name: 'Intel Core Ultra 7 265K',
          total_memory: 32 * GIB,
          free_memory: 22 * GIB,
          supports_fp16: false,
          is_integrated: false,
          recommended_tile_sizes: [64, 128, 256],
        },
      ],
      media: {
        image_output: ['dng'],
        external_ffmpeg: { detected: [], candidates: [] },
      },
    }),
    selectedDeviceId: 'openvino:NPU',
    videoEngines: [],
    expectedFileManager: 'the file manager',
    expectedInstallCommand: 'sudo apt install ffmpeg',
    expectsNeuralEngine: false,
    expectsNpu: true,
    expectsSystemMov: false,
    expectsHeic: false,
    forbiddenMachineClaims: [
      /Neural Engine/i,
      /Core ML/i,
      /Apple GPU/i,
      /\bthis Mac\b/i,
      /\bFinder\b/,
      /\bExplorer\b/,
      /\bbrew install\b/i,
      /\bwinget\b/i,
      /\bDirectML\b/,
    ],
  },
  {
    id: 'linux-cpu-intel-driver-hint',
    platform: 'linux',
    capabilities: baseCapabilities({
      system_ram_total: 16 * GIB,
      system_ram_available: 11 * GIB,
      devices: [
        {
          id: 'cpu',
          type: 'cpu',
          name: 'Intel Core i7-13700H',
          total_memory: 16 * GIB,
          free_memory: 11 * GIB,
          supports_fp16: false,
          is_integrated: false,
          recommended_tile_sizes: [64, 128, 256],
        },
      ],
      gpu_suggestion: { name: 'Intel(R) Iris(R) Xe Graphics', download: 'intel-driver' },
      media: { image_output: [], external_ffmpeg: { detected: [], candidates: [] } },
    }),
    selectedDeviceId: 'cpu',
    videoEngines: [],
    expectedFileManager: 'the file manager',
    expectedInstallCommand: 'sudo apt install ffmpeg',
    expectsNeuralEngine: false,
    expectsNpu: false,
    expectsSystemMov: false,
    expectsHeic: false,
    forbiddenMachineClaims: [
      /Neural Engine/i,
      /Core ML/i,
      /Apple GPU/i,
      /\bthis Mac\b/i,
      /\bFinder\b/,
      /\bExplorer\b/,
      /\bbrew install\b/i,
      /\bwinget\b/i,
      /\bDirectML\b/,
    ],
  },
  {
    id: 'linux-cpu-fedora-npu-hint',
    platform: 'linux',
    capabilities: baseCapabilities({
      system_ram_total: 32 * GIB,
      system_ram_available: 24 * GIB,
      devices: [
        {
          id: 'cpu',
          type: 'cpu',
          name: 'Intel Core Ultra 7 265K',
          total_memory: 32 * GIB,
          free_memory: 24 * GIB,
          supports_fp16: false,
          is_integrated: false,
          recommended_tile_sizes: [64, 128, 256],
        },
      ],
      npu_hint: { name: 'Intel(R) AI Boost', missing: 'compiler', distro: 'fedora' },
      media: { image_output: [], external_ffmpeg: { detected: [], candidates: [] } },
    }),
    selectedDeviceId: 'cpu',
    videoEngines: [],
    expectedFileManager: 'the file manager',
    expectedInstallCommand: 'sudo apt install ffmpeg',
    expectsNeuralEngine: false,
    expectsNpu: false,
    expectsSystemMov: false,
    expectsHeic: false,
    forbiddenMachineClaims: [
      /Neural Engine/i,
      /Core ML/i,
      /Apple GPU/i,
      /\bthis Mac\b/i,
      /\bFinder\b/,
      /\bExplorer\b/,
      /\bbrew install\b/i,
      /\bwinget\b/i,
      /\bthe current Intel NPU driver\b/,
    ],
  },
];

const SAMPLE_ARCHITECTURES = [
  undefined,
  'SPAN',
  'PULSE',
  'ESRGAN',
  'RealESRGAN',
  'FBCNN',
  'NAFNet',
  'RealPLKSR',
  'HAT',
  'DDColor',
  'BiRefNet',
] as const;

interface ClaimEntry {
  source: string;
  text: string;
}

/** Collect capability-dependent machine-describing badges, hints, and tooltips for a profile. */
function collectMachineClaims(profile: PlatformProfile): ClaimEntry[] {
  const snapshot: AppSnapshot = demoSnapshot();
  snapshot.capabilities = structuredClone(profile.capabilities);
  snapshot.runtime.worker = 'ready';
  snapshot.runtime.status_title = 'Ready';
  snapshot.engine = {
    protocol_version: 1,
    minimum_protocol_version: 1,
    engine_id: 'localsr.pytorch-spandrel',
    engine_version: '0.8.0-beta',
    features: [
      'image',
      'video',
      'edit',
      'image_kandinsky_sr',
      'image_vosr',
      SEQUENCE_OUTPUT_FEATURE,
    ],
    model_formats: ['.safetensors', '.pth'],
    video_engines: [...profile.videoEngines],
  };

  const activeDevice = snapshot.capabilities.devices.find((d) => d.id === profile.selectedDeviceId);
  const settings: UiSettings = {
    ...snapshot.settings,
    task: 'upscale',
    selected_model_id: 'span_photo_x4',
    device_id: profile.selectedDeviceId,
    // Deliberately keep neural_engine=true to prove non-Mac profiles never leak Neural Engine claims!
    neural_engine: true,
  };

  const claims: ClaimEntry[] = [];
  const push = (source: string, text: string | undefined | null) => {
    if (text && text.trim()) claims.push({ source, text });
  };

  // 1. Platform & file-manager labels
  const fm = fileManagerName(profile.platform);
  push('fileManagerName', fm);
  const seqActions = resultActionLabels('/out/clip.frames', fm);
  push('resultActionLabels.open', seqActions.open);
  push('resultActionLabels.reveal', seqActions.reveal);
  push(
    'plainError(fileTypeNotOpened)',
    plainError(
      { code: 'errors.host.fileTypeNotOpened', detail: '' },
      undefined,
      translate,
      profile.platform,
    ).message,
  );
  push('INSTALL_COMMANDS', INSTALL_COMMANDS[profile.platform]);

  // 2. Hardware routes and CPU hints
  for (const device of snapshot.capabilities.devices) {
    push(`deviceLabel(${device.id})`, deviceLabel(device));
  }
  for (const group of groupedHardware(snapshot.capabilities.devices)) {
    push(`groupedHardware.name`, group.name);
    for (const opt of group.options) {
      push(`groupedHardware.option(${opt.id})`, opt.label);
    }
  }
  const hint = cpuHint(snapshot.capabilities, profile.platform);
  if (hint) push('cpuHint', hint.text);
  const hwHint = hardwareHint({
    snapshot,
    activeDownload: '',
    preparing: false,
    booting: false,
    lastFailure: '',
    downloadFailureLine: null,
    cudaUnavailableReason: null,
    engineOffer: null,
    settings: { task: 'upscale', device_id: 'cpu' },
    platform: profile.platform,
  });
  if (hwHint) push('hardwareHint', hwHint.text);

  // 3. Neural Engine / NPU / accelerator claims across all architectures
  for (const arch of SAMPLE_ARCHITECTURES) {
    const archName = arch ?? 'custom';
    for (const choice of hardwareChoices(snapshot.capabilities, arch)) {
      push(`hardwareChoices(${archName}).name`, choice.name);
    }
    push(`acceleratorFor(${archName})`, acceleratorFor(snapshot.capabilities, arch));
    push(
      `runsOnAccelerator(${archName})`,
      runsOnAccelerator(settings, snapshot.capabilities, arch),
    );

    const fallback = activeDevice ? deviceLabel(activeDevice) : 'CPU';
    const label = engineLabel(settings, snapshot.capabilities, arch, fallback);
    push(`engineLabel(${archName})`, label);
    push(
      `interpolationHardwareLabel(${archName})`,
      interpolationHardwareLabel(label, settings.device_id, true),
    );
    push(`colourHardwareLabel(${archName})`, colourHardwareLabel(label, settings.device_id, true));

    const fit = fitLine(
      { architecture: arch, vram_estimate_mb: 1500 },
      settings,
      snapshot.capabilities,
      activeDevice,
    );
    if (fit) {
      push(`fitLine(${archName}).text`, fit.text);
      push(`fitLine(${archName}).unit`, fit.unit);
    }
  }

  // 4. Plan hardware tags and tooltips across representative model plans
  const planConfigs: { name: string; patch: Partial<UiSettings> }[] = [
    { name: 'upscale-span', patch: { task: 'upscale', selected_model_id: 'span_photo_x4' } },
    { name: 'upscale-hat', patch: { task: 'upscale', selected_model_id: 'hat_l_x4_imagenet' } },
    {
      name: 'upscale-ddcolor',
      patch: {
        task: 'upscale',
        selected_model_id: 'span_photo_x4',
        fix_stages: [{ fix: 'colour', model_id: 'ddcolor_modelscope' }],
        fixes: ['colour'],
      },
    },
    {
      name: 'upscale-bg',
      patch: {
        task: 'upscale',
        selected_model_id: 'span_photo_x4',
        step_stages: [{ step: 'remove_background', model_id: 'birefnet_general' }],
      },
    },
    {
      name: 'upscale-custom',
      patch: {
        task: 'upscale',
        selected_model_id: '__custom__',
        custom_model_path: '/models/custom.safetensors',
      },
    },
    {
      name: 'video-interp-audio',
      patch: {
        task: 'video',
        selected_video_model_id: 'frame_by_frame',
        selected_model_id: 'span_photo_x4',
        video_interpolation: 'x2',
        video_clean_audio: true,
      },
    },
  ];
  for (const cfg of planConfigs) {
    const s: UiSettings = { ...settings, ...cfg.patch };
    const plan = resolvePlan(snapshot, s, {
      usingTemporalVideo: false,
      hasAudio: true,
      features: snapshot.engine.features,
    });
    const details = planHardwareDetails(plan, s, snapshot.capabilities, activeDevice);
    push(`planHardwareDetails(${cfg.name}).tag`, details.tag);
    push(`planHardwareDetails(${cfg.name}).title`, details.title);
    push(
      `idleHardwareTag(${cfg.name})`,
      idleHardwareTag({
        settings: s,
        editingDevice: editDevice(snapshot.capabilities, s),
        plan,
        snapshot,
        activeDevice,
      }),
    );
  }

  // 5. Edit, photo-bundle, and dereflect machine-specific claims (when an editing/GPU device exists)
  const ed = editDevice(snapshot.capabilities, settings);
  if (ed) {
    push('editHardwareLabel', editHardwareLabel(snapshot.capabilities, ed));
    const qwen = available(snapshot.edit.models).find((m) => m.family === 'qwen-image-edit-2511');
    if (qwen) {
      push('editRuntimeLabel', editRuntimeLabel(ed, qwen));
      push(
        'editBlockMemoryMessage',
        editBlockMemoryMessage({
          model: qwen,
          device: ed,
          capabilities: snapshot.capabilities,
          editModels: available(snapshot.edit.models),
          expert: {
            textEncoder: 'auto',
            vae: 'auto',
            vramLimitMb: 0,
            allowOverMinimum: false,
          },
        }),
      );
    }
    const dereflect = dereflectModels(snapshot.edit)[0];
    if (dereflect) {
      push('dereflectNeeds', dereflectNeeds(dereflect, ed));
      push('dereflectMissing', dereflectMissing(dereflect, ed));
    }
  }
  const photoBundle = available(snapshot.catalog.photo_models ?? [])[0];
  if (photoBundle) {
    push('photoModelNeeds', photoModelNeeds(photoBundle, settings.device_id));
    push('photoModelRequirement', photoModelRequirement(photoBundle, settings.device_id));
  }

  return claims;
}

describe('F4: claims match the machine (platform & hardware truth table)', () => {
  it.each(PLATFORM_PROFILES)(
    '$id: badges, hints, and tooltips never claim the wrong platform or hardware',
    (profile) => {
      const claims = collectMachineClaims(profile);
      expect(claims.length).toBeGreaterThan(25);

      for (const claim of claims) {
        for (const forbidden of profile.forbiddenMachineClaims) {
          expect(
            claim.text,
            `[${profile.id}] ${claim.source} emitted forbidden claim ${forbidden}: "${claim.text}"`,
          ).not.toMatch(forbidden);
        }
      }

      // Exact platform/capability expectations.
      expect(fileManagerName(profile.platform)).toBe(profile.expectedFileManager);
      if (profile.platform === 'windows') {
        expect(fileManagerName('windows', (key, params) => translate(key, params, 'de'))).toBe(
          'Explorer',
        );
        expect(fileManagerName('windows', (key, params) => translate(key, params, 'zh-CN'))).toBe(
          '文件资源管理器',
        );
      }
      expect(INSTALL_COMMANDS[profile.platform]).toBe(profile.expectedInstallCommand);
      expect(neuralEngineAvailable(profile.capabilities)).toBe(profile.expectsNeuralEngine);

      // Output formats and container offers match announced system codecs.
      const imgFormats = imageFormatChoices(profile.capabilities).map((c) => c.value);
      expect(imgFormats.includes('heic')).toBe(profile.expectsHeic);

      const containers = containerChoices(profile.capabilities, undefined, [
        SEQUENCE_OUTPUT_FEATURE,
      ]).map((c) => c.value);
      expect(containers.includes('mov')).toBe(profile.expectsSystemMov);
      expect(externalCodecsAvailable(profile.capabilities, 'mp4')).toBe(profile.expectsSystemMov);

      const h264Settings: UiSettings = {
        ...demoSnapshot().settings,
        task: 'video',
        video_codec: 'h264',
        video_container: 'mp4',
      };
      expect(exportNeedsExternalFFmpeg(h264Settings, profile.capabilities)).toBe(
        !profile.expectsSystemMov,
      );
    },
  );

  it('Neural Engine is offered and named ONLY on Apple Silicon Macs, never on Windows or Linux', () => {
    for (const profile of PLATFORM_PROFILES) {
      const choicesSpan = hardwareChoices(profile.capabilities, 'SPAN');
      const hasNeChoice = choicesSpan.some(
        (d) => d.id === NEURAL_ENGINE_ID || /Neural Engine/i.test(d.name),
      );
      expect(hasNeChoice, profile.id).toBe(profile.expectsNeuralEngine);

      const selected = selectedHardware(
        { device_id: profile.selectedDeviceId, neural_engine: true },
        profile.capabilities,
        'SPAN',
      );
      expect(selected === NEURAL_ENGINE_ID, profile.id).toBe(profile.expectsNeuralEngine);

      const accelSpan = acceleratorFor(profile.capabilities, 'SPAN');
      if (profile.expectsNeuralEngine) {
        expect(accelSpan).toBe('Neural Engine');
      } else if (profile.expectsNpu) {
        expect(accelSpan).toBe('NPU');
      } else {
        expect(accelSpan).toBeUndefined();
      }
    }
  });

  it('NPU profiles (Windows QNN and Linux OpenVINO NPU) route supported models to NPU and unsupported to CPU', () => {
    const npuProfiles = PLATFORM_PROFILES.filter((p) => p.expectsNpu);
    expect(npuProfiles.map((p) => p.id)).toEqual(['windows-qnn-npu', 'linux-openvino-npu']);

    for (const profile of npuProfiles) {
      const settings = { device_id: profile.selectedDeviceId, neural_engine: true };
      const npuDevice = profile.capabilities.devices.find(
        (d) => d.id === profile.selectedDeviceId,
      )!;

      // Supported NPU architecture: SPAN
      expect(acceleratorFor(profile.capabilities, 'SPAN')).toBe('NPU');
      expect(runsOnAccelerator(settings, profile.capabilities, 'SPAN')).toBe('NPU');
      expect(hardwareChoices(profile.capabilities, 'SPAN').some((d) => d.type === 'npu')).toBe(
        true,
      );
      const spanFit = fitLine(
        { architecture: 'SPAN', vram_estimate_mb: 1200 },
        settings,
        profile.capabilities,
        npuDevice,
      );
      expect(spanFit?.unit).toBe('NPU');

      // Unsupported NPU architecture: HAT
      expect(acceleratorFor(profile.capabilities, 'HAT')).toBeUndefined();
      expect(runsOnAccelerator(settings, profile.capabilities, 'HAT')).toBeUndefined();
      expect(hardwareChoices(profile.capabilities, 'HAT').some((d) => d.type === 'npu')).toBe(
        false,
      );
      expect(engineLabel(settings, profile.capabilities, 'HAT', deviceLabel(npuDevice))).toBe(
        'CPU · this model does not run on the NPU',
      );
      const hatFit = fitLine(
        { architecture: 'HAT', vram_estimate_mb: 1200 },
        settings,
        profile.capabilities,
        npuDevice,
      );
      expect(hatFit?.unit).not.toBe('NPU');
      expect(hatFit?.unit).not.toMatch(/Neural Engine/i);
    }
  });

  it('CPU hints match the exact OS and Linux distribution without cross-platform package leakage', () => {
    const winNpu = PLATFORM_PROFILES.find((p) => p.id === 'windows-cpu-with-npu-hint')!;
    const winHint = cpuHint(winNpu.capabilities, 'windows');
    expect(winHint?.downloads).toBe(false);
    expect(winHint?.text).toContain('the current Intel NPU driver');
    expect(winHint?.text).not.toContain('intel-driver-compiler-npu');

    const linuxUbuntuNpu = cpuHint(
      baseCapabilities({
        devices: winNpu.capabilities.devices,
        npu_hint: { name: 'Intel(R) AI Boost', missing: 'compiler' },
      }),
      'linux',
    );
    expect(linuxUbuntuNpu?.downloads).toBe(false);
    expect(linuxUbuntuNpu?.text).toContain('intel-driver-compiler-npu');
    expect(linuxUbuntuNpu?.text).not.toContain('the current Intel NPU driver');

    const linuxFedora = PLATFORM_PROFILES.find((p) => p.id === 'linux-cpu-fedora-npu-hint')!;
    const fedoraHint = cpuHint(linuxFedora.capabilities, 'linux');
    expect(fedoraHint?.downloads).toBe(false);
    expect(fedoraHint?.text).toContain('libnpu_driver_compiler.so');
    expect(fedoraHint?.text).toContain('Fedora');

    const linuxIntel = PLATFORM_PROFILES.find((p) => p.id === 'linux-cpu-intel-driver-hint')!;
    const intelHint = cpuHint(linuxIntel.capabilities, 'linux');
    expect(intelHint?.downloads).toBe(false);
    expect(intelHint?.text).toContain('intel-opencl-icd');
  });

  it('paired DirectML + OpenVINO GPU on Windows groups cleanly without duplicate cards', () => {
    const dmlProfile = PLATFORM_PROFILES.find((p) => p.id === 'windows-directml-paired')!;
    const groups = groupedHardware(dmlProfile.capabilities.devices);
    const arcGroup = groups.find((g) => g.name === 'Intel Arc Graphics');
    expect(arcGroup).toBeDefined();
    expect(arcGroup?.options.map((o) => o.label)).toEqual([
      'Intel Arc Graphics · DirectML',
      'Intel Arc Graphics · OpenVINO',
    ]);
  });

  it('engine offers and refusal messages stay truthful to each backend', () => {
    expect(engineDisplayName('mps')).toBe('Apple Silicon (MPS)');
    expect(engineDisplayName('cuda')).toBe('NVIDIA CUDA');
    expect(engineDisplayName('rocm')).toBe('AMD ROCm');
    expect(engineDisplayName('directml')).toBe('DirectML');
    expect(engineShortName('cuda')).toBe('NVIDIA');
    expect(engineShortName('rocm')).toBe('AMD');

    const linuxRocmOffer: EngineManagerSnapshot = {
      ...demoSnapshot().engines!,
      recommendation: { backend: 'rocm', adapter_name: 'AMD Radeon RX 7900 XTX' },
      catalog: [
        {
          backend: 'rocm',
          engine_id: 'linux-x86_64-rocm',
          version: '0.8.0-beta',
          size: 3_200_000_000,
          manifest_url: 'https://localsr.com/updates/rocm.engine-payload.json',
          parts_count: 2,
          installed: false,
          active: false,
        },
      ],
    };
    const offer = recommendedEngineOffer(linuxRocmOffer, demoSnapshot().settings);
    expect(offer?.backend).toBe('rocm');
    expect(offer?.message).toContain('AMD');
    expect(offer?.message).not.toMatch(/Apple|Metal|Neural Engine|DirectML|NVIDIA/i);

    // Temporal video & photo bundle refusals never claim "this Mac" on Linux/Windows.
    const flash = demoSnapshot().catalog.video_models.find((m) => m.model_id === 'flashvsr_v11')!;
    const photo = (demoSnapshot().catalog.photo_models ?? [])[0];
    for (const profile of PLATFORM_PROFILES.filter((p) => p.platform !== 'macos')) {
      const engine = {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: 'localsr.pytorch-spandrel',
        engine_version: '0.8.0-beta',
        features: ['image_kandinsky_sr', 'image_vosr'],
        model_formats: ['.safetensors'],
        video_engines: profile.videoEngines,
      };
      const vRefusal = videoModelUnavailable(
        flash,
        engine,
        profile.capabilities,
        profile.selectedDeviceId,
      );
      if (vRefusal) {
        expect(vRefusal.reason, `${profile.id} flashvsr`).not.toMatch(/this Mac|Neural Engine/i);
      }
      const pRefusal = photoModelUnavailable(
        photo,
        engine,
        profile.capabilities,
        profile.selectedDeviceId,
      );
      if (pRefusal) {
        expect(pRefusal.reason, `${profile.id} photo bundle`).not.toMatch(
          /this Mac|Neural Engine/i,
        );
      }
    }
  });
});
