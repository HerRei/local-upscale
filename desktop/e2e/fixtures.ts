import type { Scenario } from './fake-host';

const FEATURES = [
  'image_multi_fix',
  'video_interpolation',
  'image_dehalo',
  'image_sharpen',
  'video_high_depth_sdr',
  'video_sequence_output',
  'video_sdr_to_hdr',
  'video_inverse_telecine',
];
const QUICK = 'localsr_quick_x4_v1';

/** One photo, Quick upscale selected, no worker (the app's browser preview). */
export const upscale: Scenario = {
  photos: 1,
  task: 'upscale',
  installed: [QUICK],
  settings: { quality: 'quick', content: 'photo', selected_model_id: QUICK },
  features: FEATURES,
};

/** The upscale plan with a ready worker, so Try others… is available. */
export const ready: Scenario = { ...upscale, worker: 'ready' };

/**
 * A Mac whose engine has measured RealPLKSR NomosWebPhoto only: its time is measured, HAT-S and
 * HAT-L are estimated from it by the catalog's weights, and the others have none. The weights
 * are fixture values, not measurements.
 */
export const photoTimes: Scenario = {
  ...ready,
  modelSpeeds: {
    speeds: [
      {
        model_id: 'realplksr_nomoswebphoto_x4',
        unit: 'megapixel',
        seconds: 1.5,
        backend: 'mps',
        updated: 1,
      },
    ],
  },
  relativeTime: { realplksr_nomoswebphoto_x4: 1.5, hat_s_x4: 3, hat_l_x4_imagenet: 6 },
};

/** A ready engine that can remove backgrounds; BiRefNet is not downloaded. */
export const cutout: Scenario = {
  ...ready,
  features: [...FEATURES, 'image_background_removal', 'stage_params_and_masks'],
  settings: { ...ready.settings, output_directory: '/Users/test/Desktop' },
};

/**
 * A ready engine that can brighten dark photos and preview a part of one; HVI-CIDNet is not
 * downloaded.
 */
export const dim: Scenario = {
  ...ready,
  features: [...FEATURES, 'image_lowlight', 'stage_params_and_masks', 'patch_preview'],
  settings: { ...ready.settings, output_directory: '/Users/test/Desktop' },
};

/**
 * A ready engine that can remove reflections and preview a part of a photo, on a 16 GB graphics
 * card with no size of the model downloaded.
 */
export const glass: Scenario = {
  ...ready,
  features: [...FEATURES, 'image_dereflect', 'stage_params_and_masks', 'patch_preview'],
  devices: 'cuda',
  memoryGb: 16,
  settings: { ...ready.settings, output_directory: '/Users/test/Desktop' },
};

/** `glass` on a 12 GB card: Large does not fit. */
export const glassMid: Scenario = { ...glass, memoryGb: 12 };

/** `glass` on a 6 GB card: no size fits. */
export const glassSmall: Scenario = { ...glass, memoryGb: 6 };

/** A 6000 × 4000 photo at 4× with WebP chosen: the result is 24000 px, which WebP cannot store. */
export const webpTooBig: Scenario = {
  ...ready,
  photoSize: { width: 6000, height: 4000 },
  settings: {
    ...ready.settings,
    output_scale: 4,
    output_format: 'webp',
    output_directory: '/Users/test/Desktop',
  },
};

/** A ready engine that can keep lettering readable and detect lines: Text joins the Finish list. */
export const lettered: Scenario = {
  ...ready,
  features: [...FEATURES, 'image_text', 'text_detect', 'stage_params_and_masks'],
  settings: { ...ready.settings, output_directory: '/Users/test/Desktop' },
};

/** A ready engine that can restore faces: Faces joins the Finish list, its model still to download. */
export const faced: Scenario = {
  ...ready,
  features: [...FEATURES, 'image_faces', 'stage_params_and_masks', 'patch_preview'],
  settings: { ...ready.settings, output_directory: '/Users/test/Desktop' },
};

