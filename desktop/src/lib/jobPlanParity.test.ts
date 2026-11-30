import fs from 'node:fs';
import path from 'node:path';
import { describe, expect, it } from 'vitest';
import type { HostPlanStage } from './api';
import { demoSnapshot } from './demo';
import { toHostStage } from './jobPlanClient';
import { withListedDevice } from './neuralEngine';
import { resolvePlan } from './plan';
import { buildStartInput } from './startInput';
import { STEPS, type StepDefinition } from './steps';
import type {
  CapabilityInfo,
  CatalogModel,
  FixKind,
  FixStageSelection,
  InterpolationOrder,
  InterpolationTarget,
  StartBatchInput,
  TargetSizeSetting,
  TaskKind,
  UiSettings,
} from './types';

type FixKindNoFace = Exclude<FixKind, 'faces'>;

interface ParityCase {
  id: string;
  installed_ids: string[];
  /** Steps and catalog models that exist only in this case. */
  extra_steps?: StepDefinition[];
  extra_models?: CatalogModel[];
  capabilities: CapabilityInfo;
  settings: UiSettings;
  options: {
    using_temporal_video: boolean;
    selected_video_model_id: string | null;
    edit_model_id: string | null;
    /** The speed add-on Quick would use; left out of a case that names none. */
    edit_addon_id?: string;
    has_audio: boolean | null;
    /** Left out of a case that names none. */
    masked_steps?: string[];
    /** The engine's features; left out of a case that names none. */
    features?: string[];
    /** The pixels of the photos the plan is for; left out of a case that names none. */
    source_sizes?: [number, number][];
  };
  start_request: {
    media_ids: string[];
    task: TaskKind | '';
    batch_mode: boolean;
    recipe_name: string;
  };
  expected_plan: HostPlanStage[];
  expected_start_input: StartBatchInput;
}

const FIXTURE_PATH = path.resolve(__dirname, '../../src-tauri/tests/fixtures/job_plan_cases.json');

const ALL_FIXES: FixKindNoFace[] = ['noise', 'jpeg', 'blur', 'colour'];

const DEFAULT_FIX_MODELS: Record<FixKindNoFace, string> = {
  noise: 'denoise_realplksr_1x',
  jpeg: 'fbcnn_color',
  blur: 'nafnet_gopro_deblur',
  colour: 'ddcolor_modelscope',
};

const ALT_FIX_MODELS: Record<FixKindNoFace, string> = {
  noise: 'scunet_color_real_psnr',
  jpeg: 'fbcnn_color',
  blur: 'nafnet_gopro_deblur',
  colour: 'ddcolor_modelscope',
};

function makeCapabilities(deviceIds: string[]): CapabilityInfo {
  const base = demoSnapshot().capabilities;
  return {
    ...base,
    devices: deviceIds.map((id) => ({
      id,
      type: id === 'cpu' ? 'cpu' : id.startsWith('cuda') ? 'cuda' : 'mps',
      name: id.toUpperCase(),
      total_memory: 16 * 1024 ** 3,
      free_memory: 12 * 1024 ** 3,
      supports_fp16: id !== 'cpu',
      is_integrated: id === 'mps',
      recommended_tile_sizes: [64, 128, 256],
      neural_engine: id === 'mps',
    })),
  };
}

function makeCase(
  id: string,
  spec: {
    settingsPatch: Partial<UiSettings>;
    installedIds?: string[];
    deviceIds?: string[];
    usingTemporalVideo?: boolean;
    selectedVideoModelId?: string | null;
    editModelId?: string | null;
    editAddonId?: string;
    hasAudio?: boolean | null;
    maskedSteps?: string[];
    features?: string[];
    sourceSizes?: [number, number][];
    mediaIds?: string[];
    batchMode?: boolean;
    recipeName?: string;
    extraSteps?: StepDefinition[];
    extraModels?: CatalogModel[];
  },
): ParityCase {
  const shared = demoSnapshot();
  const extraModels = (spec.extraModels ?? []).map((model) => structuredClone(model));
  const snapshot =
    extraModels.length > 0
      ? {
          ...shared,
          catalog: { ...shared.catalog, models: [...shared.catalog.models, ...extraModels] },
        }
      : shared;
  const steps = spec.extraSteps ? [...STEPS, ...spec.extraSteps] : undefined;
  const installedIds = [...new Set(spec.installedIds ?? [])].sort();
  const installedSet = new Set(installedIds);

  for (const model of [...snapshot.catalog.models, ...(snapshot.catalog.step_downloads ?? [])]) {
    model.installed = installedSet.has(model.model_id);
  }
  for (const model of [
    ...snapshot.catalog.video_models,
    ...snapshot.catalog.interpolation_models,
    ...(snapshot.catalog.audio_models ?? []),
    ...(snapshot.catalog.photo_models ?? []),
  ]) {
    model.installed = installedSet.has(model.model_id);
  }
  for (const model of [
    ...snapshot.edit.models,
    ...(snapshot.edit.addons ?? []),
    ...(snapshot.edit.step_models ?? []),
  ]) {
    model.installed = installedSet.has(model.model_id);
  }

  const capabilities = makeCapabilities(spec.deviceIds ?? ['cpu', 'mps']);
  const settings: UiSettings = {
    ...snapshot.settings,
    ...spec.settingsPatch,
  };
  const effectiveSettings = withListedDevice(settings, capabilities);

  const usingTemporalVideo = spec.usingTemporalVideo ?? false;
  const selectedVideoModelId = spec.selectedVideoModelId ?? null;
  const editModelId = spec.editModelId ?? null;
  const hasAudio = spec.hasAudio === undefined ? null : spec.hasAudio;
  const maskedSteps = spec.maskedSteps ?? [];
  const features = spec.features ?? [];
  const sourceSizes = spec.sourceSizes ?? [];

  const selectedVideoModel = selectedVideoModelId
    ? snapshot.catalog.video_models.find((m) => m.model_id === selectedVideoModelId)
    : undefined;
  const editModel = editModelId
    ? snapshot.edit.models.find((m) => m.model_id === editModelId)
    : undefined;
  const editAddon = spec.editAddonId
    ? snapshot.edit.addons?.find((m) => m.model_id === spec.editAddonId)
    : undefined;

  const plan = resolvePlan(snapshot, effectiveSettings, {
    usingTemporalVideo,
    selectedVideoModel,
    editModel,
    editAddon,
    hasAudio: hasAudio === null ? undefined : hasAudio,
    maskedSteps,
    features,
    sourceSizes,
    stepModels: snapshot.edit.step_models ?? [],
    steps,
  });

  const mediaIds = spec.mediaIds ?? ['media-1'];
  const batchMode = spec.batchMode ?? false;
  const recipeName = spec.recipeName ?? '';
  const startInput = buildStartInput(settings, {
    mediaIds,
    task: effectiveSettings.task,
    batchMode,
    hasAudio: hasAudio === null ? true : hasAudio,
    recipeName,
    capabilities,
    steps,
  });

  return {
    id,
    installed_ids: installedIds,
    ...(spec.extraSteps ? { extra_steps: spec.extraSteps } : {}),
    ...(extraModels.length > 0 ? { extra_models: extraModels } : {}),
    capabilities,
    settings,
    options: {
      using_temporal_video: usingTemporalVideo,
      selected_video_model_id: selectedVideoModelId,
      edit_model_id: editModelId,
      ...(spec.editAddonId ? { edit_addon_id: spec.editAddonId } : {}),
      has_audio: hasAudio,
      ...(maskedSteps.length > 0 ? { masked_steps: maskedSteps } : {}),
      ...(features.length > 0 ? { features } : {}),
      ...(sourceSizes.length > 0 ? { source_sizes: sourceSizes } : {}),
    },
    start_request: {
      media_ids: mediaIds,
      task: settings.task,
      batch_mode: batchMode,
      recipe_name: recipeName,
    },
    expected_plan: plan.map(toHostStage),
    expected_start_input: startInput,
  };
}

