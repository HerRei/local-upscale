import { describe, expect, it } from 'vitest';
import { available, isComingSoon, withStoredModels } from './comingSoon';
import { demoSnapshot } from './demo';
import {
  EDIT_LIGHTNING_FEATURE,
  editBlockMemoryMessage,
  editDevice,
  editExpert,
  editFitFor,
  editModelOverMinimum,
  editRecommendedSize,
  editSizeFor,
  editSpeed,
  editSpeedAddon,
  editSystemMemoryState,
  recommendAnyEditModel,
} from './editing';
import { exportNeedsExternalFFmpeg } from './ffmpeg';
import { chooseFixModel, fitsFix } from './fixStages';
import { withListedDevice } from './neuralEngine';
import {
  AV1_FILM_GRAIN_FEATURE,
  HIGH_DEPTH_FEATURE,
  SDR_TO_HDR_FEATURE,
  SEQUENCE_OUTPUT_FEATURE,
  bitDepthState,
  codecPatch,
  codecsForContainer,
  containerChoices,
  containerPatch,
  hdrPatch,
  highDepthBlockReason,
  highDepthLock,
  imageFormatChoices,
  sdrOnlyFormat,
} from './outputFormats';
import { photoModelUnavailable } from './photoBundles';
import {
  activeStepStages,
  choosePresetModel,
  effectiveVideoTask,
  isRestoreTask,
  modelsForTask,
  outputFormatKeepingAlpha,
  photoModel,
  resolvePlan,
  slowMotionApplies,
  stageTargets,
  stepStagesReady,
  supportsHdrPreservation,
  type PlanStage,
} from './plan';
import { buildStartInput } from './startInput';
import { headBlockReason, startBlockReason, tailBlockReason } from './startReasons';
import { MULTI_FIX_FEATURE, STEPS, stepFeature, validateStageParams } from './steps';
import { targetSizeProblemFor } from './targetSize';
import type {
  AppSnapshot,
  CapabilityInfo,
  ContentKind,
  DeviceInfo,
  EditModel,
  FixKind,
  FixStageSelection,
  MediaItem,
  StartBatchInput,
  StepStageSelection,
  TargetSizeSetting,
  TaskKind,
  UiSettings,
  VideoCodec,
} from './types';
import { videoModelUnavailable, videoModelsForJob } from './videoEngines';

const GIB = 1024 ** 3;

const ALL_ENGINE_FEATURES = [
  'image',
  'video',
  'image_faces',
  'image_target_size',
  MULTI_FIX_FEATURE,
  'stage_params',
  'edit',
  EDIT_LIGHTNING_FEATURE,
  'edit_placement',
  'edit_expert',
  'image_kandinsky_sr',
  'image_vosr',
  'image_dereflect',
  'image_lowlight',
  'image_background_removal',
  'image_dehalo',
  'image_sharpen',
  'image_repair',
  'image_repair_model',
  'image_remove_objects',
  'image_raw_denoise',
  'image_text',
  'film_grain',
  'video_deinterlace',
  'video_stabilise',
  'video_temporal_denoise',
  'video_interpolate',
  HIGH_DEPTH_FEATURE,
  SEQUENCE_OUTPUT_FEATURE,
  SDR_TO_HDR_FEATURE,
  AV1_FILM_GRAIN_FEATURE,
];

interface DeviceProfileSpec {
  id: string;
  devices: DeviceInfo[];
  selectedDeviceId: string;
  systemRamGb: number;
  videoEngines: string[];
  imageOutput: string[];
  systemCodecs?: { label: string; containers: string[]; encode: string[]; decode: string[] };
  externalFfmpeg?: string[];
  hasEditRuntime: boolean;
}

const DEVICE_PROFILES: Record<string, DeviceProfileSpec> = {
  macos_mps_16g: {
    id: 'macos_mps_16g',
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
        free_memory: 10 * GIB,
        supports_fp16: false,
        is_integrated: false,
        recommended_tile_sizes: [64, 128, 256],
      },
    ],
    selectedDeviceId: 'mps',
    systemRamGb: 16,
    videoEngines: ['seedvr2', 'flashvsr', 'kandinsky_vsr'],
    imageOutput: ['heic', 'dng'],
    systemCodecs: {
      label: 'macOS',
      containers: ['mp4', 'mov'],
      encode: ['h264', 'hevc', 'prores'],
      decode: ['h264', 'hevc', 'prores'],
    },
    hasEditRuntime: true,
  },
  windows_cuda_12g: {
    id: 'windows_cuda_12g',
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
    selectedDeviceId: 'cuda:0',
    systemRamGb: 32,
    videoEngines: ['seedvr2', 'flashvsr', 'kandinsky_vsr'],
    imageOutput: ['dng'],
    externalFfmpeg: ['C:\\Program Files\\FFmpeg\\bin\\ffmpeg.exe'],
    hasEditRuntime: true,
  },
  windows_directml_8g: {
    id: 'windows_directml_8g',
    devices: [
      {
        id: 'directml:0',
        type: 'directml',
        name: 'AMD Radeon RX 6600 (DirectML)',
        total_memory: 8 * GIB,
        free_memory: 7 * GIB,
        supports_fp16: true,
        is_integrated: false,
        recommended_tile_sizes: [128, 256],
      },
      {
        id: 'cpu',
        type: 'cpu',
        name: 'Intel Core i5-12400',
        total_memory: 16 * GIB,
        free_memory: 10 * GIB,
        supports_fp16: false,
        is_integrated: false,
        recommended_tile_sizes: [64, 128, 256],
      },
    ],
    selectedDeviceId: 'directml:0',
    systemRamGb: 16,
    videoEngines: [],
    imageOutput: [],
    hasEditRuntime: false,
  },
  windows_qnn_npu: {
    id: 'windows_qnn_npu',
    devices: [
      {
        id: 'qnn:0',
        type: 'npu',
        name: 'Qualcomm Hexagon NPU',
        total_memory: 16 * GIB,
        free_memory: 10 * GIB,
        supports_fp16: true,
        is_integrated: true,
        recommended_tile_sizes: [128, 256],
      },
      {
        id: 'cpu',
        type: 'cpu',
        name: 'Snapdragon X Elite',
        total_memory: 16 * GIB,
        free_memory: 10 * GIB,
        supports_fp16: false,
        is_integrated: false,
        recommended_tile_sizes: [64, 128],
      },
    ],
    selectedDeviceId: 'qnn:0',
    systemRamGb: 16,
    videoEngines: [],
    imageOutput: [],
    hasEditRuntime: false,
  },
  linux_rocm_24g: {
    id: 'linux_rocm_24g',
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
    selectedDeviceId: 'cuda:0',
    systemRamGb: 64,
    videoEngines: ['seedvr2', 'flashvsr', 'kandinsky_vsr'],
    imageOutput: ['dng'],
    externalFfmpeg: ['/usr/bin/ffmpeg'],
    hasEditRuntime: true,
  },
  linux_openvino_npu: {
    id: 'linux_openvino_npu',
    devices: [
      {
        id: 'openvino:NPU',
        type: 'npu',
        name: 'Intel AI Boost NPU',
        total_memory: 16 * GIB,
        free_memory: 10 * GIB,
        supports_fp16: true,
        is_integrated: true,
        recommended_tile_sizes: [128, 256],
      },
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
    selectedDeviceId: 'openvino:NPU',
    systemRamGb: 32,
    videoEngines: [],
    imageOutput: ['dng'],
    hasEditRuntime: false,
  },
  cpu_only_16g: {
    id: 'cpu_only_16g',
    devices: [
      {
        id: 'cpu',
        type: 'cpu',
        name: 'Generic x86_64 CPU',
        total_memory: 16 * GIB,
        free_memory: 10 * GIB,
        supports_fp16: false,
        is_integrated: false,
        recommended_tile_sizes: [64, 128, 256],
      },
    ],
    selectedDeviceId: 'cpu',
    systemRamGb: 16,
    videoEngines: [],
    imageOutput: [],
    hasEditRuntime: false,
  },
};