/** A ready engine that can add film grain and preview a part of a photo, at 4×. */
export const grainy: Scenario = {
  ...ready,
  features: [...FEATURES, 'film_grain', 'stage_params_and_masks', 'patch_preview'],
  settings: { ...ready.settings, output_scale: 4, output_directory: '/Users/test/Desktop' },
};

/** `dim` on a graphics card with 4 GB, too little for Low light. */
export const dimSmall: Scenario = { ...dim, devices: 'cuda', memoryGb: 4 };

/**
 * A ready engine that can run Kandinsky ImageSR (Labs) and preview a part of a photo, on a 16 GB
 * graphics card, with neither variant downloaded and Q8 chosen at 4×.
 */
export const kandinsky: Scenario = {
  ...ready,
  features: [...FEATURES, 'image_kandinsky_sr', 'stage_params_and_masks', 'patch_preview'],
  devices: 'cuda',
  memoryGb: 16,
  settings: {
    ...ready.settings,
    quality: 'custom',
    selected_model_id: 'kandinsky_imagesr_2_q8',
    output_scale: 4,
    output_directory: '/Users/test/Desktop',
  },
};

/** `kandinsky` on a 12 GB card: BF16 does not fit. */
export const kandinskyMid: Scenario = { ...kandinsky, memoryGb: 12 };

/** `kandinsky` on an 8 GB card: neither variant fits. */
export const kandinskySmall: Scenario = { ...kandinsky, memoryGb: 8 };

/** A ready engine that can change how strongly Blur, JPEG artifacts and Noise are applied. */
export const strength: Scenario = {
  ...ready,
  features: [...FEATURES, 'fix_strength', 'stage_params_and_masks'],
};

/** Two photos; the first has three finished outputs, the second one. */
export const withOutputs: Scenario = {
  ...upscale,
  photos: 2,
  outputs: {
    1: [
      { id: 'span', label: 'SPAN ×4', quality: 'Quick', seconds: 9 },
      { id: 'hat', label: 'HAT-S ×4', quality: 'Best', seconds: 64 },
      { id: 'esrgan', label: 'RealESRGAN ×4', quality: 'Quick', seconds: 31 },
    ],
    2: [{ id: 'span2', label: 'SPAN ×4', quality: 'Quick', seconds: 8 }],
  },
};

export const empty: Scenario = { welcome: false, features: FEATURES };
export const firstRun: Scenario = { welcome: true, features: FEATURES };

export const windows: Scenario = { ...upscale, devices: 'windows', platform: 'Win32' };

export const video: Scenario = {
  ...upscale,
  photos: 0,
  video: true,
  task: 'video',
  settings: { video_interpolation: 'x2' },
};

/** A 12 s clip at 2× slower, on an engine that lists slow motion. */
export const slow: Scenario = {
  ...video,
  features: [...FEATURES, 'video_slow_motion'],
  settings: {
    video_interpolation: 'x2',
    video_interpolation_order: 'after_upscale',
    video_slow_motion: true,
  },
};

/** An interlaced PAL video (768 × 576, 25 fps) on a ready engine that can deinterlace. */
export const tape: Scenario = {
  ...video,
  worker: 'ready',
  videoFieldOrder: 'bff',
  features: [...FEATURES, 'video_deinterlace', 'stage_params_and_masks'],
  settings: {
    ...video.settings,
    video_interpolation: 'off',
    output_directory: '/Users/test/Desktop',
  },
};

/** A ready engine that can remove objects; one photo, no paint. */
export const objects: Scenario = {
  ...ready,
  features: [
    ...FEATURES,
    'image_remove_objects',
    'image_repair',
    'stage_params_and_masks',
    'patch_preview',
    'patch_remove',
  ],
  settings: { ...ready.settings, output_directory: '/Users/test/Desktop' },
};

/** A ready engine on which a step can be limited to a painted area (the host feature `step_areas`). */
export const areas: Scenario = {
  ...ready,
  features: [...FEATURES, 'image_repair', 'film_grain', 'stage_params_and_masks', 'step_areas'],
  settings: { ...ready.settings, output_directory: '/Users/test/Desktop' },
};

