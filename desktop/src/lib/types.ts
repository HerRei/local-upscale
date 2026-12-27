export type TaskKind = 'upscale' | 'denoise' | 'edit' | 'video';
export type ModelAvailability = 'available' | 'coming_soon';
export type ModelDetail = 'faithful' | 'texture' | 'generative';
export type SettingsSection =
  | 'general'
  | 'appearance'
  | 'accessibility'
  | 'performance'
  | 'benchmark'
  | 'storage'
  | 'privacy'
  | 'labs';
export type MediaKind = 'image' | 'video' | 'unknown';
export type JobStatus =
  | 'queued'
  | 'starting'
  | 'running'
  | 'cancelling'
  | 'completed'
  | 'cancelled'
  | 'failed'
  | 'interrupted';

export interface CatalogModel {
  model_id: string;
  name: string;
  filename: string;
  description: string;
  size_bytes: number;
  sha256: string;
  download_url: string;
  architecture: string;
  detail?: ModelDetail;
  native_scale: number;
  purposes: string[];
  quality_tier: number;
  speed_tier: number;
  recommended_halo: number;
  shared_tile_statistics?: boolean;
  /** The Core ML units the engine runs it on, in order (`CPU_AND_NE` first: the Neural Engine);
   *  empty when it runs on PyTorch. Exported from coreml_runtime.catalog_coreml_units. */
  core_ml_units?: string[];
  source_url: string;
  license_name: string;
  license_url: string;
  author: string;
  memory_factor: number;
  time_factor: number;
  speed_factor: number;
  vram_estimate_mb: number;
  pair_with: string;
  commercial_use_status: string;
  commercial_use_allowed: boolean | null;
  /** False: the library offers it, but no preset picks it on its own. */
  preset_eligible?: boolean;
  /** Models that are sizes of one design share a family; `variant` names the size. */
  family?: string;
  variant?: string;
  /** Seconds per megapixel relative to Real-ESRGAN ×4 (1.0), measured by us; 0 or missing: not measured. */
  relative_time?: number;
  automated_download_allowed: boolean;
  redistribution_allowed: boolean;
  attribution_required: boolean;
  terms_acceptance_required: boolean;
  engine_id: string;
  support_tier: string;
  // Model-library fields (catalog schema 2). Optional so an older manifest or
  // a hand-built test model still type-checks; helpers derive fallbacks.
  rights_status?: RightsStatus;
  display_name?: string;
  role?: string;
  stage?: StageKind;
  fixes?: FixKind[];
  content?: ContentKind[];
  availability?: ModelAvailability;
  expected_size_bytes?: number;
  /** Optional stage parameters declared by this model (e.g. `['amount']` on AstroDeconv). */
  parameters?: string[];
  installed: boolean;
  installed_path?: string;
  /** Benchmark v4: the model type profile whose sweep row estimates this model, and its digest. */
  bench_profile?: string;
  bench_profile_digest?: string;
}

export type Quality = 'quick' | 'best' | 'custom';
export type ContentKind =
  'photo' | 'illustration' | 'film' | 'old_video' | 'astro' | 'scan' | 'face';
export type FixKind = 'noise' | 'jpeg' | 'blur' | 'colour' | 'faces';
export type StageKind = 'upscale' | 'deblock' | 'restore' | 'face_recovery';
export type RightsStatus = 'verified' | 'attribution' | 'unresolved' | 'non_commercial';

export interface ModelFile {
  role: string;
  filename: string;
  size_bytes: number;
  sha256: string;
  download_url: string;
}

/** How an edit samples (the engine's words): `lightning` is Quick, `full` is Best. */
export type EditSpeed = 'full' | 'lightning';
/**
 * Run settings › Speed: what Auto picks for models that run in tiles. Balanced (also when
 * absent) is the behaviour without a mode; Faster allows FP16 where the FP16 gate measured a
 * finite speedup above 45 dB, Finest keeps FP32 and leaves the Neural Engine out.
 */
export type SpeedMode = 'faster' | 'balanced' | 'finest';

export interface EditComponentLicense {
  part: string;
  license_name: string;
  holder: string;
  url: string;
}

/** An editing bundle, or with `kind` a speed add-on of its family (`EditSetup.addons`). */
export interface EditModel {
  model_id: string;
  /**
   * Set on a speed add-on and on a pipeline step's model (Reflections' sizes); neither is a
   * model to edit with.
   */
  kind?: 'speed_addon' | 'step_model' | 'task_addon';
  /** The speed an add-on gives. */
  speed?: EditSpeed;
  /** A step model's task: the `model_task` of the step it serves (`dereflect`). */
  task?: string;
  name: string;
  family: string;
  role?: string;
  description?: string;
  quantization: string;
  /** Optional engine runtime id (e.g. `kandinsky5_i2i`); absent means native `sd-cli`. */
  runtime?: string;
  /** Validation tier (`supported` or `labs`). */
  support_tier?: 'supported' | 'labs';
  /** Optional faster step count preset (e.g. 20 steps for Kandinsky 5.0 I2I Lite). */
  fast_steps?: number;
  /** ROCm AOTriton flash attention default (true on ROCm AOTriton GPUs; math elsewhere). */
  use_flash_attention?: boolean;
  /** Per-component licence attribution for multi-component bundles. */
  licenses?: EditComponentLicense[];
  /** The library's name for this size where the quantization gives none (`Small`). */
  variant_name?: string;
  /**
   * The model id of the size this one is an alternative to. It is never the default; the engine
   * suggests it when the free memory fits it but not that size (Qwen Image Edit 2511 Small
   * beside Q2_K).
   */
  alternative_to?: string;
  files: ModelFile[];
  /** 0 on a step model that has not been measured on a Mac: it does not run there. */
  min_unified_memory_gb: number;
  min_vram_gb: number;
  /**
   * The bundle runs on the CPU backend on every computer (Mage-Flow-Edit-Turbo: its GPU output
   * was blank on Metal and noise under Vulkan). The engine keeps all of it in system memory
   * and ignores the GPU placement; `peak_unified_bytes` is then what it needs free beside a
   * dedicated GPU too. Absent otherwise. On a computer with no GPU that can edit, the host
   * also marks the `cpu_fallback` bundles `cpu_only` (`editing.rs::on_this_computer`).
   */
  cpu_only?: boolean;
  /**
   * The bundle runs on the CPU where no GPU can edit (FLUX.2 klein 4B): the editor of such a
   * computer, slower than on a GPU. Absent otherwise.
   */
  cpu_fallback?: boolean;
  /**
   * What a 512 px edit (a Reflections tile, on a step model) needs free on a Mac without the
   * reserve for other apps, as the engine admits it; the catalog carries it. 0 on a step model
   * not measured on a Mac.
   */
  peak_unified_bytes?: number;
  /** The same with the speed add-on applied (Quick); absent where the family has none. */
  peak_unified_quick_bytes?: number;
  default_steps: number;
  cfg_scale: number;
  /** How many reference images this model accepts (absent or 0 means none). */
  max_references?: number;
  author?: string;
  license_name: string;
  license_url: string;
  source_url: string;
  commercial_use_allowed?: boolean | null;
  attribution_required?: boolean;
  terms_acceptance_required: boolean;
  automated_download_allowed: boolean;
  availability?: ModelAvailability;
  expected_size_bytes?: number;
  /** Optional stage parameters declared by this model (e.g. `['amount']` on AstroDeconv). */
  parameters?: string[];
  installed: boolean;
  total_size_bytes: number;
  /** Bytes still missing on disk for this bundle (excluding shared family files already present). */
  missing_size_bytes?: number;
}

export interface CustomEditModel {
  family: string;
  diffusion_path: string;
  text_encoder_path: string;
  vision_path: string;
  vae_path: string;
}

export interface EditReference {
  id: string;
  name: string;
  width: number;
  height: number;
  preview_data_url: string;
  status: 'pending' | 'ready' | 'failed';
  error: string;
}

export interface EditUserLora {
  id: string;
  name: string;
  size_bytes: number;
  weight: number;
  missing?: boolean;
}

export type EditUserLoraErrorCode =
  'wrong_extension' | 'invalid' | 'missing' | 'unreadable' | 'duplicate' | 'over_limit';

export interface EditUserLoraError {
  code: EditUserLoraErrorCode | string;
  name: string;
}

export interface AddEditUserLorasResult {
  added: EditUserLora[];
  errors: EditUserLoraError[];
}

export interface EditKindRule {
  kind: 'remove' | 'restyle' | 'light' | string;
  family: string;
  words: string[];
}

export interface EditSetup {
  models: EditModel[];
  /** Speed add-ons (the Lightning LoRA) with their install state; absent from older hosts. */
  addons?: EditModel[];
  /** The bundles pipeline steps run (Reflections), with their install state; absent from older hosts. */
  step_models?: EditModel[];
  /** Instruction-kind hints for which edit model family fits better (C9). */
  edit_kinds?: EditKindRule[];
  runtime_path: string;
  custom_model?: EditModel | null;
  references?: EditReference[];
  user_loras?: EditUserLora[];
}