type ScaleOption = 1 | 2 | 4 | 'target_long_edge_2000' | 'target_resize_only';
type FixPreset = 'none' | 'noise' | 'jpeg' | 'blur' | 'colour' | 'noise+jpeg';
type StepPreset =
  | 'none'
  | 'grain'
  | 'remove_background'
  | 'dehalo'
  | 'deinterlace'
  | 'stabilise'
  | 'temporal_denoise'
  | 'sdr_to_hdr'
  | 'repair_unpainted'
  | 'repair_painted';
type VideoOptionPreset =
  | 'fbf_mp4_av1_8'
  | 'fbf_mp4_h264_10'
  | 'fbf_mkv_ffv1_10'
  | 'fbf_mov_prores_hq_10'
  | 'fbf_seq_png16'
  | 'fbf_seq_png16_interp'
  | 'fbf_seq_tiff16_hdr'
  | 'fbf_interp_x2_slowmo_audio'
  | 'fbf_deflicker_10bit'
  | 'fbf_hdr_preserve_non_hat'
  | 'fbf_hdr_preserve_hat'
  | 'temporal_flashvsr'
  | 'temporal_seedvr2'
  | 'temporal_kandinsky_vsr';

interface PairwiseCase {
  task: TaskKind;
  content: Exclude<ContentKind, 'face'>;
  scale: ScaleOption;
  format: UiSettings['output_format'];
  photo_bit_depth: 8 | 16;
  fix_stages: FixPreset;
  step_stages: StepPreset;
  video_options: VideoOptionPreset;
  device: keyof typeof DEVICE_PROFILES;
}

const FACTOR_DOMAINS: { [K in keyof PairwiseCase]: readonly PairwiseCase[K][] } = {
  task: ['upscale', 'denoise', 'video', 'edit'],
  content: ['photo', 'illustration', 'film', 'old_video'],
  scale: [1, 2, 4, 'target_long_edge_2000', 'target_resize_only'],
  format: ['png', 'jpg', 'tif', 'webp', 'heic', 'dng'],
  photo_bit_depth: [8, 16],
  fix_stages: ['none', 'noise', 'jpeg', 'blur', 'colour', 'noise+jpeg'],
  step_stages: [
    'none',
    'grain',
    'remove_background',
    'dehalo',
    'deinterlace',
    'stabilise',
    'temporal_denoise',
    'sdr_to_hdr',
    'repair_unpainted',
    'repair_painted',
  ],
  video_options: [
    'fbf_mp4_av1_8',
    'fbf_mp4_h264_10',
    'fbf_mkv_ffv1_10',
    'fbf_mov_prores_hq_10',
    'fbf_seq_png16',
    'fbf_seq_png16_interp',
    'fbf_seq_tiff16_hdr',
    'fbf_interp_x2_slowmo_audio',
    'fbf_deflicker_10bit',
    'fbf_hdr_preserve_non_hat',
    'fbf_hdr_preserve_hat',
    'temporal_flashvsr',
    'temporal_seedvr2',
    'temporal_kandinsky_vsr',
  ],
  device: [
    'macos_mps_16g',
    'windows_cuda_12g',
    'windows_directml_8g',
    'windows_qnn_npu',
    'linux_rocm_24g',
    'linux_openvino_npu',
    'cpu_only_16g',
  ],
};

/**
 * Deterministic greedy all-pairs covering array generator (IPOG-style).
 * Produces the same ordered list of combinations on every run with zero external dependencies
 * and covers 100% of value pairs across all 9 setting dimensions.
 */
function generateAllPairs<T extends object>(domains: {
  [K in keyof T]: readonly T[K][];
}): T[] {
  const keys = Object.keys(domains) as (keyof T)[];
  const pairKey = (i: number, vi: number, j: number, vj: number) => `${i}:${vi}|${j}:${vj}`;

  const uncovered = new Set<string>();
  for (let i = 0; i < keys.length; i += 1) {
    for (let j = i + 1; j < keys.length; j += 1) {
      for (let vi = 0; vi < domains[keys[i]].length; vi += 1) {
        for (let vj = 0; vj < domains[keys[j]].length; vj += 1) {
          uncovered.add(pairKey(i, vi, j, vj));
        }
      }
    }
  }

  const rows: number[][] = [];
  // Sort dimensions largest-first internally for compact horizontal growth.
  const order = keys
    .map((_, index) => index)
    .sort((a, b) => domains[keys[b]].length - domains[keys[a]].length || a - b);

  while (uncovered.size > 0) {
    // Seed a new row with the first uncovered pair in deterministic order.
    const first = uncovered.values().next().value!;
    const [left, right] = first.split('|');
    const [li, lvi] = left.split(':').map(Number);
    const [ri, rvi] = right.split(':').map(Number);
    const row = new Array<number>(keys.length).fill(-1);
    row[li] = lvi;
    row[ri] = rvi;

    for (const dim of order) {
      if (row[dim] !== -1) continue;
      let bestVal = 0;
      let bestGain = -1;
      for (let v = 0; v < domains[keys[dim]].length; v += 1) {
        let gain = 0;
        for (let other = 0; other < keys.length; other += 1) {
          if (row[other] === -1) continue;
          const a = dim < other ? dim : other;
          const va = dim < other ? v : row[other];
          const b = dim < other ? other : dim;
          const vb = dim < other ? row[other] : v;
          if (uncovered.has(pairKey(a, va, b, vb))) gain += 1;
        }
        if (gain > bestGain) {
          bestGain = gain;
          bestVal = v;
        }
      }
      row[dim] = bestVal;
    }

    for (let i = 0; i < keys.length; i += 1) {
      for (let j = i + 1; j < keys.length; j += 1) {
        uncovered.delete(pairKey(i, row[i], j, row[j]));
      }
    }
    rows.push(row);
  }

  return rows.map((row) => {
    const item = {} as T;
    for (let i = 0; i < keys.length; i += 1) {
      const k = keys[i];
      item[k] = domains[k][row[i]];
    }
    return item;
  });
}