/** An interlaced NTSC tape (720 × 480 at 29.97 fps) on an engine that can bring film back. */
export const ntsc: Scenario = { ...tape, videoFps: 29.97 };

/** A numbered PNG sequence opened as one video (24 fps), on an engine that lists sequences. */
export const sequence: Scenario = {
  ...video,
  worker: 'ready',
  imageSequence: true,
  features: [...FEATURES, 'video_sequence_input'],
  settings: { ...video.settings, video_interpolation: 'off' },
};

/** A shaky 1080p clip on a ready engine that can stabilise. */
export const shaky: Scenario = {
  ...video,
  worker: 'ready',
  videoSource: true,
  features: [...FEATURES, 'video_stabilise', 'stage_params_and_masks'],
  settings: {
    ...video.settings,
    video_interpolation: 'off',
    output_directory: '/Users/test/Desktop',
  },
};

/** A noisy 1080p clip on a ready engine that can take out noise over time. */
export const noisyClip: Scenario = {
  ...video,
  worker: 'ready',
  videoSource: true,
  features: [...FEATURES, 'video_temporal_denoise', 'stage_params_and_masks'],
  settings: {
    ...video.settings,
    video_interpolation: 'off',
    output_directory: '/Users/test/Desktop',
  },
};

/** A noisy clip whose section preview runs in the fake host and ends with a clip. */
export const sectionClip: Scenario = {
  ...noisyClip,
  estimateSeconds: 40,
  sectionRun: {},
};

/** Two photos on an engine that repairs marks; the first has three marks painted on its sky. */
export const scratched: Scenario = {
  ...ready,
  photos: 2,
  features: [...FEATURES, 'image_repair', 'stage_params_and_masks'],
  settings: { ...ready.settings, output_directory: '/Users/test/Desktop' },
  marks: {
    1: [
      { mode: 'paint', size: 18, points: [310, 150] },
      { mode: 'paint', size: 14, points: [520, 230, 560, 236, 600, 250] },
      { mode: 'paint', size: 22, points: [940, 120] },
    ],
  },
};

/** `scratched` on an engine that finds marks by itself: a search finds 312. */
export const dusty: Scenario = {
  ...scratched,
  features: [...(scratched.features ?? []), 'dust_find'],
};

/**
 * `scratched` on an engine that fills the wider marks with MI-GAN, which is not downloaded: the
 * first start with a painted photo fetches it. The plan wants its 28 MB, and the patch's chip
 * names it.
 */
export const scratchedModel: Scenario = {
  ...scratched,
  features: [...(scratched.features ?? []), 'image_repair_model'],
};

/**
 * The preview on a photo with the longest plan the window can show: Dust & scratches (three
 * marks), Low light, Background, the four fixes and the 4× upscale, every model downloaded. The
 * bar has nine chips with Original.
 */
export const patchNine: Scenario = {
  ...scratched,
  features: [
    ...(scratched.features ?? []),
    'image_lowlight',
    'image_background_removal',
    'patch_preview',
  ],
  installed: [
    'localsr_quick_x4_v1',
    'nafnet_gopro_deblur',
    'fbcnn_color',
    'denoise_realplksr_1x',
    'ddcolor_modelscope',
    'cidnet_lowlight',
    'birefnet_general',
  ],
  settings: {
    ...ready.settings,
    output_directory: '/Users/test/Desktop',
    output_scale: 4,
    step_stages: [
      { step: 'repair' },
      { step: 'lowlight', model_id: 'cidnet_lowlight', params: { lowlight_strength: 0.5 } },
      { step: 'remove_background', model_id: 'birefnet_general' },
    ],
    fix_stages: [
      { fix: 'blur', model_id: 'nafnet_gopro_deblur' },
      { fix: 'jpeg', model_id: 'fbcnn_color' },
      { fix: 'noise', model_id: 'denoise_realplksr_1x' },
      { fix: 'colour', model_id: 'ddcolor_modelscope' },
    ],
    fixes: ['blur', 'jpeg', 'noise', 'colour'],
  },
};