export type EditPlacement = 'auto' | 'gpu' | 'cpu';

export interface StartEditInput {
  then_upscale?: boolean;
  then_scale?: number;
  media_id: string;
  /** The photos of a batch, edited one after another in this order; absent is `[media_id]`. */
  media_ids?: string[];
  /** The launches whose own automatic start this is (`LaunchIntent.launch_id`). */
  launch_ids?: string[];
  model_id: string;
  prompt: string;
  runtime_path: string;
  device: string;
  max_dimension: number;
  steps: number;
  seed: number;
  accepted_terms: boolean;
  output_directory: string;
  /** The folder picked for this idle Ask start. */
  ask_output_directory?: string;
  edit_text_encoder?: EditPlacement;
  edit_vae?: EditPlacement;
  edit_vram_limit_mb?: number;
  edit_allow_any_size?: boolean;
  edit_allow_over_minimum?: boolean;
  /** `full` when absent. */
  speed?: EditSpeed;
  /** Reference image ids for this edit, in order. */
  reference_ids?: string[];
  /** Expand (Labs): pixels to add on each side of the photo. Absent for an ordinary edit. */
  expand?: { left: number; top: number; right: number; bottom: number };
  /** User-selected LoRA adapters for this edit, in display order. */
  user_loras?: { id: string; weight: number }[];
}

export interface CatalogVideoModel {
  model_id: string;
  name: string;
  description: string;
  family: string;
  engine_kind: string;
  detail?: ModelDetail;
  files: ModelFile[];
  license_name: string;
  license_url: string;
  author: string;
  source_url: string;
  min_unified_memory_gb: number;
  min_vram_gb: number;
  min_rocm_vram_gb?: number;
  temporal_window: number;
  temporal_overlap: number;
  summary?: string;
  /** The size in plain words when the family has several members. */
  variant?: string;
  /** The library's dots, rated for video models only: quality 1–4, speed 0–3. */
  quality_tier?: number;
  speed_tier?: number;
  commercial_use_allowed: boolean | null;
  automated_download_allowed: boolean;
  redistribution_allowed?: boolean;
  attribution_required?: boolean;
  terms_acceptance_required: boolean;
  engine_id: string;
  support_tier: string;
  architecture?: string;
  availability?: ModelAvailability;
  expected_size_bytes?: number;
  total_size_bytes: number;
  /** Bytes still missing on disk for this bundle (excluding shared family files already present). */
  missing_size_bytes?: number;
  installed: boolean;
  installed_path?: string;
  /** Multi-frame video upscaler that replaces only the upscale step; Scan, Clean up and Frames stay (C7). */
  keeps_steps?: boolean;
  /** Photo bundles: the factors the model runs at natively (Kandinsky ImageSR: 1, 2, 4). */
  scales?: number[];
  /** Stage parameters the model declares (`creativity` for photo bundles; `'vsr_tuning'` for VSR, C7). */
  parameters?: string[];
  /** Photo bundles: Q8_0 weights, about half the memory of the BF16 ones. */
  quantized?: boolean;
  /** Photo bundles: too slow on the CPU to offer there (measured); the engine refuses it. */
  gpu_only?: boolean;
  /** Photo bundles: the peak the engine admits a job from on Apple GPUs (measured). */
  peak_memory_bytes?: number;
  /** Photo bundles: the free graphics memory the engine needs on CUDA and ROCm. */
  peak_vram_bytes?: number;
  /** The licence of each part of a bundle whose parts have different ones. */
  licenses?: ComponentLicense[];
  /** Backends this checkpoint cannot run on (e.g. `['mps']` for FP8 on Apple GPUs). */
  unsupported_backends?: string[];
}

/** The licence of one part of a bundle (Kandinsky ImageSR: MIT transformer, Apache-2.0 VAE). */
export interface ComponentLicense {
  part: string;
  license_name: string;
  holder: string;
  url: string;
}

export type PhotoPlanReasonCode =
  | ''
  | 'runtime_unavailable'
  | 'unsupported_cpu'
  | 'unsupported_device'
  | 'unsupported_backend'
  | 'installed_gpu_too_small'
  | 'installed_mac_too_small'
  | 'busy_gpu'
  | 'busy_mac'
  | 'host_shortage'
  | 'telemetry_unavailable'
  | 'device_busy_job';

/** Weight-free worker memory admission verdict for one photo generative bundle. */
export interface PhotoPlanEntry {
  model_id: string;
  admitted: boolean;
  execution_unit: string;
  plan: string;
  runs_in_parts: boolean;
  uses_host_ram: boolean;
  may_change_seams: boolean;
  reason_code: PhotoPlanReasonCode;
  pool: '' | 'gpu' | 'unified' | 'host';
  required_bytes: number;
  available_bytes: number;
  host_required_bytes: number;
  host_available_bytes: number;
}

export interface PhotoPlanPreview {
  available: boolean;
  device: string;
  busy: boolean;
  models: PhotoPlanEntry[];
}

export interface CatalogManifest {
  schema_version: number;
  catalog_revision: string;
  models: CatalogModel[];
  video_models: CatalogVideoModel[];
  /** Optional frame-interpolation stages of a video job; never video engines. */
  interpolation_models: CatalogVideoModel[];
  /** Optional speech audio denoising stages. */
  audio_models?: CatalogVideoModel[];
  /** Photo models that come as several files (Kandinsky ImageSR 2.0, Labs): a photo job's main
   * model in Upscale, at 1× too. */
  photo_models?: CatalogVideoModel[];
  /** Files that pipeline steps fetch for themselves (detectors listed under StepDefinition.downloads). */
  step_downloads?: CatalogModel[];
}

export interface FitsInfo {
  linear: boolean;
  mono: boolean;
}

export interface RemoveGenerativeLimit {
  share: number;
  limit: number;
}

/** `mode:parity` of the stored `deinterlace` step; `auto` is no step at all (C15). */
export type ScanChoice =
  'auto' | `${'frame' | 'field'}:${'auto' | 'tff' | 'bff'}` | 'film:auto' | 'detect:auto';

/** Low-resolution playback proxy state for an image sequence (C16). */
export interface SequenceProxyStatus {
  state: 'none' | 'making' | 'ready' | 'failed';
  progress: number;
  url?: string;
  message?: string;
}

export interface MediaItem {
  id: string;
  path: string;
  name: string;
  kind: MediaKind;
  width: number;
  height: number;
  frame_count: number;
  fps: number;
  /** A numbered PNG/TIFF sequence opened as one video; sequence_fps overrides its sidecar or 24. */
  image_sequence?: boolean;
  /** The host's resolved Beside destination, or absent when it is unknown. */
  beside_folder?: string | null;
  sequence_fps?: number | null;
  duration_seconds: number;
  preview_data_url: string;
  /** The host's small media-list thumbnail, when available. */
  thumbnail_data_url?: string;
  probe_status: 'pending' | 'ready' | 'failed';
  hdr_format?: '' | 'HLG' | 'PQ';
  audio_warning?: string;
  has_audio?: boolean;
  /** What the probe says about interlacing; empty for a photo and for a file probed by an older build. */
  field_order?: '' | 'progressive' | 'tff' | 'bff' | 'unknown';
  /** Marks Dust & scratches will fill on this photo: the strokes that paint (they stay in the host) and the marks the engine found. */
  repair_marks?: number;
  /** How many of `repair_marks` the engine found by itself (`find_marks`). */
  repair_found?: number;
  /** Counts each save of the paint, so a view can tell when it changed. */
  repair_rev?: number;
  /** The same two for the paint of Remove objects, kept apart from Dust & scratches'. */
  remove_marks?: number;
  remove_rev?: number;
  /** How many strokes paint the area of each other step that takes one on this photo (Noise, Natural sharpen, ...); a step without paint is not listed and runs on the whole photo. Dust & scratches and Remove objects have their own counts above. Present with the host feature `step_areas`. */
  step_areas?: Record<string, number>;
  /** The photo's or video's own Enhance settings; absent when it uses the shared ones (C18). */
  own_settings?: EnhanceSettings | null;
  /** Why the last Start left this file out; absent when it was not left out (C19). */
  skip_reason?: string;
  /** Probed photo format, e.g. `fits`, `raw`, `tiff`, `png` (C4). */
  source_format?: string;
  /** Bit depth per channel of the source file (`8`, `16`, `32`) when known (C4). */
  bits?: number;
  /** Colour filter array of a camera RAW file (`bayer`, `xtrans`, `linear`, `other`) (C4). */
  raw_cfa?: string;
  /** FITS header properties when `source_format` is `fits` (C4). */
  fits?: FitsInfo;
  /** Set when Remove objects' largest painted connected object exceeds the Generative fill limit (C12). */
  remove_generative?: RemoveGenerativeLimit | null;
  /** Coded video Scan choice belonging to the clip; absent means Automatic (C15). */
  scan?: ScanChoice;
  /** Low-resolution playback proxy state for an image sequence (C16). */
  proxy?: SequenceProxyStatus;
  /** Coded probe failure for tailored UI wording (C20). */
  probe_error_code?: 'no_video' | 'video_as_image' | string;
  probe_stage?: string;
  probe_started_at?: number;
  error: string;
  selected: boolean;
}

