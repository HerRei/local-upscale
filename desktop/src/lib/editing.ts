import type { Fit } from './plan';
import type {
  CapabilityInfo,
  DeviceInfo,
  EditModel,
  EditPlacement,
  EditSpeed,
  UiSettings,
} from './types';

export const EDIT_GIB = 1024 ** 3;
const EDIT_MIB = 1024 ** 2;

/** The model families in the editing catalog, in the order they are shown and preferred. */
export const EDIT_FAMILIES: { id: string; label: string; summary: string }[] = [
  {
    id: 'qwen-image-edit-2511',
    label: 'Qwen Image Edit 2511',
    summary: 'Edits a photo from a written instruction · Apache-2.0',
  },
  {
    id: 'flux2-klein-4b',
    label: 'FLUX.2 klein 4B',
    summary: 'Fast 4-step editor for 16 GB computers · Apache-2.0',
  },
  {
    id: 'mage-flow-edit-turbo',
    label: 'Mage-Flow-Edit-Turbo',
    // The catalog marks the bundle `cpu_only`: it runs on the CPU on every computer, as its
    // GPU output was wrong on Metal and under Vulkan.
    summary: '4-step editor (CPU only) · MIT',
  },
];

export interface CustomEditFamilySpec {
  id: string;
  label: string;
  summary: string;
  needsVision: boolean;
  defaultSteps: number;
  cfgScale: number;
}

/** Families the bundled stable-diffusion.cpp revision supports for local custom files. */
export const CUSTOM_EDIT_FAMILIES: CustomEditFamilySpec[] = [
  {
    id: 'qwen-image-edit-2511',
    label: 'Qwen Image Edit 2511',
    summary: 'Edits a photo from a written instruction',
    needsVision: true,
    defaultSteps: 40,
    cfgScale: 2.5,
  },
  {
    id: 'qwen-image-2.1',
    label: 'Qwen Image 2.1',
    summary: 'Edits a photo with Qwen Image 2.1',
    needsVision: true,
    defaultSteps: 40,
    cfgScale: 6.0,
  },
  {
    id: 'flux2-klein',
    label: 'FLUX.2 klein',
    summary: 'Fast 4-step editor',
    needsVision: false,
    defaultSteps: 4,
    cfgScale: 1.0,
  },
  {
    id: 'mage-flow-edit-turbo',
    label: 'Mage-Flow-Edit-Turbo',
    summary: '4-step editor (CPU only)',
    needsVision: true,
    defaultSteps: 4,
    cfgScale: 1.0,
  },
];

export function customEditFamilySpec(family: string): CustomEditFamilySpec {
  return CUSTOM_EDIT_FAMILIES.find((item) => item.id === family) ?? CUSTOM_EDIT_FAMILIES[0];
}

export const EDIT_FIT_LABELS: Record<Fit, string> = {
  runs: 'Fits this computer',
  heavy: 'Needs most of the memory',
  too_heavy: 'Too heavy for this computer',
  unknown: '',
};

/**
 * A plain name for a quantization. People choose between sizes, not GGUF
 * formats; the technical name stays in the library's details.
 */
export function editVariantName(model: Pick<EditModel, 'quantization' | 'variant_name'>): string {
  if (model.variant_name) return model.variant_name;
  const bits = Number(/^Q(\d)/i.exec(model.quantization)?.[1] ?? 0);
  if (bits >= 8) return 'Full detail';
  if (bits >= 5) return 'High detail';
  if (bits === 4) return 'Balanced';
  return bits ? 'Compact' : model.quantization;
}

export function editFamilyLabel(family: string): string {
  return (
    EDIT_FAMILIES.find((candidate) => candidate.id === family)?.label ??
    CUSTOM_EDIT_FAMILIES.find((candidate) => candidate.id === family)?.label ??
    family
  );
}

export function editFamilySummary(family: string): string {
  return (
    EDIT_FAMILIES.find((candidate) => candidate.id === family)?.summary.split(' · ')[0] ??
    CUSTOM_EDIT_FAMILIES.find((candidate) => candidate.id === family)?.summary ??
    ''
  );
}

