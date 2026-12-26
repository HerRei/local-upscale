import rawCatalog from '../../src-tauri/resources/model-catalog.json';
import rawEditModels from '../../../src/localsr/core/edit_catalog.json';
import type {
  AppSnapshot,
  AutopilotOffer,
  CatalogManifest,
  DeviceChoice,
  EditKindRule,
  EditModel,
  EnhanceSettings,
  FeedUnreachableError,
  FoundStamps,
  JobRecord,
  MediaItem,
  OpenTargetError,
  QueueSummary,
  SequenceProxyStatus,
  UiSettings,
} from './types';

const catalog = structuredClone(rawCatalog) as unknown as CatalogManifest;
for (const model of [...catalog.models, ...(catalog.step_downloads ?? [])]) {
  model.installed = false;
}
for (const model of [
  ...catalog.video_models,
  ...catalog.interpolation_models,
  ...(catalog.audio_models ?? []),
  ...(catalog.photo_models ?? []),
]) {
  model.total_size_bytes = model.files.reduce((total, file) => total + file.size_bytes, 0);
  model.installed = false;
}

// Like the host (`catalog_for_window`), the demo lists Live ×2 (Labs) only while its switch is on,
// which it is not in the demo settings; `demoLiveVideoModel` hands the entry to a test that needs it.
const liveVideoEntry = catalog.video_models.find((model) => model.engine_kind === 'live_ane');
catalog.video_models = catalog.video_models.filter((model) => model.engine_kind !== 'live_ane');

/** The shipped Live ×2 (Labs) entry, as the host lists it once its Labs switch is on. */
/** @public */
export function demoLiveVideoModel(): CatalogManifest['video_models'][number] | undefined {
  return liveVideoEntry && structuredClone(liveVideoEntry);
}

// Ensure every catalog group in the demo preview has at least one coming-soon stand-in
// (`photos`, `fix` and `video` already carry entries from model-catalog.json).
const demoIllustrationSoon: CatalogManifest['models'][number] = {
  model_id: 'localsr_illustration_m_soon',
  name: 'LocalSR Illustration M',
  display_name: 'LocalSR Illustration M',
  filename: '',
  role: 'Detailed upscaler for drawn art and anime',
  stage: 'upscale',
  description: '4× illustration and anime upscaler. Planned model; weights are not published yet.',
  size_bytes: 0,
  expected_size_bytes: 240_000_000,
  sha256: '',
  download_url: '',
  architecture: 'PULSE',
  native_scale: 4,
  purposes: ['illustration', 'anime'],
  quality_tier: 4,
  speed_tier: 2,
  recommended_halo: 32,
  source_url: 'https://github.com/HerRei/localsr-models',
  license_name: 'CC BY 4.0',
  license_url: 'https://creativecommons.org/licenses/by/4.0/',
  author: 'LocalSR',
  memory_factor: 1,
  time_factor: 1,
  speed_factor: 1,
  vram_estimate_mb: 0,
  pair_with: '',
  commercial_use_status: 'allowed',
  commercial_use_allowed: true,
  preset_eligible: false,
  automated_download_allowed: false,
  redistribution_allowed: false,
  attribution_required: true,
  terms_acceptance_required: false,
  rights_status: 'attribution',
  engine_id: 'localsr.pytorch-spandrel',
  support_tier: 'supported',
  availability: 'coming_soon',
  installed: false,
};
catalog.models.push(demoIllustrationSoon);

const demoAudioSoon: NonNullable<CatalogManifest['audio_models']>[number] = {
  model_id: 'localsr_audio_clean_soon',
  name: 'LocalSR Audio Clean',
  summary: 'Removes room echo and background hiss from speech',
  description:
    'Speech denoising and de-reverb model for video soundtracks. Planned model; weights are not published yet.',
  family: 'localsr_audio',
  engine_kind: 'onnx_audio',
  files: [],
  license_name: 'CC BY 4.0',
  license_url: 'https://creativecommons.org/licenses/by/4.0/',
  author: 'LocalSR',
  source_url: 'https://github.com/HerRei/localsr-models',
  min_unified_memory_gb: 0,
  min_vram_gb: 0,
  temporal_window: 0,
  temporal_overlap: 0,
  commercial_use_allowed: true,
  automated_download_allowed: false,
  terms_acceptance_required: false,
  engine_id: 'localsr.onnx',
  support_tier: 'supported',
  availability: 'coming_soon',
  expected_size_bytes: 48_000_000,
  total_size_bytes: 0,
  installed: false,
};
catalog.audio_models = [...(catalog.audio_models ?? []), demoAudioSoon];