/**
 * The part of the Enhance settings one file can keep for itself: what the image contains, the
 * Fix and Finish rows, the size, the preset and the model picks. Not the output, hardware or
 * advanced settings, which stay shared (C18). The host reads every field it is sent.
 */
export interface EnhanceSettings {
  quality: Quality | '';
  content: Exclude<ContentKind, 'face'>;
  fixes: FixKind[];
  preset_pins: Record<string, string>;
  selected_model_id: string;
  selected_video_model_id: string;
  fix_stages: FixStageSelection[];
  step_stages?: StepStageSelection[];
  primary_params?: Record<string, number | boolean>;
  output_scale: number;
  target_size?: TargetSizeSetting | null;
}

/** How a queue of two or more jobs ended (C19); `seconds` runs from the first job queued to the last one finished. */
export interface QueueSummary {
  done: number;
  failed: number;
  cancelled: number;
  skipped: number;
  seconds: number;
}

export interface JobRecord {
  /** Whether the job ran a section of a video (a preview), as the host read it from the request. */
  section?: boolean;
  chained_from?: string;
  estimate?: Estimate | null;
  /** The primary model of the recorded request, and its catalog name. */
  model_id?: string;
  model_label?: string;
  id: string;
  media_id: string;
  media_name: string;
  media_kind: MediaKind;
  status: JobStatus;
  progress: number;
  output_path: string;
  /** The frozen output path of a waiting or running job. */
  planned_output_path?: string;
  error: string;
  created_at: number;
  /** Authoritative queue order for waiting jobs; missing on older hosts. */
  queue_position?: number;
  work_key?: string;
  work_units?: number;
  elapsed_seconds?: number;
  /** What one work unit typically took in comparable earlier runs; 0 or missing until two ran. */
  seconds_per_unit?: number;
  /** What the job is. Older hosts leave it out; the window then reads the picture's kind. */
  kind?: 'upscale' | 'restore' | 'edit' | 'video' | 'trial';
  /** Why a job failed at its turn, as a code the window maps to a sentence (EQ-7). */
  error_code?:
    | 'memory_at_start'
    | 'source_changed'
    | 'path_not_allowed'
    | 'model_missing'
    | 'folder_not_writable'
    | 'cannot_run';
  /** The job's own words: for an edit the first 40 characters of the instruction. */
  label?: string;
  /** The model the job runs, by name; missing means the panel's model is shown (C33). */
  model_name?: string;
  /** Whether the job is an enhance run rather than a restore (C33); missing follows the panel. */
  enhance?: boolean;
}

export interface DeviceInfo {
  id: string;
  type: string;
  name: string;
  /** CPU brand name reported by the engine on macOS, Windows or Linux, when available. */
  chip?: string;
  total_memory: number;
  free_memory: number;
  supports_fp16: boolean;
  is_integrated: boolean;
  recommended_tile_sizes: number[];
  /** Apple GPU entries: supported models can also run through Core ML on the Neural Engine. */
  neural_engine?: boolean;
  /** DirectML adapters: a name that stays when Windows changes the `directml:N` order. */
  identity?: string;
  /** Whether Faster and Finest change anything on this device (the engine's rules); an
   * older engine leaves it out. */
  speed_modes?: SpeedModeEffects;
}

/** What Run settings › Speed can change on a device; neither fixes the row at Balanced. */
export interface SpeedModeEffects {
  faster: boolean;
  finest: boolean;
}

/** Weight-free planner preview returned by the worker for one candidate model. */
export interface VideoPlanPreview {
  model_id: string;
  engine_kind: string;
  execution_unit: string;
  plan: string;
  size: number;
  missing_bytes: number;
  required_bytes: { gpu: number; host: number };
  available_bytes: { gpu: number; host: number };
  admitted: boolean;
  preset_eligible: boolean;
  reason_code: string;
  reason: string;
}

/** Programs that open and write the formats LocalSR's own runtime omits. */
export interface MediaCapabilities {
  /** The operating system's codecs (macOS), reached through the localsr-media helper. */
  system_codecs?: {
    label: string;
    decode: string[];
    encode: string[];
    containers: string[];
  } | null;
  /** Still-image formats the system writes beyond PNG, JPEG, TIFF and WebP (HEIC on macOS). */
  image_output?: string[];
  /** An FFmpeg found on this computer, used without being selected. */
  external_ffmpeg?: { detected: string[]; candidates: string[] };
}

/** Per-model-family automatic skip when a device crashed only for that family. */
export interface FamilyDeviceSkip {
  device_id: string;
  skipped_device_id: string;
  skipped_name: string;
  skipped_recorded?: string;
}

/** Automatic default device choice and why it landed there (C24). */
export interface DeviceChoice {
  device_id: string;
  code: 'cpu_faster' | 'only_device' | 'picked';
  slower_name?: string;
  skipped_device_id?: string;
  skipped_name?: string;
  skipped_recorded?: string;
  family_skips?: Record<string, FamilyDeviceSkip>;
}

export interface CapabilityInfo {
  system_ram_total: number;
  system_ram_available: number;
  system_memory_pressure_percent: number;
  system_memory_pressure_level: string;
  system_compressed_memory: number;
  system_swap_total: number;
  system_swap_used: number;
  devices: DeviceInfo[];
  media?: MediaCapabilities | null;
  gpu_suggestion?: {
    name: string;
    download: 'DirectML' | 'CUDA' | 'ROCm' | 'intel-driver';
    /** Set when `download` is the edition running: what keeps the GPU away (R1-01). `arch`:
     * ROCm has no code for the card's architecture, in any edition (PA-02). */
    unusable?: 'kfd' | 'driver' | 'arch';
    /** The card's architecture (e.g. `gfx1010`) when `unusable` is `arch`. */
    arch?: string;
  } | null;
  /** An Intel NPU the machine has but cannot use yet (its compiler is missing). */
  npu_hint?: { name: string; missing: 'compiler'; distro?: string } | null;
  /** Model architectures the detected NPU supports, in display order (C24). */
  npu_architectures?: string[];
  /** Automatic default device choice and why it landed there (C24). */
  device_choice?: DeviceChoice;
  /** A native GPU route (Windows Intel XPU or AMD ROCm) this computer cannot use, and the
   *  device that takes the work: DirectML on the same GPU, or the CPU (core/gpu_fallback.py). */
  gpu_fallback?: GpuFallback | null;
}

/** Why a native GPU route was left out and where its work goes (core/gpu_fallback.py). A
 *  route that crashed during a job is the Automatic skip note instead (`device_choice`). */
export interface GpuFallback {
  route: string;
  route_name: string;
  reason: 'unsupported' | 'init_failed';
  device_name: string;
  fallback_device_id: string;
  fallback_name: string;
  detail?: string;
}

export interface EngineInfo {
  protocol_version: number;
  minimum_protocol_version: number;
  engine_id: string;
  engine_version: string;
  features: string[];
  model_formats: string[];
  video_engines: string[];
}

/**
 * A photo's output size in pixels or as a print size (`target_size.rs`); when set it replaces
 * the factor `output_scale`, which stays saved for when it is cleared. Photos only.
 */
export interface TargetSizeSetting {
  /** `long_edge`, `width` and `height` use `pixels`; `print` uses `width` x `height` in `unit`. */
  kind: 'long_edge' | 'width' | 'height' | 'print';
  pixels?: number;
  width?: number;
  height?: number;
  unit?: 'cm' | 'in';
  /** Written into the file; needed for a print size, optional otherwise. */
  ppi?: number | null;
}

/** The box of one found mark: left, top, right, bottom, kind and area (`found_marks.rs`). */
export type FoundMark = [number, number, number, number, number, number];

/** What a search for dust and scratches found (`find_marks`). */
export interface FoundSummary {
  /** How many marks the engine found. */
  count: number;
  /** The boxes of the marks, top to bottom, at most 5000. */
  marks: FoundMark[];
  seconds: number;
  /** The photo's paint revision after the search. */
  rev: number;
  marks_per_megapixel: number;
  /** So many for the photo's size that stars, glints, sand or small text are probably marked. */
  many: boolean;
}

/** The lines of text the engine found on a photo, in source pixels (`text_detect`). */
export interface TextLines {
  /** Four corners of each line `[x0, y0, x1, y1, x2, y2, x3, y3]`, top to bottom. */
  lines: number[][];
  width: number;
  height: number;
}

export type StampKind = 'text' | 'date';

/** One classified region returned by `find_stamps`: `kind` (`date` or `text`) and its 4 corners (C13). */
export interface StampRegion {
  kind: StampKind | string;
  corners: number[];
}

/** Date stamps and text lines found on a photo in source pixels (C13). */
export interface FoundStamps {
  regions: StampRegion[];
  width: number;
  height: number;
}