function buildCorpus(): ParityCase[] {
  const cases: ParityCase[] = [];
  let index = 0;
  const push = (tag: string, spec: Parameters<typeof makeCase>[1]) => {
    index += 1;
    cases.push(makeCase(`case-${String(index).padStart(3, '0')}-${tag}`, spec));
  };

  // 1. Image upscale: qualities x contents x single fixes x face x installed (64 cases)
  for (const quality of ['quick', 'best'] as const) {
    for (const content of ['photo', 'illustration'] as const) {
      const selectedModelId =
        content === 'photo'
          ? quality === 'quick'
            ? 'span_photo_x4'
            : 'realplksr_nomoswebphoto_x4'
          : quality === 'quick'
            ? 'realesrgan_x4plus_anime_6b'
            : 'esrgan_hfa2k_x4';
      for (const fix of ALL_FIXES) {
        for (const mainInstalled of [false, true]) {
          const fixModelId = DEFAULT_FIX_MODELS[fix];
          const installedIds = mainInstalled ? [selectedModelId, fixModelId] : [fixModelId];
          push(`upscale-${quality}-${content}-${fix}-main_${mainInstalled}`, {
            settingsPatch: {
              task: 'upscale',
              quality,
              content,
              output_scale: quality === 'quick' ? 2 : 4,
              selected_model_id: selectedModelId,
              fixes: [fix],
              fix_stages: [{ fix, model_id: fixModelId }],
            },
            installedIds,
          });
        }
      }
    }
  }

  // 2. All ordered pairs of fix kinds across upscale & denoise, with pins & missing models (72 cases)
  const fixPairs: [FixKindNoFace, FixKindNoFace][] = [];
  for (const first of ALL_FIXES) {
    for (const second of ALL_FIXES) {
      if (first !== second) fixPairs.push([first, second]);
    }
  }
  for (const [first, second] of fixPairs) {
    for (const task of ['upscale', 'denoise'] as const) {
      for (const pinFirst of [false, true]) {
        const firstModel = ALT_FIX_MODELS[first];
        const secondModel = DEFAULT_FIX_MODELS[second];
        const primaryId = task === 'denoise' ? secondModel : 'span_photo_x4';
        const presetPins: Record<string, string> = pinFirst
          ? { [`fix/${first}/best`]: firstModel }
          : {};
        push(`pair-${task}-${first}-${second}-pin_${pinFirst}`, {
          settingsPatch: {
            task,
            quality: 'best',
            selected_model_id: primaryId,
            output_scale: task === 'denoise' ? 1 : 4,
            fixes: [first, second],
            fix_stages: [
              { fix: first, model_id: firstModel },
              { fix: second, model_id: secondModel },
            ],
            preset_pins: presetPins,
          },
          installedIds: pinFirst ? [primaryId, firstModel] : [secondModel],
        });
      }
    }
  }
  // Additional 12 cases for all pairs with quick quality + one missing model on second fix
  for (const [first, second] of fixPairs) {
    push(`pair-missing-${first}-${second}`, {
      settingsPatch: {
        task: 'upscale',
        quality: 'quick',
        selected_model_id: 'localsr_quick_x4_v1',
        fixes: [first, second],
        fix_stages: [
          { fix: first, model_id: DEFAULT_FIX_MODELS[first] },
          { fix: second, model_id: 'missing_model_id' },
        ],
      },
      installedIds: [DEFAULT_FIX_MODELS[first]],
    });
  }

  // 3. Restore task ('denoise') variations: single fixes, 3 fixes, 4 fixes, custom, missing, no-fix (32 cases)
  for (const quality of ['quick', 'best', 'custom', ''] as const) {
    for (const fix of ALL_FIXES) {
      const modelId = ALT_FIX_MODELS[fix];
      push(`restore-${quality || 'empty'}-${fix}`, {
        settingsPatch: {
          task: 'denoise',
          quality,
          output_scale: 1,
          selected_model_id: modelId,
          fixes: [fix],
          fix_stages: [{ fix, model_id: modelId }],
          preset_pins: { [`fix/${fix}/best`]: modelId },
        },
        installedIds: quality === 'quick' ? [modelId] : [],
      });
    }
  }
  for (const customPath of ['', '/models/custom_restore.safetensors']) {
    for (const installed of [false, true]) {
      push(`restore-custom-${customPath ? 'set' : 'empty'}-${installed}`, {
        settingsPatch: {
          task: 'denoise',
          quality: 'custom',
          output_scale: 1,
          selected_model_id: '__custom__',
          custom_model_path: customPath,
          fix_stages: [],
          fixes: [],
        },
        installedIds: installed ? ['span_photo_x4'] : [],
      });
    }
  }
  for (const fixStages of [
    [] as FixStageSelection[],
    [{ fix: 'blur' as const, model_id: 'fbcnn_color' }], // misfit
    [{ fix: 'jpeg' as const, model_id: 'missing' }], // missing
    [
      { fix: 'blur' as const, model_id: 'nafnet_gopro_deblur' },
      { fix: 'jpeg' as const, model_id: 'fbcnn_color' },
      { fix: 'noise' as const, model_id: 'scunet_color_real_psnr' },
    ],
    [
      { fix: 'blur' as const, model_id: 'nafnet_gopro_deblur' },
      { fix: 'jpeg' as const, model_id: 'fbcnn_color' },
      { fix: 'noise' as const, model_id: 'scunet_color_real_psnr' },
      { fix: 'colour' as const, model_id: 'ddcolor_modelscope' },
    ],
  ]) {
    for (const selectedId of ['denoise_realplksr_1x', 'missing_primary']) {
      push(`restore-multi-${fixStages.length}-${selectedId}`, {
        settingsPatch: {
          task: 'denoise',
          output_scale: 1,
          selected_model_id: selectedId,
          fix_stages: fixStages,
          fixes: fixStages.map((s) => s.fix),
        },
        installedIds: ['nafnet_gopro_deblur', 'fbcnn_color'],
      });
    }
  }

  // 4. Upscale custom model, preset pins, face installed/uninstalled, batch/device fallback (36 cases)
  for (const customPath of ['', '/models/my_upscaler.pth']) {
    for (const batched of [false, true]) {
      for (const upscalerInstalled of [false, true]) {
        push(
          `upscale-custom-${customPath ? 'set' : 'empty'}-batch_${batched}_${upscalerInstalled}`,
          {
            settingsPatch: {
              task: 'upscale',
              quality: 'custom',
              selected_model_id: '__custom__',
              custom_model_path: customPath,
              output_scale: 4,
              device_id: 'cuda:0', // unlisted in ['cpu', 'mps'] -> falls back to cpu
            },
            deviceIds: ['cpu', 'mps'],
            installedIds: upscalerInstalled ? ['span_photo_x4'] : [],
            batchMode: batched,
            mediaIds: batched ? ['m1', 'm2'] : ['m1'],
            recipeName: 'Custom upscale',
          },
        );
      }
    }
  }
  const pinConfigs: Record<string, string>[] = [
    {},
    { 'upscale/photo/best': 'hat_l_x4_imagenet' },
    { 'fix/noise/best': 'scunet_color_real_psnr' },
    { 'fix/noise/quick': 'scunet_color_real_psnr' },
    { 'fix/noise/best': 'fbcnn_color' }, // invalid pin for noise
    { 'fix/jpeg/best': 'fbcnn_color', 'fix/blur/quick': 'nafnet_gopro_deblur' },
  ];
  for (const pins of pinConfigs) {
    for (const quality of ['quick', 'best'] as const) {
      for (const installed of [false, true]) {
        push(`pins-${quality}-${Object.keys(pins).length}-${installed}`, {
          settingsPatch: {
            task: 'upscale',
            quality,
            selected_model_id: 'realplksr_nomoswebphoto_x4',
            fix_stages: [
              { fix: 'noise', model_id: 'scunet_color_real_psnr' },
              { fix: 'jpeg', model_id: 'fbcnn_color' },
            ],
            fixes: ['noise', 'jpeg'],
            preset_pins: pins,
            device_id: 'mps',
          },
          deviceIds: ['mps'], // no cpu, mps listed
          installedIds: installed ? ['realplksr_nomoswebphoto_x4', 'scunet_color_real_psnr'] : [],
        });
      }
    }
  }

  // 5. Video frame-by-frame upscale: interpolation x order x clean audio x hasAudio x fixes (96 cases)
  const interpTargets: InterpolationTarget[] = ['off', 'x2', 'fps60'];
  const interpOrders: InterpolationOrder[] = ['after_upscale', 'before_upscale'];
  for (const target of interpTargets) {
    for (const order of interpOrders) {
      for (const cleanAudio of [false, true]) {
        for (const hasAudio of [true, false, null] as const) {
          for (const audioModel of ['', 'dpdfnet8_48khz_hr']) {
            for (const withFix of [false, true]) {
              if (cases.length >= 340 && target === 'off' && order === 'before_upscale') continue;
              const installedIds = withFix
                ? ['span_photo_x4', 'rife_4_26', 'deepfilternet3']
                : ['dpdfnet8_48khz_hr'];
              push(
                `video-fbf-${target}-${order}-aud_${cleanAudio}_${hasAudio}-${audioModel || 'def'}-fix_${withFix}`,
                {
                  settingsPatch: {
                    task: 'video',
                    video_task: 'upscale',
                    selected_video_model_id: 'frame_by_frame',
                    selected_model_id: 'span_photo_x4',
                    output_scale: 4,
                    deflicker: withFix,
                    video_hdr_mode: withFix ? 'tone_map' : 'preserve',
                    video_interpolation: target,
                    video_interpolation_order: order,
                    video_clean_audio: cleanAudio,
                    video_audio_model: audioModel,
                    fix_stages: withFix ? [{ fix: 'blur', model_id: 'nafnet_gopro_deblur' }] : [],
                    fixes: withFix ? ['blur'] : [],
                  },
                  installedIds,
                  hasAudio,
                  batchMode: withFix,
                  mediaIds: withFix ? ['v1', 'v2'] : ['v1'],
                },
              );
            }
          }
        }
      }
    }
  }

  // Additional interpolation targets x4 and fps120 + unknown audio model
  for (const target of ['x4', 'fps120'] as const) {
    for (const order of interpOrders) {
      push(`video-interp-${target}-${order}`, {
        settingsPatch: {
          task: 'video',
          video_task: 'upscale',
          selected_video_model_id: 'frame_by_frame',
          selected_model_id: 'span_photo_x4',
          video_interpolation: target,
          video_interpolation_order: order,
          video_clean_audio: true,
          video_audio_model: 'unknown_id',
        },
        installedIds: ['span_photo_x4'],
        hasAudio: true,
      });
    }
  }

  // Slow motion counts for x2 and x4 only, and leaves the Clean audio stage out with it
  for (const target of ['x2', 'x4', 'fps60'] as const) {
    for (const hasAudio of [true, null] as const) {
      push(`video-slow-${target}-aud_${hasAudio}`, {
        settingsPatch: {
          task: 'video',
          video_task: 'upscale',
          selected_video_model_id: 'frame_by_frame',
          selected_model_id: 'span_photo_x4',
          output_scale: 2,
          video_interpolation: target,
          video_interpolation_order: 'after_upscale',
          video_slow_motion: true,
          video_clean_audio: true,
        },
        installedIds: ['span_photo_x4', 'rife_4_26', 'deepfilternet3'],
        hasAudio,
      });
    }
  }

  // 6. Video temporal (SeedVR2 / FlashVSR): target_resolution, fixes ignored, interp ignored, audio kept (24 cases)
  for (const videoModelId of ['flashvsr_v11', 'seedvr2_3b']) {
    for (const targetRes of [0, 720]) {
      for (const cleanAudio of [false, true]) {
        for (const hasAudio of [true, false]) {
          for (const installed of [false, true]) {
            if (videoModelId === 'seedvr2_3b' && targetRes === 720 && cleanAudio && !installed) {
              continue;
            }
            push(
              `video-temporal-${videoModelId}-res_${targetRes}-aud_${cleanAudio}_${hasAudio}-${installed}`,
              {
                settingsPatch: {
                  task: 'video',
                  video_task: 'upscale',
                  selected_video_model_id: videoModelId,
                  selected_model_id: 'span_photo_x4',
                  output_scale: 4,
                  video_target_resolution: targetRes,
                  deflicker: true,
                  video_hdr_mode: 'preserve',
                  video_interpolation: 'fps60',
                  video_interpolation_order: 'before_upscale',
                  video_clean_audio: cleanAudio,
                  fix_stages: [{ fix: 'jpeg', model_id: 'fbcnn_color' }],
                  fixes: ['jpeg'],
                },
                installedIds: installed ? [videoModelId, 'deepfilternet3'] : [],
                usingTemporalVideo: true,
                selectedVideoModelId: videoModelId,
                hasAudio,
              },
            );
          }
        }
      }
    }
  }

  // 7. Video restore ('video' + video_task: 'denoise'): with fixes, without fixes, custom, interp, audio (24 cases)
  for (const fixMode of ['none', 'single', 'pair', 'custom', 'missing'] as const) {
    for (const cleanAudio of [false, true]) {
      for (const target of ['off', 'x2'] as const) {
        const fixStages: FixStageSelection[] =
          fixMode === 'none' || fixMode === 'custom'
            ? []
            : fixMode === 'single'
              ? [{ fix: 'colour', model_id: 'ddcolor_modelscope' }]
              : fixMode === 'missing'
                ? [{ fix: 'noise', model_id: 'missing' }]
                : [
                    { fix: 'jpeg', model_id: 'fbcnn_color' },
                    { fix: 'noise', model_id: 'scunet_color_real_psnr' },
                  ];
        push(`video-restore-${fixMode}-aud_${cleanAudio}-${target}`, {
          settingsPatch: {
            task: 'video',
            video_task: 'denoise',
            selected_video_model_id: 'flashvsr_v11', // restoring overrides temporal to false
            selected_model_id:
              fixMode === 'custom'
                ? '__custom__'
                : fixMode === 'single'
                  ? 'ddcolor_modelscope'
                  : 'scunet_color_real_psnr',
            custom_model_path: fixMode === 'custom' ? '/models/vid_fix.safetensors' : '',
            output_scale: 1,
            deflicker: true,
            video_interpolation: target,
            video_clean_audio: cleanAudio,
            fix_stages: fixStages,
            fixes: fixStages.map((s) => s.fix),
          },
          installedIds: ['ddcolor_modelscope', 'fbcnn_color'],
          usingTemporalVideo: false,
          hasAudio: true,
        });
      }
    }
  }

  // 8. Edit task & empty task (16 cases)
  for (const editModelId of ['qwen_edit_2511_q4_k_m', 'flux2_klein_4b_q4_0', null]) {
    for (const installed of [false, true]) {
      if (editModelId === null && installed) continue;
      push(`edit-${editModelId ?? 'none'}-inst_${installed}`, {
        settingsPatch: {
          task: 'edit',
          edit_model_id: editModelId ?? '',
          fix_stages: [{ fix: 'noise', model_id: 'scunet_color_real_psnr' }],
          fixes: ['noise'],
          video_clean_audio: true,
          video_interpolation: 'x2',
        },
        installedIds: installed && editModelId ? [editModelId] : [],
        editModelId,
      });
    }
  }
  // 8b. Quick: the saved quality, or the default rule, adds the Lightning stage (12 cases)
  for (const speed of [undefined, 'lightning', 'full'] as const) {
    for (const [modelInstalled, addonInstalled] of [
      [false, false],
      [true, false],
      [true, true],
      [false, true],
    ]) {
      const installedIds = [
        ...(modelInstalled ? ['qwen_edit_2511_q2_k'] : []),
        ...(addonInstalled ? ['qwen_edit_2511_lightning_4step'] : []),
      ];
      push(`edit-quick-${speed ?? 'unset'}-model_${modelInstalled}-addon_${addonInstalled}`, {
        settingsPatch: {
          task: 'edit',
          edit_model_id: 'qwen_edit_2511_q2_k',
          ...(speed ? { edit_speed: speed } : {}),
        },
        installedIds,
        editModelId: 'qwen_edit_2511_q2_k',
        editAddonId: 'qwen_edit_2511_lightning_4step',
      });
    }
  }
  push('empty-task', {
    settingsPatch: {
      task: '',
      selected_model_id: '',
      fix_stages: [{ fix: 'noise', model_id: 'scunet_color_real_psnr' }],
    },
    installedIds: [],
  });

  // 9. Extra colour/purpose fallback and video-only edge cases
  push('upscale-colorize-restore-fallback', {
    settingsPatch: {
      task: 'denoise',
      selected_model_id: 'ddcolor_modelscope',
      fix_stages: [],
      fixes: [],
    },
    installedIds: ['ddcolor_modelscope'],
  });

  // 10. Step stages added by id: photos run them, video, temporal models and Edit leave them out
  const grain = { step: 'grain', params: { strength: 40, seed: 7 } };
  const maskedGrain = { ...grain, mask_path: '/in/mask.png' };
  const background = { step: 'remove_background', model_id: 'birefnet_general' };
  const stepCases: [
    string,
    Partial<UiSettings>,
    (Omit<Parameters<typeof makeCase>[1], 'settingsPatch'> & { installedExtra?: string[] })?,
  ][] = [
    ['upscale', { task: 'upscale', step_stages: [grain] }],
    [
      'upscale-fix-mask',
      {
        task: 'upscale',
        fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
        fixes: ['noise'],
        step_stages: [maskedGrain],
      },
    ],
    [
      'upscale-unknown-step',
      { task: 'upscale', step_stages: [{ step: 'tool_from_a_newer_version' }, grain] },
    ],
    [
      'restore',
      {
        task: 'denoise',
        selected_model_id: 'denoise_realplksr_1x',
        output_scale: 1,
        fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
        fixes: ['noise'],
        step_stages: [grain],
      },
    ],
    [
      'video-frame-by-frame',
      { task: 'video', selected_video_model_id: 'frame_by_frame', step_stages: [grain] },
    ],
    [
      'video-temporal',
      { task: 'video', selected_video_model_id: 'seedvr2_3b', step_stages: [grain] },
      { usingTemporalVideo: true, selectedVideoModelId: 'seedvr2_3b' },
    ],
    ['edit', { task: 'edit', step_stages: [grain] }, { editModelId: null }],
    ['background-missing', { task: 'upscale', output_format: 'jpg', step_stages: [background] }],
    [
      'background-installed-tif',
      { task: 'upscale', output_format: 'tif', step_stages: [background, grain] },
      { installedExtra: ['birefnet_general'] },
    ],
    [
      'background-restore-alone',
      {
        task: 'denoise',
        selected_model_id: '',
        output_scale: 1,
        fix_stages: [],
        fixes: [],
        step_stages: [background],
      },
      { installedExtra: ['birefnet_general'] },
    ],
    [
      'background-and-deinterlace-on-a-photo',
      { task: 'upscale', step_stages: [{ step: 'deinterlace', params: {} }, background] },
    ],
    [
      'deinterlace-video-before-interpolation',
      {
        task: 'video',
        selected_video_model_id: 'frame_by_frame',
        video_interpolation: 'x2',
        video_interpolation_order: 'before_upscale',
        step_stages: [{ step: 'deinterlace', params: { mode: 'field', parity: 'auto' } }],
      },
    ],
    [
      'deinterlace-and-background-stored-on-a-photo',
      {
        task: 'upscale',
        step_stages: [
          { step: 'deinterlace', params: { mode: 'field', parity: 'auto' } },
          background,
        ],
      },
    ],
    [
      'stabilise-video-alone',
      {
        task: 'video',
        selected_video_model_id: 'frame_by_frame',
        output_scale: 1,
        step_stages: [{ step: 'stabilise', params: { smoothing: 'medium' } }],
      },
    ],
    [
      'deinterlace-and-stabilise-video',
      {
        task: 'video',
        selected_video_model_id: 'frame_by_frame',
        step_stages: [
          { step: 'stabilise', params: { smoothing: 'strong' } },
          { step: 'deinterlace', params: { mode: 'frame', parity: 'tff' } },
        ],
      },
    ],
    [
      'stabilise-stored-on-a-photo',
      { task: 'upscale', step_stages: [{ step: 'stabilise', params: { smoothing: 'light' } }] },
    ],
    [
      'background-video',
      { task: 'video', selected_video_model_id: 'frame_by_frame', step_stages: [background] },
    ],
  ];
  for (const [tag, patch, { installedExtra = [], ...spec } = {}] of stepCases) {
    push(`step-stages-${tag}`, {
      ...spec,
      settingsPatch: { selected_model_id: 'span_photo_x4', output_scale: 4, ...patch },
      installedIds: ['span_photo_x4', 'denoise_realplksr_1x', ...installedExtra],
    });
  }

  // 11. Steps that exist only in these cases: with a catalog model, and setting the alpha
  const base = STEPS.find((step) => step.id === 'grain')!;
  const testStep = (overrides: Partial<StepDefinition>): StepDefinition => ({
    ...base,
    media: ['image'],
    supports_mask: false,
    stage_label: '',
    required_feature: null,
    dev_only: false,
    parameters: [],
    ...overrides,
  });
  const extraSteps = [
    testStep({
      id: 'test_cutout',
      phase: 'cleanup',
      needs_model: true,
      label: 'Test cut-out',
      model_task: 'test_cutout',
      output_alpha: true,
    }),
    testStep({
      id: 'test_tone',
      phase: 'grade',
      needs_model: true,
      label: 'Test tone',
      model_task: 'test_tone',
    }),
    testStep({ id: 'test_key', phase: 'geometry', label: 'Test key', output_alpha: true }),
  ];
  const shipped = demoSnapshot().catalog.models.find(
    (model) => model.model_id === 'denoise_realplksr_1x',
  )!;
  const taskModel = (modelId: string, task: string, downloadable: boolean): CatalogModel => {
    const { availability: _, ...clone } = structuredClone(shipped);
    return {
      ...clone,
      model_id: modelId,
      name: `Test ${modelId}`,
      display_name: `Test ${modelId}`,
      filename: `${modelId}.safetensors`,
      purposes: [task],
      fixes: [],
      size_bytes: 4321,
      automated_download_allowed: downloadable,
    };
  };
  const extraModels = [
    taskModel('test_cutout_ready', 'test_cutout', true),
    taskModel('test_cutout_download', 'test_cutout', true),
    taskModel('test_cutout_manual', 'test_cutout', false),
    taskModel('test_tone_model', 'test_tone', true),
  ];
  const cutout = (modelId?: string) => ({
    step: 'test_cutout',
    ...(modelId === undefined ? {} : { model_id: modelId }),
  });
  const tone = { step: 'test_tone', model_id: 'test_tone_model' };
  const modelStepCases: [
    string,
    Partial<UiSettings>,
    Omit<Parameters<typeof makeCase>[1], 'settingsPatch'>?,
  ][] = [
    ['ready-jpg', { output_format: 'jpg', step_stages: [cutout('test_cutout_ready')] }],
    ['ready-heic', { output_format: 'heic', step_stages: [cutout('test_cutout_ready')] }],
    ['ready-tif', { output_format: 'tif', step_stages: [cutout('test_cutout_ready')] }],
    ['ready-webp', { output_format: 'webp', step_stages: [cutout('test_cutout_ready')] }],
    ['download', { output_format: 'png', step_stages: [cutout('test_cutout_download')] }],
    ['manual', { output_format: 'png', step_stages: [cutout('test_cutout_manual')] }],
    ['unchosen', { output_format: 'jpg', step_stages: [cutout()] }],
    ['unknown-model', { step_stages: [cutout('not_in_this_catalog')] }],
    ['other-task-model', { step_stages: [cutout('denoise_realplksr_1x')] }],
    [
      'key-tone',
      {
        output_format: 'jpg',
        step_stages: [{ step: 'test_key' }, tone],
      },
    ],
    ['tone-only-no-alpha', { output_format: 'jpg', step_stages: [tone] }],
    [
      'restore-step-alone',
      {
        task: 'denoise',
        selected_model_id: '',
        output_scale: 1,
        output_format: 'jpg',
        fix_stages: [],
        fixes: [],
        step_stages: [cutout('test_cutout_ready')],
      },
    ],
    [
      'restore-fix-then-tone',
      {
        task: 'denoise',
        selected_model_id: 'denoise_realplksr_1x',
        output_scale: 1,
        fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
        fixes: ['noise'],
        step_stages: [cutout('test_cutout_download'), tone],
      },
    ],
    [
      'video-frame-by-frame',
      {
        task: 'video',
        selected_video_model_id: 'frame_by_frame',
        step_stages: [cutout('test_cutout_ready')],
      },
    ],
  ];
  for (const [tag, patch, spec] of modelStepCases) {
    push(`model-steps-${tag}`, {
      ...spec,
      settingsPatch: {
        task: 'upscale',
        selected_model_id: 'span_photo_x4',
        output_scale: 4,
        ...patch,
      },
      installedIds: ['span_photo_x4', 'denoise_realplksr_1x', 'test_cutout_ready'],
      extraSteps,
      extraModels,
    });
  }

  // 9. A fix's strength changes neither the plan nor the model: each case has a twin without it.
  for (const task of ['upscale', 'denoise'] as const) {
    for (const strength of [undefined, 0.4]) {
      push(`strength-${task}-${strength ?? 'full'}`, {
        settingsPatch: {
          task,
          quality: 'best',
          selected_model_id: task === 'denoise' ? 'denoise_realplksr_1x' : 'span_photo_x4',
          output_scale: task === 'denoise' ? 1 : 4,
          fixes: ['noise'],
          fix_stages: [
            {
              fix: 'noise',
              model_id: 'denoise_realplksr_1x',
              ...(strength === undefined ? {} : { params: { strength } }),
            },
          ],
        },
        installedIds: ['span_photo_x4', 'denoise_realplksr_1x'],
      });
    }
  }

  // 12. Dust & scratches runs for a photo that has paint: the plan lists the step only then,
  // ahead of the fixes and the background; a start always carries it, and the host checks each photo.
  const repair = { step: 'repair' };
  const repairCases: [string, Partial<UiSettings>, string[]][] = [
    ['upscale-painted', { task: 'upscale', step_stages: [repair] }, ['repair']],
    ['upscale-unpainted', { task: 'upscale', step_stages: [repair] }, []],
    [
      'upscale-with-fix-and-background',
      {
        task: 'upscale',
        fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
        fixes: ['noise'],
        step_stages: [{ step: 'remove_background', model_id: 'birefnet_general' }, repair],
      },
      ['repair'],
    ],
    [
      'restore-alone-painted',
      {
        task: 'denoise',
        selected_model_id: '',
        output_scale: 1,
        fix_stages: [],
        fixes: [],
        step_stages: [repair],
      },
      ['repair'],
    ],
    [
      'restore-alone-unpainted',
      {
        task: 'denoise',
        selected_model_id: '',
        output_scale: 1,
        fix_stages: [],
        fixes: [],
        step_stages: [repair],
      },
      [],
    ],
    [
      'video',
      { task: 'video', selected_video_model_id: 'frame_by_frame', step_stages: [repair] },
      ['repair'],
    ],
  ];
  for (const [tag, patch, maskedSteps] of repairCases) {
    push(`repair-${tag}`, {
      maskedSteps,
      settingsPatch: { selected_model_id: 'span_photo_x4', output_scale: 4, ...patch },
      installedIds: ['span_photo_x4', 'denoise_realplksr_1x', 'birefnet_general'],
    });
  }
  // With the engine's `image_repair_model`, the step names MI-GAN: its download is on the plan
  // while it is missing, and nothing when it is installed or the photo has no paint.
  const withModel = ['image_repair', 'image_repair_model'];
  const modelCases: [string, Partial<UiSettings>, string[], string[]][] = [
    ['painted-missing', { task: 'upscale', step_stages: [repair] }, ['repair'], []],
    ['painted-installed', { task: 'upscale', step_stages: [repair] }, ['repair'], ['migan']],
    ['unpainted-missing', { task: 'upscale', step_stages: [repair] }, [], []],
    [
      'with-fix-and-background',
      {
        task: 'upscale',
        fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
        fixes: ['noise'],
        step_stages: [{ step: 'remove_background', model_id: 'birefnet_general' }, repair],
      },
      ['repair'],
      [],
    ],
    [
      'restore-alone-missing',
      {
        task: 'denoise',
        selected_model_id: '',
        output_scale: 1,
        fix_stages: [],
        fixes: [],
        step_stages: [repair],
      },
      ['repair'],
      [],
    ],
  ];
  for (const [tag, patch, maskedSteps, installed] of modelCases) {
    push(`repair-model-${tag}`, {
      maskedSteps,
      features: withModel,
      settingsPatch: { selected_model_id: 'span_photo_x4', output_scale: 4, ...patch },
      installedIds: ['span_photo_x4', 'denoise_realplksr_1x', 'birefnet_general', ...installed],
    });
  }
  // A catalog or engine without the model: the stage is today's.
  push('repair-model-engine-without-feature', {
    maskedSteps: ['repair'],
    features: ['image_repair'],
    settingsPatch: { task: 'upscale', selected_model_id: 'span_photo_x4', step_stages: [repair] },
    installedIds: ['span_photo_x4'],
  });

  // 13. Low light (Labs) brings its own model: its row waits for the download like a fix's; it
  // runs after Dust & scratches and before the background and the fixes, alone at Same size,
  // and never on a video.
  const lowlight = {
    step: 'lowlight',
    model_id: 'cidnet_lowlight',
    params: { lowlight_strength: 0.5 },
  };
  const lowlightCases: [string, Partial<UiSettings>, string[], string[]][] = [
    ['missing', { task: 'upscale', step_stages: [lowlight] }, [], []],
    [
      'installed',
      { task: 'upscale', step_stages: [{ ...lowlight, params: { lowlight_strength: 0.8 } }] },
      [],
      ['cidnet_lowlight'],
    ],
    [
      'with-repair-and-background',
      {
        task: 'upscale',
        fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
        fixes: ['noise'],
        step_stages: [
          { step: 'remove_background', model_id: 'birefnet_general' },
          lowlight,
          repair,
        ],
      },
      ['repair'],
      ['cidnet_lowlight'],
    ],
    [
      'restore-alone',
      {
        task: 'denoise',
        selected_model_id: '',
        output_scale: 1,
        fix_stages: [],
        fixes: [],
        step_stages: [lowlight],
      },
      [],
      [],
    ],
    [
      'video',
      { task: 'video', selected_video_model_id: 'frame_by_frame', step_stages: [lowlight] },
      [],
      ['cidnet_lowlight'],
    ],
  ];
  for (const [tag, patch, maskedSteps, installed] of lowlightCases) {
    push(`lowlight-${tag}`, {
      maskedSteps,
      features: ['image_lowlight', 'image_repair'],
      settingsPatch: { selected_model_id: 'span_photo_x4', output_scale: 4, ...patch },
      installedIds: ['span_photo_x4', 'denoise_realplksr_1x', 'birefnet_general', ...installed],
    });
  }

  // 14. Reflections (Labs) runs a bundle of the editing catalog: its row carries the size the
  // entry names as `editModel`, with the bundle's bytes while it is missing; it runs after Dust &
  // scratches and before Low light, the background and the fixes; an id the catalog lacks waits.
  const dereflect = { step: 'dereflect', model_id: 'windowseat_q3' };
  const dereflectCases: [string, Partial<UiSettings>, string[], string[]][] = [
    ['missing', { task: 'upscale', step_stages: [dereflect] }, [], []],
    ['installed', { task: 'upscale', step_stages: [dereflect] }, [], ['windowseat_q3']],
    [
      'another-size-installed',
      { task: 'upscale', step_stages: [{ step: 'dereflect', model_id: 'windowseat_q4' }] },
      [],
      ['windowseat_q2'],
    ],
    [
      'with-repair-lowlight-and-background',
      {
        task: 'upscale',
        fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
        fixes: ['noise'],
        step_stages: [
          { step: 'remove_background', model_id: 'birefnet_general' },
          lowlight,
          dereflect,
          repair,
        ],
      },
      ['repair'],
      ['windowseat_q3', 'cidnet_lowlight'],
    ],
    [
      'restore-alone',
      {
        task: 'denoise',
        selected_model_id: '',
        output_scale: 1,
        fix_stages: [],
        fixes: [],
        step_stages: [dereflect],
      },
      [],
      ['windowseat_q3'],
    ],
    [
      'unknown-size',
      { task: 'upscale', step_stages: [{ step: 'dereflect', model_id: 'cidnet_lowlight' }] },
      [],
      ['cidnet_lowlight'],
    ],
    [
      'video',
      { task: 'video', selected_video_model_id: 'frame_by_frame', step_stages: [dereflect] },
      [],
      ['windowseat_q3'],
    ],
  ];
  for (const [tag, patch, maskedSteps, installed] of dereflectCases) {
    push(`dereflect-${tag}`, {
      maskedSteps,
      features: ['image_dereflect', 'image_lowlight', 'image_repair'],
      settingsPatch: { selected_model_id: 'span_photo_x4', output_scale: 4, ...patch },
      installedIds: ['span_photo_x4', 'denoise_realplksr_1x', 'birefnet_general', ...installed],
    });
  }

  // 15. Kandinsky ImageSR (Labs), a photo bundle: its row downloads all its files; Upscale runs
  // it at every scale up to 4×, 1× included; its creativity rides the start input in Upscale
  // and nowhere else; before a fix and with Faces asked for, its row is the same.
  for (const model of ['kandinsky_imagesr_2_q8', 'kandinsky_imagesr_2_bf16']) {
    for (const installed of [false, true]) {
      for (const scale of [1, 2, 3, 4]) {
        for (const creativity of [undefined, 0, 8]) {
          push(`kandinsky-${model.slice(20)}-${installed}-x${scale}-c${creativity ?? 'none'}`, {
            settingsPatch: {
              task: 'upscale',
              selected_model_id: model,
              output_scale: scale,
              fixes: [],
              fix_stages: [],
              ...(creativity === undefined ? {} : { primary_params: { creativity } }),
            },
            installedIds: installed ? [model] : [],
            features: ['image_kandinsky_sr'],
          });
        }
      }
    }
  }
  const kandinskyCases: [string, Partial<UiSettings>, string[]][] = [
    [
      'after-noise-fix',
      {
        task: 'upscale',
        selected_model_id: 'kandinsky_imagesr_2_q8',
        output_scale: 2,
        fixes: ['noise'],
        fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
        primary_params: { creativity: 2 },
      },
      ['kandinsky_imagesr_2_q8', 'denoise_realplksr_1x'],
    ],
    [
      'restore-keeps-no-creativity',
      {
        task: 'denoise',
        selected_model_id: 'denoise_realplksr_1x',
        output_scale: 1,
        fixes: ['noise'],
        fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
        primary_params: { creativity: 2 },
      },
      ['denoise_realplksr_1x'],
    ],
    [
      'other-upscaler-carries-saved-creativity',
      {
        task: 'upscale',
        selected_model_id: 'span_photo_x4',
        output_scale: 4,
        fixes: [],
        fix_stages: [],
        primary_params: { creativity: 7 },
      },
      ['span_photo_x4'],
    ],
    [
      'video-leaves-it-out',
      {
        task: 'video',
        selected_model_id: 'span_photo_x4',
        selected_video_model_id: 'frame_by_frame',
        output_scale: 2,
        fixes: [],
        fix_stages: [],
        primary_params: { creativity: 3 },
      },
      ['span_photo_x4'],
    ],
  ];
  for (const [tag, patch, installed] of kandinskyCases) {
    push(`kandinsky-${tag}`, {
      settingsPatch: patch,
      installedIds: installed,
      features: ['image_kandinsky_sr'],
    });
  }

  // 15. Remove objects with Classic fills from the photo itself: no model row and nothing to
  // download, though the engine lists the feature that gives the step's other methods MI-GAN.
  push('classic-remove-without-model', {
    maskedSteps: ['remove'],
    features: ['image_remove_objects', 'image_remove_objects_model'],
    settingsPatch: {
      task: 'upscale',
      selected_model_id: 'span_photo_x4',
      output_scale: 4,
      step_stages: [{ step: 'remove', params: { remove_method: 'classic' } }],
    },
    installedIds: ['span_photo_x4', 'denoise_realplksr_1x', 'birefnet_general'],
  });
  push('gan-remove-waits-for-its-model', {
    maskedSteps: ['remove'],
    features: ['image_remove_objects', 'image_remove_objects_model'],
    settingsPatch: {
      task: 'upscale',
      selected_model_id: 'span_photo_x4',
      output_scale: 4,
      step_stages: [{ step: 'remove', params: { remove_method: 'gan' } }],
    },
    installedIds: ['span_photo_x4', 'denoise_realplksr_1x', 'birefnet_general'],
  });

  // 18. DNG output is always 16-bit; any other format keeps the chosen depth.
  const depthCases: [string, Partial<UiSettings>][] = [
    ['dng-8-bit-setting', { output_format: 'dng', output_bit_depth: 8 }],
    ['dng-16-bit-setting', { output_format: 'dng', output_bit_depth: 16 }],
    ['tiff-16-bit', { output_format: 'tif', output_bit_depth: 16 }],
    ['png-8-bit', { output_format: 'png', output_bit_depth: 8 }],
  ];
  for (const [tag, patch] of depthCases) {
    push(`depth-${tag}`, { settingsPatch: { task: 'upscale', ...patch } });
  }

  // 12. A photo's target size: its row, the model it needs, and what start sends.
  const target = (setting: TargetSizeSetting): Partial<UiSettings> => ({
    task: 'upscale',
    selected_model_id: 'span_photo_x4',
    output_scale: 2,
    fixes: [],
    fix_stages: [],
    target_size: setting,
  });
  const longEdge: TargetSizeSetting = { kind: 'long_edge', pixels: 3000 };
  const printSize: TargetSizeSetting = {
    kind: 'print',
    width: 30,
    height: 20,
    unit: 'cm',
    ppi: 300,
  };
  const targetCases: [string, Partial<UiSettings>, string[], [number, number][]][] = [
    ['long-edge-no-photo', target(longEdge), ['span_photo_x4'], []],
    ['width-no-photo', target({ kind: 'width', pixels: 4096 }), ['span_photo_x4'], []],
    ['height-with-ppi', target({ kind: 'height', pixels: 2000, ppi: 300 }), [], []],
    ['print-cm-no-photo', target(printSize), ['span_photo_x4'], []],
    [
      'print-inches',
      target({ kind: 'print', width: 8, height: 10, unit: 'in', ppi: 300 }),
      ['span_photo_x4'],
      [[1500, 1000]],
    ],
    ['enlarged-photo', target(longEdge), ['span_photo_x4'], [[1000, 750]]],
    ['enlarged-photo-fraction', target({ kind: 'long_edge', pixels: 3200 }), [], [[1000, 750]]],
    ['reduced-photo-needs-no-model', target(longEdge), [], [[4000, 3000]]],
    ['same-size-photo-needs-no-model', target(longEdge), [], [[3000, 2250]]],
    [
      'under-five-percent-more-needs-no-model',
      target({ kind: 'long_edge', pixels: 4199 }),
      [],
      [[4000, 3000]],
    ],
    [
      'five-percent-more-needs-the-model',
      target({ kind: 'long_edge', pixels: 4200 }),
      ['span_photo_x4'],
      [[4000, 3000]],
    ],
    [
      'batch-of-reduced-photos-needs-no-model',
      target(longEdge),
      [],
      [
        [4000, 3000],
        [3000, 4000],
      ],
    ],
    [
      'batch-with-one-enlarged-photo-needs-the-model',
      target(longEdge),
      [],
      [
        [4000, 3000],
        [1000, 750],
      ],
    ],
    ['photo-too-small-for-the-target', target(longEdge), [], [[100, 100]]],
    [
      'invalid-target-falls-back-to-the-words',
      target({ kind: 'long_edge', pixels: 0 }),
      [],
      [[1000, 750]],
    ],
    [
      'with-a-fix-ahead',
      {
        ...target(longEdge),
        fixes: ['noise'],
        fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
      },
      ['denoise_realplksr_1x'],
      [[4000, 3000]],
    ],
    [
      'kandinsky-bundle',
      {
        ...target(longEdge),
        selected_model_id: 'kandinsky_imagesr_2_q8',
        primary_params: { creativity: 2 },
      },
      ['kandinsky_imagesr_2_q8'],
      [[1000, 750]],
    ],
    [
      'custom-model',
      {
        ...target(longEdge),
        selected_model_id: '__custom__',
        custom_model_path: '/models/own.pth',
      },
      [],
      [[1000, 750]],
    ],
    [
      'restore-ignores-it',
      {
        ...target(longEdge),
        task: 'denoise',
        selected_model_id: 'denoise_realplksr_1x',
        output_scale: 1,
        fixes: ['noise'],
        fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
      },
      ['denoise_realplksr_1x'],
      [[1000, 750]],
    ],
    [
      'video-ignores-it',
      {
        ...target(longEdge),
        task: 'video',
        selected_video_model_id: 'frame_by_frame',
        output_scale: 2,
      },
      ['span_photo_x4'],
      [],
    ],
  ];
  for (const [tag, patch, installed, sizes] of targetCases) {
    push(`target-${tag}`, {
      settingsPatch: patch,
      installedIds: installed,
      features: ['image_kandinsky_sr'],
      sourceSizes: sizes,
    });
  }

  const sharedDetectorStep: StepDefinition = {
    ...STEPS.find((step) => step.id === 'dehalo')!,
    id: 'test_shared_detector',
    label: 'Shared detector',
    required_feature: null,
    downloads: STEPS.find((step) => step.id === 'faces')!.downloads,
  };
  const detectorCases: Array<{
    tag: string;
    stepStages: UiSettings['step_stages'];
    installedIds: string[];
    extraSteps?: StepDefinition[];
  }> = [
    {
      tag: 'text-missing',
      stepStages: [{ step: 'text' }],
      installedIds: ['span_photo_x4'],
    },
    {
      tag: 'text-installed',
      stepStages: [{ step: 'text' }],
      installedIds: ['span_photo_x4', 'ppocrv4_text_detector'],
    },
    {
      tag: 'faces-both-missing',
      stepStages: [{ step: 'faces', model_id: 'localsr_faces_x1', params: { strength: 0.7 } }],
      installedIds: ['span_photo_x4'],
    },
    {
      tag: 'faces-detector-missing',
      stepStages: [{ step: 'faces', model_id: 'localsr_faces_x1', params: { strength: 0.7 } }],
      installedIds: ['span_photo_x4', 'localsr_faces_x1'],
    },
    {
      tag: 'faces-both-installed',
      stepStages: [{ step: 'faces', model_id: 'localsr_faces_x1', params: { strength: 0.7 } }],
      installedIds: ['span_photo_x4', 'localsr_faces_x1', 'face_landmarker_bundle'],
    },
    {
      tag: 'shared-detector-dedup',
      stepStages: [
        { step: 'faces', model_id: 'localsr_faces_x1', params: { strength: 0.7 } },
        { step: 'test_shared_detector' },
      ],
      installedIds: ['span_photo_x4', 'localsr_faces_x1'],
      extraSteps: [sharedDetectorStep],
    },
  ];
  for (const item of detectorCases) {
    push(`detector-${item.tag}`, {
      settingsPatch: {
        task: 'upscale',
        selected_model_id: 'span_photo_x4',
        output_scale: 4,
        step_stages: item.stepStages,
      },
      installedIds: item.installedIds,
      features: ['image_text', 'image_faces'],
      extraSteps: item.extraSteps,
    });
  }

  // RAW denoise (Labs) brings an ONNX model of its own: its row waits for the download like a
  // fix's; it runs before every other step stage (Dust & scratches, Low light), alone at Same
  // size, never on a video. Quick and Best both name TreeNet; the X-Trans model named on the
  // stage is the same row with its own download.
  const rawDenoise = { step: 'raw_denoise', model_id: 'rawdenoise_treenet' };
  const rawDenoiseCases: [string, Partial<UiSettings>, string[], string[]][] = [
    ['missing', { task: 'upscale', step_stages: [rawDenoise] }, [], []],
    ['installed', { task: 'upscale', step_stages: [rawDenoise] }, [], ['rawdenoise_treenet']],
    [
      'quick',
      { task: 'upscale', quality: 'quick', step_stages: [rawDenoise] },
      [],
      ['rawdenoise_treenet'],
    ],
    [
      'best-with-iso',
      {
        task: 'upscale',
        quality: 'best',
        step_stages: [{ ...rawDenoise, params: { iso: 6400 } }],
      },
      [],
      ['rawdenoise_treenet'],
    ],
    [
      'xtrans-named',
      {
        task: 'upscale',
        step_stages: [{ step: 'raw_denoise', model_id: 'rawdenoise_treenet_xtrans' }],
      },
      [],
      [],
    ],
    [
      'with-repair-and-lowlight',
      {
        task: 'upscale',
        fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
        fixes: ['noise'],
        step_stages: [
          { step: 'lowlight', model_id: 'cidnet_lowlight', params: { lowlight_strength: 0.5 } },
          repair,
          rawDenoise,
        ],
      },
      ['repair'],
      ['rawdenoise_treenet', 'cidnet_lowlight'],
    ],
    [
      'restore-alone',
      {
        task: 'denoise',
        selected_model_id: '',
        output_scale: 1,
        fix_stages: [],
        fixes: [],
        step_stages: [rawDenoise],
      },
      [],
      ['rawdenoise_treenet'],
    ],
    [
      'video',
      { task: 'video', selected_video_model_id: 'frame_by_frame', step_stages: [rawDenoise] },
      [],
      ['rawdenoise_treenet'],
    ],
  ];
  for (const [tag, patch, maskedSteps, installed] of rawDenoiseCases) {
    push(`raw-denoise-${tag}`, {
      maskedSteps,
      features: ['image_raw_denoise', 'image_lowlight', 'image_repair'],
      settingsPatch: { selected_model_id: 'span_photo_x4', output_scale: 4, ...patch },
      installedIds: ['span_photo_x4', 'denoise_realplksr_1x', 'birefnet_general', ...installed],
    });
  }

  return cases;
}