/** Editing runs natively on Apple Silicon (Metal) or a CUDA/ROCm card; never on the CPU. */
export function editingDevices(capabilities: CapabilityInfo): DeviceInfo[] {
  return capabilities.devices.filter(
    (device) => device.id === 'mps' || /^cuda(?::\d+)?$/.test(device.id),
  );
}

/** The GPU an edit uses: the chosen hardware when it can edit, otherwise the first that can. */
export function editDevice(
  capabilities: CapabilityInfo,
  settings: Pick<UiSettings, 'device_id'>,
): DeviceInfo | undefined {
  const devices = editingDevices(capabilities);
  return devices.find((device) => device.id === settings.device_id) ?? devices[0];
}

/**
 * Whether the engine runs the bundle on the CPU backend on every computer (the catalog's
 * `cpu_only`: Mage-Flow-Edit-Turbo, whose GPU output was blank on Metal and noise under
 * Vulkan). It then keeps every part in system memory, ignores the GPU placement and the
 * card's memory (`edit_memory.runs_on_cpu`).
 */
export function editRunsOnCpu(model: Pick<EditModel, 'cpu_only'> | undefined): boolean {
  return Boolean(model?.cpu_only);
}

/**
 * A CPU-only bundle beside a dedicated card: system memory decides, as on a Mac, with the
 * host's reserve instead of macOS's (`edit_memory._plan_on_host`). A Mac's own rules stand.
 */
function editInHostMemory(model: Pick<EditModel, 'cpu_only'>, device?: DeviceInfo): boolean {
  return editRunsOnCpu(model) && Boolean(device) && device?.id !== 'mps';
}

/**
 * The memory that decides which bundle fits. A Mac's GPU shares the system
 * memory, so the whole bundle has to fit in unified memory. A dedicated card
 * holds the diffusion model while the text encoder runs from system RAM;
 * drivers report a little under the nominal size, so a quarter GiB is added.
 */
export function editCapacity(
  capabilities: CapabilityInfo,
  device?: DeviceInfo,
  model?: Pick<EditModel, 'cpu_only'>,
): number {
  if (!device) return 0;
  if (device.id === 'mps' || (model && editInHostMemory(model, device))) {
    return capabilities.system_ram_total;
  }
  return device.total_memory + EDIT_GIB / 4;
}

/**
 * The smallest whole-GB system memory that admits a CPU-only bundle beside a dedicated GPU:
 * its peak plus the host's reserve for other apps, which grows with the memory. 0 without a
 * peak.
 */
export function editHostMemoryGb(model: EditModel): number {
  const peak = editPeakEstimate(model);
  if (!peak) return 0;
  let gb = Math.ceil(peak / EDIT_GIB);
  while (gb * EDIT_GIB - editReserve(gb * EDIT_GIB, false) < peak) gb++;
  return gb;
}

/** What the bundle needs on this device: Mac memory, a card's memory, or system memory. */
export function editRequirement(model: EditModel, device?: DeviceInfo): number {
  if (editInHostMemory(model, device)) {
    return (editHostMemoryGb(model) || model.min_unified_memory_gb) * EDIT_GIB;
  }
  return (device?.id === 'mps' ? model.min_unified_memory_gb : model.min_vram_gb) * EDIT_GIB;
}

export function editModelFits(
  model: EditModel,
  capabilities: CapabilityInfo,
  device?: DeviceInfo,
): boolean {
  if (!device) return false;
  const peak = editPeakEstimate(model);
  if (editInHostMemory(model, device) && peak) {
    const total = capabilities.system_ram_total;
    return total > 0 && peak + editReserve(total, false) <= total;
  }
  return editCapacity(capabilities, device, model) >= editRequirement(model, device);
}

/**
 * Catalog starting profile against this computer; the worker re-checks live memory before
 * loading. `quick` is whether the edit runs with the speed add-on, which adds its memory.
 */
export function editFitFor(
  model: EditModel,
  capabilities: CapabilityInfo,
  device?: DeviceInfo,
  quick = false,
): Fit {
  if (!device || !editCapacity(capabilities, device, model)) return 'unknown';
  if (!editModelFits(model, capabilities, device)) return 'too_heavy';
  // On a Mac, and for a CPU-only bundle in system memory, the bundle's peak plus the engine's
  // reserve for other apps is what has to be free; above two thirds of the memory the edit
  // starts only when little else is open.
  const hostMemory = editInHostMemory(model, device);
  if (device.id === 'mps' || hostMemory) {
    const total = capabilities.system_ram_total;
    if (editPeakEstimate(model, quick) + editReserve(total, !hostMemory) > total * HEAVY_SHARE) {
      return 'heavy';
    }
  }
  return 'runs';
}