export interface Recipe {
  id: string;
  name: string;
  task: TaskKind;
  video_task?: 'upscale' | 'denoise' | '';
  model_id: string;
  output_scale: number;
  /** A photo's output size instead of `output_scale`. */
  target_size?: TargetSizeSetting | null;
  tile_size: number;
  halo: number;
  precision: string;
  safe_memory: boolean;
  video_model_id?: string;
  custom_model_path?: string;
  output_format?: 'png' | 'jpg' | 'tif' | 'webp' | 'heic' | 'dng' | 'fits';
  output_bit_depth?: 8 | 16;
  photo_bit_depth?: 'auto' | '8' | '16';
  preserve_metadata?: boolean;
  jpeg_quality?: number;
  deflicker?: boolean;
  deflicker_window?: number;
  video_hdr_mode?: 'tone_map' | 'preserve';
  video_target_resolution?: number;
  video_low_memory?: boolean;
  video_container?: 'mp4' | 'mkv' | 'mov' | 'sequence';
  video_codec?: VideoCodec | '';
  video_crf?: number;
  stages?: RecipeStage[];
  step_stages?: StepStageSelection[];
  quality?: Quality | '';
  content?: Exclude<ContentKind, 'face'> | '';
  fixes?: FixKind[];
  video_interpolation?: InterpolationTarget | '';
  video_interpolation_order?: InterpolationOrder | '';
  video_slow_motion?: boolean;
  video_clean_audio?: boolean;
  video_audio_model?: string;
  // An Edit recipe (`task: 'edit'`) stores what decides the picture; the fields above then
  // carry neutral values and are not read.
  /** The instruction, 1 to 4000 characters, trimmed. */
  edit_prompt?: string;
  /** The exact editing bundle, or `__custom__`. */
  edit_model_id?: string;
  /** Only when the model had the Quality row. */
  edit_speed?: EditSpeed;
  /** The saved number; 0 is the model's own. */
  edit_steps?: number;
  /** The saved size, not the one this computer allows. */
  edit_max_dimension?: number;
  edit_seed?: number;
}

/** AV1/VP9/FFV1 are bundled and royalty-free; H.264/HEVC use the user's own FFmpeg. */
export type VideoCodec =
  'auto' | 'av1' | 'vp9' | 'ffv1' | 'h264' | 'hevc' | 'prores' | 'prores_hq' | 'png16' | 'tiff16';

/** One fix in run order; in Restore the last one is the model itself. */
export interface FixStageSelection {
  fix: Exclude<FixKind, 'faces'>;
  /** Empty while no catalog model fixes this problem; Start then waits. */
  model_id: string;
  params?: Record<string, unknown>;
  mask_path?: string;
}

/** A registry step the job adds by id beside its fixes (`steps.ts` `stepStage`). */
export interface StepStageSelection {
  step: string;
  params?: Record<string, unknown>;
  mask_path?: string;
  /** The catalog model of a step that needs one; absent while none is chosen. */
  model_id?: string;
}

/** Frame interpolation: a frame-rate multiplier or a fixed output rate. */
export type InterpolationTarget = 'off' | 'x2' | 'x4' | 'fps60' | 'fps120';
export type InterpolationOrder = 'after_upscale' | 'before_upscale';

export interface RecipeStage {
  /** The problem a restoration stage fixes; recipes saved before several fixes omit it. */
  fix?: Exclude<FixKind, 'faces'>;
  kind: 'deblock' | 'restore' | 'upscale' | 'video';
  model_id: string;
  fidelity?: number;
  params?: Record<string, unknown>;
  mask_path?: string;
}

export type OutputLocation = 'folder' | 'beside' | 'ask';

export type LanguageSetting = 'system' | 'en' | 'zh-CN' | 'de' | 'ja';

export type PreviewPatchSize = 192 | 256 | 384 | 512 | 768;

export interface UiSettings {
  appearance: 'dark' | 'black' | 'light' | 'system' | 'christmas';
  colour_blind_palette: boolean;
  contrast?: 'system' | 'standard' | 'high';
  viewer_background?: 'checker' | 'black' | 'grey' | 'white';
  /** Interface typeface choice: IBM Plex Sans, Atkinson Hyperlegible, or Lexend (Labs). */
  interface_font?: 'plex' | 'legible' | 'lexend';
  /** How folders of >= 8 consecutive numbered frames are imported (C17). */
  folder_frames?: 'ask' | 'sequence' | 'photos';
  /** Interface language preference: follow OS default or an explicit catalog. */
  language?: LanguageSetting;
  /** When the preview patch updates; host-owned like `viewer_background`. */
  preview_patch?: PreviewPatchSetting;
  /** The remembered on/off of the viewer's Preview button. */
  preview_patch_shown?: boolean;
  /** Preferred preview square side in source pixels (`192`, `256`, `384`, `512` or `768`). */
  preview_patch_size?: PreviewPatchSize;
  /** Suggestions (Settings › Labs), off by default; host-owned like `preview_patch`. */
  suggestions?: boolean;
  /** Labs: Recover (SeedVR2-3B Q4) for single photos; off until the user turns it on. */
  photo_recover?: boolean;
  /** Labs: Kandinsky ImageSR 2.0 Flash, fast one-step generative upscaling; off by default. */
  photo_flash?: boolean;
  /** Labs: Live ×2, fast 2× video on the Neural Engine; off until the user turns it on. */
  live_video?: boolean;
  /** Settings › Labs › Expand: make a photo larger and fill the new area. Off by default. */
  expand?: boolean;
  hardware_video_encode?: boolean;
  hardware_video_decode?: boolean;
  suggest_look?: 'strict' | 'natural' | 'more_detail';
  /** Automatically guess Content (Photo/Illustration/Film/Old video) when opening media. */
  auto_detect_content?: boolean;
  /** Scale Quick & Best presets according to the active CPU/NPU/iGPU/dGPU tier. */
  hardware_aware_presets?: boolean;
  /** Use WebGL shaders for synchronized split video comparison (off forces 2D canvas). */
  video_compare_webgl?: boolean;
  /** Automatically reveal finished output files in the file manager. */
  open_output_on_finish?: boolean;
  /** Automatically run Auto recipe when opening a photo or video (when Suggestions is on). */
  auto_recipe_on_open?: boolean;
  /** Show subtle falling snow while the Christmas theme is active. */
  festive_snow?: boolean;
  accent?: 'system' | 'localsr' | 'custom';
  accent_custom?: string;
  interface_scale: 100 | 110 | 125 | 150;
  output_name_pattern?: string;
  batch_mode: boolean;
  task: TaskKind | '';
  video_task?: 'upscale' | 'denoise';
  selected_model_id: string;
  selected_video_model_id: string;
  fix_stages: FixStageSelection[];
  step_stages?: StepStageSelection[];
  /**
   * Parameters of the main model's stage that its model declares (a photo bundle's
   * `parameters`: Kandinsky ImageSR's `creativity`, 0 to 8, default 4; or VSR tuning). Kept while
   * another model is chosen; only a model that declares them gets them.
   */
  primary_params?: Record<string, number | boolean>;
  custom_model_path: string;
  custom_models?: { path: string; name: string }[];
  trusted_checkpoint_sha256?: string[];
  output_scale: number;
  /** A photo's output size instead of the factor `output_scale` (which stays for when it is cleared). */
  target_size?: TargetSizeSetting | null;
  output_directory: string;
  /** The stored folder stays available in every mode. Missing means Folder. */
  output_location?: OutputLocation;
  output_format: 'png' | 'jpg' | 'tif' | 'webp' | 'heic' | 'dng' | 'fits';
  output_bit_depth?: 8 | 16;
  photo_bit_depth?: 'auto' | '8' | '16';
  fits_stretch?: 'auto' | 'none';
  preserve_metadata: boolean;
  jpeg_quality: number;
  device_id: string;
  automatic_device?: boolean;
  /** Host-owned marker for the saved hardware default migration. */
  automatic_device_migrated?: boolean;
  /** Host-owned: the identity of the hand-picked DirectML adapter, so the pick follows it. */
  device_identity?: string;
  /** Host-owned: the name of a picked graphics card that is gone (LocalSR switched to Automatic). */
  device_pick_lost?: string;
  tile_size: number;
  halo: number;
  precision: string;
  safe_memory: boolean;
  neural_engine?: boolean;
  /** Run settings › Speed; missing means Balanced (engine feature `speed_modes`). */
  speed_mode?: SpeedMode;
  deflicker: boolean;
  deflicker_window: number;
  video_hdr_mode?: 'tone_map' | 'preserve';
  video_target_resolution?: number;
  video_low_memory?: boolean;
  video_container: 'mp4' | 'mkv' | 'mov' | 'sequence';
  video_codec: VideoCodec;
  /** SDR video bit depth; 10 needs HEVC, AV1, VP9, FFV1 or ProRes 422 HQ. */
  video_bit_depth?: 8 | 10;
  /** Signal Film grain via AV1 film-grain synthesis parameters instead of pixel noise. */
  video_av1_film_grain?: boolean;
  /** Set once the old AV1 default moved to 'auto'; kept so it is not repeated. */
  automatic_video_format?: boolean;
  external_ffmpeg_path: string;
  video_crf: number;
  /** Off by default; the host fills both in for settings saved before 0.3.7. */
  video_interpolation?: InterpolationTarget;
  video_interpolation_order?: InterpolationOrder;
  /** Plays the added frames over 2 or 4 times the length, without sound. */
  video_slow_motion?: boolean;
  video_clean_audio?: boolean;
  video_audio_model?: string;
  /** Direct builds send version, platform and channel after an update check. Off unless turned on. */
  anonymous_update_count?: boolean;
  completion_sound?: boolean;
  check_updates_at_launch?: boolean;
  privacy_choice_made?: boolean;
  crash_reports?: boolean;
  skipped_update_version?: string;
  enable_live_preview: boolean;
  low_priority?: boolean;
  allow_unsafe_pickle_model: boolean;
  // Model-library state. `quality` is the active recipe ('' before any choice,
  // 'custom' after a manual pick); `preset_pins` maps a slot such as
  // "upscale/photo/best" to the checkpoint that slot is pinned to.
  quality: Quality | '';
  content: Exclude<ContentKind, 'face'>;
  fixes: FixKind[];
  preset_pins: Record<string, string>;
  recipe_pins?: string[];
  recipe_recent?: string[];
  // Image editing: the chosen Qwen bundle, the longest output edge in pixels
  // and the sampler settings. The prompt is kept in memory only.
  edit_model_id: string;
  edit_max_dimension: number;
  edit_steps: number;
  edit_seed: number;
  then_upscale?: boolean;
  then_scale?: number;
  edit_text_encoder?: EditPlacement;
  edit_vae?: EditPlacement;
  edit_vram_limit_mb?: number;
  edit_allow_any_size?: boolean;
  edit_allow_over_minimum?: boolean;
  /** The quality the user chose for Qwen edits; absent until then (see `editSpeed`). */
  edit_speed?: EditSpeed;
  custom_edit_model?: CustomEditModel;
  model_directory?: string;
  gpu_download_notice_dismissed?: boolean;
  linux_menu_prompt_dismissed?: boolean;
  show_in_menu_bar?: boolean;
  notify_on_finish?: boolean;
  menu_bar_icon_monochrome?: boolean;
  auto_cache_cleanup?: boolean;
  keep_awake?: boolean;
  stopped_job_result?: 'ask' | 'keep' | 'discard';
  confirm_trash_output?: boolean;
}