function makeSnapshotForProfile(profile: DeviceProfileSpec): AppSnapshot {
  const snapshot = demoSnapshot();
  for (const model of [...snapshot.catalog.models, ...(snapshot.catalog.step_downloads ?? [])]) {
    model.installed = !isComingSoon(model);
  }
  for (const model of [
    ...snapshot.catalog.video_models,
    ...snapshot.catalog.interpolation_models,
    ...(snapshot.catalog.audio_models ?? []),
    ...(snapshot.catalog.photo_models ?? []),
  ]) {
    model.installed = !isComingSoon(model);
  }
  for (const model of [
    ...snapshot.edit.models,
    ...(snapshot.edit.addons ?? []),
    ...(snapshot.edit.step_models ?? []),
  ]) {
    model.installed = !isComingSoon(model);
  }

  const capabilities: CapabilityInfo = {
    ...snapshot.capabilities,
    system_ram_total: profile.systemRamGb * GIB,
    system_ram_available: Math.round(profile.systemRamGb * 0.7) * GIB,
    devices: profile.devices.map((d) => ({ ...d })),
    media: {
      image_output: [...profile.imageOutput],
      system_codecs: profile.systemCodecs,
      // The engine never uses an FFmpeg it finds (17351adfe): the profile's FFmpeg is the one
      // the user selected under Settings → Storage.
      external_ffmpeg: {
        detected: [],
        candidates: [...(profile.externalFfmpeg ?? [])],
      },
    },
  };
  snapshot.capabilities = capabilities;
  snapshot.settings.external_ffmpeg_path = profile.externalFfmpeg?.[0] ?? '';
  snapshot.engine = {
    protocol_version: 1,
    minimum_protocol_version: 1,
    engine_id: 'localsr.pytorch-spandrel',
    engine_version: '0.8.0-beta',
    features: [...ALL_ENGINE_FEATURES],
    model_formats: ['.safetensors', '.pth'],
    video_engines: [...profile.videoEngines],
  };
  snapshot.runtime.worker = 'ready';
  snapshot.runtime.status_title = 'Ready';
  snapshot.edit.runtime_path = profile.hasEditRuntime ? '/opt/localsr/sd-cli' : '';
  return snapshot;
}

function fixStagesFromPreset(
  snapshot: AppSnapshot,
  preset: FixPreset,
  device: DeviceInfo | undefined,
): FixStageSelection[] {
  const fixes: Exclude<FixKind, 'faces'>[] =
    preset === 'none' ? [] : preset === 'noise+jpeg' ? ['jpeg', 'noise'] : [preset];
  return fixes.map((fix) => ({
    fix,
    model_id: chooseFixModel(snapshot, fix, 'best', {}, device)?.model_id ?? '',
  }));
}

function stepStagesFromPreset(preset: StepPreset): {
  stepStages: StepStageSelection[];
  maskedSteps: string[];
} {
  switch (preset) {
    case 'none':
      return { stepStages: [], maskedSteps: [] };
    case 'grain':
      return {
        stepStages: [{ step: 'grain', params: { strength: 40, seed: 7 } }],
        maskedSteps: [],
      };
    case 'remove_background':
      return {
        stepStages: [{ step: 'remove_background', model_id: 'birefnet_general' }],
        maskedSteps: [],
      };
    case 'dehalo':
      return { stepStages: [{ step: 'dehalo', params: { strength: 0.5 } }], maskedSteps: [] };
    case 'deinterlace':
      return {
        stepStages: [{ step: 'deinterlace', params: { mode: 'field', parity: 'auto' } }],
        maskedSteps: [],
      };
    case 'stabilise':
      return {
        stepStages: [{ step: 'stabilise', params: { smoothing: 'medium' } }],
        maskedSteps: [],
      };
    case 'temporal_denoise':
      return {
        stepStages: [{ step: 'temporal_denoise', params: { strength: 40 } }],
        maskedSteps: [],
      };
    case 'sdr_to_hdr':
      return {
        stepStages: [{ step: 'sdr_to_hdr', params: { format: 'pq', strength: 0.5 } }],
        maskedSteps: [],
      };
    case 'repair_unpainted':
      return { stepStages: [{ step: 'repair', params: {} }], maskedSteps: [] };
    case 'repair_painted':
      return { stepStages: [{ step: 'repair', params: {} }], maskedSteps: ['repair'] };
  }
}

function applyVideoOptionPreset(
  settings: UiSettings,
  preset: VideoOptionPreset,
): { settings: UiSettings; sourceHdr: boolean } {
  const next: UiSettings = { ...settings };
  let sourceHdr = false;
  switch (preset) {
    case 'fbf_mp4_av1_8':
      next.selected_video_model_id = 'frame_by_frame';
      next.video_container = 'mp4';
      next.video_codec = 'av1';
      next.video_bit_depth = 8;
      break;
    case 'fbf_mp4_h264_10':
      next.selected_video_model_id = 'frame_by_frame';
      next.video_container = 'mp4';
      next.video_codec = 'h264';
      next.video_bit_depth = 10;
      break;
    case 'fbf_mkv_ffv1_10':
      next.selected_video_model_id = 'frame_by_frame';
      next.video_container = 'mkv';
      next.video_codec = 'ffv1';
      next.video_bit_depth = 10;
      break;
    case 'fbf_mov_prores_hq_10':
      next.selected_video_model_id = 'frame_by_frame';
      next.video_container = 'mov';
      next.video_codec = 'prores_hq';
      next.video_bit_depth = 10;
      break;
    case 'fbf_seq_png16':
      next.selected_video_model_id = 'frame_by_frame';
      next.video_container = 'sequence';
      next.video_codec = 'png16';
      break;
    case 'fbf_seq_png16_interp':
      next.selected_video_model_id = 'frame_by_frame';
      next.video_container = 'sequence';
      next.video_codec = 'png16';
      next.video_interpolation = 'x2';
      break;
    case 'fbf_seq_tiff16_hdr':
      next.selected_video_model_id = 'frame_by_frame';
      next.video_container = 'sequence';
      next.video_codec = 'tiff16';
      next.video_hdr_mode = 'preserve';
      next.selected_model_id = 'hat_l_x4_imagenet';
      sourceHdr = true;
      break;
    case 'fbf_interp_x2_slowmo_audio':
      next.selected_video_model_id = 'frame_by_frame';
      next.video_container = 'mp4';
      next.video_codec = 'av1';
      next.video_interpolation = 'x2';
      next.video_slow_motion = true;
      next.video_clean_audio = true;
      break;
    case 'fbf_deflicker_10bit':
      next.selected_video_model_id = 'frame_by_frame';
      next.video_container = 'mkv';
      next.video_codec = 'av1';
      next.video_bit_depth = 10;
      next.deflicker = true;
      break;
    case 'fbf_hdr_preserve_non_hat':
      next.selected_video_model_id = 'frame_by_frame';
      next.video_container = 'mp4';
      next.video_codec = 'av1';
      next.video_hdr_mode = 'preserve';
      next.selected_model_id = 'span_photo_x4';
      sourceHdr = true;
      break;
    case 'fbf_hdr_preserve_hat':
      next.selected_video_model_id = 'frame_by_frame';
      next.video_container = 'mp4';
      next.video_codec = 'av1';
      next.video_hdr_mode = 'preserve';
      next.selected_model_id = 'hat_l_x4_imagenet';
      sourceHdr = true;
      break;
    case 'temporal_flashvsr':
      next.selected_video_model_id = 'flashvsr_v11';
      next.video_container = 'mp4';
      next.video_codec = 'av1';
      break;
    case 'temporal_seedvr2':
      next.selected_video_model_id = 'seedvr2_3b';
      next.video_container = 'mp4';
      next.video_codec = 'av1';
      break;
    case 'temporal_kandinsky_vsr':
      next.selected_video_model_id = 'kandinsky_vsr_2_q8';
      next.video_container = 'mp4';
      next.video_codec = 'av1';
      break;
  }
  return { settings: next, sourceHdr };
}

type GatingOutcome =
  | { status: 'not_offered'; why: string }
  | { status: 'refused'; reason: string }
  | {
      status: 'runnable';
      plan: PlanStage[];
      startInput: StartBatchInput;
      settings: UiSettings;
      snapshot: AppSnapshot;
      usingTemporalVideo: boolean;
      preservingHdr: boolean;
    };