/** The share of a Mac's memory above which a model is listed as needing most of it. */
const HEAVY_SHARE = 2 / 3;

/** Share of a Mac's unified memory the default editing model plans to use. */
export const MAC_DEFAULT_EDIT_SHARE = 0.35;

/**
 * What the engine leaves to macOS and other apps on a Mac, or to the system and other apps
 * beside a dedicated GPU (`edit_memory.reserve_for`).
 */
export function editReserve(total: number, unified = true): number {
  return Math.max((unified ? 2 : 4) * EDIT_GIB, Math.floor(total * 0.1));
}

/**
 * What a 512 px edit needs free on a Mac without the reserve for other apps, with the speed
 * add-on when `quick`. The engine works it out and the catalog carries it
 * (`peak_unified_bytes`, `peak_unified_quick_bytes`); nothing is recomputed here, so a new
 * measurement reaches the labels once the catalog is regenerated. 0 without a number. For a
 * CPU-only bundle it is also what the engine needs free in system memory beside a dedicated
 * GPU (`_plan_on_host` asks for the same estimate).
 */
export function editPeakEstimate(model: EditModel, quick = false): number {
  return (quick ? model.peak_unified_quick_bytes : undefined) ?? model.peak_unified_bytes ?? 0;
}

/** Whether the edit runs with the model's speed add-on: Quick is offered and chosen. */
export function editRunsQuick(
  settings: Pick<UiSettings, 'edit_speed'>,
  model: EditModel | undefined,
  addons: readonly EditModel[] | undefined,
  features: readonly string[],
): boolean {
  return editSpeed(settings, model, editSpeedAddon(model, addons, features)) === 'lightning';
}

export type EditPromptKind = 'removal' | 'whole_picture' | 'light_mood';
export type EditPreferredFamily = 'flux2-klein-4b' | 'qwen-image-edit-2511';

export interface EditPromptHint {
  kind: EditPromptKind;
  family: EditPreferredFamily;
}

const UNCHANGED_CLAUSE_RE = /\bkeep\b[^.!?]*\bunchanged\b/gi;

const REMOVAL_PATTERNS: readonly RegExp[] = [
  /\b(?:remove|removes|removed|removing|removal)\b/gi,
  /\b(?:erase|erases|erased|erasing)\b/gi,
  /\b(?:delete|deletes|deleted|deleting)\b/gi,
  /\bget\s+rid\s+of\b/gi,
];

const WHOLE_PICTURE_PATTERNS: readonly RegExp[] = [
  /\bblack[\s-]+and[\s-]+white\b/gi,
  /\bb\s*&\s*w\b/gi,
  /\b(?:monochrome|gr[ae]yscale|sepia)\b/gi,
  /\bcolou?ri[sz](?:e|es|ed|ing)\b/gi,
  /\brecolou?r(?:s|ed|ing)?\b/gi,
  /\badd\s+(?:natural\s+)?colou?rs?\b/gi,
  /\bsnow(?:y|ing|ed|fall|storm)?\b/gi,
  /\bwinter\b/gi,
  /\breplac(?:e|es|ed|ing)\b/gi,
  /\bswap(?:s|ped|ping)?\b/gi,
  /\b(?:watercolou?r|oil\s+painting|sketch|cartoon|anime)\b/gi,
];