export interface ModelMoveProgress {
  moved_bytes: number;
  total_bytes: number;
  moved_files: number;
  total_files: number;
  progress: number;
  current_file: string;
}

export interface VideoMemoryStatus {
  job_id: string;
  device: string;
  stage: string;
  low_memory: boolean;
  clip_frames: number;
  vae_tile_size: number;
  blocks_to_swap: number;
  offload_tensors: boolean;
  output_width: number;
  output_height: number;
  gpu_sample_available: boolean;
  shared_memory: boolean;
  device_total_memory: number;
  device_free_memory: number;
  device_allocated_memory: number;
  device_reserved_memory: number;
  device_peak_memory: number;
  system_ram_available: number;
  process_ram: number;
  elapsed_seconds: number;
  oom: boolean;
}

export interface ModelDownloadStatus {
  model_id: string;
  status: 'queued' | 'downloading';
  progress: number;
  downloaded_bytes?: number;
  total_bytes?: number;
  /** Sent by 0.7.0 hosts; older hosts leave it out. */
  phase?: 'downloading' | 'verifying' | 'preparing' | 'waiting_for_connection';
  /** Bytes that arrived over the network in this run, without a resumed part. */
  received_bytes?: number;
}

/** One step of the running photo job, as the host fills it (`types.rs`, `JobStep`). */
export interface JobStep {
  kind: string;
  fix: string;
  model_id: string;
  state: 'waiting' | 'running' | 'done' | 'skipped';
  /** Why the engine skipped the step. */
  note: string;
  /** The step's finished picture; empty until it arrived. */
  preview_url: string;
  /** A full-size file of the step's picture exists. */
  kept: boolean;
  /** Known not to run before the job starts (unpainted Dust & scratches, C14). */
  skipped_before_start?: boolean;
}

/**
 * A photo job whose finished result is being written, by job id (`types.rs`, `SavingResult`):
 * from the engine's status that the write began until the job's `job_completed`, `job_failed`
 * or `job_cancelled`. Only `job_completed` says the file is in place.
 */
export interface SavingResult {
  job_id: string;
  /** The finished picture's size once the engine holds it in memory; 0 until then. */
  width: number;
  height: number;
  /** The finished picture's preview, from the pixels being written; empty until it arrived. */
  preview_url: string;
  preview_width: number;
  preview_height: number;
}

export interface LastSteps {
  job_id: string;
  media_id: string;
  steps: JobStep[];
}

export type PreviewPatchSetting = 'auto' | 'live' | 'manual' | 'off';