function makeMediaItem(
  task: TaskKind,
  opts: { raw: boolean; sourceHdr: boolean; painted: boolean },
): MediaItem {
  if (task === 'video') {
    return {
      id: 'media-1',
      path: '/work/clip.mkv',
      name: 'clip.mkv',
      kind: 'video',
      width: 640,
      height: 360,
      fps: 24,
      frame_count: 48,
      duration_seconds: 2,
      has_audio: true,
      hdr_format: opts.sourceHdr ? 'PQ' : '',
      preview_data_url: '',
      error: '',
      probe_status: 'ready',
      selected: true,
    };
  }
  return {
    id: 'media-1',
    path: opts.raw ? '/work/photo.dng' : '/work/photo.png',
    name: opts.raw ? 'photo.dng' : 'photo.png',
    kind: 'image',
    width: 1200,
    height: 800,
    fps: 0,
    frame_count: 1,
    duration_seconds: 0,
    preview_data_url: '',
    error: '',
    probe_status: 'ready',
    selected: true,
    repair_marks: opts.painted ? 3 : 0,
  };
}

/**
 * Run a setting combination through the window's actual gating functions
 * (mirroring App.svelte's reactive Start gating and option lists).
 */
function evaluateOfferedCombination(
  spec: PairwiseCase,
  opts?: { rawPhoto?: boolean; editPrompt?: string },
): GatingOutcome {
  const profile = DEVICE_PROFILES[spec.device];
  const snapshot = makeSnapshotForProfile(profile);
  const features = snapshot.engine?.features ?? [];
  const rawPhoto = opts?.rawPhoto ?? false;
  const activeDevice = profile.devices.find((d) => d.id === profile.selectedDeviceId);

  const { stepStages, maskedSteps } = stepStagesFromPreset(spec.step_stages);
  const fixStages = fixStagesFromPreset(snapshot, spec.fix_stages, activeDevice);
  const isVideo = spec.task === 'video';
  const isRestore = spec.task === 'denoise';

  // Target size / scale setup.
  let outputScale = 4;
  let targetSize: TargetSizeSetting | null = null;
  if (spec.scale === 'target_long_edge_2000') {
    targetSize = { kind: 'long_edge', pixels: 2000 };
    outputScale = 4;
  } else if (spec.scale === 'target_resize_only') {
    targetSize = { kind: 'long_edge', pixels: 800 };
    outputScale = 4;
  } else {
    outputScale = spec.scale;
  }

  // Primary model selection mirrors preset resolution.
  const presetPrimary =
    spec.task === 'upscale' || spec.task === 'video'
      ? choosePresetModel(snapshot, spec.task, 'best', spec.content, {}, 'upscale', activeDevice)
      : undefined;
  const selectedModelId = isRestore
    ? (fixStages.at(-1)?.model_id ?? '')
    : (presetPrimary?.model_id ?? '');

  // Edit model selection mirrors Edit panel default selection.
  const editingDevice = editDevice(snapshot.capabilities, { device_id: profile.selectedDeviceId });
  const recommendedEdit = recommendAnyEditModel(
    snapshot.edit.models,
    snapshot.capabilities,
    editingDevice,
  );

  let settings: UiSettings = {
    ...snapshot.settings,
    task: spec.task,
    video_task: 'upscale',
    content: spec.content,
    quality: 'best',
    output_scale: isRestore ? 1 : outputScale,
    target_size: spec.task === 'upscale' ? targetSize : null,
    output_format: spec.format,
    output_bit_depth: spec.photo_bit_depth,
    photo_bit_depth: spec.photo_bit_depth === 16 ? '16' : '8',
    selected_model_id: selectedModelId,
    selected_video_model_id: 'frame_by_frame',
    fix_stages: fixStages,
    fixes: fixStages.map((s) => s.fix),
    step_stages: stepStages,
    device_id: profile.selectedDeviceId,
    neural_engine: profile.devices.some((d) => d.id === 'mps' && d.neural_engine),
    edit_model_id: recommendedEdit?.model_id ?? '',
  };

  let sourceHdr = false;
  if (isVideo) {
    const applied = applyVideoOptionPreset(settings, spec.video_options);
    settings = applied.settings;
    sourceHdr = applied.sourceHdr;
    // Mirror the window's codec/container pairing when the user picks H.264 with 10-bit.
    const bitState = bitDepthState(settings, {
      features,
      usingTemporalVideo: settings.selected_video_model_id !== 'frame_by_frame',
      preservingHdr: settings.video_hdr_mode === 'preserve' && sourceHdr,
      sourceHdr,
    });
    if (bitState.shown && bitState.disabled?.segment === 10 && settings.video_bit_depth === 10) {
      return { status: 'refused', reason: bitState.disabled.reason };
    }
  }

  // Strip any stored coming-soon stand-ins and unlisted devices just as the window does.
  settings = withStoredModels(settings, snapshot.catalog, snapshot.edit);
  settings = withListedDevice(settings, snapshot.capabilities);

  // Check option-list gating: is the chosen format / container / codec offered on this machine?
  if (!isVideo && spec.task !== 'edit') {
    const formatOptions = imageFormatChoices(snapshot.capabilities, undefined, rawPhoto);
    const chosenFormat = formatOptions.find((choice) => choice.value === settings.output_format);
    if (!chosenFormat) {
      return {
        status: 'not_offered',
        why: `image format ${settings.output_format} is not offered on ${profile.id}`,
      };
    }
    if (chosenFormat.disabled) {
      return {
        status: 'not_offered',
        why: `image format ${settings.output_format} is disabled (${chosenFormat.label})`,
      };
    }
  }

  if (isVideo) {
    const containers = containerChoices(
      snapshot.capabilities,
      undefined,
      features,
      undefined,
      settings.external_ffmpeg_path,
    );
    if (!containers.some((c) => c.value === settings.video_container)) {
      return {
        status: 'not_offered',
        why: `video container ${settings.video_container} is not offered on ${profile.id}`,
      };
    }
    const codecs = codecsForContainer(
      settings.video_container,
      snapshot.capabilities,
      settings.external_ffmpeg_path,
    );
    const codec = (settings.video_codec ?? 'auto') as VideoCodec;
    if (!codecs.includes(codec)) {
      return {
        status: 'not_offered',
        why: `video codec ${codec} is not offered for ${settings.video_container} on ${profile.id}`,
      };
    }
    const hasSdrToHdr = (settings.step_stages ?? []).some((s) => s.step === 'sdr_to_hdr');
    if (hasSdrToHdr && !sourceHdr && sdrOnlyFormat(codec, settings.video_container)) {
      return {
        status: 'not_offered',
        why: `SDR-only format ${settings.video_container}/${codec} is disabled while SDR-to-HDR is enabled`,
      };
    }
  }

  const media = makeMediaItem(spec.task, {
    raw: rawPhoto,
    sourceHdr,
    painted: spec.step_stages === 'repair_painted',
  });
  snapshot.media = [media];

  const videoTask = effectiveVideoTask(settings);
  const restoring = isRestoreTask(settings);
  const usingTemporalVideo =
    settings.task === 'video' &&
    !restoring &&
    settings.selected_video_model_id !== 'frame_by_frame';
  const selectedVideoModel = videoModelsForJob(snapshot.catalog, settings.task, videoTask).find(
    (m) => m.model_id === settings.selected_video_model_id,
  );
  const editModel = available(snapshot.edit.models).find(
    (m) => m.model_id === settings.edit_model_id,
  );
  const editAddon = editSpeedAddon(editModel, snapshot.edit.addons, features);
  const editSpeedNow = editSpeed(settings, editModel, editAddon);
  const editExpertState = editExpert(settings, editModel, editingDevice, features);
  const editFit = editModel
    ? editFitFor(
        editModel,
        snapshot.capabilities,
        editingDevice,
        editSpeedNow === 'lightning',
        editExpertState,
        editAddon,
      )
    : 'unknown';
  const editOverMin = editModelOverMinimum(
    editModel,
    snapshot.capabilities,
    editingDevice,
    editExpertState,
  );
  const editSizeAllowed = editRecommendedSize(
    editModel,
    snapshot.capabilities,
    editingDevice,
    editExpertState,
    editSpeedNow === 'lightning' ? editAddon : undefined,
  );
  const editSizeShown = editSizeFor(settings.edit_max_dimension, editSizeAllowed, editExpertState);
  const editSysState = editModel
    ? editSystemMemoryState(
        editModel,
        snapshot.capabilities,
        editingDevice,
        editSizeShown,
        editExpertState,
        editSpeedNow === 'lightning' ? editAddon : undefined,
      )
    : undefined;

  const editBlockReason =
    settings.task !== 'edit'
      ? ''
      : !editingDevice
        ? 'Editing needs Apple Silicon or a CUDA/ROCm GPU; none was detected.'
        : !features.includes(stepFeature('edit'))
          ? 'This engine cannot edit yet. Update LocalSR.'
          : !snapshot.edit.runtime_path && editModel?.runtime !== 'kandinsky5_i2i'
            ? 'The editing runtime is missing from this build.'
            : !editModel
              ? 'Choose an editing model.'
              : (editFit === 'too_heavy' && !editOverMin) ||
                  (editOverMin && Boolean(editSysState?.minimumExceedsTotal))
                ? editBlockMemoryMessage({
                    model: editModel,
                    device: editingDevice,
                    capabilities: snapshot.capabilities,
                    editModels: available(snapshot.edit.models),
                    expert: editExpertState,
                    sysState: editSysState,
                  })
                : '';

  const temporalUnavailableReason =
    usingTemporalVideo && selectedVideoModel
      ? (videoModelUnavailable(
          selectedVideoModel,
          snapshot.engine,
          snapshot.capabilities,
          settings.device_id,
        )?.reason ?? '')
      : '';

  const chosenPhoto =
    settings.task === 'upscale' ? photoModel(snapshot, settings.selected_model_id) : undefined;
  const photoModelReason = chosenPhoto
    ? (photoModelUnavailable(
        chosenPhoto,
        snapshot.engine,
        snapshot.capabilities,
        settings.device_id,
      )?.reason ?? '')
    : '';

  const preservingHdr =
    settings.task === 'video' &&
    settings.video_hdr_mode === 'preserve' &&
    !usingTemporalVideo &&
    Boolean(media.hdr_format);

  const hdrModelCompatible = !preservingHdr || supportsHdrPreservation(settings, snapshot.catalog);
  const hdrBlockReason = hdrModelCompatible
    ? ''
    : 'HDR preservation requires a HAT upscaler with frame-by-frame mode and no fix stages.';

  const videoHighDepthConflict =
    settings.task === 'video' &&
    highDepthLock(settings, {
      features,
      usingTemporalVideo,
      preservingHdr,
      sourceHdr,
    })
      ? highDepthBlockReason(settings)
      : null;

  const videoSequenceHdrConflict =
    preservingHdr &&
    (settings.video_container === 'sequence' ||
      settings.video_codec === 'png16' ||
      settings.video_codec === 'tiff16')
      ? 'Image sequence export supports SDR only.'
      : null;

  const ffmpegMissingReason = exportNeedsExternalFFmpeg(settings, snapshot.capabilities)
    ? 'H.264 and HEVC export require FFmpeg or system codecs on this computer.'
    : '';

  const videoFormatBlockReason =
    videoSequenceHdrConflict || videoHighDepthConflict || ffmpegMissingReason || '';

  const imageFixes =
    !usingTemporalVideo && settings.task !== 'edit' && Boolean(settings.task)
      ? settings.fix_stages
      : [];
  const noRestoreModel =
    restoring && imageFixes.length === 0 && settings.selected_model_id !== '__custom__';
  const hasVideoOnlyWork =
    settings.task === 'video' &&
    ((Boolean(settings.deflicker) && !preservingHdr) ||
      (settings.video_interpolation ?? 'off') !== 'off' ||
      Boolean(settings.video_clean_audio));
  const activeStepsForPhoto = activeStepStages(settings, usingTemporalVideo, STEPS, maskedSteps);
  const hasStepWork = activeStepsForPhoto.length > 0;
  const paintOnlyWork =
    noRestoreModel &&
    !hasVideoOnlyWork &&
    activeStepStages(settings, usingTemporalVideo, STEPS, []).length === 0 &&
    activeStepStages(settings, usingTemporalVideo, STEPS).length > 0;
  const hasNothingToRun = noRestoreModel && !hasVideoOnlyWork && !hasStepWork;
  const nothingToRunReason =
    settings.task === 'video'
      ? 'Nothing to run. Pick what to fix, or turn on De-flicker, Frames or Clean up audio.'
      : paintOnlyWork
        ? 'Nothing to run. Paint over the marks first, or pick another fix.'
        : 'Nothing to run. Pick what to fix, or choose a larger size.';

  const plan = resolvePlan(snapshot, settings, {
    usingTemporalVideo,
    selectedVideoModel,
    editModel,
    editAddon,
    hasAudio: media.has_audio,
    maskedSteps,
    features,
    stepModels: snapshot.edit.step_models ?? [],
    sourceSizes: [[media.width, media.height]],
  });

  const compatibleModels = modelsForTask(snapshot, settings.task, videoTask);
  const selectedModel = compatibleModels.find((m) => m.model_id === settings.selected_model_id);
  const editInstructionReady = (opts?.editPrompt ?? 'Enhance lighting').trim().length > 0;
  const editReady =
    settings.task !== 'edit' ||
    (!editBlockReason &&
      Boolean(editModel?.installed) &&
      (editSpeedNow !== 'lightning' || Boolean(editAddon?.installed)) &&
      editInstructionReady);

  const modelReady =
    settings.task === 'edit'
      ? editReady
      : noRestoreModel
        ? hasVideoOnlyWork || hasStepWork
        : usingTemporalVideo
          ? !temporalUnavailableReason && Boolean(selectedVideoModel?.installed)
          : chosenPhoto
            ? !photoModelReason && chosenPhoto.installed
            : Boolean(selectedModel?.installed);

  const fixesReady =
    imageFixes.every((selection) => {
      const model = snapshot.catalog.models.find((entry) => entry.model_id === selection.model_id);
      return Boolean(model?.installed && fitsFix(model, selection.fix));
    }) &&
    (!restoring ||
      imageFixes.length === 0 ||
      imageFixes.at(-1)?.model_id === settings.selected_model_id);

  const interpolationStage = plan.find((stage) => stage.kind === 'interpolate');
  const interpolationReady = !interpolationStage || interpolationStage.installed;
  const audioStage = plan.find((stage) => stage.kind === 'audio_denoise');
  const audioReady = !audioStage || audioStage.installed;
  const stepsReady = stepStagesReady(plan);

  const savedFormat = outputFormatKeepingAlpha(
    activeStepsForPhoto.map((s) => s.selection),
    settings.output_format,
  );
  const sizeProblem = targetSizeProblemFor(
    settings.task === 'upscale' && !restoring ? settings.target_size : null,
    '',
    savedFormat,
    [media],
    settings.task,
    restoring,
    settings.output_scale,
  );

  const canStart =
    !sizeProblem &&
    !hasNothingToRun &&
    !temporalUnavailableReason &&
    !photoModelReason &&
    !hdrBlockReason &&
    !videoFormatBlockReason &&
    !editBlockReason &&
    modelReady &&
    fixesReady &&
    interpolationReady &&
    audioReady &&
    stepsReady;

  if (!canStart) {
    const head = headBlockReason({
      snapshot,
      movingModels: false,
      anyDownloadBlockingStart: false,
      planState: { status: 'ready', stages: plan },
      settings,
    });
    const tail = tailBlockReason({
      editBlockReason:
        editBlockReason || temporalUnavailableReason || photoModelReason || hdrBlockReason,
      editReferenceReason: '',
      videoFormatBlockReason,
      settings,
      editInstructionReady,
      modelReady,
      fixesReady,
      interpolationReady,
      stepsReady,
    });
    const reason = startBlockReason({
      headBlockReason: head,
      queueSelection: [media],
      hasNothingToRun,
      settings,
      hasReadableTaskMedia: true,
      selectedMedia: media,
      nothingToRunReason,
      unreadableTaskMedia: [],
      unreadyMedia: undefined,
      scopeHint: '',
      sizeProblemQueue: sizeProblem,
      tailBlockReason: tail,
    });
    return { status: 'refused', reason };
  }

  const startInput = buildStartInput(settings, {
    mediaIds: [media.id],
    task: settings.task,
    batchMode: false,
    hasAudio: media.has_audio ?? true,
    capabilities: snapshot.capabilities,
  });

  return {
    status: 'runnable',
    plan,
    startInput,
    settings,
    snapshot,
    usingTemporalVideo,
    preservingHdr,
  };
}