// One catalog file lists the bundles, their speed add-ons and the steps' models; the host splits
// them into `edit.models`, `edit.addons` and `edit.step_models` (`catalog_in`, `addons_in` and
// `step_models_in` in src-tauri/src/editing.rs).
const editEntries: EditModel[] = (
  (Array.isArray(rawEditModels) ? rawEditModels : rawEditModels.models) as unknown as EditModel[]
).map((model) => ({
  ...model,
  min_unified_memory_gb: model.min_unified_memory_gb ?? 0,
  min_vram_gb: model.min_vram_gb ?? 0,
  installed: false,
  total_size_bytes: model.files.reduce((total, file) => total + file.size_bytes, 0),
}));
const demoEditSoon: EditModel = {
  model_id: 'localsr_edit_soon',
  name: 'LocalSR Edit',
  family: 'localsr-edit',
  role: 'Edits a photo from a written instruction',
  description: 'Compact prompt-guided photo editor. Planned model; weights are not published yet.',
  quantization: 'Q4_K_M',
  files: [],
  min_unified_memory_gb: 0,
  min_vram_gb: 0,
  default_steps: 20,
  cfg_scale: 4,
  author: 'LocalSR',
  license_name: 'PolyForm-Shield-1.0.0',
  license_url: 'https://polyformproject.org/licenses/shield/1.0.0/',
  source_url: 'https://github.com/HerRei/localsr-app-models',
  commercial_use_allowed: true,
  attribution_required: true,
  terms_acceptance_required: false,
  automated_download_allowed: false,
  availability: 'coming_soon',
  installed: false,
  total_size_bytes: 0,
};
const editModels = [...editEntries.filter((model) => !model.kind), demoEditSoon];
const editAddons = editEntries.filter(
  (model) => model.kind === 'speed_addon' || model.kind === 'task_addon',
);
const editStepModels = editEntries.filter((model) => model.kind === 'step_model');

export interface DemoScenario {
  fitsItem?: boolean | Partial<MediaItem>;
  rawItem?: boolean | Partial<MediaItem>;
  interlacedClip?: boolean | Partial<MediaItem>;
  sequenceProxy?: boolean | SequenceProxyStatus | Partial<MediaItem>;
  folderFrames?: UiSettings['folder_frames'];
  offers?: AutopilotOffer[];
  stamps?: boolean | FoundStamps;
  trash?: boolean | JobRecord[];
  armQnn?: boolean;
  npuArchitectures?: string[];
  deviceChoice?: DeviceChoice;
  unreachableHosts?: string[] | FeedUnreachableError;
  ownSettings?: EnhanceSettings | null;
  queueSummary?: QueueSummary;
  skipReason?: string;
  about?: AppSnapshot['about'];
  build?: AppSnapshot['build'];
  editKinds?: boolean | EditKindRule[];
  openNoHandler?: OpenTargetError;
}

const demoEditKinds: EditKindRule[] = Array.isArray(rawEditModels)
  ? []
  : (((rawEditModels as unknown as { edit_kinds?: EditKindRule[] }).edit_kinds ??
      []) as EditKindRule[]);