/** A square of the source picture, in source pixels. */
export interface PatchRegion {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface PatchStep {
  kind: string;
  fix: string;
  model_id: string;
  state: 'waiting' | 'running' | 'done' | 'skipped' | 'missing';
  /** The picture's address in the preview folder; empty until the step is done. */
  url: string;
  width: number;
  height: number;
  seconds: number;
  /** The engine's reason for a skipped step, or a completion note. */
  note: string;
  /** Fill windows finished and in all while running. */
  done?: number;
  total?: number;
}

/** A reason code and its values; the window turns it into words (docs/design/autopilot.md, 8.3). */
export interface AutopilotReason {
  code: string;
  args: Record<string, number | string | boolean | string[]>;
}

/** One defect the photo check looked for. Only a sure `clear` or `strong` reaches the planner. */
export interface AutopilotFinding {
  defect: 'noise' | 'jpeg' | string;
  level: 'none' | 'slight' | 'clear' | 'strong';
  severity: number;
  sure: boolean;
  /** `iso`, `crops_over`, `table_quality`, `grid_crops`: the sentences behind `?`. */
  evidence: Record<string, unknown>;
}

/** One place the check looked at, in source pixels; the preview square opens on the strongest. */
export interface AutopilotRegion {
  x: number;
  y: number;
  size: number;
  noise: number;
  jpeg: number;
}

/** One fix stage proposed by `use_suggestion`. */
export interface AutopilotFixChange {
  fix: Exclude<FixKind, 'faces'>;
  model_id: string;
  strength: number;
  held_by?: string;
}

/** What `use_suggestion` writes: either a single fix or a full 0.7.0 multi-field recipe. */
export interface AutopilotChange {
  fix: string;
  model_id: string;
  strength: number;
  held_by?: string;
  content?: ContentKind;
  output_scale?: number;
  upscaler_model_id?: string;
  fixes?: AutopilotFixChange[];
  steps?: StepStageSelection[];
  remove_fixes?: string[];
  remove_steps?: string[];
  look?: 'strict';
  video_deflicker?: boolean;
}

/** One rejected option in a plan decision. */
export interface AutopilotRejected {
  id: string;
  reason: AutopilotReason;
}

/** One decision in the plan, in panel order. */
export interface AutopilotExplainItem {
  element: string;
  action: string;
  chosen?: string;
  because: AutopilotReason[];
  rejected: AutopilotRejected[];
  estimate?: Estimate;
}

/** A complete alternative to the main plan, with comparable job times. */
export interface AutopilotAlternative {
  kind: string;
  plan_id: string;
  change: AutopilotChange;
  estimate: Estimate;
  main_estimate: Estimate;
  saved_seconds: number;
  download_bytes: number;
  sets_preset?: string;
  generative?: AutopilotGenerative;
  notes: AutopilotReason[];
}

export interface AutopilotGenerative {
  model_id: string;
  creativity: 'faithful' | 'balanced';
}

/** What `Use` wrote, for whichever photo; `undo_suggestion` reverts it. */
export interface AutopilotApplied {
  media_id: string;
  plan_id: string;
  kind?: string;
  fields: Record<string, unknown>;
}

/** One optional step offered alongside a suggestion (`colour`, `repair`, or `dereflect`, C8). */
export interface AutopilotOffer {
  step: 'colour' | 'repair' | 'dereflect' | string;
  code: string;
  args: Record<string, unknown>;
}

/** Time and download cost for a suggestion plan with optional selected offers (C8). */
export interface AutopilotPlanCost {
  added_cost: number;
  download_bytes: number;
  estimate?: Estimate | null;
}

/** Suggestions for the selected photo; `RuntimeStatus.autopilot` while they are switched on. */
export interface AutopilotPlan {
  estimate?: Estimate | null;
  explain?: AutopilotExplainItem[];
  alternatives?: AutopilotAlternative[];
  look_available?: boolean;
  faithful_available?: boolean;
  strict_timing?: { strict: Estimate; natural?: Estimate };
  more_detail_too_slow?: Estimate;
  plan_id: string;
  media_id: string;
  quality: string;
  data_version: string;
  /** False for the pilot table: every plan then carries the note `not_measured`. */
  measured: boolean;
  check:
    | 'not_offered'
    | 'not_checked'
    | 'checking'
    | 'checked'
    | 'failed'
    | 'unsupported'
    | 'model_missing'
    | 'unavailable';
  findings: AutopilotFinding[];
  regions: AutopilotRegion[];
  state: 'suggest' | 'matches' | 'nothing_at_quality' | 'none';
  change?: AutopilotChange;
  reason: AutopilotReason;
  notes: AutopilotReason[];
  /** Catalog units (`relative_time` × megapixels); the window turns them into time. */
  added_cost: number;
  download_bytes: number;
  applied?: AutopilotApplied;
  /** Optional steps the check saw that LocalSR does not switch on by itself (C8). */
  offers?: AutopilotOffer[];
}

export interface PatchState {
  state: 'idle' | 'running' | 'ready' | 'stale' | 'busy' | 'failed';
  media_id: string;
  region: PatchRegion | null;
  /** Video frame index the patch was rendered for (-1 for photos). */
  frame_index?: number;
  /** 0 when unknown. */
  estimate_seconds: number;
  /** Estimated seconds for an active run (0 when unknown). */
  run_estimate_seconds?: number;
  error: string;
  steps: PatchStep[];
}

/**
 * Variant A is the plan as it stands; B swaps one slot's model for comparison.
 * @public Sent by the two-model comparison (task P7).
 */
export interface PatchReplace {
  slot: 'a' | 'b';
  fix: string;
  model_id: string;
}

export type ImproveEstimateScope =
  | { kind: 'start'; media_ids: string[]; input: StartBatchInput }
  | { kind: 'edit'; input: StartEditInput }
  | { kind: 'plan'; plan_id: string }
  | { kind: 'trials'; media_id: string; model_ids: string[]; base: StartBatchInput }
  | { kind: 'model'; model_id: string; device: string };

export interface SpeedProbeProgress {
  state: 'running' | 'done' | 'stopped' | 'failed';
  scope_key: string;
  done: number;
  total: number;
  fraction: number;
  current_model_id: string;
  items: {
    model_id: string;
    state: 'waiting' | 'running' | 'measured' | 'missing' | 'rejected' | 'stopped' | 'failed';
    code?: 'route' | 'memory' | 'engine';
  }[];
}

export interface FolderScan {
  paths: string[];
  results_left_out: number;
  queue_running?: boolean;
  /** When adding this folder should also change Save to. */
  output_directory?: string;
}

/** Question returned by `add_folder` when >= 8 consecutive numbered frames are found and `folder_frames == 'ask'` (C17). */
export interface AddFolderQuestion {
  question: 'sequence';
  count: number;
  first: string;
  last: string;
  folder: string;
}

/** Result returned by `add_folder` (when not asking) and `add_folder_as` (C17). */
export interface AddFolderAdded {
  media_ids: string[];
  mode: 'sequence' | 'photos' | string;
  results_left_out: number;
  output_directory?: string;
}

export type AddFolderResponse = AddFolderQuestion | AddFolderAdded;

/** Coded opener failure when no file manager or browser handler is configured (C21). */
export interface OpenTargetError {
  code: 'no_handler';
  path_or_url: string;
}

/** Coded update/engine feed failure when all configured hosts are unreachable (C23). */
export interface FeedUnreachableError {
  code: 'unreachable';
  hosts: string[];
  portable_url: string;
}

export type TrashCode = 'moved' | 'deleted' | 'missing' | 'no_trash' | 'in_use' | 'blocked';

/** Outcome of moving one recorded output to the OS Trash (`trash_result`, C26). */
export interface TrashResult {
  code: TrashCode;
}

/** Outcome of moving all eligible recorded outputs to the OS Trash (`trash_all_results`, C26). */
export interface TrashAllResult {
  moved: number;
  deleted?: number;
  stayed: number;
}

export interface OutputFallbackNote {
  kind: 'photo' | 'video' | 'file';
  count: number;
  folder: string;
  message: string;
}

export interface RuntimeStatus {
  timing_stamps_enabled?: boolean;
  /** The picker choice from the current Ask run, for appending without another picker. */
  active_ask_output_directory?: string;
  /** Files redirected to the stored folder by the latest successful Start or Add. */
  output_fallbacks?: OutputFallbackNote[];
  speed_probe?: SpeedProbeProgress;
  speed_revision?: number;
  benchmark?: {
    phase: BenchmarkPhaseId;
    phases: { id: BenchmarkPhaseId; state: 'waiting' | 'running' | 'done' | 'skipped' }[];
    model_index?: number;
    model_total?: number;
  };
  /** Sent when the engine lists `patch_preview`. */
  patches?: { a: PatchState; b: PatchState };
  /** Suggestions for the selected photo; absent while they are switched off. */
  autopilot?: AutopilotPlan;
  comparison_pair?: ComparisonPair;
  preview_original?: PreviewOriginalRegion;
  compare?: CompareState;
  video_memory?: VideoMemoryStatus;
  worker: 'starting' | 'negotiating' | 'ready' | 'unavailable' | 'failed';
  /** The host gave up restarting the engine; `retryEngine` starts it again. */
  engine_retry?: boolean;
  active_job_id: string;
  active_batch_job_ids?: string[];
  status_title: string;
  status_detail: string;
  progress: number;
  last_output_path: string;
  result_preview_data_url: string;
  comparison_media_id?: string;
  comparison_output_path?: string;
  comparison_preview_data_url?: string;
  comparison_error?: string;
  download_model_id: string;
  download_progress: number;
  downloads?: ModelDownloadStatus[];
  elapsed_seconds: number;
  estimated_remaining_seconds: number;
  throughput: number;
  throughput_unit: string;
  active_tile_size: number;
  device_free_memory: number;
  device_allocated_memory: number;
  live_system_ram_available: number;
  live_memory_pressure_percent: number;
  thermal_status: string;
  /** What the engine said about the hardware route during this job; outlives progress ticks
   *  (worker.rs keeps it in the host's snapshot until the job ends). */
  hardware_note: string;
  /** Sent once every job of a queue of two or more has ended; the next queue clears it (C19). */
  queue_summary?: QueueSummary;
  /** How long a cancelled job may take to stop before the engine is restarted. */
  cancel_grace_seconds?: number;
  /** Queued jobs left from before LocalSR closed that this start-up continues. */
  resumed_queued_jobs?: number;
  /** C32: ids of catalog models that running or waiting jobs name; missing means none. */
  models_in_queue?: string[];
  queue_paused?: boolean;
  frames_processed?: number;
  total_frames?: number;
  /** Tiles of the running photo stage that are finished, counted here from its progress. */
  tiles_completed?: number;
  tiles_total?: number;
  /**
   * Where the running photo job is with its main model: 'waiting' (a step before it runs),
   * 'running' or 'done' (a step after it runs); '' or absent when the engine does not say.
   * Only the main model's tiles can be kept, and once it is done, all of it.
   */
  main_model?: string;
  can_keep_partial?: boolean;
  /** The running photo job's steps; empty outside a job of two or more steps. */
  job_steps?: JobStep[];
  last_steps?: LastSteps | null;
  /** The photo jobs whose results are being written, in the order their saves began. */
  saving?: SavingResult[];
}

export interface BenchmarkRender {
  device: string;
  scene_id: string;
  model_name?: string;
  input_width: number;
  input_height: number;
  output_width: number;
  output_height: number;
  input_data_url: string;
  output_data_url: string;
}

export interface BenchmarkSceneResult {
  scene_id: string;
  purpose: string;
  input_width: number;
  input_height: number;
  output_width: number;
  output_height: number;
  iterations: number;
  median_ms: number;
  p05_ms: number;
  p95_ms: number;
  /** V4 robust CV (0.7413 × inclusive IQR / median) in percent, null if unmeasurable. */
  cv_percent: number | null;
  megapixels_per_second: number;
  seconds_per_input_mp?: number | null;
  encode_ms?: number | null;
  preview?: BenchmarkRender | null;
}

export interface BenchmarkDeviceResult {
  completed_at_unix?: number;
  device: string;
  device_type: string;
  device_name: string;
  preset?: string;
  model_id?: string;
  model_name?: string;
  thermal_state: string;
  warmup_iterations: number;
  peak_memory_bytes?: number | null;
  peak_device_memory_bytes?: number | null;
  stable: boolean;
  cv_percent: number | null;
  score: number;
  seconds_per_input_mp?: number | null;
  matched_cpu?: boolean | null;
  psnr_db?: number | null;
  status?: string;
  status_note?: string | null;
  recommended?: boolean;
  /** Benchmark v4: the device's index among devices of its type, and the part's score. */
  device_slot?: number | null;
  part_score?: number | null;
  scenes: BenchmarkSceneResult[];
}

export interface CpuThreadBenchmark {
  physical_cores: number;
  logical_cores: number;
  recommended_threads: number;
  tested?: boolean;
  physical_seconds_per_input_mp?: number | null;
  logical_seconds_per_input_mp?: number | null;
  model_id?: string | null;
  model_name?: string | null;
}

export interface MissingPresetModel {
  preset: string;
  preset_label: string;
  model_id: string;
  model_name: string;
}

export interface BenchmarkedModelSummary {
  preset: string;
  preset_label: string;
  model_id: string;
  model_name: string;
  scale: number;
  recommended_device?: string | null;
  recommended_device_name?: string | null;
  recommended_seconds_per_input_mp?: number | null;
}

export type BenchmarkPhaseId = 'quick' | 'best' | 'cleanup' | 'model_speeds';

export interface BenchmarkModelSpeed {
  model_id: string;
  model_sha256?: string | null;
  catalog_revision?: string | null;
  device: string;
  backend: string;
  precision: string;
  requested_precision?: string;
  tile: number;
  halo: number;
  unit: 'out_mp' | 'run' | 'tile1024';
  seconds: number | null;
  samples: number;
  cv_percent: number | null;
  load_seconds: number | null;
  status: 'ok' | 'missing' | 'route_rejected' | 'failed';
  reason: string;
  neural_engine: boolean;
  measured_at: number | null;
}

export interface LeaderboardModelSpeed {
  model_id: string;
  device_type: string;
  precision: string;
  unit: BenchmarkModelSpeed['unit'];
  seconds: number;
  cv_percent: number;
}

/** Benchmark v4: one row of the unscored architecture sweep as it is uploaded. */
export interface LeaderboardArchSpeed {
  profile_id: string;
  device_type: string;
  precision: string;
  unit: 'out_mp' | 'run' | 'tile1024' | 'frame';
  seconds: number;
  cv_percent: number;
}

export interface BenchmarkPlanAnswer {
  score: Estimate;
  model_speeds: { models: number; estimate: Estimate };
  kandinsky?: { installed: boolean; estimate: Estimate } | null;
}

export interface BenchmarkSpeedRow {
  model_id: string;
  name: string;
  group: 'upscale' | 'fix' | 'redraw';
  role: string;
  device_id: string;
  device_name: string;
  estimate: Estimate | null;
  state: 'idle' | 'waiting' | 'running' | 'measured' | 'skipped' | 'rejected';
  /** False for a catalog model that is not downloaded (benchmark v4 lists those too). */
  installed?: boolean;
}

export interface BenchmarkResult {
  model_speeds?: BenchmarkModelSpeed[];
  workload_version: string;
  backend: string;
  device: string;
  model_id: string;
  model_name: string;
  scale: number;
  input_width: number;
  input_height: number;
  warmup_count: number;
  measured_frame_count: number;
  median_inference_ms: number;
  p95_inference_ms: number;
  end_to_end_fps: number;
  processed_megapixels_per_second: number;
  total_elapsed_seconds: number;
  peak_memory_bytes: number | null;
  score: number;
  device_results?: BenchmarkDeviceResult[];
  device_history?: BenchmarkDeviceResult[];
  system_score?: number | null;
  cpu_score?: number | null;
  stable?: boolean;
  /** V4 maximum robust CV across verified rows, null if any measurement is missing. */
  cv_percent?: number | null;
  result_elapsed_seconds?: number;
  thermal_state?: string;
  reference_label?: string | null;
  reference_ratio?: number | null;
  recommended_device?: string | null;
  recommended_device_name?: string | null;
  recommended_device_seconds_per_input_mp?: number | null;
  recommended_cpu_threads?: number | null;
  cpu_threads?: CpuThreadBenchmark | null;
  cpu_avx2?: boolean | null;
  cpu_memory_format?: string | null;
  missing_presets?: MissingPresetModel[];
  completed_at_unix?: number;
  benchmarked_models?: BenchmarkedModelSummary[];
  /** Benchmark v4: "ok" when the workload files and the CPU output matched the frozen ones. */
  workload_check?: string | null;
  /** benchmark_v4_spec.spec_digest() of the engine that ran it; uploaded, pinned by the server. */
  spec_digest?: string | null;
  scores?: {
    overall: number | null;
    cpu: number | null;
    gpu: number | null;
    npu: number | null;
  } | null;
  sweep_revision?: number | null;
  /** Benchmark v4: largest difference from the frozen CPU block means, per part. */
  golden_delta?: Record<string, number> | null;
  /** True when timed CPU passes were skipped for a local accelerator-only run. */
  gpu_only?: boolean;
}

export interface VideoComparisonProgress {
  request_id: string;
  media_id: string;
  stage: string;
  frame: number;
  total: number;
  elapsed_seconds: number;
}

export interface VideoComparisonSources {
  playback_note?: string;
  original_url: string;
  /** Empty while the video has no finished result; only the source plays. */
  enhanced_url: string;
  /** Frame-paired single combined video for zero-drift Original/Enhanced playback. */
  combined?: CompareVideoSources;
  window_start?: number;
  full_duration?: number;
}

export interface CompareVideoSlot {
  x: number;
  y: number;
  width: number;
  height: number;
  fps: number;
  duration: number;
  frames: number;
  audio_url: string;
}

export interface CompareVideoSources {
  playback_note?: string;
  video_url: string;
  width: number;
  height: number;
  duration: number;
  /** A playback window: where it starts on the shared timeline, and that timeline's length. */
  window_start?: number;
  full_duration?: number;
  slots: CompareVideoSlot[];
}

export interface InstalledEngine {
  id: string;
  backend: string;
  bundled: boolean;
  active: boolean;
  path: string;
  needs_reinstall?: boolean;
  /** Installed by an earlier version; not started until its signed file list is kept. */
  awaiting_file_list?: boolean;
  /** Why the last read of the update feed did not give it its list. */
  file_list_error?: string | null;
  /** A waiting engine the host was told to use; it keeps it and refuses Remove. */
  selected?: boolean;
}

export interface EngineRecommendation {
  backend: string;
  adapter_name?: string | null;
  cuda_unavailable_reason?: string | null;
}

export interface EngineCatalogEntry {
  backend: string;
  engine_id: string;
  version: string;
  size: number;
  manifest_url: string;
  parts_count: number;
  installed: boolean;
  active: boolean;
}

export interface EngineDownloadStatus {
  stage: string;
  backend: string;
  engine_id: string;
  downloaded: number;
  total: number;
  error?: string | null;
}

export interface MlxComponentSnapshot {
  installed: boolean;
  available: boolean;
  component_id?: string | null;
  version?: string | null;
  size: number;
  stage: string;
  downloaded: number;
  total: number;
  error?: string | null;
}

export interface EngineManagerSnapshot {
  supported: boolean;
  managed_by_store: boolean;
  configured: boolean;
  active_backend: string;
  active_engine_id: string;
  bundled_backend: string;
  installed: InstalledEngine[];
  recommendation: EngineRecommendation;
  catalog: EngineCatalogEntry[];
  catalog_error?: string | null;
  download: EngineDownloadStatus;
  /**
   * The kind of graphics engine a portable copy's data folder brought from another version:
   * this version's engine of that kind is offered until it is installed or turned down.
   */
  offer_after_move?: string | null;
  /** On-demand macOS arm64 MLX runtime component status. */
  mlx_component?: MlxComponentSnapshot | null;
}

export interface AppSnapshot {
  /** Not part of the host's snapshot: api.ts copies it from the change answer that brought this
   * state (snapshot_changes.rs `awake_seconds`), the host's awake clock in seconds, which stops
   * while the computer sleeps. Missing from an older host and outside the app. */
  host_awake_seconds?: number;
  app_version: string;
  protocol_version: number;
  catalog: CatalogManifest;
  media: MediaItem[];
  jobs: JobRecord[];
  settings: UiSettings;
  recipes: Recipe[];
  capabilities: CapabilityInfo;
  engine: EngineInfo | null;
  runtime: RuntimeStatus;
  latest_benchmark: BenchmarkResult | null;
  edit: EditSetup;
  default_model_directory?: string;
  model_directory_missing?: boolean;
  /**
   * Installed catalog files that are one file on disk under several family folders (a hard
   * link): `family/filename` to the file's SHA-256. The window counts each such file once.
   */
  shared_model_files?: Record<string, string>;
  gpu_download_notice?: string | null;
  linux_menu_offer?: boolean;
  linux_menu_installed?: boolean;
  linux_menu_available?: boolean;
  engines?: EngineManagerSnapshot;
  /** A portable copy: its data folder beside the app. Null or absent for an installed copy. */
  portable?: PortableInfo | null;
  /** About dialog copy for Windows and Linux (C21). */
  about?: { version: string; licence_line: string; portable_line?: string };
  /** Build architecture, Labs marker, emulation flag, and optional edition identifier (C25, L3). */
  build?: {
    arch: 'x64' | 'arm64';
    labs: boolean;
    emulated: boolean;
    edition?: BuildEdition;
  };
}

export type BuildEdition = 'macos-intel' | 'windows-arm' | 'linux-xpu' | 'windows-xpu';

/** What the window shows of a portable copy; the host gives the folder's real path and name. */
export interface PortableInfo {
  data_directory: string;
  folder_name: string;
  /** Free space on the data folder's drive; null when the host cannot read it. */
  free_bytes: number | null;
}

export interface WorkerEnvelope {
  type: string;
  data: Record<string, unknown>;
}

export interface BenchmarkModelSpeedEvent extends WorkerEnvelope {
  type: 'benchmark_model_speed';
  data: { job_id: string; measurement: BenchmarkModelSpeed };
}

export interface StartBatchInput {
  append?: boolean;
  ui?: ResultUi;
  media_ids: string[];
  /** The launches whose own automatic start this is (`LaunchIntent.launch_id`). */
  launch_ids?: string[];
  batch_mode: boolean;
  task: TaskKind;
  video_task?: 'upscale' | 'denoise';
  model_id: string;
  video_model_id: string;
  fix_stages: FixStageSelection[];
  step_stages?: StepStageSelection[];
  /** The main model's stage parameters in Upscale or Video (`UiSettings.primary_params`). */
  primary_params?: Record<string, number | boolean>;
  custom_model_path: string;
  output_directory: string;
  /** The folder picked for this idle Ask start. */
  ask_output_directory?: string;
  output_format: string;
  output_bit_depth?: 8 | 16;
  photo_bit_depth?: 'auto' | '8' | '16';
  fits_stretch?: 'auto' | 'none';
  output_scale: number;
  /** Photos only; the engine is then sent this instead of `output_scale`. */
  target_size?: TargetSizeSetting | null;
  preserve_metadata: boolean;
  jpeg_quality: number;
  device: string;
  automatic_device?: boolean;
  tile_size: number;
  halo: number;
  precision: string;
  safe_memory: boolean;
  neural_engine?: boolean;
  /** Faster or Finest; omitted for Balanced, so a Balanced start input stays the same. */
  speed_mode?: Exclude<SpeedMode, 'balanced'>;
  deflicker: boolean;
  deflicker_window: number;
  video_hdr_mode?: 'tone_map' | 'preserve';
  video_target_resolution?: number;
  video_low_memory?: boolean;
  video_container: string;
  video_codec: string;
  video_bit_depth?: number;
  video_av1_film_grain?: boolean;
  external_ffmpeg_path: string;
  video_crf: number;
  enable_live_preview: boolean;
  allow_unsafe_pickle_model: boolean;
  video_interpolation?: InterpolationTarget;
  video_interpolation_order?: InterpolationOrder;
  /** Plays the added frames over 2 or 4 times the length, without sound. */
  video_slow_motion?: boolean;
  video_clean_audio?: boolean;
  video_audio_model?: string;
  /** Run only this part of the single video chosen (frames of the source, `end_frame` after the last one). Its result is a short clip in LocalSR's cache; `ResultSummary.section` is true for it. */
  video_range?: VideoRange | null;
}

export interface RetryJobOptions {
  safe_memory?: boolean;
  scale?: number;
}

/** A part of a video in frames of the source; the end is exclusive. */
export interface VideoRange {
  start_frame: number;
  end_frame: number;
}

export interface SkippedStep {
  step: string;
  reason: string;
}

/** The plan card's labels when a job was queued; host-only, never sent to the worker. */
export interface ResultUi {
  quality: string;
  content: string;
  recipe_name: string;
  fixes?: string[];
  skipped?: SkippedStep[];
  skipped_before_start?: string[];
}
export interface ResultStage {
  kind: string;
  model_id: string;
  model_label: string;
}
/** One finished attempt of a media item, as `list_media_results` returns it. */
export interface ResultSummary {
  job_id: string;
  completed_at: number;
  status: 'completed' | 'failed' | 'cancelled' | 'interrupted' | string;
  kind: 'upscale' | 'restore' | 'edit' | 'video' | string;
  output_path: string;
  output_name: string;
  /** Current file size in bytes, or 0 when unavailable. */
  size_bytes?: number;
  output_duration_seconds?: number;
  /** Output frame rate when this result is a video. */
  output_fps?: number;
  /** Low-resolution playback copy for a sequence result (C16). */
  proxy?: SequenceProxyStatus;
  /** The clip of a run of a part of a video (`StartBatchInput.video_range`): a preview in LocalSR's cache, not a result of the video. The host leaves it out of a media's `completed_count`, `available_count` and `default_result_id`. */
  section?: boolean;
  /** Stopped before the end and kept: a video's first frames, or a photo's finished tiles. */
  partial?: boolean;
  /** Video: seconds kept (0.074 for two frames). */
  kept_seconds?: number;
  /** Video: frames kept. */
  kept_frames?: number;
  /** Photo: the finished tiles as [x, y, width, height] in pixels of the saved file. */
  finished_tiles?: [number, number, number, number][];
  /** Photo: the tiles the job had. */
  total_tiles?: number;
  /** Completed and its file exists. */
  available: boolean;
  model_id: string;
  model_label: string;
  scale: number;
  /** The written instruction of an Edit; empty for other kinds. */
  prompt: string;
  /** The longest output edge an Edit was asked for; 0 for other kinds. */
  max_dimension: number;
  /** Whether an Edit ran on a painted mask. */
  masked?: boolean;
  /** How many reference images an Edit used; 0 or absent for edits without references. */
  references?: number;
  stages: ResultStage[];
  notes: string;
  /** Fixes skipped during the run, each with its label and reason (W-12). */
  skipped?: SkippedStep[];
  /** Run time including loading and saving; 0 when unknown. */
  elapsed_seconds: number;
  /** Requested device and Neural Engine preference, if recorded. */
  device?: string;
  neural_engine?: boolean;
  /** Actual tiled devices when an automatic job fell back to the CPU. */
  actual_devices?: string[];
  ui: ResultUi | null;
}
export interface MediaResults {
  media_id: string;
  /** Newest first, up to the requested page size. */
  results: ResultSummary[];
  total_count: number;
  completed_count: number;
  available_count: number;
  default_result_id: string | null;
  next_before: string | null;
}
export type ComparePick =
  { kind: 'original'; media_id: string } | { kind: 'output'; media_id: string; job_id: string };
export interface CompareSlot {
  pick: ComparePick;
  media_kind?: string;
  status: 'loading' | 'ready' | 'error' | 'missing';
  preview_data_url: string;
  error: string;
  width: number;
  height: number;
  preview_width: number;
  preview_height: number;
  region?: import('./compareRegions').RegionResult | null;
}
export interface CompareState {
  generation: number;
  slots: CompareSlot[];
}
/** "original" or the job id of a saved result. */
export type ResultTarget = string;
export interface PairChoice {
  showing: ResultTarget;
  against: ResultTarget;
  /** A manual choice; it holds through later completions for this session. */
  pinned: boolean;
}
export interface PreviewOriginalRegion {
  media_id: string;
  region?: import('./compareRegions').RegionResult | null;
}
export interface ComparisonSlot {
  target_id: string;
  preview_data_url: string;
  error?: string;
  width?: number;
  height?: number;
  preview_width?: number;
  preview_height?: number;
  region?: import('./compareRegions').RegionResult | null;
}
export interface ComparisonPair {
  media_id: string;
  generation: number;
  showing: ComparisonSlot;
  against: ComparisonSlot;
}
export type EstimateSource =
  'job' | 'probe' | 'benchmark' | 'arch' | 'anchor' | 'shared' | 'catalog';

export interface EstimatePart {
  model_id: string;
  stage: string;
  seconds: number;
  source: EstimateSource;
  measured_at: number | null;
  samples?: number;
  stale?: 'age' | 'version';
  anchor_model_id?: string;
}

export type ImproveEstimateBlock =
  'queue_busy' | 'engine_not_ready' | 'downloading' | 'updating' | 'benchmark_running';

export interface Estimate {
  seconds: number;
  low: number;
  high: number;
  source: EstimateSource;
  measured_at: number | null;
  parts: EstimatePart[];
  whole_job?: boolean;
  /** True when a marginal estimate is known to add 0 extra seconds (distinct from absent = unknown). */
  zero_extra?: boolean;
  device_name?: string;
  class_name?: string;
  shared_count?: number;
  improve?: { models: number; of: number; seconds: number; blocked?: ImproveEstimateBlock };
  /** How many jobs the time covers: what Start would queue, without the files it skips. */
  jobs?: number;
}

export type ModelTimeAnswer = { model_id: string; estimate: Estimate | null };

export interface TrialEstimate {
  estimate?: Estimate | null;
  model_id: string;
  model_label: string;
  seconds: number | null;
}

export interface LaunchIntent {
  files: string[];
  preset: 'quick' | 'best' | null;
  recipe: string | null;
  auto_start: boolean;
  // Host-side only: where the results go and where the progress file is written.
  result_file?: string | null;
  output_dir?: string | null;
  /** A request file without LocalSR's plugin token was opened: files await user consent. */
  untrusted_run_file?: boolean;
  /** Host-issued token for approving or dismissing an untrusted request file's candidates. */
  untrusted_request_id?: string | null;
  /** Names the launch whose own automatic start may use the folders it asked for. */
  launch_id?: string | null;
  /** The request came from a request file: its files go through the photos-only path. */
  from_request_file?: boolean;
  /** Why the host did not take a signed request (an output folder it refuses). */
  refused?: string | null;
}

export interface IntegrationStatus {
  platform: string;
  installed: boolean;
  summary: string;
  command_name: string;
}