describe('job_plan parity corpus', () => {
  it('downloads both sensor models for RAW denoise from either quality preset', () => {
    for (const quality of ['quick', 'best'] as const) {
      const spec = makeCase(quality, {
        settingsPatch: {
          task: 'upscale',
          quality,
          step_stages: [{ step: 'raw_denoise', model_id: 'rawdenoise_treenet' }],
        },
        features: ['image_raw_denoise'],
        installedIds: ['rawdenoise_treenet'],
      });
      expect(spec.expected_plan.find((stage) => stage.kind === 'raw_denoise')).toMatchObject({
        model_id: 'rawdenoise_treenet',
        download_ids: ['rawdenoise_treenet_xtrans'],
        can_download: true,
        installed: false,
        size_bytes: 9_996_092,
      });
    }
  });

  it('covers all required plan and start-input combinations with at least 300 cases', () => {
    const cases = buildCorpus();
    expect(cases.length).toBeGreaterThanOrEqual(300);

    const tasks = new Set(cases.map((c) => c.settings.task));
    expect(tasks).toEqual(new Set(['upscale', 'denoise', 'video', 'edit', '']));

    const kinds = new Set(cases.flatMap((c) => c.expected_plan.map((s) => s.kind)));
    expect(kinds).toEqual(
      new Set([
        'deblock',
        'restore',
        'upscale',
        'video',
        'edit',
        'edit_addon',
        'deflicker',
        'interpolate',
        'audio_denoise',
        'grain',
        'remove_background',
        'repair',
        'remove',
        'dereflect',
        'lowlight',
        'raw_denoise',
        'deinterlace',
        'stabilise',
        'test_cutout',
        'test_tone',
        'test_key',
        'text',
        'faces',
        'test_shared_detector',
      ]),
    );
    expect(cases.some((c) => (c.expected_start_input.step_stages ?? []).length > 0)).toBe(true);
    // Quick adds the Lightning file as a stage of its own; Best and an install that predates
    // it (model there, file not, nothing chosen) do not.
    const quick = (tag: string) =>
      cases
        .find((c) => c.id.endsWith(`-edit-quick-${tag}`))!
        .expected_plan.filter((stage) => stage.kind === 'edit_addon');
    expect(quick('unset-model_false-addon_false')).toEqual([
      expect.objectContaining({
        role: 'step',
        label: 'Quick',
        edit_model_id: 'qwen_edit_2511_lightning_4step',
        installed: false,
        can_download: true,
        size_bytes: 849_608_296,
      }),
    ]);
    expect(quick('unset-model_true-addon_false')).toEqual([]);
    expect(quick('unset-model_true-addon_true')).toEqual([
      expect.objectContaining({ installed: true, size_bytes: 0 }),
    ]);
    expect(quick('lightning-model_true-addon_false')).toHaveLength(1);
    expect(quick('full-model_false-addon_false')).toEqual([]);
    const repairPlans = new Map(
      cases
        .filter((c) => c.id.includes('-repair-'))
        .map((c) => [c.id.replace(/^case-\d+-repair-/, ''), c]),
    );
    const planned = (tag: string) => repairPlans.get(tag)!.expected_plan.map((s) => s.kind);
    expect(planned('upscale-painted')[0]).toBe('repair');
    expect(planned('upscale-unpainted')).not.toContain('repair');
    expect(planned('upscale-with-fix-and-background').slice(0, 3)).toEqual([
      'repair',
      'remove_background',
      'restore',
    ]);
    expect(planned('restore-alone-painted')).toEqual(['repair']);
    expect(planned('restore-alone-unpainted')).toEqual([]);
    expect(planned('video')).not.toContain('repair');
    for (const [tag, c] of repairPlans) {
      const sent = (c.expected_start_input.step_stages ?? []).map((stage) => stage.step);
      expect(sent.includes('repair')).toBe(tag !== 'video');
    }
    expect(
      repairPlans
        .get('upscale-with-fix-and-background')!
        .expected_start_input.step_stages!.map((stage) => stage.step),
    ).toEqual(['repair', 'remove_background']);
    const lowlightPlans = new Map(
      cases
        .filter((c) => c.id.includes('-lowlight-'))
        .map((c) => [c.id.replace(/^case-\d+-lowlight-/, ''), c]),
    );
    const lowlightPlan = (tag: string) => lowlightPlans.get(tag)!.expected_plan;
    expect(lowlightPlan('missing')[0]).toEqual(
      expect.objectContaining({
        kind: 'lowlight',
        role: 'step',
        label: 'Low light',
        model_id: 'cidnet_lowlight',
        installed: false,
        can_download: true,
        size_bytes: 7_920_332,
      }),
    );
    expect(lowlightPlan('installed')[0]).toEqual(
      expect.objectContaining({ kind: 'lowlight', installed: true, size_bytes: 0 }),
    );
    expect(lowlightPlan('with-repair-and-background').map((s) => s.kind)).toEqual([
      'repair',
      'lowlight',
      'remove_background',
      'restore',
      'upscale',
    ]);
    expect(lowlightPlan('restore-alone').map((s) => s.kind)).toEqual(['lowlight']);
    expect(lowlightPlan('video').map((s) => s.kind)).not.toContain('lowlight');
    expect(
      lowlightPlans.get('installed')!.expected_start_input.step_stages!.map((s) => s.params),
    ).toEqual([{ lowlight_strength: 0.8 }]);
    const dereflectPlans = new Map(
      cases
        .filter((c) => c.id.includes('-dereflect-'))
        .map((c) => [c.id.replace(/^case-\d+-dereflect-/, ''), c]),
    );
    const dereflectPlan = (tag: string) => dereflectPlans.get(tag)!.expected_plan;
    // The bundle's three files: the Q3 mix, the Qwen VAE and the conditioning file.
    expect(dereflectPlan('missing')[0]).toEqual(
      expect.objectContaining({
        kind: 'dereflect',
        role: 'step',
        label: 'Reflections',
        edit_model_id: 'windowseat_q3',
        installed: false,
        can_download: true,
        size_bytes: 9_947_672_032 + 253_806_246 + 4_845_592,
      }),
    );
    expect(dereflectPlan('installed')[0]).toEqual(
      expect.objectContaining({ kind: 'dereflect', installed: true, size_bytes: 0 }),
    );
    expect(dereflectPlan('another-size-installed')[0]).toEqual(
      expect.objectContaining({ edit_model_id: 'windowseat_q4', installed: false }),
    );
    expect(dereflectPlan('with-repair-lowlight-and-background').map((s) => s.kind)).toEqual([
      'repair',
      'dereflect',
      'lowlight',
      'remove_background',
      'restore',
      'upscale',
    ]);
    expect(dereflectPlan('restore-alone').map((s) => s.kind)).toEqual(['dereflect']);
    expect(dereflectPlan('unknown-size')[0]).toEqual(
      expect.objectContaining({ kind: 'dereflect', missing: true, installed: false }),
    );
    expect(dereflectPlan('video').map((s) => s.kind)).not.toContain('dereflect');
    expect(dereflectPlans.get('installed')!.expected_start_input.step_stages).toEqual([
      { step: 'dereflect', model_id: 'windowseat_q3' },
    ]);
    const modelStepRows = cases.flatMap((c) =>
      c.expected_plan.filter((s) => s.role === 'step' && s.kind.startsWith('test_')),
    );
    expect(modelStepRows.some((s) => s.model_id && s.installed)).toBe(true);
    expect(modelStepRows.some((s) => s.can_download)).toBe(true);
    expect(modelStepRows.some((s) => s.needs_file)).toBe(true);
    expect(modelStepRows.some((s) => s.missing)).toBe(true);
    expect(
      cases.some(
        (c) => c.settings.output_format === 'jpg' && c.expected_start_input.output_format === 'png',
      ),
    ).toBe(true);

    expect(cases.some((c) => c.expected_plan.some((s) => s.missing === true))).toBe(true);
    expect(cases.some((c) => c.expected_plan.some((s) => s.remembered === true))).toBe(true);
    expect(cases.some((c) => c.expected_plan.some((s) => s.custom !== undefined))).toBe(true);
    expect(cases.some((c) => c.expected_plan.some((s) => s.needs_file))).toBe(true);
    expect(
      cases.some(
        (c) => c.expected_start_input.device === 'cpu' && c.settings.device_id === 'cuda:0',
      ),
    ).toBe(true);

    const kandinsky = (tag: string) => cases.find((c) => c.id.endsWith(`kandinsky-${tag}`))!;
    expect(kandinsky('q8-false-x4-cnone').expected_plan).toEqual([
      expect.objectContaining({
        kind: 'upscale',
        role: 'primary',
        label: 'Upscale ×4',
        photo_model_id: 'kandinsky_imagesr_2_q8',
        installed: false,
        can_download: true,
        size_bytes: 4_243_504_000 + 167_666_902,
      }),
    ]);
    expect(kandinsky('bf16-true-x1-c8').expected_plan).toEqual([
      expect.objectContaining({ label: 'Upscale ×1', installed: true, size_bytes: 0 }),
    ]);
    expect(kandinsky('bf16-true-x1-c8').expected_start_input).toEqual(
      expect.objectContaining({
        model_id: 'kandinsky_imagesr_2_bf16',
        output_scale: 1,
        primary_params: { creativity: 8 },
      }),
    );
    expect(kandinsky('q8-true-x2-cnone').expected_start_input.primary_params).toBeUndefined();
    expect(kandinsky('after-noise-fix').expected_plan.map((s) => s.kind)).toEqual([
      'restore',
      'upscale',
    ]);
    expect(
      kandinsky('restore-keeps-no-creativity').expected_start_input.primary_params,
    ).toBeUndefined();
    expect(kandinsky('video-leaves-it-out').expected_start_input.primary_params).toBeUndefined();

    const depth = (tag: string) => cases.find((c) => c.id.endsWith(`depth-${tag}`))!;
    expect(depth('dng-8-bit-setting').expected_start_input).toEqual(
      expect.objectContaining({ output_format: 'dng', output_bit_depth: 16 }),
    );
    expect(depth('dng-16-bit-setting').expected_start_input.output_bit_depth).toBe(16);
    expect(depth('tiff-16-bit').expected_start_input).toEqual(
      expect.objectContaining({ output_format: 'tif', output_bit_depth: 16 }),
    );
    expect(depth('png-8-bit').expected_start_input.output_bit_depth).toBe(8);

    const targeted = (tag: string) => cases.find((c) => c.id.endsWith(`target-${tag}`))!;
    expect(targeted('long-edge-no-photo').expected_plan.at(-1)).toEqual(
      expect.objectContaining({ label: 'Upscale to 3000 px', model_id: 'span_photo_x4' }),
    );
    expect(targeted('width-no-photo').expected_plan.at(-1)!.label).toBe('Upscale to 4096 px wide');
    expect(targeted('height-with-ppi').expected_plan.at(-1)!.label).toBe('Upscale to 2000 px high');
    expect(targeted('print-cm-no-photo').expected_plan.at(-1)!.label).toBe(
      'Upscale to 30 × 20 cm at 300 PPI',
    );
    // A 10 x 8 in sheet at 300 PPI turns to the landscape photo: 3000 x 2400 px.
    expect(targeted('print-inches').expected_plan.at(-1)!.label).toBe(
      'Upscale ×2 to 3000 × 2000 px',
    );
    expect(targeted('enlarged-photo').expected_plan.at(-1)!.label).toBe(
      'Upscale ×3 to 3000 × 2250 px',
    );
    expect(targeted('enlarged-photo-fraction').expected_plan.at(-1)!.label).toBe(
      'Upscale ×3.2 to 3200 × 2400 px',
    );
    for (const tag of ['reduced-photo-needs-no-model', 'same-size-photo-needs-no-model']) {
      expect(targeted(tag).expected_plan).toEqual([
        expect.objectContaining({
          kind: 'upscale',
          role: 'primary',
          installed: true,
          can_download: false,
          size_bytes: 0,
        }),
      ]);
      expect(targeted(tag).expected_plan[0].model_id).toBeUndefined();
    }
    expect(targeted('reduced-photo-needs-no-model').expected_plan[0].label).toBe(
      'Resize to 3000 × 2250 px',
    );
    expect(targeted('batch-of-reduced-photos-needs-no-model').expected_plan[0]).toEqual(
      expect.objectContaining({ label: 'Resize to 3000 px', installed: true, size_bytes: 0 }),
    );
    expect(targeted('batch-with-one-enlarged-photo-needs-the-model').expected_plan[0]).toEqual(
      expect.objectContaining({ label: 'Upscale to 3000 px', model_id: 'span_photo_x4' }),
    );
    expect(targeted('photo-too-small-for-the-target').expected_plan[0].label).toBe(
      'Upscale to 3000 px',
    );
    expect(targeted('invalid-target-falls-back-to-the-words').expected_plan[0].label).toBe(
      'Upscale to 0 px',
    );
    expect(targeted('with-a-fix-ahead').expected_plan.map((s) => s.kind)).toEqual([
      'restore',
      'upscale',
    ]);
    expect(targeted('kandinsky-bundle').expected_plan[0]).toEqual(
      expect.objectContaining({
        label: 'Upscale ×3 to 3000 × 2250 px',
        photo_model_id: 'kandinsky_imagesr_2_q8',
      }),
    );
    expect(targeted('custom-model').expected_plan[0]).toEqual(
      expect.objectContaining({ label: 'Upscale ×3 to 3000 × 2250 px', custom: '/models/own.pth' }),
    );
    // Photos only: Restore and video send and show the factor, not the target.
    for (const tag of ['restore-ignores-it', 'video-ignores-it']) {
      expect(targeted(tag).expected_start_input.target_size).toBeUndefined();
    }
    expect(targeted('restore-ignores-it').expected_plan.at(-1)!.label).toBe('Fix noise');
    expect(targeted('video-ignores-it').expected_plan.at(-1)!.label).toBe('Upscale ×2');
    expect(targeted('print-cm-no-photo').expected_start_input.target_size).toEqual({
      kind: 'print',
      width: 30,
      height: 20,
      unit: 'cm',
      ppi: 300,
    });
    expect(targeted('print-cm-no-photo').expected_start_input.output_scale).toBe(2);

    for (const task of ['upscale', 'denoise']) {
      const full = cases.find((c) => c.id.endsWith(`strength-${task}-full`));
      const light = cases.find((c) => c.id.endsWith(`strength-${task}-0.4`));
      expect(full && light).toBeTruthy();
      expect(light!.expected_plan).toEqual(full!.expected_plan);
      expect(light!.expected_start_input.fix_stages[0].params).toEqual({ strength: 0.4 });
      expect(full!.expected_start_input.fix_stages[0].params).toBeUndefined();
    }

    const removal = (method: string) =>
      cases.find((c) =>
        c.id.endsWith(
          `${method}-remove-${method === 'gan' ? 'waits-for-its-model' : 'without-model'}`,
        ),
      )!;
    const classicRow = removal('classic').expected_plan.find((row) => row.kind === 'remove')!;
    expect(classicRow.model_id).toBeUndefined();
    expect(classicRow.installed).toBe(true);
    expect(classicRow.can_download).toBe(false);
    expect(removal('gan').expected_plan.find((row) => row.kind === 'remove')!.model_id).toBe(
      'migan',
    );

    const detectorCase = (tag: string) =>
      cases.find((c) => c.id.endsWith(`detector-${tag}`))!.expected_plan;
    expect(detectorCase('text-missing').find((row) => row.kind === 'text')).toEqual(
      expect.objectContaining({
        installed: false,
        can_download: true,
        size_bytes: 4_745_517,
        download_ids: ['ppocrv4_text_detector'],
      }),
    );
    expect(detectorCase('text-installed').find((row) => row.kind === 'text')).toEqual(
      expect.objectContaining({ installed: true, can_download: false, size_bytes: 0 }),
    );
    expect(detectorCase('faces-both-missing').find((row) => row.kind === 'faces')).toEqual(
      expect.objectContaining({
        installed: false,
        can_download: true,
        size_bytes: 68_510_420 + 3_758_596,
        download_ids: ['face_landmarker_bundle'],
      }),
    );
    const sharedRows = detectorCase('shared-detector-dedup').filter(
      (row) => row.kind === 'faces' || String(row.kind) === 'test_shared_detector',
    );
    expect(sharedRows.reduce((sum, row) => sum + row.size_bytes, 0)).toBe(3_758_596);
    expect(sharedRows.find((row) => String(row.kind) === 'test_shared_detector')!.installed).toBe(
      true,
    );

    const serialized = `{\n  "schema_version": 1,\n  "cases": [\n${cases.map((c) => `    ${JSON.stringify(c)}`).join(',\n')}\n  ]\n}\n`;
    if (process.env.UPDATE_JOB_PLAN_FIXTURE === '1') {
      fs.mkdirSync(path.dirname(FIXTURE_PATH), { recursive: true });
      fs.writeFileSync(FIXTURE_PATH, serialized, 'utf8');
    }

    expect(fs.existsSync(FIXTURE_PATH)).toBe(true);
    const committed = fs.readFileSync(FIXTURE_PATH, 'utf8');
    expect(serialized).toBe(committed);
  });
});