const LIGHT_MOOD_PATTERNS: readonly RegExp[] = [
  // Avoid "lightweight", "lighter", and colour modifiers such as "light grey" or "light blue".
  /\blight(?!(?:er|est|ly|weight)\b)(?!\s+(?:grey|gray|blue|green|red|pink|yellow|brown|purple|orange|beige|tan)\b)(?:s|ed|ing)?\b/gi,
  /\b(?:lamp|sun|moon|day|candle)light\b/gi,
  /\blamps?\b/gi,
  /\blit(?:\s+up)?\b/gi,
  /\bsun(?:ny|rise|set|shine)?\b/gi,
  /\bmoon\b/gi,
  /\bgolden\s+hour\b/gi,
  /\btwi\s*light\b/gi,
  /\b(?:dusk|dawn|evening)\b/gi,
  /\bshadows?\b/gi,
  /\billuminat(?:e|es|ed|ing)\b/gi,
  /\bglow(?:s|ing)?\b/gi,
  /\bbrighten(?:s|ed|ing)?\b/gi,
  /\bdarken(?:s|ed|ing)?\b/gi,
  /\bsk(?:y|ies)\b/gi,
  /\bclouds?\b/gi,
  /\b(?:cloudy|overcast)\b/gi,
  /\bstorm(?:y|s)?\b/gi,
  /\brain(?:y|ing|fall)?\b/gi,
  /\b(?:fog|foggy|mist|misty)\b/gi,
  /\bmood(?:y)?\b/gi,
  /\batmospher(?:e|ic)\b/gi,
  /\bnight(?:\s*time)?\b/gi,
  /\bnighttime\b/gi,
  /\b(?:wet|damp)\b/gi,
  /\bpuddles?\b/gi,
];

function countPatternMatches(text: string, patterns: readonly RegExp[]): number {
  let count = 0;
  for (const pattern of patterns) {
    count += text.match(pattern)?.length ?? 0;
  }
  return count;
}

/**
 * Classifies an editing prompt into the edit type that favoured either FLUX.2 klein 4B
 * (removals, whole-picture changes and object replacements) or Qwen Image Edit 2511
 * (light, sky and mood) in blind testing. Returns undefined when the prompt gives no clear hint.
 */
export function classifyEditPrompt(prompt: string): EditPromptHint | undefined {
  const active = prompt.replace(UNCHANGED_CLAUSE_RE, ' ').trim();
  if (!active) return undefined;
  if (countPatternMatches(active, REMOVAL_PATTERNS) > 0) {
    return { kind: 'removal', family: 'flux2-klein-4b' };
  }
  const wholePicture = countPatternMatches(active, WHOLE_PICTURE_PATTERNS);
  const lightMood = countPatternMatches(active, LIGHT_MOOD_PATTERNS);
  if (wholePicture > lightMood) {
    return { kind: 'whole_picture', family: 'flux2-klein-4b' };
  }
  if (lightMood > wholePicture) {
    return { kind: 'light_mood', family: 'qwen-image-edit-2511' };
  }
  return undefined;
}

function pickEditModel(
  pool: EditModel[],
  capabilities: CapabilityInfo,
  device: DeviceInfo | undefined,
  quickFor: (model: EditModel) => boolean,
  preferredFamily?: EditPreferredFamily,
): EditModel | undefined {
  const pickFrom = (candidates: EditModel[]): EditModel | undefined => {
    if (!candidates.length) return undefined;
    const families =
      preferredFamily &&
      candidates.some((model) => model.family === 'qwen-image-edit-2511') &&
      candidates.some((model) => model.family === 'flux2-klein-4b')
        ? [
            ...EDIT_FAMILIES.filter((family) => family.id === preferredFamily),
            ...EDIT_FAMILIES.filter((family) => family.id !== preferredFamily),
          ]
        : EDIT_FAMILIES;
    for (const family of families) {
      const match = candidates.filter((model) => model.family === family.id).at(-1);
      if (match) return match;
    }
    return undefined;
  };
  if (device?.id === 'mps') {
    const budget = capabilities.system_ram_total * MAC_DEFAULT_EDIT_SHARE;
    const comfortable = pool.filter(
      (model) =>
        model.quantization !== 'Q2_K' &&
        editModelFits(model, capabilities, device) &&
        editPeakEstimate(model, quickFor(model)) <= budget,
    );
    const match = pickFrom(comfortable);
    if (match) return match;
  }
  const fitting = pool.filter((model) => editModelFits(model, capabilities, device));
  return pickFrom(fitting);
}