/** Builds a demo snapshot, optionally seeded with scenario fixtures without changing the default state. */
export function demoSnapshot(scenario?: DemoScenario): AppSnapshot {
  const media: MediaItem[] = [];
  const jobs: JobRecord[] = [];
  const snapshot: AppSnapshot = {
    app_version: '0.8.0-beta',
    protocol_version: 1,
    catalog,
    media,
    jobs,
    settings: {
      interface_scale: 100,
      batch_mode: false,
      task: '',
      video_task: 'upscale',
      selected_model_id: '',
      selected_video_model_id: 'frame_by_frame',
      fix_stages: [],
      custom_model_path: '',
      output_scale: 4,
      output_directory: '',
      output_format: 'png',
      preserve_metadata: true,
      jpeg_quality: 98,
      device_id: 'cpu',
      tile_size: 256,
      halo: 32,
      precision: 'auto',
      safe_memory: false,
      deflicker: false,
      deflicker_window: 3,
      video_container: 'mp4',
      video_codec: 'av1',
      external_ffmpeg_path: '',
      video_hdr_mode: 'tone_map',
      video_crf: 18,
      video_interpolation: 'off',
      video_interpolation_order: 'after_upscale',
      video_clean_audio: false,
      video_audio_model: '',
      appearance: 'dark',
      colour_blind_palette: false,
      contrast: 'system',
      viewer_background: 'checker',
      accent: 'localsr',
      accent_custom: '#2968de',
      anonymous_update_count: false,
      completion_sound: false,
      check_updates_at_launch: true,
      privacy_choice_made: true,
      crash_reports: false,
      enable_live_preview: true,
      low_priority: false,
      allow_unsafe_pickle_model: false,
      quality: '',
      content: 'photo',
      fixes: [],
      preset_pins: {},
      edit_model_id: '',
      edit_max_dimension: 512,
      edit_steps: 40,
      edit_seed: 42,
      edit_text_encoder: 'auto',
      edit_vae: 'auto',
      edit_vram_limit_mb: 0,
      edit_allow_any_size: false,
      edit_allow_over_minimum: false,
      custom_edit_model: {
        family: '',
        diffusion_path: '',
        text_encoder_path: '',
        vision_path: '',
        vae_path: '',
      },
      model_directory: '',
      gpu_download_notice_dismissed: false,
      linux_menu_prompt_dismissed: false,
      show_in_menu_bar: true,
      notify_on_finish: true,
      menu_bar_icon_monochrome: true,
      auto_cache_cleanup: true,
      keep_awake: true,
      stopped_job_result: 'ask',
      confirm_trash_output: true,
    },
    recipes: [],
    capabilities: {
      system_ram_total: 0,
      system_ram_available: 0,
      system_memory_pressure_percent: 0,
      system_memory_pressure_level: 'unknown',
      system_compressed_memory: 0,
      system_swap_total: 0,
      system_swap_used: 0,
      devices: [
        {
          id: 'cpu',
          type: 'cpu',
          name: 'CPU · launch with Tauri to detect hardware',
          total_memory: 0,
          free_memory: 0,
          supports_fp16: false,
          is_integrated: false,
          recommended_tile_sizes: [64, 128, 192, 256],
        },
      ],
    },
    engine: null,
    runtime: {
      worker: 'unavailable',
      active_job_id: '',
      status_title: 'Interface preview',
      status_detail: 'Run npm run tauri dev to connect the inference worker.',
      progress: 0,
      last_output_path: '',
      result_preview_data_url: '',
      download_model_id: '',
      download_progress: 0,
      downloads: [],
      elapsed_seconds: 0,
      estimated_remaining_seconds: 0,
      throughput: 0,
      throughput_unit: '',
      active_tile_size: 0,
      device_free_memory: 0,
      device_allocated_memory: 0,
      live_system_ram_available: 0,
      live_memory_pressure_percent: 0,
      thermal_status: 'Not exposed by this backend',
      hardware_note: '',
      frames_processed: 0,
      total_frames: 0,
      job_steps: [],
      last_steps: null,
    },
    latest_benchmark: null,
    edit: {
      models: structuredClone(editModels),
      addons: structuredClone(editAddons),
      step_models: structuredClone(editStepModels),
      runtime_path: '',
      custom_model: null,
      references: [],
    },
    default_model_directory: '~/Library/Application Support/LocalSR/models',
    model_directory_missing: false,
    gpu_download_notice: null,
    linux_menu_offer: false,
    linux_menu_installed: false,
    linux_menu_available: false,
    engines: {
      supported: true,
      managed_by_store: false,
      configured: true,
      active_backend: 'cpu',
      active_engine_id: 'windows-x86_64-cpu-demo',
      bundled_backend: 'cpu',
      installed: [
        {
          id: 'windows-x86_64-cpu-demo',
          backend: 'cpu',
          bundled: true,
          active: true,
          path: '',
        },
      ],
      recommendation: {
        backend: 'cuda',
        adapter_name: 'NVIDIA GeForce RTX 4070',
      },
      catalog: [
        {
          backend: 'cuda',
          engine_id: 'windows-x86_64-cuda-demo',
          version: '0.5.0-beta',
          size: 4_574_000_000,
          manifest_url: 'https://localsr.com/updates/cuda.engine-payload.json',
          parts_count: 3,
          installed: false,
          active: false,
        },
        {
          backend: 'directml',
          engine_id: 'windows-x86_64-directml-demo',
          version: '0.5.0-beta',
          size: 451_000_000,
          manifest_url: 'https://localsr.com/updates/directml.engine-payload.json',
          parts_count: 1,
          installed: false,
          active: false,
        },
        {
          backend: 'cpu',
          engine_id: 'windows-x86_64-cpu-demo',
          version: '0.5.0-beta',
          size: 332_000_000,
          manifest_url: 'https://localsr.com/updates/cpu.engine-payload.json',
          parts_count: 1,
          installed: true,
          active: true,
        },
      ],
      catalog_error: null,
      download: {
        stage: 'idle',
        backend: '',
        engine_id: '',
        downloaded: 0,
        total: 0,
        error: null,
      },
    },
  };
  if (!scenario) return snapshot;

  const basePhoto = (id: string, path: string, name: string): MediaItem => ({
    id,
    path,
    name,
    kind: 'image',
    width: 1600,
    height: 1067,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: '',
    probe_status: 'ready',
    error: '',
    selected: media.length === 0,
  });

  if (scenario.fitsItem) {
    media.push({
      ...basePhoto('demo-fits', '/demo/m31.fits', 'M31.fits'),
      width: 4144,
      height: 2822,
      source_format: 'fits',
      bits: 32,
      fits: { linear: true, mono: true },
      ...(typeof scenario.fitsItem === 'object' ? scenario.fitsItem : {}),
    });
  }
  if (scenario.rawItem) {
    media.push({
      ...basePhoto('demo-raw', '/demo/DSC0001.ARW', 'DSC0001.ARW'),
      width: 6000,
      height: 4000,
      source_format: 'raw',
      bits: 16,
      raw_cfa: 'bayer',
      ...(typeof scenario.rawItem === 'object' ? scenario.rawItem : {}),
    });
  }
  if (scenario.interlacedClip) {
    media.push({
      id: 'demo-interlaced',
      path: '/demo/tape.mp4',
      name: 'Tape.mp4',
      kind: 'video',
      width: 768,
      height: 576,
      frame_count: 250,
      fps: 25,
      duration_seconds: 10,
      preview_data_url: '',
      probe_status: 'ready',
      field_order: 'tff',
      has_audio: true,
      scan: 'auto',
      error: '',
      selected: media.length === 0,
      ...(typeof scenario.interlacedClip === 'object' ? scenario.interlacedClip : {}),
    });
  }
  if (scenario.sequenceProxy) {
    const seq = scenario.sequenceProxy;
    const isProxyStatus =
      typeof seq === 'object' && 'state' in seq && !('id' in seq) && !('path' in seq);
    media.push({
      id: 'demo-sequence',
      path: '/demo/frames',
      name: 'Frames',
      kind: 'video',
      width: 1920,
      height: 1080,
      frame_count: 240,
      fps: 24,
      image_sequence: true,
      sequence_fps: null,
      duration_seconds: 10,
      preview_data_url: '',
      probe_status: 'ready',
      has_audio: false,
      proxy: isProxyStatus ? seq : { state: 'none', progress: 0 },
      error: '',
      selected: media.length === 0,
      ...(typeof seq === 'object' && !isProxyStatus ? seq : {}),
    });
  }
  if (
    (scenario.ownSettings !== undefined || scenario.skipReason !== undefined) &&
    media.length === 0
  ) {
    media.push(basePhoto('demo-photo-1', '/demo/photo.jpg', 'Photo.jpg'));
  }
  if (media.length > 0) {
    if (scenario.ownSettings !== undefined) media[0].own_settings = scenario.ownSettings;
    if (scenario.skipReason !== undefined) media[0].skip_reason = scenario.skipReason;
  }

  if (scenario.folderFrames) snapshot.settings.folder_frames = scenario.folderFrames;
  if (scenario.queueSummary) snapshot.runtime.queue_summary = scenario.queueSummary;
  if (scenario.about) snapshot.about = scenario.about;
  if (scenario.build) snapshot.build = scenario.build;
  if (scenario.editKinds) {
    snapshot.edit.edit_kinds = Array.isArray(scenario.editKinds)
      ? scenario.editKinds
      : structuredClone(demoEditKinds);
  }
  if (scenario.offers) {
    snapshot.runtime.autopilot = {
      plan_id: 'demo-ap-offers',
      media_id: media[0]?.id ?? 'demo-photo-1',
      quality: snapshot.settings.quality || 'best',
      data_version: 'demo',
      measured: true,
      check: 'checked',
      findings: [],
      regions: [],
      state: 'suggest',
      change: { fix: 'noise', model_id: 'nafnet_sidd_width64', strength: 0.7 },
      reason: { code: 'found', args: { defect: 'noise', level: 'strong' } },
      notes: [],
      added_cost: 12,
      download_bytes: 0,
      offers: scenario.offers,
    };
  }
  if (scenario.stamps) {
    snapshot.engine = {
      protocol_version: 1,
      minimum_protocol_version: 1,
      engine_id: 'demo',
      engine_version: '0.8.0',
      features: ['image', 'remove_find'],
      model_formats: ['pth'],
      video_engines: [],
    };
  }
  if (scenario.trash) {
    if (Array.isArray(scenario.trash)) {
      jobs.push(...scenario.trash);
    } else {
      const targetId = media[0]?.id ?? 'demo-photo-1';
      jobs.push({
        id: 'demo-trash-job-1',
        media_id: targetId,
        media_name: media[0]?.name ?? 'Photo.jpg',
        media_kind: 'image',
        status: 'completed',
        progress: 100,
        output_path: '/demo/results/photo_upscaled_4x.png',
        error: '',
        created_at: 1794160000,
      });
    }
  }
  if (scenario.armQnn) {
    snapshot.capabilities.devices = [
      {
        id: 'cpu',
        type: 'cpu',
        name: 'Snapdragon X Elite (CPU)',
        total_memory: 16 * 1024 ** 3,
        free_memory: 10 * 1024 ** 3,
        supports_fp16: false,
        is_integrated: false,
        recommended_tile_sizes: [64, 128, 192, 256],
      },
      {
        id: 'qnn:0',
        type: 'npu',
        name: 'Hexagon NPU (QNN)',
        total_memory: 16 * 1024 ** 3,
        free_memory: 10 * 1024 ** 3,
        supports_fp16: true,
        is_integrated: true,
        recommended_tile_sizes: [64, 128, 192, 256],
      },
    ];
    snapshot.capabilities.npu_architectures = scenario.npuArchitectures ?? [
      'SPAN',
      'PULSE',
      'NAFNet',
    ];
    snapshot.capabilities.device_choice = scenario.deviceChoice ?? {
      device_id: 'qnn:0',
      code: 'picked',
    };
    snapshot.settings.device_id = 'qnn:0';
    snapshot.build = scenario.build ?? { arch: 'arm64', labs: true, emulated: false };
  } else {
    if (scenario.npuArchitectures)
      snapshot.capabilities.npu_architectures = scenario.npuArchitectures;
    if (scenario.deviceChoice) snapshot.capabilities.device_choice = scenario.deviceChoice;
  }
  if (scenario.unreachableHosts && snapshot.engines) {
    const hosts = Array.isArray(scenario.unreachableHosts)
      ? scenario.unreachableHosts
      : scenario.unreachableHosts.hosts;
    snapshot.engines.catalog_error = `Could not reach ${hosts.join(', ')}`;
  }
  return snapshot;
}