/** Assert that a refusal reason is a plain, complete pre-Start sentence. */
function assertPlainRefusalSentence(reason: string, context: string): void {
  expect(
    reason.trim().length,
    `${context}: refusal reason must be non-empty`,
  ).toBeGreaterThanOrEqual(10);
  expect(reason, `${context}: refusal must not leak raw JS values`).not.toMatch(
    /\bundefined\b|\bnull\b|\bNaN\b|\[object Object\]/,
  );
  expect(reason.trim(), `${context}: refusal must end with punctuation`).toMatch(/[.!?]$/);
}

/** Collect every coming-soon model ID in a snapshot across all catalogs. */
function allComingSoonIds(snapshot: AppSnapshot): Set<string> {
  const ids = new Set<string>();
  const add = (entries?: readonly { model_id: string; availability?: string }[]) => {
    for (const entry of entries ?? []) {
      if (isComingSoon(entry as Parameters<typeof isComingSoon>[0])) ids.add(entry.model_id);
    }
  };
  add(snapshot.catalog.models);
  add(snapshot.catalog.video_models);
  add(snapshot.catalog.interpolation_models);
  add(snapshot.catalog.audio_models);
  add(snapshot.catalog.photo_models);
  add(snapshot.catalog.step_downloads);
  add(snapshot.edit.models);
  add(snapshot.edit.addons);
  add(snapshot.edit.step_models);
  return ids;
}