/** Two finished results of photo 1 on a host with pair slots: an upscale and an Edit at 512 px. */
export const withEdit: Scenario = {
  ...ready,
  pairs: true,
  finished: true,
  outputs: {
    1: [
      { id: 'edit', label: 'Qwen Edit', edit: { width: 512, height: 320 } },
      { id: 'span', label: 'SPAN ×4' },
    ],
  },
};

/** One photo with an upscale and two Edit results, the way the Outputs tab lists them. */
export const withEdits: Scenario = {
  ...ready,
  pairs: true,
  finished: true,
  outputs: {
    1: [
      { id: 'edit2', label: 'FLUX.2 klein 4B', seconds: 61, edit: { width: 512, height: 320 } },
      { id: 'edit1', label: 'FLUX.2 klein 4B', seconds: 48, edit: { width: 512, height: 320 } },
      { id: 'span', label: 'SPAN ×4', quality: 'Quick', seconds: 31 },
    ],
  },
};

// A 6400 x 4268 result in 1024 px tiles: seven columns and five rows, 35 tiles.
const tile = (column: number, row: number): [number, number, number, number] => [
  column * 1024,
  row * 1024,
  Math.min(1024, 6400 - column * 1024),
  Math.min(1024, 4268 - row * 1024),
];

/** Photo 1 was stopped after ten of its 35 tiles and kept; an earlier run finished. */
export const withUnfinished: Scenario = {
  ...ready,
  pairs: true,
  finished: true,
  outputs: {
    1: [
      {
        id: 'hat-part',
        label: 'HAT-S ×4',
        quality: 'Best',
        seconds: 48,
        partial: {
          tiles: Array.from({ length: 10 }, (_, index) => tile(index % 7, Math.floor(index / 7))),
          total: 35,
        },
      },
      { id: 'span', label: 'SPAN ×4', quality: 'Quick', seconds: 9 },
    ],
  },
};

const chain = [
  'SCUNet GAN',
  'FBCNN colour',
  'NAFNet GoPro Deblur',
  'DDColor ModelScope',
  'CodeFormer',
  'HAT-L ×4 SRx4 ImageNet-pretrain',
];

/** Four results of photo 1 that each ran every fix and a long chain of models. */
export const withLongDetails: Scenario = {
  ...ready,
  outputs: {
    1: ['one', 'two', 'three', 'four'].map((id, index) => ({
      id,
      label: `${chain[5 - index]} run ${index + 1}`,
      quality: 'Best',
      seconds: 100 + index,
      stages: chain,
      fixes: ['noise', 'jpeg', 'blur', 'colour', 'faces'],
    })),
  },
};

/** A video with two finished results and one stopped after two frames, on a host with pair slots. */
export const videoUnfinished: Scenario = {
  pairs: true,
  photos: 1,
  video: true,
  videoCompare: true,
  videoPartial: true,
  task: 'video',
};

/** Real PyAV test clips (30/24/60 fps, 1s unfinished, audio overhang) with burned-in frame counters. */
export const videoSync: Scenario = {
  pairs: true,
  photos: 0,
  video: true,
  videoSyncCompare: true,
  task: 'video',
};

/** A 16 GB Mac whose engine lists Quick for edits, Qwen Compact chosen, nothing downloaded. */
export const qwenMac16: Scenario = {
  devices: 'mac',
  platform: 'MacIntel',
  memoryGb: 16,
  photos: 1,
  task: 'edit',
  worker: 'ready',
  editRuntime: '/fixture/sd-cli',
  features: ['image_edit', 'edit_placement', 'edit_lightning'],
  settings: { edit_model_id: 'qwen_edit_2511_q2_k', edit_max_dimension: 512 },
  installed: [],
  concurrentDownloads: true,
};

/** A 36 GB Mac: five of Qwen's six sizes fit, and only Full detail (Q8_0, 48 GB) does not. */
export const qwenMac36: Scenario = { ...qwenMac16, memoryGb: 36 };