/**
 * The bundle a computer starts with. On a Mac: the preferred family's largest
 * bundle whose engine peak stays within 35% of unified memory, leaving the rest to macOS and
 * open apps. `quickFor` says whether a model's edits run Quick: the add-on's memory then counts
 * (with Quick, 16 GB → FLUX.2 klein Q4_0, 24–36 GB → FLUX.2 klein Q8_0, 48 GB → Qwen Q3_K_S,
 * 64 GB → Q6_K, 96 GB → Q8_0; with Best, 36 GB → Qwen Q3_K_S and 48 GB → Q4_K_M). Qwen at 2 bits
 * is left to an explicit choice: FLUX.2 klein Q8_0 is the faster default there.
 * When `prompt` matches an edit type and both FLUX.2 klein and Qwen Image Edit fit and are
 * installed or downloadable, the preferred family is tried first.
 * A dedicated GPU, and a Mac where nothing fits the share, take the preferred
 * family's largest bundle that fits; otherwise the smallest bundle of all.
 */
export function recommendAnyEditModel(
  listed: EditModel[],
  capabilities: CapabilityInfo,
  device?: DeviceInfo,
  quickFor: (model: EditModel) => boolean = () => false,
  prompt = '',
): EditModel | undefined {
  // A speed add-on shares the catalog file but is never a model to edit with: as "the
  // smallest bundle of all" it would win the last fallback below. A size that is an alternative
  // to another (Qwen Small beside Q2_K) is offered in its place, never started with.
  const models = listed.filter((model) => !model.kind && !model.alternative_to);
  const preferredFamily = classifyEditPrompt(prompt)?.family;
  const usable = models.filter((model) => model.installed || model.automated_download_allowed);
  const match =
    pickEditModel(usable, capabilities, device, quickFor, preferredFamily) ??
    pickEditModel(models, capabilities, device, quickFor);
  if (match) return match;
  const size = (model: EditModel): number =>
    model.total_size_bytes || model.files.reduce((total, file) => total + file.size_bytes, 0);
  return [...models].sort((left, right) => size(left) - size(right))[0];
}

/** The engine feature for `speed` and `lightning_lora_path` on an edit job. */
export const EDIT_LIGHTNING_FEATURE = 'edit_lightning';

/**
 * The speed add-on Quick uses with this model: the add-on of the model's family, while the
 * engine lists `edit_lightning`. Your own edit model gets none.
 */
export function editSpeedAddon(
  model: EditModel | undefined,
  addons: readonly EditModel[] | undefined,
  features: readonly string[],
): EditModel | undefined {
  if (!model || model.model_id === '__custom__' || !features.includes(EDIT_LIGHTNING_FEATURE)) {
    return undefined;
  }
  return addons?.find(
    (addon) =>
      addon.kind === 'speed_addon' && addon.speed === 'lightning' && addon.family === model.family,
  );
}

/** The add-on's own name in the library and the download line: `Lightning 4-step`. */
export function editAddonName(addon: Pick<EditModel, 'name'>): string {
  return addon.name.split(' · ').at(-1) ?? addon.name;
}

/**
 * The speed an edit runs, null when Quick is not offered (no add-on). The user's saved
 * choice wins; until there is one it is `lightning`, unless the model is installed and its
 * add-on is not, so an existing install edits as before without a new download. The host's
 * planner applies the same rule (`edit_speed` in src-tauri/src/editing.rs).
 */
export function editSpeed(
  settings: Pick<UiSettings, 'edit_speed'>,
  model: EditModel | undefined,
  addon: EditModel | undefined,
): EditSpeed | null {
  if (!addon) return null;
  if (settings.edit_speed) return settings.edit_speed;
  return model?.installed && !addon.installed ? 'full' : 'lightning';
}

/** Steps the edit runs: the add-on's in Quick, else the saved number or the model's own. */
export function editStepsFor(
  settings: Pick<UiSettings, 'edit_steps'>,
  model: EditModel,
  speed: EditSpeed | null,
  addon: EditModel | undefined,
): number {
  if (speed === 'lightning' && addon) return addon.default_steps;
  return settings.edit_steps || model.default_steps;
}

export interface EditExpertState {
  textEncoder: EditPlacement;
  vae: EditPlacement;
  vramLimitMb: number;
  allowAnySize: boolean;
}

export interface EditVramOption {
  value: number;
  label: string;
}

const DEFAULT_EXPERT: EditExpertState = {
  textEncoder: 'auto',
  vae: 'auto',
  vramLimitMb: 0,
  allowAnySize: false,
};

function validPlacement(value: string | undefined): EditPlacement {
  return value === 'gpu' || value === 'cpu' ? value : 'auto';
}