/** Assert that a runnable outcome satisfies every F1 "offered means it runs" invariant. */
function assertRunnablePlanIsValid(
  outcome: Extract<GatingOutcome, { status: 'runnable' }>,
  context: string,
): void {
  const { plan, startInput, settings, snapshot, usingTemporalVideo, preservingHdr } = outcome;
  const comingSoonIds = allComingSoonIds(snapshot);

  expect(plan.length, `${context}: runnable plan must contain at least one stage`).toBeGreaterThan(
    0,
  );
  for (const stage of plan) {
    expect(stage.missing, `${context}: runnable plan stage "${stage.label}" is missing`).not.toBe(
      true,
    );
    for (const target of stageTargets(stage)) {
      expect(
        isComingSoon(target),
        `${context}: runnable plan stage "${stage.label}" picked coming-soon stand-in "${target.model_id}"`,
      ).toBe(false);
    }
  }

  // Start input must never carry a coming-soon stand-in id.
  expect(comingSoonIds.has(startInput.model_id), `${context}: model_id is coming_soon`).toBe(false);
  expect(
    comingSoonIds.has(startInput.video_model_id),
    `${context}: video_model_id is coming_soon`,
  ).toBe(false);
  expect(
    comingSoonIds.has(startInput.video_audio_model ?? ''),
    `${context}: video_audio_model is coming_soon`,
  ).toBe(false);
  for (const fix of startInput.fix_stages) {
    expect(comingSoonIds.has(fix.model_id), `${context}: fix ${fix.fix} is coming_soon`).toBe(
      false,
    );
  }
  for (const step of startInput.step_stages ?? []) {
    if (step.model_id) {
      expect(comingSoonIds.has(step.model_id), `${context}: step ${step.step} is coming_soon`).toBe(
        false,
      );
    }
    const paramError = validateStageParams(step.step, step.params);
    expect(paramError, `${context}: invalid params for step ${step.step}`).toBeNull();
  }

  // Device must exist on the machine.
  expect(
    snapshot.capabilities.devices.some((d) => d.id === startInput.device),
    `${context}: device "${startInput.device}" is not listed`,
  ).toBe(true);

  // Alpha-setting steps must write into an alpha-capable format.
  const setsAlpha = (startInput.step_stages ?? []).some(
    (s) => STEPS.find((def) => def.id === s.step)?.output_alpha === true,
  );
  if (setsAlpha) {
    expect(
      ['png', 'tif', 'webp'],
      `${context}: alpha-setting step saved into non-alpha format "${startInput.output_format}"`,
    ).toContain(startInput.output_format);
  }

  // DNG always saves at 16-bit.
  if (settings.output_format === 'dng' || startInput.output_format === 'dng') {
    expect(startInput.output_bit_depth, `${context}: DNG must write 16-bit`).toBe(16);
  }

  // Video output invariants (guards 0.7.0 regressions like PNG16 sequence + interpolation).
  if (settings.task === 'video') {
    const isSequence =
      startInput.video_container === 'sequence' ||
      startInput.video_codec === 'png16' ||
      startInput.video_codec === 'tiff16';
    const isHighDepth =
      isSequence || startInput.video_bit_depth === 10 || startInput.video_codec === 'prores_hq';

    if (isSequence) {
      expect(preservingHdr, `${context}: image sequence cannot preserve HDR`).toBe(false);
    }
    if (isHighDepth && !usingTemporalVideo && !preservingHdr) {
      expect(startInput.deflicker, `${context}: high-depth output cannot run deflicker`).toBe(
        false,
      );
      expect(
        startInput.video_interpolation,
        `${context}: high-depth output cannot run interpolation`,
      ).toBe('off');
      expect(
        startInput.fix_stages.some((f) => f.fix === 'colour'),
        `${context}: high-depth output cannot run 8-bit Colour fix`,
      ).toBe(false);
      expect(
        (startInput.step_stages ?? []).some((s) => s.step === 'temporal_denoise'),
        `${context}: high-depth output cannot run 8-bit temporal_denoise`,
      ).toBe(false);
    }
    if (startInput.video_codec === 'h264' || startInput.video_codec === 'prores') {
      expect(
        startInput.video_bit_depth,
        `${context}: ${startInput.video_codec} must be 8-bit`,
      ).toBe(8);
    }
    if (slowMotionApplies(settings, usingTemporalVideo)) {
      expect(
        startInput.video_clean_audio,
        `${context}: slow motion drops audio and cannot plan audio cleanup`,
      ).toBe(false);
    }
    const hasSdrToHdrStep = (startInput.step_stages ?? []).some((s) => s.step === 'sdr_to_hdr');
    if (hasSdrToHdrStep && !preservingHdr) {
      expect(
        sdrOnlyFormat(
          startInput.video_codec as VideoCodec,
          startInput.video_container as UiSettings['video_container'],
        ),
        `${context}: SDR-to-HDR must never run with an SDR-only format`,
      ).toBe(false);
    }
    expect(
      exportNeedsExternalFFmpeg(settings, snapshot.capabilities),
      `${context}: runnable video job must not require missing FFmpeg`,
    ).toBe(false);
  }

  // Edit task must have an editing GPU.
  if (settings.task === 'edit') {
    expect(
      editDevice(snapshot.capabilities, settings),
      `${context}: runnable edit must have a supported GPU`,
    ).toBeDefined();
  }
}