/** A 16 GB graphics card with Qwen Q4_K_M and the Lightning file installed. */
export const qwenCard: Scenario = {
  devices: 'cuda',
  platform: 'Win32',
  memoryGb: 16,
  photos: 1,
  task: 'edit',
  worker: 'ready',
  editRuntime: '/fixture/sd-cli',
  features: ['image_edit', 'edit_placement', 'edit_expert', 'edit_lightning'],
  settings: { edit_model_id: 'qwen_edit_2511_q4_k_m', edit_max_dimension: 512 },
  installed: ['qwen_edit_2511_q4_k_m', 'qwen_edit_2511_lightning_4step'],
};

/**
 * Twelve photos on a 16 GB Mac with Qwen Compact and the Lightning file installed, Quick, two
 * edits measured at 140 s each, the batch scope chosen.
 */
export const editBatch: Scenario = {
  ...qwenMac16,
  photos: 12,
  installed: ['qwen_edit_2511_q2_k', 'qwen_edit_2511_lightning_4step'],
  settings: { ...qwenMac16.settings, edit_speed: 'lightning', batch_mode: true },
  estimateEditSeconds: 140,
  editMeasured: true,
};

/** `editBatch` whose Start runs: the first edit done after 2 min 5 s, the second at 38%. */
export const editBatchRunning: Scenario = {
  ...editBatch,
  rows: {
    1: { status: 'completed', progress: 100, elapsed_seconds: 125 },
    2: { status: 'running', progress: 38 },
  },
};

const COLOURISE =
  'Add natural colour to this black-and-white photo. Keep the faces, the lighting and every detail unchanged.';

/** The fields every recipe has, as the host stores them for an Edit recipe. */
const editRecipe = {
  task: 'edit',
  model_id: '',
  output_scale: 4,
  tile_size: 256,
  halo: 32,
  precision: 'fp32',
  safe_memory: false,
  output_format: 'png',
  edit_model_id: 'qwen_edit_2511_q2_k',
  edit_speed: 'lightning',
  edit_steps: 0,
  edit_max_dimension: 512,
  edit_seed: 42,
};

/** `editBatch` with one photo, two Edit recipes (one pinned) and one Enhance recipe. */
export const editRecipes: Scenario = {
  ...editBatch,
  photos: 1,
  recipes: [
    { ...editRecipe, id: 'colourise', name: 'Colourise prints', edit_prompt: COLOURISE },
    {
      task: 'upscale',
      id: 'phone',
      name: 'Phone photos',
      model_id: 'span_photo_x4',
      output_scale: 4,
      tile_size: 512,
      halo: 32,
      precision: 'fp32',
      safe_memory: false,
      fixes: ['noise'],
      stages: [
        { kind: 'restore', model_id: 'scunet_color_real_psnr', fix: 'noise' },
        { kind: 'upscale', model_id: 'span_photo_x4' },
      ],
    },
    {
      ...editRecipe,
      id: 'date',
      name: 'Remove the date stamp',
      edit_prompt:
        'Remove the date stamp in the lower right corner. Keep everything else unchanged.',
      edit_model_id: 'qwen_edit_2511_q3_k_s',
      edit_speed: 'full',
      edit_steps: 40,
    },
  ],
  settings: { ...editBatch.settings, batch_mode: false, recipe_pins: ['colourise', 'phone'] },
};

/**
 * A Windows portable copy on a USB stick: its data folder beside the app with 41 GB free, and
 * a new version the copy only reports.
 */
export const portableStick: Scenario = {
  ...windows,
  portable: {
    dataDirectory: 'E:\\LocalSR\\LocalSR-Data',
    folderName: 'LocalSR-Data',
    freeBytes: 41_000_000_000,
  },
  target: 'windows-x86_64-cpu-native',
  update: '0.7.1-beta',
};

/**
 * `scenario` with Content left at Photo. The fixture picture is a flat drawing, so the Content
 * guess would read it as an illustration and switch to an anime upscaler.
 */
export const asPhoto = (scenario: Scenario): Scenario => ({
  ...scenario,
  settings: { ...scenario.settings, auto_detect_content: false },
});