/** GPU memory choices for a discrete card: Automatic plus whole-GB bounds from 4 GB up. */
export function editVramOptions(device?: DeviceInfo): EditVramOption[] {
  const options: EditVramOption[] = [{ value: 0, label: 'Automatic' }];
  if (!device || device.id === 'mps') return options;
  const maxGb = Math.floor((device.total_memory + EDIT_GIB / 4) / EDIT_GIB);
  const totalMb = Math.floor(device.total_memory / EDIT_MIB);
  for (let gb = 4; gb <= maxGb; gb++) {
    options.push({ value: Math.min(gb * 1024, totalMb), label: `Up to ${gb} GB` });
  }
  return options;
}

/** The four expert values that apply to this engine, device and model. */
export function editExpert(
  settings: Pick<
    UiSettings,
    'edit_text_encoder' | 'edit_vae' | 'edit_vram_limit_mb' | 'edit_allow_any_size'
  >,
  model: EditModel | undefined,
  device: DeviceInfo | undefined,
  features: readonly string[],
): EditExpertState {
  if (!device || !features.includes('edit_placement')) return { ...DEFAULT_EXPERT };
  const isMac = device.id === 'mps';
  // The engine puts a CPU-only bundle's parts on the CPU whatever is chosen, and its card's
  // memory plays no part.
  const cpuOnly = editRunsOnCpu(model);
  const textEncoder = cpuOnly ? 'auto' : validPlacement(settings.edit_text_encoder);
  const vae = cpuOnly ? 'auto' : validPlacement(settings.edit_vae);
  if (!features.includes('edit_expert') || isMac) {
    return { textEncoder, vae, vramLimitMb: 0, allowAnySize: false };
  }
  const savedLimit = settings.edit_vram_limit_mb ?? 0;
  let vramLimitMb = 0;
  if (savedLimit > 0 && !cpuOnly) {
    const choices = editVramOptions(device)
      .map((option) => option.value)
      .filter((value) => value > 0);
    if (choices.length) {
      const notAbove = choices.filter((value) => value <= savedLimit);
      vramLimitMb = notAbove.length ? notAbove[notAbove.length - 1] : choices[0];
    }
  }
  return {
    textEncoder,
    vae,
    vramLimitMb,
    allowAnySize: Boolean(settings.edit_allow_any_size),
  };
}

/** Human-readable phrases for each active expert override, in display order. */
export function editExpertChanges(expert: EditExpertState): string[] {
  const changes: string[] = [];
  if (expert.textEncoder !== 'auto') {
    changes.push(`Text encoder on the ${expert.textEncoder === 'cpu' ? 'CPU' : 'GPU'}`);
  }
  if (expert.vae !== 'auto') {
    changes.push(`VAE on the ${expert.vae === 'cpu' ? 'CPU' : 'GPU'}`);
  }
  if (expert.vramLimitMb > 0) {
    changes.push(`GPU memory up to ${Math.round(expert.vramLimitMb / 1024)} GB`);
  }
  if (expert.allowAnySize) {
    changes.push('Any edit size');
  }
  return changes;
}

/**
 * The longest edit edge recommended for this model, computer and expert settings,
 * matching the engine's size fit on discrete cards and Mac memory tiers on Apple Silicon.
 */