describe('F1: offered means it runs (pairwise setting enumeration)', () => {
  const pairwiseCases = generateAllPairs<PairwiseCase>(FACTOR_DOMAINS);

  it('covers 100% of value pairs across all 9 setting dimensions deterministically', () => {
    const keys = Object.keys(FACTOR_DOMAINS) as (keyof PairwiseCase)[];
    let totalPairs = 0;
    for (let i = 0; i < keys.length; i += 1) {
      for (let j = i + 1; j < keys.length; j += 1) {
        for (const a of FACTOR_DOMAINS[keys[i]]) {
          for (const b of FACTOR_DOMAINS[keys[j]]) {
            totalPairs += 1;
            const covered = pairwiseCases.some((c) => c[keys[i]] === a && c[keys[j]] === b);
            expect(
              covered,
              `missing pair (${String(keys[i])}=${String(a)}, ${String(keys[j])}=${String(b)})`,
            ).toBe(true);
          }
        }
      }
    }
    // Re-running the generator produces byte-identical cases.
    expect(generateAllPairs<PairwiseCase>(FACTOR_DOMAINS)).toEqual(pairwiseCases);
    expect(totalPairs).toBeGreaterThan(500);
    expect(pairwiseCases.length).toBeGreaterThan(80);
  });

  it('every offered pairwise combination either produces a valid runnable plan or refuses cleanly before Start', () => {
    let runnableCount = 0;
    let refusedCount = 0;
    let notOfferedCount = 0;

    for (let index = 0; index < pairwiseCases.length; index += 1) {
      const spec = pairwiseCases[index];
      const tag = `case[${index}] ${spec.task}/${spec.content}/${String(spec.scale)}/${spec.format}/${spec.photo_bit_depth}b/fix=${spec.fix_stages}/step=${spec.step_stages}/vid=${spec.video_options}/dev=${spec.device}`;
      const outcome = evaluateOfferedCombination(spec);

      if (outcome.status === 'not_offered') {
        notOfferedCount += 1;
        expect(outcome.why.length).toBeGreaterThan(0);
      } else if (outcome.status === 'refused') {
        refusedCount += 1;
        assertPlainRefusalSentence(outcome.reason, tag);
      } else {
        runnableCount += 1;
        assertRunnablePlanIsValid(outcome, tag);
      }
    }

    // Ensure all three branches are genuinely exercised by the covering array.
    expect(runnableCount).toBeGreaterThan(30);
    expect(refusedCount).toBeGreaterThan(20);
    expect(notOfferedCount).toBeGreaterThan(5);
  });

  it('refuses impossible video high-depth and sequence combinations before Start (0.7.0 guards)', () => {
    const badVideoCases: { label: string; spec: PairwiseCase; expectedFragment: RegExp }[] = [
      {
        label: 'PNG16 sequence + interpolation',
        spec: {
          task: 'video',
          content: 'photo',
          scale: 2,
          format: 'png',
          photo_bit_depth: 8,
          fix_stages: 'none',
          step_stages: 'none',
          video_options: 'fbf_seq_png16_interp',
          device: 'macos_mps_16g',
        },
        expectedFragment: /added frames.*8-bit/i,
      },
      {
        label: 'TIFF16 sequence + HDR preserve',
        spec: {
          task: 'video',
          content: 'photo',
          scale: 2,
          format: 'png',
          photo_bit_depth: 8,
          fix_stages: 'none',
          step_stages: 'none',
          video_options: 'fbf_seq_tiff16_hdr',
          device: 'macos_mps_16g',
        },
        expectedFragment: /Image sequence export supports SDR only/i,
      },
      {
        label: '10-bit video + De-flicker',
        spec: {
          task: 'video',
          content: 'photo',
          scale: 2,
          format: 'png',
          photo_bit_depth: 8,
          fix_stages: 'none',
          step_stages: 'none',
          video_options: 'fbf_deflicker_10bit',
          device: 'linux_rocm_24g',
        },
        expectedFragment: /De-flicker.*8-bit/i,
      },
      {
        label: '10-bit video + 8-bit Colour fix',
        spec: {
          task: 'video',
          content: 'film',
          scale: 2,
          format: 'png',
          photo_bit_depth: 8,
          fix_stages: 'colour',
          step_stages: 'none',
          video_options: 'fbf_mkv_ffv1_10',
          device: 'windows_cuda_12g',
        },
        expectedFragment: /Colour.*8-bit/i,
      },
      {
        label: '10-bit H.264',
        spec: {
          task: 'video',
          content: 'photo',
          scale: 2,
          format: 'png',
          photo_bit_depth: 8,
          fix_stages: 'none',
          step_stages: 'none',
          video_options: 'fbf_mp4_h264_10',
          device: 'macos_mps_16g',
        },
        expectedFragment: /H\.264 is written in 8-bit/i,
      },
      {
        label: 'PNG16 sequence + temporal denoise',
        spec: {
          task: 'video',
          content: 'old_video',
          scale: 2,
          format: 'png',
          photo_bit_depth: 8,
          fix_stages: 'none',
          step_stages: 'temporal_denoise',
          video_options: 'fbf_seq_png16',
          device: 'linux_rocm_24g',
        },
        expectedFragment: /Temporal denoise.*8-bit/i,
      },
      {
        label: 'Temporal FlashVSR on DirectML',
        spec: {
          task: 'video',
          content: 'photo',
          scale: 2,
          format: 'png',
          photo_bit_depth: 8,
          fix_stages: 'none',
          step_stages: 'none',
          video_options: 'temporal_flashvsr',
          device: 'windows_directml_8g',
        },
        expectedFragment: /FlashVSR/i,
      },
      {
        label: 'Edit on CPU-only machine',
        spec: {
          task: 'edit',
          content: 'photo',
          scale: 1,
          format: 'png',
          photo_bit_depth: 8,
          fix_stages: 'none',
          step_stages: 'none',
          video_options: 'fbf_mp4_av1_8',
          device: 'cpu_only_16g',
        },
        expectedFragment: /Editing needs Apple Silicon or a CUDA\/ROCm GPU/i,
      },
    ];

    for (const entry of badVideoCases) {
      const outcome = evaluateOfferedCombination(entry.spec);
      expect(outcome.status, `${entry.label} must be refused before Start`).toBe('refused');
      if (outcome.status === 'refused') {
        assertPlainRefusalSentence(outcome.reason, entry.label);
        expect(outcome.reason, `${entry.label} reason`).toMatch(entry.expectedFragment);
      }
    }
  });

  it('containerPatch and codecPatch always move to a compatible container/codec/bit-depth triple', () => {
    const containers = ['mp4', 'mkv', 'mov', 'sequence'] as const;
    const codecs: VideoCodec[] = [
      'auto',
      'av1',
      'vp9',
      'ffv1',
      'h264',
      'hevc',
      'prores',
      'prores_hq',
      'png16',
      'tiff16',
    ];
    for (const profile of Object.values(DEVICE_PROFILES)) {
      const snapshot = makeSnapshotForProfile(profile);
      for (const targetContainer of containers) {
        const holds = codecsForContainer(
          targetContainer,
          snapshot.capabilities,
          snapshot.settings.external_ffmpeg_path,
        );
        for (const startCodec of codecs) {
          const patch = containerPatch(targetContainer, startCodec, holds);
          const nextCodec = (patch.video_codec ?? startCodec) as VideoCodec;
          if (targetContainer === 'sequence') {
            expect(['png16', 'tiff16']).toContain(nextCodec);
          } else if (targetContainer === 'mov') {
            expect(['hevc', 'prores', 'prores_hq']).toContain(nextCodec);
          } else {
            expect(['prores', 'prores_hq', 'png16', 'tiff16']).not.toContain(nextCodec);
          }
        }
      }
      for (const targetCodec of codecs) {
        for (const bitDepth of [8, 10] as const) {
          const patch = codecPatch(targetCodec, bitDepth);
          const finalDepth = patch.video_bit_depth ?? bitDepth;
          if (targetCodec === 'h264' || targetCodec === 'prores') {
            expect(finalDepth).toBe(8);
          }
          if (targetCodec === 'ffv1') expect(patch.video_container).toBe('mkv');
          if (targetCodec === 'prores' || targetCodec === 'prores_hq') {
            expect(patch.video_container).toBe('mov');
          }
          if (targetCodec === 'png16' || targetCodec === 'tiff16') {
            expect(patch.video_container).toBe('sequence');
          }
          const hdrMoved = hdrPatch(
            { ...snapshot.settings, video_codec: targetCodec, video_container: 'mp4' },
            'pq',
            50,
          );
          if (sdrOnlyFormat(targetCodec, 'mp4')) {
            expect(hdrMoved.video_codec).toBe('auto');
            expect(hdrMoved.video_container).toBe('mp4');
          }
        }
      }
    }
  });

  it('never picks or retains a coming-soon stand-in across any catalog slot', () => {
    const snapshot = makeSnapshotForProfile(DEVICE_PROFILES.macos_mps_16g);
    const comingSoonModel = snapshot.catalog.models.find(isComingSoon);
    const comingSoonVideo = snapshot.catalog.video_models.find(isComingSoon);
    const comingSoonAudio = (snapshot.catalog.audio_models ?? []).find(isComingSoon);
    const comingSoonEdit = snapshot.edit.models.find(isComingSoon);

    expect(comingSoonModel).toBeDefined();
    expect(comingSoonVideo).toBeDefined();
    expect(comingSoonAudio).toBeDefined();
    expect(comingSoonEdit).toBeDefined();

    const poisoned: UiSettings = {
      ...snapshot.settings,
      task: 'video',
      selected_model_id: comingSoonModel!.model_id,
      selected_video_model_id: comingSoonVideo!.model_id,
      video_audio_model: comingSoonAudio!.model_id,
      edit_model_id: comingSoonEdit!.model_id,
      fix_stages: [{ fix: 'noise', model_id: comingSoonModel!.model_id }],
      step_stages: [{ step: 'remove_background', model_id: comingSoonModel!.model_id }],
      preset_pins: { 'upscale/photo/best': comingSoonModel!.model_id },
      video_clean_audio: true,
    };

    const cleaned = withStoredModels(poisoned, snapshot.catalog, snapshot.edit);
    expect(cleaned.selected_model_id).toBe('');
    expect(cleaned.selected_video_model_id).toBe('frame_by_frame');
    expect(cleaned.video_audio_model).toBe('');
    expect(cleaned.edit_model_id).toBe('');
    expect(cleaned.fix_stages[0].model_id).toBe('');
    expect(cleaned.step_stages?.[0].model_id).toBeUndefined();
    expect(cleaned.preset_pins['upscale/photo/best']).toBeUndefined();

    // Even if passed directly into resolvePlan without withStoredModels, no stand-in enters the plan.
    for (const [task, extra] of [
      ['upscale', { usingTemporalVideo: false }],
      ['video', { usingTemporalVideo: true, selectedVideoModel: comingSoonVideo }],
      ['edit', { usingTemporalVideo: false, editModel: comingSoonEdit as EditModel }],
    ] as const) {
      const stages = resolvePlan(snapshot, { ...poisoned, task }, extra);
      for (const stage of stages) {
        for (const target of stageTargets(stage)) {
          expect(isComingSoon(target)).toBe(false);
        }
      }
    }
  });

  it('photo bundles are either runnable or refused cleanly on every device profile', () => {
    for (const profile of Object.values(DEVICE_PROFILES)) {
      const snapshot = makeSnapshotForProfile(profile);
      for (const bundle of available(snapshot.catalog.photo_models ?? [])) {
        const refusal = photoModelUnavailable(
          bundle,
          snapshot.engine,
          snapshot.capabilities,
          profile.selectedDeviceId,
        );
        if (refusal) {
          assertPlainRefusalSentence(refusal.reason, `${bundle.model_id}@${profile.id}`);
          expect(refusal.tag.length).toBeGreaterThan(0);
        } else {
          // Runnable bundle must produce a valid plan stage pointing at the bundle.
          const settings: UiSettings = {
            ...snapshot.settings,
            task: 'upscale',
            selected_model_id: bundle.model_id,
            output_scale: 2,
            device_id: profile.selectedDeviceId,
          };
          const plan = resolvePlan(snapshot, settings, {
            usingTemporalVideo: false,
            features: snapshot.engine?.features ?? [],
          });
          expect(plan.some((s) => s.photoModel?.model_id === bundle.model_id)).toBe(true);
        }
      }
    }
  });

  it('RAW photo enables DNG and enforces 16-bit output when offered', () => {
    const outcome = evaluateOfferedCombination(
      {
        task: 'upscale',
        content: 'photo',
        scale: 2,
        format: 'dng',
        photo_bit_depth: 8,
        fix_stages: 'none',
        step_stages: 'none',
        video_options: 'fbf_mp4_av1_8',
        device: 'macos_mps_16g',
      },
      { rawPhoto: true },
    );
    expect(outcome.status).toBe('runnable');
    if (outcome.status === 'runnable') {
      assertRunnablePlanIsValid(outcome, 'raw-dng');
      expect(outcome.startInput.output_format).toBe('dng');
      expect(outcome.startInput.output_bit_depth).toBe(16);
    }
  });
});