export function editRecommendedSize(
  model: EditModel | undefined,
  capabilities: CapabilityInfo,
  device: DeviceInfo | undefined,
  expert: EditExpertState,
  addon?: EditModel,
): number {
  if (!device) return 512;
  if (device.id === 'mps') {
    return capabilities.system_ram_total < 36 * EDIT_GIB
      ? 512
      : capabilities.system_ram_total < 48 * EDIT_GIB
        ? 768
        : 1024;
  }
  if (!model) return 512;
  if (editInHostMemory(model, device)) return editHostRecommendedSize(model, capabilities);
  const total = device.total_memory;
  const free = device.free_memory || total;
  const reserve = Math.max(EDIT_GIB, Math.floor(total * 0.08));
  const budget =
    expert.vramLimitMb > 0
      ? expert.vramLimitMb * EDIT_MIB
      : Math.min(Math.floor(total * 0.9), free - reserve);
  const size = (role: string): number =>
    model.files
      .filter((file) => file.role === role)
      .reduce((sum, file) => sum + file.size_bytes, 0);
  // The engine holds the Lightning LoRA with the transformer on a card (`lora_footprint`).
  const diffusion =
    size('diffusion') + (addon?.files ?? []).reduce((sum, file) => sum + file.size_bytes, 0);
  const vae = size('vae');
  const encoders = size('text_encoder') + size('vision');
  for (const candidate of [1024, 768] as const) {
    const working = EDIT_GIB * (candidate / 512) ** 2;
    if (diffusion + working > budget) continue;
    const vaeFits = diffusion + vae + working <= budget;
    if (expert.vae === 'gpu' && !vaeFits) continue;
    const vaeOnGpu = expert.vae === 'gpu' || (expert.vae === 'auto' && vaeFits);
    if (
      expert.textEncoder === 'gpu' &&
      diffusion + (vaeOnGpu ? vae : 0) + encoders + working > budget
    ) {
      continue;
    }
    return candidate;
  }
  return 512;
}

/**
 * The longest edit edge recommended for a CPU-only bundle held in system memory: the largest
 * size whose estimate (the 512 px peak plus the engine's larger working buffers) and the
 * host's reserve stay within two thirds of the memory, so it starts with a few apps open. The
 * engine itself takes the largest size that fits what is free, unless any size is allowed.
 */
function editHostRecommendedSize(model: EditModel, capabilities: CapabilityInfo): number {
  const total = capabilities.system_ram_total;
  const peak = editPeakEstimate(model);
  if (!total || !peak) return 512;
  const activations = (limit: number): number => 1.5 * EDIT_GIB * (limit / 512) ** 2;
  for (const candidate of [1024, 768] as const) {
    const needed = peak + 1.1 * (activations(candidate) - activations(512));
    if (needed + editReserve(total, false) <= total * HEAVY_SHARE) return candidate;
  }
  return 512;
}

/** The edit size shown in the panel and sent to the engine. */
export function editSizeFor(
  savedSize: number,
  recommendedSize: number,
  expert: Pick<EditExpertState, 'allowAnySize'>,
): number {
  return expert.allowAnySize ? savedSize : Math.min(savedSize, recommendedSize);
}

/** Output size of an edit: fit inside the limit, aligned to 32 pixels like the worker does. */
export function editDimensions(width: number, height: number, limit: number): [number, number] {
  const ratio = Math.min(1, limit / Math.max(1, width, height));
  const align = (value: number): number => Math.max(32, Math.floor((value * ratio) / 32) * 32);
  return [align(width), align(height)];
}

/** What this computer offers, for the sentence beside a bundle's requirement. */
export function editHardwareLabel(
  capabilities: CapabilityInfo,
  device?: DeviceInfo,
  model?: Pick<EditModel, 'cpu_only'>,
): string {
  if (!device) return 'No Apple Silicon or CUDA/ROCm GPU was detected';
  const gb = Math.round(editCapacity(capabilities, device, model) / EDIT_GIB);
  if (device.id === 'mps') return `this Mac has ${gb} GB of unified memory`;
  return model && editInHostMemory(model, device)
    ? `this computer has ${gb} GB of memory`
    : `${device.name} has ${gb} GB`;
}

/**
 * The memory a bundle needs on this computer and where it is: a Mac's `unified` memory, the
 * `system` memory of a computer that runs a CPU-only bundle, or a card's `gpu` memory.
 * `gb` is 0 for a Mac size nobody measured.
 */
export function editNeededMemory(
  model: EditModel,
  device?: DeviceInfo,
): { gb: number; where: 'unified' | 'system' | 'gpu' } {
  if (device?.id === 'mps') return { gb: model.min_unified_memory_gb, where: 'unified' };
  if (editInHostMemory(model, device)) {
    return { gb: Math.round(editRequirement(model, device) / EDIT_GIB), where: 'system' };
  }
  return { gb: model.min_vram_gb, where: 'gpu' };
}

export function editRuntimeLabel(device?: DeviceInfo, model?: Pick<EditModel, 'cpu_only'>): string {
  if (model && editRunsOnCpu(model)) return 'CPU';
  return device?.id === 'mps' ? 'Metal' : 'CUDA, ROCm or Vulkan';
}
